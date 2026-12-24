// Pure policy and temporary files only. No preferences, AppKit, daemon or IPC.
import Foundation

@main
enum ProxyLeaseTests {
    static func main() throws {
        typealias Settings = [String: Any]
        var count = 0
        func check(_ ok: Bool, _ label: String) {
            precondition(ok, label)
            count += 1
        }
        let wifi: Settings = [
            "HTTPEnable": 0, "HTTPPort": 3128, "HTTPProxy": "prior.invalid", "HTTPUser": "fake",
            "ProxyAutoConfigEnable": 1, "ProxyAutoConfigURLString": "https://example.invalid/sample.pac",
            "ExceptionsList": ["localhost", "lab.invalid"], "nested": ["unchanged": true],
        ]
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("lane-value-" + UUID().uuidString)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: false,
                                                attributes: [.posixPermissions: 0o700])
        defer { try? FileManager.default.removeItem(at: dir) }
        let url = dir.appendingPathComponent("fake.plist")
        check(try ProxyLease.load(url).isEmpty, "first run")
        check(!ProxyLease.permitsChange(mock: true, isolated: false), "demo exit")
        check(!ProxyLease.permitsChange(mock: nil, isolated: false), "unknown mode")
        check(!ProxyLease.permitsChange(mock: false, isolated: true), "isolated smoke")
        check(ProxyLease.permitsChange(mock: false, isolated: false), "normal exit")
        check(!ProxyLease.compatibleService(["ok": true, "version": "2"]), "no legacy writes")
        check(!ProxyLease.compatibleService(["ok": false, "version": "3"]), "unauthenticated helper")
        check(ProxyLease.compatibleService(["ok": true, "version": "3"]), "authenticated v3")
        check(ProxyLease.compatibleService(["ok": true, "version": "4"]), "authenticated v4")
        check(!ProxyLease.compatibleService(["ok": false, "version": "4"]), "unauthenticated v4")
        for flag in ProxyLease.manualFlags {
            check(ProxyLease.target([flag: 1], host: "::1", port: 9) == nil, "do not overwrite " + flag)
        }
        check(ProxyLease.target([:], host: "example.invalid", port: 9) == nil, "local target only")
        check(ProxyLease.target([:], host: "::1", port: 0) == nil, "invalid port")
        for privileged in [false, true] {
            var a = ProxyLease(id: "wifi", original: wifi, host: "127.0.0.1", port: 17890, viaService: privileged)!
            var b = ProxyLease(id: "ether", original: [:], host: "::1", port: 17890, viaService: !privileged)!
            check(a.accepts(id: "wifi", current: wifi, enable: true, recordedNonce: nil), "stable snapshot")
            check(!a.accepts(id: "ether", current: wifi, enable: true, recordedNonce: nil), "changed primary")
            check(!a.accepts(id: "wifi", current: [:], enable: true, recordedNonce: nil), "changed settings")
            check(a.installed["HTTPUser"] == nil, "no stale username")
            check(a.installed["ProxyAutoConfigEnable"] as? Int == 0, "disable PAC temporarily")
            check(a.installed["ExceptionsList"] as? [String] != nil, "exceptions written")
            try ProxyLease.save(["wifi": a], to: url)
            let pending = try ProxyLease.load(url)["wifi"]!
            check(pending.state(id: "wifi", current: wifi) == .original, "crash before commit")
            check(pending.state(id: "wifi", current: a.installed) == .conflict, "unconfirmed write not owned")
            a.confirmed = true
            b.confirmed = true
            try ProxyLease.save(["wifi": a, "ether": b], to: url)
            let attributes = try FileManager.default.attributesOfItem(atPath: url.path)
            check((attributes[.posixPermissions] as? NSNumber)?.intValue == 0o600, "private journal")
            var reopened = try ProxyLease.load(url)
            check(reopened.count == 2 && reopened["wifi"]?.viaService == privileged, "runner switch keeps ownership")
            check(!a.accepts(id: "ether", current: a.installed, enable: false, recordedNonce: a.nonce), "wrong service")
            check(!a.accepts(id: "wifi", current: a.installed, enable: false, recordedNonce: nil), "no proof")
            check(!a.accepts(id: "wifi", current: a.installed, enable: false, recordedNonce: b.nonce), "replaced lease")
            check(a.accepts(id: "wifi", current: a.installed, enable: false, recordedNonce: a.nonce), "valid restore")
            var other = a.installed
            other["ExceptionsList"] = ["third-party.invalid"]
            check(a.state(id: "wifi", current: other) == .conflict, "third party using same port")
            other = a.installed
            other["SOCKSPort"] = 8888
            check(a.state(id: "wifi", current: other) == .conflict, "one protocol moved")
            // Exit while Ethernet is primary and Wi-Fi inactive.
            var network = ["wifi": a.installed, "ether": b.installed, "other": other]
            for (id, lease) in Array(reopened) where lease.state(id: id, current: network[id]!) == .installed {
                network[id] = lease.original
                reopened[id] = nil
            }
            check(ProxyLease.equal(network["wifi"]!, wifi), "original PAC, username and unknown keys")
            check(network["ether"]!.isEmpty, "originally absent keys stay absent")
            check(ProxyLease.equal(network["other"]!, other), "unrelated network untouched")
            check(a.state(id: "wifi", current: network["wifi"]!) == .original, "interrupted cleanup")
            try ProxyLease.save(reopened, to: url)
            check(try ProxyLease.load(url).isEmpty, "finished exit")
            var damaged = a.encoded
            damaged["installed"] = other
            let bad = try PropertyListSerialization.data(fromPropertyList: ["wifi": damaged], format: .binary, options: 0)
            try bad.write(to: url)
            do {
                _ = try ProxyLease.load(url)
                preconditionFailure("tampered journal accepted")
            } catch { check(try Data(contentsOf: url) == bad, "damaged journal preserved") }
        }
        print("ProxyLeaseTests passed: \(count) checks")
    }
}
