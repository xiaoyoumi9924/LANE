import Darwin
import Foundation
import Security
import SystemConfiguration

// Value-only policy. The journal is also the recovery boundary across runner changes.
// Never expose a configuration (which may contain PAC URLs or users) to JavaScript.
struct ProxyLease {
    typealias Settings = [String: Any]
    enum State { case installed, original, conflict }
    static let manualFlags = ["HTTPEnable", "HTTPSEnable", "SOCKSEnable"]
    let serviceID: String
    let nonce: String
    let original: Settings
    let installed: Settings
    let viaService: Bool
    // A request sent to the helper is not proof of a successful write.
    var confirmed = false

    static func permitsChange(mock: Bool?, isolated: Bool) -> Bool {
        mock == false && !isolated
    }

    static func compatibleService(_ reply: Settings?) -> Bool {
        // v4 changes kernel listener isolation. Existing v3 proxy receipts remain recoverable.
        guard reply?["ok"] as? Bool == true, let version = reply?["version"] as? String else { return false }
        return version == "3" || version == "4"
    }

    func accepts(id: String, current: Settings, enable: Bool, recordedNonce: String?) -> Bool {
        guard id == serviceID else { return false }
        if enable { return Self.equal(current, original) }
        return recordedNonce == nonce && state(id: id, current: current) == .installed
    }

    static func equal(_ a: Settings, _ b: Settings) -> Bool {
        NSDictionary(dictionary: a).isEqual(to: b)
    }

    static func hasManual(_ settings: Settings) -> Bool {
        manualFlags.contains { (settings[$0] as? NSNumber)?.boolValue == true }
    }

    static func target(_ original: Settings, host: String, port: Int) -> Settings? {
        guard !hasManual(original), ["127.0.0.1", "::1"].contains(host), (1...65535).contains(port) else { return nil }
        var next = original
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
        return next
    }

    init?(id: String, original: Settings, host: String, port: Int, viaService: Bool, nonce: String = UUID().uuidString) {
        guard !id.isEmpty, UUID(uuidString: nonce) != nil,
              let target = Self.target(original, host: host, port: port) else { return nil }
        self.serviceID = id
        self.original = original
        self.installed = target
        self.viaService = viaService
        self.nonce = nonce
    }

    func state(id: String, current: Settings) -> State {
        guard id == serviceID else { return .conflict }
        if confirmed && Self.equal(current, installed) { return .installed }
        return Self.equal(current, original) ? .original : .conflict
    }

    var encoded: Settings {
        ["id": serviceID, "original": original, "installed": installed, "viaService": viaService, "nonce": nonce, "confirmed": confirmed]
    }

    static func load(_ url: URL) throws -> [String: ProxyLease] {
        let data: Data
        do { data = try Data(contentsOf: url) }
        catch CocoaError.fileReadNoSuchFile { return [:] }
        guard let entries = try PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Settings]
        else { throw CocoaError(.fileReadCorruptFile) }
        var result: [String: ProxyLease] = [:]
        for (id, row) in entries {
            guard row["id"] as? String == id, let nonce = row["nonce"] as? String,
                  let original = row["original"] as? Settings, let installed = row["installed"] as? Settings,
                  let host = installed["HTTPProxy"] as? String, let port = installed["HTTPPort"] as? Int,
                  let viaService = row["viaService"] as? Bool, let confirmed = row["confirmed"] as? Bool,
                  var lease = ProxyLease(id: id, original: original, host: host, port: port, viaService: viaService, nonce: nonce),
                  equal(lease.installed, installed) else { throw CocoaError(.fileReadCorruptFile) }
            lease.confirmed = confirmed
            result[id] = lease
        }
        return result
    }

    static func save(_ entries: [String: ProxyLease], to url: URL) throws {
        let data = try PropertyListSerialization.data(fromPropertyList: entries.mapValues { $0.encoded }, format: .binary, options: 0)
        let temp = url.deletingLastPathComponent().appendingPathComponent(".proxy-" + UUID().uuidString)
        guard FileManager.default.createFile(atPath: temp.path, contents: data, attributes: [.posixPermissions: 0o600])
        else { throw CocoaError(.fileWriteUnknown) }
        defer { try? FileManager.default.removeItem(at: temp) }
        let handle = try FileHandle(forWritingTo: temp)
        try handle.synchronize()
        try handle.close()
        guard rename(temp.path, url.path) == 0 else { throw CocoaError(.fileWriteUnknown) }
    }
}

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

    private struct Snapshot {
        let service: Service
        let nonce: String?
        let deadline = Date().addingTimeInterval(90)
    }

    private let queue = DispatchQueue(label: "local.proxypanel.system-proxy")
    private let serviceSocketPath = "/var/run/proxypanel-service.sock"
    private var snapshots: [String: Snapshot] = [:]
    private var cachedAuth: AuthorizationRef?

    deinit {
        if let auth = cachedAuth {
            AuthorizationFree(auth, [])
            cachedAuth = nil
        }
    }

    private func journal(_ directory: URL) -> URL {
        directory.appendingPathComponent(".proxy-leases-v3.plist")
    }

    // Serialize across app instances too, including the interval before a daemon reply.
    private func withJournal<T>(_ directory: URL, _ body: (URL, inout [String: ProxyLease]) throws -> T) throws -> T {
        let fd = open(directory.appendingPathComponent(".proxy-leases.lock").path, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw Failure("无法打开接管记录锁。") }
        defer { close(fd) }
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else { throw Failure("另一实例正在处理代理，请稍后重试。") }
        let url = journal(directory)
        var records = try ProxyLease.load(url)
        return try body(url, &records)
    }

    func request(_ body: [String: Any], dataDirectory: URL?, reply: @escaping ([String: Any]) -> Void) {
        queue.async {
            do {
                guard let directory = dataDirectory else { throw Failure("应用数据目录尚未就绪。") }
                let result = try self.handle(body, directory: directory)
                DispatchQueue.main.async { reply(result) }
            } catch {
                DispatchQueue.main.async { reply(["error": error.localizedDescription]) }
            }
        }
    }

    private func handle(_ body: [String: Any], directory: URL) throws -> [String: Any] {
        switch body["action"] as? String {
        case "status":
            let service = try currentService()
            let records = try ProxyLease.load(journal(directory))
            let record = records[service.id]
            let owned = record?.state(id: service.id, current: service.configuration) == .installed
            var result: [String: Any] = ["enabled": ProxyLease.hasManual(service.configuration),
                                         "owned": owned, "service": service.name,
                                         "otherPending": records.keys.contains { $0 != service.id }]
            if let endpoint = Self.manualEndpoint(service.configuration) {
                result["host"] = endpoint.host
                result["port"] = endpoint.port
            }
            if body["prepare"] as? Bool == true {
                snapshots = snapshots.filter { $0.value.deadline > Date() }
                if snapshots.count >= 16 { snapshots.removeAll() }
                let token = UUID().uuidString
                snapshots[token] = Snapshot(service: service, nonce: record?.nonce)
                result["snapshot"] = token
            }
            return result
        case "set":
            guard let token = body["snapshot"] as? String, let snapshot = snapshots.removeValue(forKey: token),
                  snapshot.deadline > Date(), let enabled = body["enabled"] as? Bool else {
                throw Failure("系统代理确认已过期，请刷新后重试。")
            }
            let service = snapshot.service
            return try withJournal(directory) { url, records in
                let prior = records[service.id]
                guard prior?.nonce == snapshot.nonce else { throw Failure("接管记录已变化，请刷新后重试。") }
                let lease: ProxyLease
                if enabled {
                    guard prior == nil || prior?.state(id: service.id, current: service.configuration) == .original,
                          let host = body["host"] as? String, let port = body["port"] as? Int,
                          let new = ProxyLease(id: service.id, original: service.configuration, host: host,
                                               port: port, viaService: serviceAvailable(directory))
                    else { throw Failure("已有其他代理或未恢复的配置，请先核对网络设置。") }
                    lease = new
                } else {
                    guard let prior, prior.state(id: service.id, current: service.configuration) == .installed
                    else { throw Failure("无法确认本应用对当前代理的归属，未修改。") }
                    lease = prior
                }
                try change(lease, enable: enabled, primary: true, deadline: snapshot.deadline,
                           directory: directory, url: url, records: &records)
                return ["enabled": enabled, "owned": enabled, "service": service.name]
            }
        default: throw Failure("系统代理操作无效。")
        }
    }

    private func serviceAvailable(_ directory: URL) -> Bool {
        let reply = serviceRequest(["action": "ping"], dataDirectory: directory)
        return ProxyLease.compatibleService(reply)
    }

    private func serviceRequest(_ request: [String: Any], dataDirectory: URL) -> [String: Any]? {
        let tokenURL = dataDirectory.appendingPathComponent(".service-token")
        guard let tokenRaw = try? String(contentsOf: tokenURL, encoding: .utf8) else { return nil }
        let token = tokenRaw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard token.count >= 16, FileManager.default.fileExists(atPath: serviceSocketPath) else { return nil }

        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var noPipe: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noPipe, socklen_t(MemoryLayout<Int32>.size))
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
        var uid: uid_t = 0
        var gid: gid_t = 0
        guard connected == 0, getpeereid(fd, &uid, &gid) == 0, uid == 0 else { return nil }

        var payload = request
        payload["token"] = token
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
        return try? JSONSerialization.jsonObject(with: respData) as? [String: Any]
    }

    private func serviceByID(_ id: String, prefs: SCPreferences? = nil) throws -> Service {
        guard let prefs = prefs ?? SCPreferencesCreate(nil, "代理分配" as CFString, nil),
              let service = SCNetworkServiceCopy(prefs, id as CFString),
              let proxy = SCNetworkServiceCopyProtocol(service, kSCNetworkProtocolTypeProxies)
        else { throw Failure("找不到原网络服务，已保留接管记录。") }
        return Service(id: id, name: (SCNetworkServiceGetName(service) as String?) ?? "原网络服务",
                       proxy: proxy, configuration: SCNetworkProtocolGetConfiguration(proxy) as? [String: Any] ?? [:])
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

    // Only report a single destination if all enabled manual protocols agree.
    static func manualEndpoint(_ configuration: [String: Any]) -> (host: String, port: Int)? {
        var destination: (host: String, port: Int)?
        for scheme in ["HTTP", "HTTPS", "SOCKS"] {
            guard (configuration[scheme + "Enable"] as? NSNumber)?.boolValue == true else { continue }
            guard let host = configuration[scheme + "Proxy"] as? String, !host.isEmpty,
                  let port = configuration[scheme + "Port"] as? Int, (1...65535).contains(port) else { return nil }
            if let previous = destination, previous.host != host || previous.port != port { return nil }
            destination = (host, port)
        }
        return destination
    }

    private func acquireAuthorizedPrefs(forceAuth: Bool = false) throws -> SCPreferences {
        if !forceAuth,
           let direct = SCPreferencesCreate(nil, "代理分配" as CFString, nil),
           SCPreferencesLock(direct, false) {
            return direct
        }
        if !forceAuth, let existing = cachedAuth,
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

    private func change(_ lease: ProxyLease, enable: Bool, primary: Bool, deadline: Date,
                        directory: URL, url: URL, records: inout [String: ProxyLease]) throws {
        let id = lease.serviceID
        let expected = enable ? lease.original : lease.installed
        let target = enable ? lease.installed : lease.original
        // A prepared entry survives a crash before or after commit. Only an exact
        // installed snapshot permits restoration, and an original match needs no write.
        if lease.viaService && (enable || serviceAvailable(directory)) {
            if enable {
                records[id] = lease
                try ProxyLease.save(records, to: url)
            }
            let data = try PropertyListSerialization.data(fromPropertyList: expected, format: .binary, options: 0)
            let request: [String: Any] = [
                "action": "setSystemProxyV3", "enabled": enable, "primary": primary, "id": id,
                "nonce": lease.nonce, "expected": data.base64EncodedString(),
                "deadline": min(deadline.timeIntervalSince1970, Date().timeIntervalSince1970 + 3),
                "host": lease.installed["HTTPProxy"]!, "port": lease.installed["HTTPPort"]!
            ]
            guard let result = serviceRequest(request, dataDirectory: directory) else {
                throw Failure("系统服务未确认操作，已保留恢复记录。请检查网络后重试。")
            }
            guard result["ok"] as? Bool == true, result["nonce"] as? String == lease.nonce else {
                if enable && result["unchanged"] as? Bool == true {
                    records[id] = nil
                    try ProxyLease.save(records, to: url)
                }
                throw Failure(result["error"] as? String ?? "服务未确认代理归属。")
            }
        } else {
            // Old daemons cannot check ownership. Never send them a legacy write.
            for forceAuth in [false, true] {
                let prefs = try acquireAuthorizedPrefs(forceAuth: forceAuth)
                defer { SCPreferencesUnlock(prefs) }
                let service = try primary ? currentService(prefs) : serviceByID(id, prefs: prefs)
                guard deadline > Date(), try ProxyLease.load(url)[id]?.nonce == records[id]?.nonce,
                      lease.accepts(id: service.id, current: service.configuration,
                                    enable: enable, recordedNonce: records[id]?.nonce) else {
                    throw Failure("主网络、代理配置或接管记录已变化，未修改。")
                }
                if enable {
                    records[id] = lease
                    try ProxyLease.save(records, to: url)
                }
                guard SCNetworkProtocolSetConfiguration(service.proxy, target as CFDictionary),
                      SCPreferencesCommitChanges(prefs) else {
                    if enable {
                        records[id] = nil
                        try ProxyLease.save(records, to: url)
                    }
                    if !forceAuth { continue }
                    throw Failure("macOS 未保存代理设置。")
                }
                guard SCPreferencesApplyChanges(prefs) else {
                    let rolledBack = SCNetworkProtocolSetConfiguration(service.proxy, expected as CFDictionary)
                        && SCPreferencesCommitChanges(prefs) && SCPreferencesApplyChanges(prefs)
                    throw Failure(rolledBack ? "应用失败，已回滚。" : "应用或回滚未确认，请核对系统网络设置。")
                }
                break
            }
        }
        if enable {
            records[id]?.confirmed = true
            try ProxyLease.save(records, to: url)
        }
        try verify(id: id, target: target)
        if !enable {
            records[id] = nil
            try ProxyLease.save(records, to: url)
        }
    }

    private func verify(id: String, target: [String: Any]) throws {
        for attempt in 0..<10 {
            let saved = try serviceByID(id)
            guard ProxyLease.equal(saved.configuration, target) else {
                throw Failure("网络服务「\(saved.name)」配置已改变，已保留接管记录。")
            }
            // An inactive service has no effective global settings. Always check its saved configuration.
            if (try? currentService().id) != id { return }
            if let active = SCDynamicStoreCopyProxies(nil) as? [String: Any] {
                let flags = ProxyLease.manualFlags + ["ProxyAutoConfigEnable", "ProxyAutoDiscoveryEnable"]
                let matches = flags.allSatisfy {
                    ((active[$0] as? NSNumber)?.boolValue ?? false) == ((target[$0] as? NSNumber)?.boolValue ?? false)
                }
                if matches && (!ProxyLease.hasManual(target) ||
                    (Self.manualEndpoint(active)?.host == Self.manualEndpoint(target)?.host &&
                     Self.manualEndpoint(active)?.port == Self.manualEndpoint(target)?.port)) { return }
            }
            if attempt < 9 { Thread.sleep(forTimeInterval: 0.15) }
        }
        throw Failure("macOS 尚未确认代理生效，已保留恢复记录。")
    }

    func inspect(_ directory: URL, live: Bool, reply: @escaping (String, [String: String], Bool) -> Void) {
        queue.async {
            var lines = [String]()
            var recoverable = [String: String]()
            var pending = false
            do {
                let records = try ProxyLease.load(self.journal(directory))
                pending = !records.isEmpty
                if !live {
                    lines.append("当前未接入真实内核。请在系统网络设置中核对上次接管的代理，或启动内核后使用网络恢复检查。")
                } else if let active = try? self.currentService() {
                    let owned = records[active.id]?.state(id: active.id, current: active.configuration) == .installed
                    let owner = owned ? "LANE 接管" : (ProxyLease.hasManual(active.configuration) ? "未确认归属" : "未开手动代理")
                    let port = Self.manualEndpoint(active.configuration).map { "，端口 \($0.port)" } ?? ""
                    lines.append("当前网络：\(active.name) · \(owner)\(port)")
                } else { lines.append("当前没有可管理的主网络。") }
                for (id, lease) in records where live {
                    guard let service = try? self.serviceByID(id) else { lines.append("原服务暂不可用，已保留记录。"); continue }
                    switch lease.state(id: id, current: service.configuration) {
                    case .installed: recoverable[id] = lease.nonce; lines.append("\(service.name)：可恢复接管前配置")
                    case .original: recoverable[id] = lease.nonce; lines.append("\(service.name)：可核对并清理记录")
                    case .conflict: lines.append("\(service.name)：配置变化或上次写入未确认，请手动核对")
                    }
                }
                if let old = UserDefaults.standard.dictionary(forKey: "ProxyPanel.SystemProxyBackup.v2"), !old.isEmpty {
                    pending = true
                    lines.append("旧版代理记录不完整，请在系统网络设置中手动核对。")
                }
                // v2 has no authenticated ownership receipt. Never infer it from a matching port.
                if FileManager.default.fileExists(atPath: "/Library/Application Support/ProxyPanelService/proxy-backup.json") {
                    pending = true
                    lines.append("存在旧版服务备份，无法证明当前归属，请手动核对。")
                }
            } catch {
                pending = true
                lines.append("接管记录无法读取，未修改系统代理。")
            }
            let result = (lines.joined(separator: "\n"), recoverable, pending)
            DispatchQueue.main.async { reply(result.0, result.1, result.2) }
        }
    }

    func restore(_ directory: URL, inspected: [String: String]? = nil, completion: @escaping (String?) -> Void) {
        queue.async {
            self.snapshots.removeAll()
            var errors = [String]()
            do {
                if try !ProxyLease.load(self.journal(directory)).isEmpty {
                    try self.withJournal(directory) { url, records in
                        if let inspected, inspected.contains(where: { records[$0.key]?.nonce != $0.value }) {
                            throw Failure("检查后接管记录已变化，请重新检查。")
                        }
                        for (id, lease) in Array(records) {
                            if let inspected, inspected[id] == nil { continue }
                            do {
                                let service = try self.serviceByID(id)
                                switch lease.state(id: id, current: service.configuration) {
                                case .installed:
                                    try self.change(lease, enable: false, primary: false,
                                                    deadline: Date().addingTimeInterval(90),
                                                    directory: directory, url: url, records: &records)
                                case .original:
                                    try self.verify(id: id, target: lease.original)
                                    records[id] = nil
                                    try ProxyLease.save(records, to: url)
                                case .conflict:
                                    throw Failure("「\(service.name)」配置变化或上次写入未确认，未覆盖。")
                                }
                            } catch { errors.append(error.localizedDescription) }
                        }
                    }
                }
            } catch { errors.append("无法核对接管记录：\(error.localizedDescription)") }
            let result = errors.isEmpty ? nil : errors.joined(separator: "\n")
            DispatchQueue.main.async { completion(result) }
        }
    }
}
