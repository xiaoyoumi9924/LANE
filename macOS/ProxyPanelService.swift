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
private let proxyBackupPath = serviceRoot + "/proxy-backup.json"
private let serviceVersion = "2"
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
            stopMihomo()
            return ["ok": true, "mihomoRunning": false]
        case "setSystemProxy":
            let enabled = (body["enabled"] as? Bool) ?? false
            let host = body["host"] as? String
            let port = body["port"] as? Int
            return setSystemProxy(enabled: enabled, host: host, port: port)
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
        let allowLan = (sanitized["allow-lan"] as? Bool) ?? false
        sanitized["allow-lan"] = allowLan
        sanitized["bind-address"] = allowLan ? "*" : "127.0.0.1"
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
        stopMihomoLocked()
        do {
            try sanitizeAndWriteConfig(config, tunEnabled: tunEnabled)
        } catch {
            return ["ok": false, "error": "无法写入内核运行配置。"]
        }
        unlink(mihomoSocketPath)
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

    func stopMihomo() {
        lock.lock()
        defer { lock.unlock() }
        stopMihomoLocked()
    }

    private func setSystemProxy(enabled: Bool, host: String?, port: Int?) -> [String: Any] {
        if enabled {
            guard let host, ["127.0.0.1", "::1"].contains(host),
                  let port, (1...65535).contains(port) else {
                return ["ok": false, "error": "无效的本机代理监听地址或端口。"]
            }
        }
        guard let prefs = SCPreferencesCreate(nil, "ProxyPanelService" as CFString, nil) else {
            return ["ok": false, "error": "无法打开 macOS 网络偏好设置。"]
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
            return ["ok": false, "error": "无法锁定 macOS 网络配置，请稍后重试。"]
        }
        defer { SCPreferencesUnlock(prefs) }

        var targetId: String?
        var targetName = "当前网络服务"
        var targetProto: SCNetworkProtocol?
        for family in ["IPv4", "IPv6"] {
            let path = "State:/Network/Global/\(family)" as CFString
            guard let global = SCDynamicStoreCopyValue(nil, path) as? [String: Any],
                  let id = global["PrimaryService"] as? String,
                  let service = SCNetworkServiceCopy(prefs, id as CFString),
                  SCNetworkServiceGetEnabled(service),
                  let proto = SCNetworkServiceCopyProtocol(service, kSCNetworkProtocolTypeProxies),
                  SCNetworkProtocolGetEnabled(proto) else { continue }
            targetId = id
            targetName = (SCNetworkServiceGetName(service) as String?) ?? targetName
            targetProto = proto
            break
        }
        guard let serviceId = targetId, let proto = targetProto else {
            return ["ok": false, "error": "找不到可管理的 macOS 主网络服务。"]
        }

        let original = (SCNetworkProtocolGetConfiguration(proto) as? [String: Any]) ?? [:]
        var next = original
        let manualFlags = ["HTTPEnable", "HTTPSEnable", "SOCKSEnable"]
        let autoKeys = ["ProxyAutoConfigEnable", "ProxyAutoConfigURLString", "ProxyAutoDiscoveryEnable"]
        let allBackupKeys = [
            "HTTPEnable", "HTTPProxy", "HTTPPort", "HTTPUser",
            "HTTPSEnable", "HTTPSProxy", "HTTPSPort", "HTTPSUser",
            "SOCKSEnable", "SOCKSProxy", "SOCKSPort", "SOCKSUser",
            "ExceptionsList", "ProxyAutoConfigEnable", "ProxyAutoConfigURLString", "ProxyAutoDiscoveryEnable"
        ]

        var backups: [String: [String: Any]] = [:]
        if let raw = try? Data(contentsOf: URL(fileURLWithPath: proxyBackupPath)),
           let parsed = try? JSONSerialization.jsonObject(with: raw) as? [String: [String: Any]] {
            backups = parsed
        }

        if enabled, let host, let port {
            if backups[serviceId] == nil {
                var origSnap: [String: Any] = [:]
                for key in allBackupKeys {
                    if let val = original[key] { origSnap[key] = val }
                }
                backups[serviceId] = origSnap
            }
            for scheme in ["HTTP", "HTTPS", "SOCKS"] {
                next[scheme + "Enable"] = 1
                next[scheme + "Proxy"] = host
                next[scheme + "Port"] = port
                next.removeValue(forKey: scheme + "User")
            }
            next["ProxyAutoConfigEnable"] = 0
            next["ProxyAutoDiscoveryEnable"] = 0
            var exceptions = (original["ExceptionsList"] as? [String]) ?? []
            for item in ["localhost", "127.0.0.1", "::1", "*.local", "169.254/16", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"] where !exceptions.contains(item) {
                exceptions.append(item)
            }
            next["ExceptionsList"] = exceptions
        } else {
            for flag in manualFlags {
                next[flag] = 0
            }
            if let origSnap = backups.removeValue(forKey: serviceId) {
                for key in autoKeys {
                    if let val = origSnap[key] { next[key] = val }
                }
                if let origEx = origSnap["ExceptionsList"] {
                    next["ExceptionsList"] = origEx
                }
            }
        }

        guard SCNetworkProtocolSetConfiguration(proto, next as CFDictionary),
              SCPreferencesCommitChanges(prefs),
              SCPreferencesApplyChanges(prefs) else {
            return ["ok": false, "error": "macOS 未能应用系统代理设置。"]
        }

        if backups.isEmpty {
            unlink(proxyBackupPath)
        } else if let encoded = try? JSONSerialization.data(withJSONObject: backups, options: [.sortedKeys, .withoutEscapingSlashes]) {
            try? encoded.write(to: URL(fileURLWithPath: proxyBackupPath), options: .atomic)
            chmod(proxyBackupPath, 0o600)
            chown(proxyBackupPath, 0, 0)
        }
        return ["ok": true, "enabled": enabled, "service": targetName]
    }

    private func stopMihomoLocked() {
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
                }
            }
            process = nil
        }
        currentTunEnabled = false
        unlink(mihomoSocketPath)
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
