import CryptoKit
import Darwin
import Foundation

final class AppUpdater: NSObject {
    private struct Failure: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    private let bundleIdentifier = "local.proxypanel.desktop"
    private let defaultRepository = "xiaoyoumi9924/LANE"
    private let queue = DispatchQueue(label: "local.proxypanel.app-updater")
    private let stateLock = NSLock()
    private var installing = false

    func request(
        _ body: [String: Any],
        onProgress: @escaping ([String: Any]) -> Void,
        onBeforeRestart: @escaping () -> Void,
        reply: @escaping ([String: Any]) -> Void
    ) {
        let action = body["action"] as? String ?? ""
        queue.async {
            do {
                let response: [String: Any]
                switch action {
                case "check":
                    response = try self.checkForUpdate()
                case "install":
                    response = try self.installUpdate(body: body, onProgress: onProgress, onBeforeRestart: onBeforeRestart)
                default:
                    throw Failure("无效的更新操作。")
                }
                DispatchQueue.main.async { reply(response) }
            } catch {
                DispatchQueue.main.async { reply(["error": error.localizedDescription]) }
            }
        }
    }

    private var currentVersion: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? "0.0.0"
    }

    private var currentBuild: String {
        (Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    private var repository: String {
        let configured = (Bundle.main.object(forInfoDictionaryKey: "LANEUpdateRepository") as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return isValidRepository(configured) ? configured : defaultRepository
    }

    private func isValidRepository(_ value: String) -> Bool {
        let parts = value.split(separator: "/")
        guard parts.count == 2 else { return false }
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "._-"))
        return parts.allSatisfy { part in
            !part.isEmpty && part.unicodeScalars.allSatisfy { allowed.contains($0) }
        }
    }

    static func parseVersion(_ raw: String) -> [Int]? {
        var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.hasPrefix("v") || trimmed.hasPrefix("V") {
            trimmed.removeFirst()
        }
        guard !trimmed.isEmpty else { return nil }
        let core = trimmed.split(whereSeparator: { $0 == "-" || $0 == "+" }).first.map(String.init) ?? ""
        guard !core.isEmpty else { return nil }
        let parts = core.split(separator: ".", omittingEmptySubsequences: false)
        guard !parts.isEmpty else { return nil }
        var numbers: [Int] = []
        for part in parts {
            guard !part.isEmpty, part.allSatisfy({ $0.isASCII && $0.isNumber }), let num = Int(part) else {
                return nil
            }
            numbers.append(num)
        }
        return numbers
    }

    static func isNewer(_ candidate: String, than current: String) -> Bool {
        guard let lhs = parseVersion(candidate), let rhs = parseVersion(current) else {
            return false
        }
        let count = max(lhs.count, rhs.count)
        for index in 0..<count {
            let a = index < lhs.count ? lhs[index] : 0
            let b = index < rhs.count ? rhs[index] : 0
            if a != b { return a > b }
        }
        return false
    }

    private func isTrustedGitHubURL(_ urlString: String) -> URL? {
        guard let url = URL(string: urlString),
              url.scheme?.lowercased() == "https",
              let host = url.host?.lowercased() else {
            return nil
        }
        if host == "github.com" || host == "api.github.com" || host.hasSuffix(".githubusercontent.com") {
            return url
        }
        return nil
    }

    private func performDataRequest(_ request: URLRequest) throws -> (Data, HTTPURLResponse) {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 20
        let session = URLSession(configuration: config)
        defer { session.finishTasksAndInvalidate() }

        let semaphore = DispatchSemaphore(value: 0)
        var resultData: Data?
        var resultResponse: URLResponse?
        var resultError: Error?

        let task = session.dataTask(with: request) { data, response, error in
            resultData = data
            resultResponse = response
            resultError = error
            semaphore.signal()
        }
        task.resume()
        if semaphore.wait(timeout: .now() + 22) == .timedOut {
            task.cancel()
            throw Failure("连接更新服务器超时，请检查网络或代理设置后重试。")
        }
        if let err = resultError {
            throw Failure("无法连接更新服务器：\(err.localizedDescription)")
        }
        guard let http = resultResponse as? HTTPURLResponse, let data = resultData else {
            throw Failure("更新服务器返回了无效响应。")
        }
        return (data, http)
    }

    private func checkForUpdate() throws -> [String: Any] {
        let repo = repository
        guard let url = URL(string: "https://api.github.com/repos/\(repo)/releases/latest") else {
            throw Failure("更新仓库配置无效。")
        }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
        request.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        request.setValue("2022-11-28", forHTTPHeaderField: "X-GitHub-Api-Version")
        request.setValue("LANE/\(currentVersion)", forHTTPHeaderField: "User-Agent")

        let (data, http) = try performDataRequest(request)
        if http.statusCode == 404 {
            return [
                "currentVersion": currentVersion,
                "currentBuild": currentBuild,
                "latestVersion": currentVersion,
                "hasUpdate": false,
                "noRelease": true,
                "repository": repo,
                "releaseURL": "https://github.com/\(repo)/releases",
            ]
        }
        if http.statusCode == 403 || http.statusCode == 429 {
            throw Failure("GitHub API 请求频率受限，请稍后再试。")
        }
        guard (200...299).contains(http.statusCode) else {
            throw Failure("检查更新失败（HTTP \(http.statusCode)）。")
        }
        guard let json = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw Failure("无法解析更新信息。")
        }
        if (json["draft"] as? Bool) == true || (json["prerelease"] as? Bool) == true {
            return [
                "currentVersion": currentVersion,
                "currentBuild": currentBuild,
                "latestVersion": currentVersion,
                "hasUpdate": false,
                "repository": repo,
                "releaseURL": (json["html_url"] as? String) ?? "https://github.com/\(repo)/releases",
            ]
        }

        let rawTag = (json["tag_name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard Self.parseVersion(rawTag) != nil else {
            throw Failure("远端版本标签格式不受支持（\(rawTag)）。")
        }
        let cleanLatest = (rawTag.hasPrefix("v") || rawTag.hasPrefix("V")) ? String(rawTag.dropFirst()) : rawTag
        let hasUpdate = Self.isNewer(cleanLatest, than: currentVersion)

        let assets = (json["assets"] as? [[String: Any]]) ?? []
        let zipAssets = assets.filter {
            (($0["name"] as? String) ?? "").lowercased().hasSuffix(".zip")
                && isTrustedGitHubURL(($0["browser_download_url"] as? String) ?? "") != nil
        }
        let preferredZip = zipAssets.first {
            let name = (($0["name"] as? String) ?? "").lowercased()
            return name.contains("代理分配") || name.contains("lane")
        } ?? zipAssets.first

        let shaAsset = assets.first {
            let name = (($0["name"] as? String) ?? "").lowercased()
            return (name == "sha256sums.txt" || name.hasSuffix(".sha256") || name.contains("sha256"))
                && isTrustedGitHubURL(($0["browser_download_url"] as? String) ?? "") != nil
        }

        let assetName = (preferredZip?["name"] as? String) ?? ""
        let assetSize = (preferredZip?["size"] as? Int) ?? 0
        let downloadURL = (preferredZip?["browser_download_url"] as? String) ?? ""
        let sha256URL = (shaAsset?["browser_download_url"] as? String) ?? ""
        let releaseName = ((json["name"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let notes = ((json["body"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let publishedAt = (json["published_at"] as? String) ?? ""
        let releaseURL = (json["html_url"] as? String) ?? "https://github.com/\(repo)/releases"

        return [
            "currentVersion": currentVersion,
            "currentBuild": currentBuild,
            "latestVersion": cleanLatest,
            "hasUpdate": hasUpdate && !downloadURL.isEmpty,
            "missingAsset": hasUpdate && downloadURL.isEmpty,
            "releaseName": releaseName.isEmpty ? "v\(cleanLatest)" : releaseName,
            "notes": String(notes.prefix(4000)),
            "publishedAt": publishedAt,
            "releaseURL": releaseURL,
            "assetName": assetName,
            "assetSize": assetSize,
            "downloadURL": downloadURL,
            "sha256URL": sha256URL,
            "repository": repo,
        ]
    }

    private func installUpdate(
        body: [String: Any],
        onProgress: @escaping ([String: Any]) -> Void,
        onBeforeRestart: @escaping () -> Void
    ) throws -> [String: Any] {
        stateLock.lock()
        if installing {
            stateLock.unlock()
            throw Failure("正在下载或安装更新，请稍候。")
        }
        installing = true
        stateLock.unlock()

        var handoffStarted = false
        defer {
            if !handoffStarted {
                stateLock.lock()
                installing = false
                stateLock.unlock()
            }
        }

        guard let rawDownload = body["downloadURL"] as? String,
              let downloadURL = isTrustedGitHubURL(rawDownload) else {
            throw Failure("更新包下载地址无效，仅允许从 GitHub Releases 下载。")
        }
        let targetVersion = ((body["version"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if !targetVersion.isEmpty && !Self.isNewer(targetVersion, than: currentVersion) {
            throw Failure("目标版本不高于当前版本，无需更新。")
        }
        let assetName = ((body["assetName"] as? String) ?? downloadURL.lastPathComponent)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let sha256URLString = ((body["sha256URL"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let sha256URL = sha256URLString.isEmpty ? nil : isTrustedGitHubURL(sha256URLString)
        if !sha256URLString.isEmpty && sha256URL == nil {
            throw Failure("校验文件地址无效。")
        }

        let currentAppURL = Bundle.main.bundleURL.resolvingSymlinksInPath()
        guard currentAppURL.pathExtension == "app" else {
            throw Failure("仅支持在打包后的桌面 App 中直接更新。")
        }
        let appParentURL = currentAppURL.deletingLastPathComponent()
        if currentAppURL.path.contains("/AppTranslocation/")
            || !FileManager.default.isWritableFile(atPath: appParentURL.path) {
            throw Failure("当前应用位于只读目录，请先将「代理分配.app」拖入「应用程序」文件夹后再更新。")
        }

        let emit: (String, Int, String) -> Void = { phase, percent, message in
            DispatchQueue.main.async {
                onProgress([
                    "phase": phase,
                    "percent": percent,
                    "message": message,
                ])
            }
        }

        let fm = FileManager.default
        let stageURL = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            .appendingPathComponent("lane-update-\(UUID().uuidString)", isDirectory: true)
        try fm.createDirectory(at: stageURL, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])

        var keepStageForScript = false
        defer {
            if !keepStageForScript {
                try? fm.removeItem(at: stageURL)
            }
        }

        emit("downloading", 0, "正在下载更新包…")
        let zipURL = stageURL.appendingPathComponent("update.zip")
        try downloadFile(from: downloadURL, to: zipURL) { percent in
            emit("downloading", percent, "正在下载更新包 \(percent)%…")
        }

        if let checksumURL = sha256URL {
            emit("verifying", 100, "正在校验更新包完整性…")
            try verifySHA256(zipURL: zipURL, checksumURL: checksumURL, assetName: assetName)
        }

        emit("extracting", 100, "正在解压并验证应用签名…")
        let extractDir = stageURL.appendingPathComponent("extracted", isDirectory: true)
        try fm.createDirectory(at: extractDir, withIntermediateDirectories: true)
        try runProcess("/usr/bin/ditto", arguments: ["-x", "-k", zipURL.path, extractDir.path],
                       failureMessage: "解压更新包失败，压缩包可能已损坏。")

        guard let newAppURL = findVerifiedAppBundle(in: extractDir) else {
            throw Failure("更新包内未找到有效的「代理分配.app」。")
        }
        try runProcess("/usr/bin/xattr", arguments: ["-dr", "com.apple.quarantine", newAppURL.path],
                       failureMessage: "", ignoreFailure: true)
        try runProcess("/usr/bin/codesign", arguments: ["--verify", "--strict", "--deep", newAppURL.path],
                       failureMessage: "更新包代码签名校验未通过，已中止安装。")

        emit("installing", 100, "校验通过，正在替换并重启应用…")
        let scriptURL = stageURL.appendingPathComponent("apply-update.sh")
        let backupURL = appParentURL.appendingPathComponent(".代理分配.app.prev.\(getpid())")
        let script = """
        #!/bin/sh
        set -u
        OLD_PID="$1"
        TARGET_APP="$2"
        NEW_APP="$3"
        BACKUP_APP="$4"
        STAGE_DIR="$5"

        WAITED=0
        while kill -0 "$OLD_PID" 2>/dev/null; do
            sleep 0.2
            WAITED=$((WAITED + 1))
            if [ "$WAITED" -ge 75 ]; then
                break
            fi
        done

        rm -rf "$BACKUP_APP" 2>/dev/null || true
        if ! mv "$TARGET_APP" "$BACKUP_APP"; then
            rm -rf "$STAGE_DIR" 2>/dev/null || true
            exit 1
        fi
        if ! mv "$NEW_APP" "$TARGET_APP"; then
            mv "$BACKUP_APP" "$TARGET_APP" 2>/dev/null || true
            rm -rf "$STAGE_DIR" 2>/dev/null || true
            exit 1
        fi

        rm -rf "$BACKUP_APP" "$STAGE_DIR" 2>/dev/null || true
        LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
        if [ -x "$LSREG" ]; then
            "$LSREG" -f "$TARGET_APP" >/dev/null 2>&1 || true
        fi
        /usr/bin/open -n "$TARGET_APP" >/dev/null 2>&1 || true
        """
        try script.write(to: scriptURL, atomically: true, encoding: .utf8)
        chmod(scriptURL.path, 0o700)

        let helper = Process()
        helper.executableURL = URL(fileURLWithPath: "/bin/sh")
        helper.arguments = [scriptURL.path, String(getpid()), currentAppURL.path, newAppURL.path, backupURL.path, stageURL.path]
        helper.standardInput = FileHandle.nullDevice
        helper.standardOutput = FileHandle.nullDevice
        helper.standardError = FileHandle.nullDevice
        try helper.run()

        keepStageForScript = true
        handoffStarted = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
            onBeforeRestart()
        }
        return [
            "installing": true,
            "version": targetVersion,
        ]
    }

    private func downloadFile(from url: URL, to destination: URL, onPercent: @escaping (Int) -> Void) throws {
        let delegate = DownloadRelay(onPercent: onPercent)
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 30
        config.timeoutIntervalForResource = 600
        let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }

        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.setValue("LANE/\(currentVersion)", forHTTPHeaderField: "User-Agent")
        let task = session.downloadTask(with: request)
        task.resume()
        delegate.semaphore.wait()
        defer {
            if let leftover = delegate.downloadedURL {
                try? FileManager.default.removeItem(at: leftover)
            }
        }

        if let error = delegate.error {
            throw Failure("下载更新包失败：\(error.localizedDescription)")
        }
        if let http = delegate.response as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
            throw Failure("下载更新包失败（HTTP \(http.statusCode)）。")
        }
        guard let tempFile = delegate.downloadedURL else {
            throw Failure("未能保存下载的更新包。")
        }
        try? FileManager.default.removeItem(at: destination)
        try FileManager.default.moveItem(at: tempFile, to: destination)
        delegate.downloadedURL = nil
    }

    private func verifySHA256(zipURL: URL, checksumURL: URL, assetName: String) throws {
        var request = URLRequest(url: checksumURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
        request.setValue("LANE/\(currentVersion)", forHTTPHeaderField: "User-Agent")
        let (data, http) = try performDataRequest(request)
        guard (200...299).contains(http.statusCode), let text = String(data: data, encoding: .utf8) else {
            throw Failure("无法读取更新包校验文件（SHA256SUMS）。")
        }
        guard let expected = parseExpectedSHA256(from: text, assetName: assetName) else {
            throw Failure("校验文件中未找到对应安装包的 SHA-256 摘要。")
        }
        let actual = try sha256Hex(of: zipURL)
        guard actual.caseInsensitiveCompare(expected) == .orderedSame else {
            throw Failure("更新包 SHA-256 校验不匹配，已中止安装。")
        }
    }

    private func parseExpectedSHA256(from text: String, assetName: String) -> String? {
        let lines = text.split(whereSeparator: \.isNewline).map {
            $0.trimmingCharacters(in: .whitespacesAndNewlines)
        }.filter { !$0.isEmpty }
        var fallback: String?
        for line in lines {
            let tokens = line.split(whereSeparator: { $0 == " " || $0 == "\t" })
            guard let first = tokens.first, first.count == 64,
                  first.allSatisfy({ $0.isHexDigit }) else { continue }
            let hash = String(first).lowercased()
            if tokens.count == 1 {
                fallback = fallback ?? hash
                continue
            }
            let filePart = tokens.dropFirst().joined(separator: " ")
                .trimmingCharacters(in: CharacterSet(charactersIn: "* "))
            let baseName = URL(fileURLWithPath: filePart).lastPathComponent
            if baseName == assetName || filePart == assetName {
                return hash
            }
            fallback = fallback ?? hash
        }
        return lines.count == 1 ? fallback : nil
    }

    private func sha256Hex(of fileURL: URL) throws -> String {
        let handle = try FileHandle(forReadingFrom: fileURL)
        defer { try? handle.close() }
        var hasher = SHA256()
        while true {
            let chunk = try handle.read(upToCount: 65536) ?? Data()
            if chunk.isEmpty { break }
            hasher.update(data: chunk)
        }
        return hasher.finalize().map { String(format: "%02x", $0) }.joined()
    }

    private func findVerifiedAppBundle(in directory: URL) -> URL? {
        let fm = FileManager.default
        guard let enumerator = fm.enumerator(
            at: directory,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        ) else {
            return nil
        }
        for case let candidate as URL in enumerator {
            guard candidate.pathExtension == "app" else { continue }
            enumerator.skipDescendants()
            let plistURL = candidate.appendingPathComponent("Contents/Info.plist")
            guard let plistData = try? Data(contentsOf: plistURL),
                  let dict = try? PropertyListSerialization.propertyList(from: plistData, format: nil) as? [String: Any],
                  (dict["CFBundleIdentifier"] as? String) == bundleIdentifier else {
                continue
            }
            return candidate
        }
        return nil
    }

    private func runProcess(_ path: String, arguments: [String], failureMessage: String, ignoreFailure: Bool = false) throws {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: path)
        proc.arguments = arguments
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = FileHandle.nullDevice
        proc.standardError = FileHandle.nullDevice
        do {
            try proc.run()
            proc.waitUntilExit()
        } catch {
            if ignoreFailure { return }
            throw Failure(failureMessage)
        }
        if proc.terminationStatus != 0 && !ignoreFailure {
            throw Failure(failureMessage)
        }
    }
}

private final class DownloadRelay: NSObject, URLSessionDownloadDelegate {
    let semaphore = DispatchSemaphore(value: 0)
    private let onPercent: (Int) -> Void
    private var lastPercent = -1
    var downloadedURL: URL?
    var response: URLResponse?
    var error: Error?

    init(onPercent: @escaping (Int) -> Void) {
        self.onPercent = onPercent
    }

    func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didWriteData bytesWritten: Int64,
        totalBytesWritten: Int64,
        totalBytesExpectedToWrite: Int64
    ) {
        guard totalBytesExpectedToWrite > 0 else { return }
        let percent = min(100, max(0, Int((Double(totalBytesWritten) / Double(totalBytesExpectedToWrite)) * 100.0)))
        if percent != lastPercent && (percent == 100 || percent - lastPercent >= 2) {
            lastPercent = percent
            onPercent(percent)
        }
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        response = downloadTask.response
        let tempCopy = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
            .appendingPathComponent("lane-dl-\(UUID().uuidString).zip")
        do {
            try FileManager.default.moveItem(at: location, to: tempCopy)
            downloadedURL = tempCopy
        } catch {
            self.error = error
        }
    }

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        guard let url = request.url,
              url.scheme?.lowercased() == "https",
              let host = url.host?.lowercased(),
              (host == "github.com" || host.hasSuffix(".githubusercontent.com") || host.hasSuffix(".githubassets.com")) else {
            completionHandler(nil)
            return
        }
        completionHandler(request)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if let error = error {
            self.error = error
        }
        if response == nil {
            response = task.response
        }
        semaphore.signal()
    }
}
