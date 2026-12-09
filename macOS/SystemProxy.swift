import Darwin
import Foundation
import Security
import SystemConfiguration

final class SystemProxySettings {
    private struct Failure: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    private struct Service {
        let id: String
        let name: String
        let proxy: SCNetworkProtocol
        let configuration: [String: Any]
    }

    private struct Plan {
        let token = UUID().uuidString
        let deadline = Date().addingTimeInterval(90)
        let service: Service
        let enabled: Bool
        let host: String?
        let port: Int?
    }

    private let queue = DispatchQueue(label: "local.proxypanel.system-proxy")
    private let manualFlags = ["HTTPEnable", "HTTPSEnable", "SOCKSEnable"]
    private let autoKeys = ["ProxyAutoConfigEnable", "ProxyAutoConfigURLString", "ProxyAutoDiscoveryEnable"]
    private let addressKeys = [
        "HTTPProxy", "HTTPPort", "HTTPUser",
        "HTTPSProxy", "HTTPSPort", "HTTPSUser",
        "SOCKSProxy", "SOCKSPort", "SOCKSUser",
        "ExceptionsList", "ProxyAutoConfigEnable", "ProxyAutoConfigURLString", "ProxyAutoDiscoveryEnable"
    ]
    private let backupStorageKey = "ProxyPanel.SystemProxyBackup.v2"
    private let serviceSocketPath = "/var/run/proxypanel-service.sock"
    private let defaults = UserDefaults.standard
    private var pendingPlan: Plan?
    private var cachedAuth: AuthorizationRef?
    private var previousAddresses: [String: (installed: [String: Any], original: [String: Any])] = [:]

    init() {
        loadBackups()
    }

    deinit {
        if let auth = cachedAuth {
            AuthorizationFree(auth, [])
            cachedAuth = nil
        }
    }

    private func loadBackups() {
        guard let raw = defaults.dictionary(forKey: backupStorageKey) as? [String: [String: [String: Any]]] else { return }
        for (serviceID, entry) in raw {
            if let installed = entry["installed"], let original = entry["original"] {
                previousAddresses[serviceID] = (installed: installed, original: original)
            }
        }
    }

    private func saveBackups() {
        var encoded: [String: [String: [String: Any]]] = [:]
        for (serviceID, entry) in previousAddresses {
            encoded[serviceID] = ["installed": entry.installed, "original": entry.original]
        }
        if encoded.isEmpty {
            defaults.removeObject(forKey: backupStorageKey)
        } else {
            defaults.set(encoded, forKey: backupStorageKey)
        }
    }

    func request(_ body: [String: Any], dataDirectory: URL? = nil, reply: @escaping ([String: Any]) -> Void) {
        queue.async {
            let response: [String: Any]
            do {
                response = try self.handle(body, dataDirectory: dataDirectory)
            } catch {
                DispatchQueue.main.async { reply(["error": error.localizedDescription]) }
                return
            }
            DispatchQueue.main.async { reply(response) }
        }
    }

    private func handle(_ body: [String: Any], dataDirectory: URL?) throws -> [String: Any] {
        switch body["action"] as? String {
        case "status":
            return try status()
        case "set":
            guard let enabled = body["enabled"] as? Bool else {
                throw Failure("缺少系统代理开关状态。")
            }
            let host = body["host"] as? String
            let port = body["port"] as? Int
            if enabled {
                guard let host, ["127.0.0.1", "::1"].contains(host),
                      let port, (1...65535).contains(port) else {
                    throw Failure("请先启动内置 Mihomo 内核。")
                }
            }
            if let serviceResult = tryServiceSetSystemProxy(enabled: enabled, host: host, port: port, dataDirectory: dataDirectory) {
                return serviceResult
            }
            let service = try currentService()
            let plan = Plan(service: service, enabled: enabled, host: host, port: port)
            try apply(plan, strictOriginalCheck: false)
            return try confirmActiveSettings(plan)
        case "plan":
            pendingPlan = nil
            let service = try currentService()
            let configuration = service.configuration
            let current = hasProxy(configuration)
            guard let expected = body["expected"] as? Bool, current == expected else {
                throw Failure("系统代理状态已变化，请刷新后重试。")
            }
            let host = body["host"] as? String
            let port = body["port"] as? Int
            if !current {
                guard let host, ["127.0.0.1", "::1"].contains(host),
                      let port, (1...65535).contains(port) else {
                    throw Failure("请先启动内置 Mihomo 内核。")
                }
            }
            let plan = Plan(service: service, enabled: !current, host: host, port: port)
            pendingPlan = plan
            return ["token": plan.token, "service": service.name]
        case "apply":
            guard let plan = pendingPlan, body["token"] as? String == plan.token,
                  plan.deadline > Date() else {
                throw Failure("系统代理确认已过期，请重新点击开关。")
            }
            pendingPlan = nil
            if let serviceResult = tryServiceSetSystemProxy(enabled: plan.enabled, host: plan.host, port: plan.port, dataDirectory: dataDirectory) {
                return serviceResult
            }
            try apply(plan, strictOriginalCheck: true)
            return try confirmActiveSettings(plan)
        default:
            throw Failure("系统代理操作无效。")
        }
    }

    private func tryServiceSetSystemProxy(enabled: Bool, host: String?, port: Int?, dataDirectory: URL?) -> [String: Any]? {
        guard let dataDirectory else { return nil }
        let tokenURL = dataDirectory.appendingPathComponent(".service-token")
        guard let tokenRaw = try? String(contentsOf: tokenURL, encoding: .utf8) else { return nil }
        let token = tokenRaw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard token.count >= 16, FileManager.default.fileExists(atPath: serviceSocketPath) else { return nil }

        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var tv = timeval(tv_sec: 4, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))

        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let pathBytes = Array(serviceSocketPath.utf8)
        guard pathBytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { return nil }
        withUnsafeMutablePointer(to: &addr.sun_path) { ptr in
            ptr.withMemoryRebound(to: CChar.self, capacity: pathBytes.count + 1) { dst in
                for i in 0..<pathBytes.count { dst[i] = CChar(bitPattern: pathBytes[i]) }
                dst[pathBytes.count] = 0
            }
        }
        let connected = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connected == 0 else { return nil }

        var payload: [String: Any] = ["action": "setSystemProxy", "enabled": enabled, "token": token]
        if let host { payload["host"] = host }
        if let port { payload["port"] = port }
        guard let jsonData = try? JSONSerialization.data(withJSONObject: payload) else { return nil }
        var reqBytes = Array(jsonData)
        reqBytes.append(0x0A)
        var sent = 0
        while sent < reqBytes.count {
            let n = reqBytes.withUnsafeBytes { raw in
                Darwin.send(fd, raw.baseAddress!.advanced(by: sent), reqBytes.count - sent, 0)
            }
            if n <= 0 { return nil }
            sent += n
        }
        var respData = Data()
        var chunk = [UInt8](repeating: 0, count: 4096)
        while respData.count < 65536 {
            let n = Darwin.recv(fd, &chunk, chunk.count, 0)
            if n <= 0 { break }
            if let nl = chunk[0..<n].firstIndex(of: 0x0A) {
                respData.append(contentsOf: chunk[0..<nl])
                break
            }
            respData.append(contentsOf: chunk[0..<n])
        }
        guard let resp = try? JSONSerialization.jsonObject(with: respData) as? [String: Any],
              resp["ok"] as? Bool == true else { return nil }
        let serviceName = (resp["service"] as? String) ?? "当前网络服务"
        return ["enabled": enabled, "service": serviceName]
    }

    private func hasProxy(_ configuration: [String: Any]) -> Bool {
        manualFlags.contains { (configuration[$0] as? NSNumber)?.boolValue == true }
    }

    private func currentService(_ authorized: SCPreferences? = nil) throws -> Service {
        guard let prefs = authorized ?? SCPreferencesCreate(nil, "代理分配" as CFString, nil) else {
            throw Failure("无法读取 macOS 网络偏好设置。")
        }
        for family in ["IPv4", "IPv6"] {
            let path = "State:/Network/Global/\(family)" as CFString
            guard let global = SCDynamicStoreCopyValue(nil, path) as? [String: Any],
                  let id = global["PrimaryService"] as? String,
                  let service = SCNetworkServiceCopy(prefs, id as CFString),
                  SCNetworkServiceGetEnabled(service),
                  let proxy = SCNetworkServiceCopyProtocol(service, kSCNetworkProtocolTypeProxies),
                  SCNetworkProtocolGetEnabled(proxy) else { continue }
            return Service(id: id, name: (SCNetworkServiceGetName(service) as String?) ?? "当前网络服务",
                           proxy: proxy, configuration: SCNetworkProtocolGetConfiguration(proxy) as? [String: Any] ?? [:])
        }
        throw Failure("找不到可管理的 macOS 主网络服务。")
    }

    private func status() throws -> [String: Any] {
        let service = try currentService()
        return ["enabled": hasProxy(service.configuration), "service": service.name]
    }

    private func confirmActiveSettings(_ plan: Plan) throws -> [String: Any] {
        for attempt in 0..<8 {
            let service = try currentService()
            if service.id != plan.service.id { break }
            if let active = SCDynamicStoreCopyProxies(nil) as? [String: Any] {
                if plan.enabled {
                    let matches = ["HTTP", "HTTPS"].allSatisfy { scheme in
                        (active[scheme + "Enable"] as? NSNumber)?.boolValue == true
                            && active[scheme + "Proxy"] as? String == plan.host
                            && active[scheme + "Port"] as? Int == plan.port
                    }
                    if matches { return ["enabled": true, "service": service.name] }
                } else if !hasProxy(active) {
                    return ["enabled": false, "service": service.name]
                }
            }
            if attempt < 7 { Thread.sleep(forTimeInterval: 0.15) }
        }
        throw Failure("设置已保存，macOS 尚未确认生效。请查看当前网络服务与代理状态。")
    }

    private func acquireAuthorizedPrefs(forceAuth: Bool = false) throws -> SCPreferences {
        if !forceAuth,
           let direct = SCPreferencesCreate(nil, "代理分配" as CFString, nil),
           SCPreferencesLock(direct, false) {
            return direct
        }
        if let existing = cachedAuth,
           let prefs = SCPreferencesCreateWithAuthorization(nil, "代理分配" as CFString, nil, existing),
           SCPreferencesLock(prefs, false) {
            return prefs
        }
        if let stale = cachedAuth {
            AuthorizationFree(stale, [])
            cachedAuth = nil
        }
        var auth: AuthorizationRef?
        let authStatus: OSStatus = "system.preferences.network".withCString { namePtr in
            var item = AuthorizationItem(name: namePtr, valueLength: 0, value: nil, flags: 0)
            return withUnsafeMutablePointer(to: &item) { itemPtr in
                var rights = AuthorizationRights(count: 1, items: itemPtr)
                let flags: AuthorizationFlags = [.interactionAllowed, .extendRights, .preAuthorize]
                return AuthorizationCreate(&rights, nil, flags, &auth)
            }
        }
        if authStatus == errAuthorizationCanceled {
            throw Failure("已取消管理员授权，系统代理未修改。")
        }
        guard authStatus == errAuthorizationSuccess, let auth else {
            throw Failure("无法请求修改 macOS 网络设置的权限。")
        }
        cachedAuth = auth
        guard let prefs = SCPreferencesCreateWithAuthorization(nil, "代理分配" as CFString, nil, auth) else {
            throw Failure("无法打开 macOS 网络偏好设置。")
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
            throw Failure("未取得 macOS 网络设置权限，或其他客户端正在修改。")
        }
        return prefs
    }

    private func apply(_ plan: Plan, strictOriginalCheck: Bool) throws {
        do {
            try applyWithPrefs(plan, strictOriginalCheck: strictOriginalCheck, forceAuth: false)
        } catch let err as Failure where err.errorDescription == "NEEDS_AUTH" {
            try applyWithPrefs(plan, strictOriginalCheck: strictOriginalCheck, forceAuth: true)
        }
    }

    private func applyWithPrefs(_ plan: Plan, strictOriginalCheck: Bool, forceAuth: Bool) throws {
        let prefs = try acquireAuthorizedPrefs(forceAuth: forceAuth)
        defer { SCPreferencesUnlock(prefs) }

        let service = try currentService(prefs)
        let original = service.configuration
        if strictOriginalCheck {
            guard plan.deadline > Date(), service.id == plan.service.id,
                  NSDictionary(dictionary: original).isEqual(to: plan.service.configuration) else {
                throw Failure("主网络服务或代理配置已变化，请重新确认。")
            }
        }

        var next = original
        var backup: (installed: [String: Any], original: [String: Any])?
        if plan.enabled, let host = plan.host, let port = plan.port {
            for protocolName in ["HTTP", "HTTPS", "SOCKS"] {
                next[protocolName + "Enable"] = 1
                next[protocolName + "Proxy"] = host
                next[protocolName + "Port"] = port
                next.removeValue(forKey: protocolName + "User")
            }
            next["ProxyAutoConfigEnable"] = 0
            next["ProxyAutoDiscoveryEnable"] = 0
            var exceptions = (original["ExceptionsList"] as? [String]) ?? []
            for loopback in ["localhost", "127.0.0.1", "::1", "*.local", "169.254/16", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"] where !exceptions.contains(loopback) {
                exceptions.append(loopback)
            }
            next["ExceptionsList"] = exceptions
            backup = (next.filter { addressKeys.contains($0.key) }, original.filter { addressKeys.contains($0.key) })
        } else {
            for flag in manualFlags {
                next[flag] = 0
            }
            if let prior = previousAddresses[service.id] {
                for key in autoKeys {
                    if let val = prior.original[key] { next[key] = val }
                }
                if let origEx = prior.original["ExceptionsList"] {
                    next["ExceptionsList"] = origEx
                }
            }
        }

        guard SCNetworkProtocolSetConfiguration(service.proxy, next as CFDictionary),
              SCPreferencesCommitChanges(prefs) else {
            if !forceAuth {
                throw Failure("NEEDS_AUTH")
            }
            throw Failure("macOS 未保存代理设置。请核对网络权限。")
        }
        if !SCPreferencesApplyChanges(prefs) {
            let restored = SCNetworkProtocolSetConfiguration(service.proxy, original as CFDictionary)
                && SCPreferencesCommitChanges(prefs) && SCPreferencesApplyChanges(prefs)
            throw Failure(restored ? "macOS 未应用新设置，已恢复原配置。" : "macOS 未确认设置，请在系统设置中核对。")
        }
        previousAddresses[service.id] = backup
        saveBackups()
    }
}
