import Darwin
import Foundation
import SystemConfiguration

// Privileged root LaunchDaemon that exclusively manages the bundled Mihomo kernel
// for ProxyPanel (LANE). Strictly enforces peer UID + high-entropy bearer token,
// fixed root-owned binary path, and config sanitization to prevent local privilege escalation.

private let serviceRoot = "/Library/Application Support/ProxyPanelService"
private let mihomoPath = serviceRoot + "/mihomo"
private let policyPath = serviceRoot + "/policy.json"
private let tokenPath = serviceRoot + "/token"
private let runtimeDir = serviceRoot + "/runtime"
private let configPath = runtimeDir + "/config.yaml"
private let serviceSocketPath = "/var/run/proxypanel-service.sock"
private let mihomoSocketPath = "/var/run/proxypanel-mihomo.sock"
private let proxyReceiptPath = serviceRoot + "/proxy-receipts-v3.plist"
private let serviceVersion = "4"
private let maxRequestBytes = 2 * 1024 * 1024

private struct Policy: Decodable {
    let allowedUid: UInt32
    let allowedGid: UInt32
    let version: String?
}

private func constantTimeEquals(_ a: String, _ b: String) -> Bool {
    let ba = Array(a.utf8)
    let bb = Array(b.utf8)
    guard ba.count == bb.count, !ba.isEmpty else { return false }
    var diff: UInt8 = 0
    for i in 0..<ba.count {
        diff |= ba[i] ^ bb[i]
    }
    return diff == 0
}

private func verifyRootOwnedExecutable(_ path: String) -> Bool {
    var st = stat()
    guard lstat(path, &st) == 0 else { return false }
    // Must be a regular file (never a symlink), owned by root, and not group/world writable.
    let isRegular = (st.st_mode & S_IFMT) == S_IFREG
    let writableByOthers = (st.st_mode & (S_IWGRP | S_IWOTH)) != 0
    let executable = (st.st_mode & S_IXUSR) != 0
    return isRegular && st.st_uid == 0 && !writableByOthers && executable
}

private final class MihomoController {
    private let policy: Policy
    private let token: String
    private let lock = NSLock()
    private let logLock = NSLock()
    private var process: Process?
    private var outputPipe: Pipe?
    private var currentTunEnabled = false
    private var recentLogLines: [String] = []

    init(policy: Policy, token: String) {
        self.policy = policy
        self.token = token
    }

    func handleRequest(_ body: [String: Any], peerUid: uid_t) -> [String: Any] {
        guard peerUid == policy.allowedUid || peerUid == 0 else {
            return ["ok": false, "error": "调用用户未被授权。"]
        }
        guard let supplied = body["token"] as? String, constantTimeEquals(supplied, token) else {
            return ["ok": false, "error": "服务认证令牌无效。"]
        }
        guard let action = body["action"] as? String else {
            return ["ok": false, "error": "缺少操作指令。"]
        }
        switch action {
        case "ping":
            return ["ok": true, "version": serviceVersion]
        case "status":
            lock.lock()
            let running = isMihomoRunningLocked()
            let tun = running ? currentTunEnabled : false
            lock.unlock()
            return [
                "ok": true,
                "version": serviceVersion,
                "mihomoRunning": running,
                "tunEnabled": tun,
                "ctrlSocket": running ? mihomoSocketPath : "",
            ]
        case "start":
            guard let config = body["config"] as? [String: Any] else {
                return ["ok": false, "error": "缺少内核配置数据。"]
            }
            let tunEnabled = (body["tunEnabled"] as? Bool) ?? false
            return startOrRestart(config: config, tunEnabled: tunEnabled)
        case "reload":
            guard let config = body["config"] as? [String: Any] else {
                return ["ok": false, "error": "缺少内核配置数据。"]
            }
            let tunEnabled = (body["tunEnabled"] as? Bool) ?? currentTunEnabled
            return reloadConfig(config: config, tunEnabled: tunEnabled)
        case "logs":
            let limit = max(10, min((body["limit"] as? Int) ?? 200, 500))
            logLock.lock()
            let lines = Array(recentLogLines.suffix(limit))
            logLock.unlock()
            return ["ok": true, "lines": lines]
        case "stop":
            guard stopMihomo() else {
                return ["ok": false, "error": "未能确认服务内核退出，请检查进程状态。"]
            }
            return ["ok": true, "mihomoRunning": false]
        case "setSystemProxy":
            return ["ok": false, "error": "请升级桌面客户端以核对接管记录。"]
        case "setSystemProxyV3":
            return setSystemProxy(body)
        default:
            return ["ok": false, "error": "不支持的服务操作。"]
        }
    }

    private func isMihomoRunningLocked() -> Bool {
        guard let proc = process else { return false }
        return proc.isRunning
    }

    private func sanitizeAndWriteConfig(_ raw: [String: Any], tunEnabled: Bool) throws {
        var sanitized = raw
        sanitized["external-controller"] = ""
        sanitized["external-controller-unix"] = mihomoSocketPath
        sanitized["external-ui"] = ""
        // The unprivileged panel alone owns temporary LAN sharing. Never
        // expose a privileged listener, even for an older IPC client.
        sanitized["allow-lan"] = false
        sanitized["bind-address"] = "127.0.0.1"
        for key in ["external-controller-tls", "external-controller-pipe", "listeners", "tunnels",
                    "port", "socks-port", "redir-port", "tproxy-port", "ss-config", "vmess-config"] {
            sanitized.removeValue(forKey: key)
        }
        if var dns = sanitized["dns"] as? [String: Any] {
            dns["listen"] = "127.0.0.1:0"
            sanitized["dns"] = dns
        }
        if var tun = sanitized["tun"] as? [String: Any] {
            tun["enable"] = tunEnabled
            sanitized["tun"] = tun
        }
        let fm = FileManager.default
        try fm.createDirectory(atPath: runtimeDir + "/providers", withIntermediateDirectories: true,
                               attributes: [.posixPermissions: 0o700])
        let data = try JSONSerialization.data(withJSONObject: sanitized, options: [.sortedKeys, .withoutEscapingSlashes])
        let tmpPath = runtimeDir + "/.config.tmp.\(UUID().uuidString)"
        let url = URL(fileURLWithPath: tmpPath)
        try data.write(to: url, options: .atomic)
        chmod(tmpPath, 0o600)
        chown(tmpPath, 0, 0)
        if rename(tmpPath, configPath) != 0 {
            unlink(tmpPath)
            throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno))
        }
        chmod(configPath, 0o600)
    }

    private func startOrRestart(config: [String: Any], tunEnabled: Bool) -> [String: Any] {
        lock.lock()
        defer { lock.unlock() }
        guard verifyRootOwnedExecutable(mihomoPath) else {
            return ["ok": false, "error": "内置 Mihomo 文件校验失败，请重新安装服务。"]
        }
        do {
            try sanitizeAndWriteConfig(config, tunEnabled: tunEnabled)
        } catch {
            return ["ok": false, "error": "无法写入内核运行配置。"]
        }
        // Keep the old listener available until the replacement config is on disk.
        guard stopMihomoLocked() else {
            return ["ok": false, "error": "旧内核仍在运行，已取消重复启动。"]
        }
        let proc = Process()
        let pipe = Pipe()
        proc.executableURL = URL(fileURLWithPath: mihomoPath)
        proc.arguments = ["-d", runtimeDir, "-f", configPath]
        proc.standardInput = FileHandle.nullDevice
        proc.standardOutput = pipe
        proc.standardError = pipe
        logLock.lock()
        recentLogLines.removeAll()
        logLock.unlock()
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if let text = String(data: data, encoding: .utf8), let self = self {
                let lines = text.split(whereSeparator: \.isNewline).map { String($0.prefix(240)) }
                if !lines.isEmpty {
                    self.logLock.lock()
                    self.recentLogLines.append(contentsOf: lines)
                    if self.recentLogLines.count > 250 {
                        self.recentLogLines.removeFirst(self.recentLogLines.count - 250)
                    }
                    self.logLock.unlock()
                }
            }
        }
        do {
            try proc.run()
        } catch {
            pipe.fileHandleForReading.readabilityHandler = nil
            return ["ok": false, "error": "无法启动内置 Mihomo 内核。"]
        }
        process = proc
        outputPipe = pipe
        currentTunEnabled = tunEnabled

        let deadline = Date().addingTimeInterval(8.0)
        var ready = false
        while Date() < deadline {
            if !proc.isRunning { break }
            var st = stat()
            if lstat(mihomoSocketPath, &st) == 0 && (st.st_mode & S_IFMT) == S_IFSOCK {
                chown(mihomoSocketPath, policy.allowedUid, policy.allowedGid)
                chmod(mihomoSocketPath, 0o600)
                ready = true
                break
            }
            Thread.sleep(forTimeInterval: 0.08)
        }
        if !ready {
            logLock.lock()
            let hint = recentLogLines.last ?? ""
            logLock.unlock()
            stopMihomoLocked()
            return ["ok": false, "error": hint.isEmpty ? "服务模式下 Mihomo 启动超时。" : "Mihomo 启动失败：\(hint)"]
        }
        return [
            "ok": true,
            "version": serviceVersion,
            "mihomoRunning": true,
            "tunEnabled": currentTunEnabled,
            "ctrlSocket": mihomoSocketPath,
        ]
    }

    private func reloadConfig(config: [String: Any], tunEnabled: Bool) -> [String: Any] {
        lock.lock()
        let running = isMihomoRunningLocked()
        let tunChanged = (tunEnabled != currentTunEnabled)
        lock.unlock()
        if !running || tunChanged {
            return startOrRestart(config: config, tunEnabled: tunEnabled)
        }
        lock.lock()
        do {
            try sanitizeAndWriteConfig(config, tunEnabled: tunEnabled)
        } catch {
            lock.unlock()
            return ["ok": false, "error": "无法更新内核配置文件。"]
        }
        lock.unlock()

        if sendUnixReload() {
            return [
                "ok": true,
                "version": serviceVersion,
                "mihomoRunning": true,
                "tunEnabled": tunEnabled,
                "ctrlSocket": mihomoSocketPath,
            ]
        }
        return startOrRestart(config: config, tunEnabled: tunEnabled)
    }

    private func sendUnixReload() -> Bool {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return false }
        defer { close(fd) }
        var tv = timeval(tv_sec: 5, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(mihomoSocketPath.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { return false }
        withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
            ptr.withMemoryRebound(to: CChar.self, capacity: bytes.count + 1) { dst in
                for i in 0..<bytes.count { dst[i] = CChar(bitPattern: bytes[i]) }
                dst[bytes.count] = 0
            }
        }
        let connectRes = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connectRes == 0 else { return false }
        let payload = "{\"path\":\"\(configPath)\"}"
        let req = "PUT /configs?force=true HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: \(payload.utf8.count)\r\nConnection: close\r\n\r\n\(payload)"
        let reqBytes = Array(req.utf8)
        var sent = 0
        while sent < reqBytes.count {
            let n = reqBytes.withUnsafeBytes { raw in
                Darwin.send(fd, raw.baseAddress!.advanced(by: sent), reqBytes.count - sent, 0)
            }
            if n <= 0 { return false }
            sent += n
        }
        var respBuf = [UInt8](repeating: 0, count: 512)
        let n = Darwin.recv(fd, &respBuf, respBuf.count, 0)
        guard n > 0, let head = String(bytes: respBuf[0..<n], encoding: .utf8) else { return false }
        return head.contains(" 204 ") || head.contains(" 200 ")
    }

    @discardableResult
    func stopMihomo() -> Bool {
        lock.lock()
        defer { lock.unlock() }
        return stopMihomoLocked()
    }

    private func setSystemProxy(_ body: [String: Any]) -> [String: Any] {
        guard let enabled = body["enabled"] as? Bool, let primary = body["primary"] as? Bool,
              !enabled || primary, let serviceId = body["id"] as? String, !serviceId.isEmpty,
              let nonce = body["nonce"] as? String, UUID(uuidString: nonce) != nil,
              let deadline = body["deadline"] as? Double,
              let encoded = body["expected"] as? String, let data = Data(base64Encoded: encoded),
              let expected = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
              let host = body["host"] as? String, ["127.0.0.1", "::1"].contains(host),
              let port = body["port"] as? Int, (1...65535).contains(port) else {
            return ["ok": false, "unchanged": true, "error": "缺少有效的代理快照。"]
        }
        guard let prefs = SCPreferencesCreate(nil, "ProxyPanelService" as CFString, nil) else {
            return ["ok": false, "unchanged": true, "error": "无法打开 macOS 网络偏好设置。"]
        }
        var locked = false
        for attempt in 0..<5 {
            if SCPreferencesLock(prefs, false) {
                locked = true
                break
            }
            if attempt < 4 { Thread.sleep(forTimeInterval: 0.1) }
        }
        guard locked else {
            return ["ok": false, "unchanged": true, "error": "无法锁定 macOS 网络配置，请稍后重试。"]
        }
        defer { SCPreferencesUnlock(prefs) }

        if primary {
            var activeID: String?
            for family in ["IPv4", "IPv6"] {
                let path = "State:/Network/Global/\(family)" as CFString
                guard let global = SCDynamicStoreCopyValue(nil, path) as? [String: Any],
                      let id = global["PrimaryService"] as? String,
                      let service = SCNetworkServiceCopy(prefs, id as CFString),
                      SCNetworkServiceGetEnabled(service),
                      let proto = SCNetworkServiceCopyProtocol(service, kSCNetworkProtocolTypeProxies),
                      SCNetworkProtocolGetEnabled(proto) else { continue }
                activeID = id
                break
            }
            guard activeID == serviceId else { return ["ok": false, "unchanged": true, "error": "主网络已变化，未修改。"] }
        }
        guard let service = SCNetworkServiceCopy(prefs, serviceId as CFString),
              let proto = SCNetworkServiceCopyProtocol(service, kSCNetworkProtocolTypeProxies) else {
            return ["ok": false, "unchanged": true, "error": "原网络服务不可用。"]
        }
        let current = SCNetworkProtocolGetConfiguration(proto) as? [String: Any] ?? [:]
        guard NSDictionary(dictionary: current).isEqual(to: expected), deadline > Date().timeIntervalSince1970 else {
            return ["ok": false, "unchanged": true, "error": "代理配置已变化或确认已过期，未修改。"]
        }

        // The unprivileged caller can compare but cannot specify arbitrary settings to restore.
        // Keep the root receipt separate from the app's cross-mode recovery journal and legacy v2 data.
        let url = URL(fileURLWithPath: proxyReceiptPath)
        var receipts: [String: [String: Any]] = [:]
        if FileManager.default.fileExists(atPath: url.path) {
            guard let bytes = try? Data(contentsOf: url),
                  let parsed = try? PropertyListSerialization.propertyList(from: bytes, format: nil) as? [String: [String: Any]]
            else { return ["ok": false, "unchanged": true, "error": "系统代理归属记录损坏，已停止。"] }
            receipts = parsed
        }
        func saveReceipts() throws {
            let bytes = try PropertyListSerialization.data(fromPropertyList: receipts, format: .binary, options: 0)
            let temp = URL(fileURLWithPath: runtimeDir).appendingPathComponent(UUID().uuidString)
            defer { try? FileManager.default.removeItem(at: temp) }
            try bytes.write(to: temp, options: .withoutOverwriting)
            guard chmod(temp.path, 0o600) == 0, rename(temp.path, url.path) == 0 else {
                throw CocoaError(.fileWriteUnknown)
            }
        }
        var next = current
        if enabled {
            for scheme in ["HTTP", "HTTPS", "SOCKS"] {
                guard (current[scheme + "Enable"] as? NSNumber)?.boolValue != true else {
                    return ["ok": false, "unchanged": true, "error": "已有手动代理，未覆盖。"]
                }
                next[scheme + "Enable"] = 1
                next[scheme + "Proxy"] = host
                next[scheme + "Port"] = port
                next.removeValue(forKey: scheme + "User")
            }
            next["ProxyAutoConfigEnable"] = 0
            next["ProxyAutoDiscoveryEnable"] = 0
            var exceptions = (current["ExceptionsList"] as? [String]) ?? []
            for item in ["localhost", "127.0.0.1", "::1", "*.local", "169.254/16", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"] where !exceptions.contains(item) {
                exceptions.append(item)
            }
            next["ExceptionsList"] = exceptions
            receipts[serviceId] = ["nonce": nonce, "original": current, "installed": next, "uid": policy.allowedUid]
            do { try saveReceipts() }
            catch { return ["ok": false, "unchanged": true, "error": "未能保存接管记录，未修改系统代理。"] }
        } else {
            guard let record = receipts[serviceId], record["nonce"] as? String == nonce,
                  record["uid"] as? UInt32 == policy.allowedUid,
                  let installed = record["installed"] as? [String: Any],
                  NSDictionary(dictionary: installed).isEqual(to: current),
                  let original = record["original"] as? [String: Any] else {
                return ["ok": false, "unchanged": true, "error": "系统服务无法确认代理归属，未修改。"]
            }
            next = original
        }

        guard SCNetworkProtocolSetConfiguration(proto, next as CFDictionary), SCPreferencesCommitChanges(prefs) else {
            return ["ok": false, "unchanged": true, "error": "macOS 未能保存系统代理设置。"]
        }
        guard SCPreferencesApplyChanges(prefs) else {
            let rolledBack = SCNetworkProtocolSetConfiguration(proto, current as CFDictionary)
                && SCPreferencesCommitChanges(prefs) && SCPreferencesApplyChanges(prefs)
            return ["ok": false, "error": rolledBack ? "应用失败，已回滚。" : "应用或回滚未确认，请核对网络设置。"]
        }
        guard let readPrefs = SCPreferencesCreate(nil, "ProxyPanelService" as CFString, nil),
              let readService = SCNetworkServiceCopy(readPrefs, serviceId as CFString),
              let readProto = SCNetworkServiceCopyProtocol(readService, kSCNetworkProtocolTypeProxies),
              NSDictionary(dictionary: SCNetworkProtocolGetConfiguration(readProto) as? [String: Any] ?? [:]).isEqual(to: next)
        else { return ["ok": false, "error": "系统代理写入回读不符。"] }
        if !enabled {
            receipts[serviceId] = nil
            do { try saveReceipts() }
            catch { return ["ok": false, "error": "原配置已恢复，但服务记录仍待清理。"] }
        }
        return ["ok": true, "nonce": nonce]
    }

    @discardableResult
    private func stopMihomoLocked() -> Bool {
        outputPipe?.fileHandleForReading.readabilityHandler = nil
        outputPipe = nil
        if let proc = process {
            if proc.isRunning {
                proc.terminate()
                let deadline = Date().addingTimeInterval(2.0)
                while proc.isRunning && Date() < deadline {
                    Thread.sleep(forTimeInterval: 0.04)
                }
                if proc.isRunning {
                    kill(proc.processIdentifier, SIGKILL)
                    let killDeadline = Date().addingTimeInterval(1)
                    while proc.isRunning && Date() < killDeadline {
                        Thread.sleep(forTimeInterval: 0.04)
                    }
                    guard !proc.isRunning else { return false }
                }
            }
            process = nil
        }
        currentTunEnabled = false
        unlink(mihomoSocketPath)
        return true
    }
}

private func writeJSONResponse(_ fd: Int32, _ dict: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: dict) else { return }
    var bytes = Array(data)
    bytes.append(0x0A)
    var offset = 0
    while offset < bytes.count {
        let n = bytes.withUnsafeBytes { raw in
            Darwin.send(fd, raw.baseAddress!.advanced(by: offset), bytes.count - offset, 0)
        }
        if n <= 0 { break }
        offset += n
    }
}

private func readLine(_ fd: Int32) -> Data? {
    var result = Data()
    var chunk = [UInt8](repeating: 0, count: 4096)
    while result.count <= maxRequestBytes {
        let n = Darwin.recv(fd, &chunk, chunk.count, 0)
        if n <= 0 { break }
        if let nl = chunk[0..<n].firstIndex(of: 0x0A) {
            result.append(contentsOf: chunk[0..<nl])
            return result
        }
        result.append(contentsOf: chunk[0..<n])
    }
    return result.isEmpty || result.count > maxRequestBytes ? nil : result
}

private var globalController: MihomoController?
private var listenFd: Int32 = -1

private func handleTermination(_ sig: Int32) {
    globalController?.stopMihomo()
    if listenFd >= 0 { close(listenFd) }
    unlink(serviceSocketPath)
    _exit(0)
}

@main
private enum ProxyPanelServiceMain {
    static func main() {
        signal(SIGPIPE, SIG_IGN)
        signal(SIGTERM, handleTermination)
        signal(SIGINT, handleTermination)

        guard let policyData = try? Data(contentsOf: URL(fileURLWithPath: policyPath)),
              let policy = try? JSONDecoder().decode(Policy.self, from: policyData),
              let tokenRaw = try? String(contentsOfFile: tokenPath, encoding: .utf8) else {
            fputs("ProxyPanelService: failed to load policy or token\n", stderr)
            exit(1)
        }
        let token = tokenRaw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard token.count >= 16 else {
            fputs("ProxyPanelService: invalid token\n", stderr)
            exit(1)
        }

        let controller = MihomoController(policy: policy, token: token)
        globalController = controller

        unlink(serviceSocketPath)
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { exit(1) }
        listenFd = fd

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let pathBytes = Array(serviceSocketPath.utf8)
        withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
            ptr.withMemoryRebound(to: CChar.self, capacity: pathBytes.count + 1) { dst in
                for i in 0..<pathBytes.count { dst[i] = CChar(bitPattern: pathBytes[i]) }
                dst[pathBytes.count] = 0
            }
        }
        let bindRes = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard bindRes == 0, Darwin.listen(fd, 16) == 0 else {
            fputs("ProxyPanelService: failed to bind/listen socket\n", stderr)
            exit(1)
        }
        // Authentication is enforced per-connection via getpeereid() + bearer token.
        chmod(serviceSocketPath, 0o666)

        while true {
            let client = Darwin.accept(fd, nil, nil)
            if client < 0 {
                if errno == EINTR { continue }
                break
            }
            var tv = timeval(tv_sec: 5, tv_usec: 0)
            setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
            setsockopt(client, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
            var peerUid: uid_t = 0
            var peerGid: gid_t = 0
            guard getpeereid(client, &peerUid, &peerGid) == 0 else {
                writeJSONResponse(client, ["ok": false, "error": "无法验证调用进程身份。"])
                close(client)
                continue
            }
            guard let line = readLine(client),
                  let obj = try? JSONSerialization.jsonObject(with: line) as? [String: Any] else {
                writeJSONResponse(client, ["ok": false, "error": "请求格式无效。"])
                close(client)
                continue
            }
            let reply = controller.handleRequest(obj, peerUid: peerUid)
            writeJSONResponse(client, reply)
            close(client)
        }
        controller.stopMihomo()
        unlink(serviceSocketPath)
    }
}
