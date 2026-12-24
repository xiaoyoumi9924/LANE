import CryptoKit
import Darwin
import Foundation

final class AppUpdater: NSObject {
    private struct Failure: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    static let bundleIdentifier = "local.proxypanel.desktop"
    static let repository = "xiaoyoumi9924/LANE"
    static let zipName = "LANE-macOS.zip"

    // Only the native check may select a release, never the WebView.
    struct Offer {
        let version: String
        let download: URL
        let checksums: URL
        let digest: String

        func matches(_ body: [String: Any]) -> Bool {
            (body["version"] as? String) == version &&
            (body["assetName"] as? String) == AppUpdater.zipName &&
            (body["downloadURL"] as? String) == download.absoluteString &&
            (body["sha256URL"] as? String) == checksums.absoluteString
        }
    }
    private var pendingOffer: Offer? // private serial queue only
    private let queue = DispatchQueue(label: "local.proxypanel.app-updater")
    private let stateLock = NSLock()
    private var installing = false

    private final class RestartGate {
        let ready = DispatchSemaphore(value: 0)
        var reason: String?
    }

    func request(
        _ body: [String: Any],
        onProgress: @escaping ([String: Any]) -> Void,
        prepareRestart: @escaping (@escaping (String?) -> Void) -> Void,
        onBeforeRestart: @escaping () -> Void,
        reply: @escaping ([String: Any]) -> Void
    ) {
        let action = body["action"] as? String ?? ""
        queue.async {
            do {
                if action == "check" { self.pendingOffer = nil }
                let info = Bundle.main.infoDictionary ?? [:]
                guard info["LANEBuildChannel"] as? String == "release" else {
                    throw Failure("本机开发版不支持自动更新，请手动安装新版本。")
                }
                guard let team = Self.publisher(in: info) else {
                    throw Failure("未固定发布者身份，已停用自动更新。")
                }
                try self.verifyPublisher(of: Bundle.main.bundleURL, team: team)
                let response: [String: Any]
                switch action {
                case "check":
                    response = try self.checkForUpdate()
                case "install":
                    response = try self.installUpdate(body: body, team: team, onProgress: onProgress, prepareRestart: prepareRestart, onBeforeRestart: onBeforeRestart)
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

    static func publisher(in info: [String: Any]) -> String? {
        guard info["LANEBuildChannel"] as? String == "release",
              let team = info["LANEUpdateTeamID"] as? String,
              team.utf8.count == 10,
              team.utf8.allSatisfy({ (65...90).contains($0) || (48...57).contains($0) }) else { return nil }
        return team
    }

    static func parseVersion(_ raw: String) -> [Int]? {
        let core = (raw.hasPrefix("v") || raw.hasPrefix("V")) ? String(raw.dropFirst()) : raw
        let parts = core.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 3 else { return nil }
        var numbers: [Int] = []
        for part in parts {
            guard let number = Int(part), number >= 0, String(number) == part else { return nil }
            numbers.append(number)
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

    static func assetURL(named name: String, tag: String, assets: [[String: Any]]) -> URL? {
        let matches = assets.filter { $0["name"] as? String == name }
        let expected = "https://github.com/\(repository)/releases/download/\(tag)/\(name)"
        guard parseVersion(tag) != nil, matches.count == 1,
              matches[0]["browser_download_url"] as? String == expected else { return nil }
        return URL(string: expected)
    }

    private func performDataRequest(_ request: URLRequest) throws -> (Data, HTTPURLResponse) {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 20
        let session = URLSession(configuration: config, delegate: GitHubRedirects(), delegateQueue: nil)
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
        let repo = Self.repository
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
        let assetName = Self.zipName
        let assetSize = assets.first { $0["name"] as? String == assetName }?["size"] as? Int ?? 0
        if hasUpdate {
            guard let zip = Self.assetURL(named: assetName, tag: rawTag, assets: assets),
                  let sums = Self.assetURL(named: "SHA256SUMS.txt", tag: rawTag, assets: assets) else {
                throw Failure("新版本缺少唯一且来源可信的 macOS 安装包或 SHA256SUMS.txt，已停止更新。")
            }
            let digest = try fetchDigest(checksumURL: sums)
            pendingOffer = Offer(version: cleanLatest, download: zip, checksums: sums, digest: digest)
        }
        let downloadURL = pendingOffer?.download.absoluteString ?? ""
        let sha256URL = pendingOffer?.checksums.absoluteString ?? ""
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
        team: String,
        onProgress: @escaping ([String: Any]) -> Void,
        prepareRestart: @escaping (@escaping (String?) -> Void) -> Void,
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

        guard let offer = pendingOffer, offer.matches(body),
              Self.isNewer(offer.version, than: currentVersion) else {
            throw Failure("更新信息已失效或与检查结果不符，请重新检查更新。")
        }
        let targetVersion = offer.version
        let downloadURL = offer.download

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

        emit("verifying", 100, "正在校验更新包完整性…")
        guard try Self.sha256Hex(of: zipURL) == offer.digest else {
            throw Failure("更新包 SHA-256 校验不匹配，已中止安装。")
        }

        emit("extracting", 100, "正在解压并验证应用签名…")
        let extractDir = stageURL.appendingPathComponent("extracted", isDirectory: true)
        try fm.createDirectory(at: extractDir, withIntermediateDirectories: true)
        try runProcess("/usr/bin/ditto", arguments: ["-x", "-k", zipURL.path, extractDir.path],
                       failureMessage: "解压更新包失败，压缩包可能已损坏。")

        let newAppURL = extractDir.appendingPathComponent("代理分配.app", isDirectory: true)
        guard let build = Int(currentBuild),
              Self.matchesTarget(newAppURL, version: targetVersion, after: build, team: team) else {
            throw Failure("更新包的应用标识、发布渠道、版本、构建号或 arm64 架构不符合要求。")
        }
        try verifyPublisher(of: newAppURL, team: team)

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
                rm -rf "$STAGE_DIR" 2>/dev/null || true
                exit 1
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
        // No helper may outlive a cancelled recovery and replace a still-running app.
        let gate = RestartGate()
        DispatchQueue.main.async {
            prepareRestart { reason in
                gate.reason = reason
                gate.ready.signal()
            }
        }
        gate.ready.wait() // private updater queue only, never the main thread
        if let reason = gate.reason { throw Failure(reason) }
        emit("installing", 100, "校验通过，正在替换并重启应用…")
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

    private func fetchDigest(checksumURL: URL) throws -> String {
        var request = URLRequest(url: checksumURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
        request.setValue("LANE/\(currentVersion)", forHTTPHeaderField: "User-Agent")
        let (data, http) = try performDataRequest(request)
        guard (200...299).contains(http.statusCode), let text = String(data: data, encoding: .utf8) else {
            throw Failure("无法读取更新包校验文件（SHA256SUMS）。")
        }
        guard let expected = Self.parseExpectedSHA256(from: text) else {
            throw Failure("校验文件缺少唯一且有效的 LANE-macOS.zip SHA-256 摘要。")
        }
        return expected
    }

    static func parseExpectedSHA256(from text: String) -> String? {
        var result: String?
        for line in text.split(whereSeparator: \.isNewline) {
            let fields = line.split(whereSeparator: { $0 == " " || $0 == "\t" })
            guard fields.count == 2, fields[0].utf8.count == 64,
                  fields[0].allSatisfy({ $0.isASCII && $0.isHexDigit }) else { return nil }
            if fields[1] == zipName || fields[1] == "*" + zipName {
                guard result == nil else { return nil }
                result = fields[0].lowercased()
            }
        }
        return result
    }

    static func sha256Hex(of fileURL: URL) throws -> String {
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

    // Runtime macOS installations may not have the Xcode tools. This channel
    // ships only thin arm64 MH_EXECUTE files, matching the build-time lipo gate.
    static func isArm64Executable(_ url: URL) -> Bool {
        guard FileManager.default.isExecutableFile(atPath: url.path),
              let file = try? FileHandle(forReadingFrom: url) else { return false }
        defer { try? file.close() }
        guard let header = try? file.read(upToCount: 16), header.count == 16 else { return false }
        return header.prefix(8) == Data([0xcf, 0xfa, 0xed, 0xfe, 0x0c, 0, 0, 1])
            && header.suffix(4) == Data([2, 0, 0, 0])
    }

    static let executables = ["Contents/MacOS/ProxyPanel", "Contents/Resources/ProxyPanelService", "Contents/Resources/mihomo"]

    static func matchesTarget(_ app: URL, version: String, after currentBuild: Int, team: String) -> Bool {
        let root = app.deletingLastPathComponent().resolvingSymlinksInPath()
        let canonical = root.appendingPathComponent("代理分配.app", isDirectory: true)
        guard app.resolvingSymlinksInPath().path == canonical.path else { return false }
        let plist = canonical.appendingPathComponent("Contents/Info.plist")
        guard plist.resolvingSymlinksInPath().path == plist.path,
              let data = try? Data(contentsOf: plist),
              let info = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              info["CFBundleIdentifier"] as? String == bundleIdentifier,
              info["CFBundleExecutable"] as? String == "ProxyPanel",
              info["CFBundlePackageType"] as? String == "APPL",
              info["CFBundleShortVersionString"] as? String == version,
              parseVersion(version) != nil,
              let raw = info["CFBundleVersion"] as? String, let build = Int(raw),
              String(build) == raw, build > currentBuild,
              publisher(in: info) == team else { return false }
        return executables.allSatisfy {
            let url = canonical.appendingPathComponent($0)
            return url.resolvingSymlinksInPath().path == url.path && isArm64Executable(url)
        }
    }

    private func verifyPublisher(of app: URL, team: String) throws {
        // The team comes from the installed app, never the download or bridge.
        let publisher = "anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = \"\(team)\""
        let requirement = publisher + " and identifier \"\(Self.bundleIdentifier)\" and notarized"
        let error = "应用未通过固定发布者 Developer ID 签名与公证校验，无法自动更新。"
        try runProcess("/usr/bin/codesign", arguments: ["--verify", "--strict", "--deep", app.path], failureMessage: error)
        try runProcess("/usr/bin/codesign", arguments: ["--verify", "--strict", "-R=" + requirement, app.path], failureMessage: error)
        for name in Self.executables.dropFirst() {
            try runProcess("/usr/bin/codesign", arguments: ["--verify", "--strict", "-R=" + publisher, app.appendingPathComponent(name).path], failureMessage: error)
        }
    }

    private func runProcess(_ path: String, arguments: [String], failureMessage: String) throws {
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
            throw Failure(failureMessage)
        }
        if proc.terminationStatus != 0 {
            throw Failure(failureMessage)
        }
    }
}

private class GitHubRedirects: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        guard let url = request.url, url.scheme == "https",
              url.user == nil, url.password == nil, url.port == nil || url.port == 443,
              let host = url.host?.lowercased(),
              ["github.com", "api.github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"].contains(host) else {
            completionHandler(nil)
            return
        }
        completionHandler(request)
    }
}

private final class DownloadRelay: GitHubRedirects, URLSessionDownloadDelegate, @unchecked Sendable {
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
