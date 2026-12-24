import Foundation

// Compile only with AppUpdater.swift. No installed app, network, keychain or service.
@main
enum AppUpdaterTests {
    static func main() async throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: root) }
        let app = root.appendingPathComponent("代理分配.app")
        let team = "FAKE123456"
        let version = "4.0.1"
        let name = AppUpdater.zipName
        let tag = "v" + version
        let digest = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        let header = Data([0xcf, 0xfa, 0xed, 0xfe, 0x0c, 0, 0, 1, 0, 0, 0, 0, 2, 0, 0, 0] as [UInt8])
        var checks = 0
        func check(_ value: Bool, line: Int = #line) {
            precondition(value, "failed on line \(line)")
            checks += 1
        }
        check(AppUpdater.isNewer(tag, than: "4.0.0"))
        for raw in ["4.0.0", "3.9.0", "", "4.1", "v4.0.1-beta", "4.1.0+build", "4.01.2", "4.2.0.0"] {
            check(!AppUpdater.isNewer(raw, than: "4.0.0"))
        }
        let line = "\(digest)  \(name)"
        check(AppUpdater.parseExpectedSHA256(from: line + "\n") == digest)
        check(AppUpdater.parseExpectedSHA256(from: "\(digest.uppercased()) *\(name)") == digest)
        for bad in ["", digest, line + "\n" + line, "\(digest) wrong.zip", "\(digest) ../\(name)", "a \(name)", "g" + line.dropFirst()] {
            check(AppUpdater.parseExpectedSHA256(from: bad) == nil)
        }
        let base = "https://github.com/xiaoyoumi9924/LANE/releases/download/\(tag)/"
        let asset = ["name": name, "browser_download_url": base + name]
        let zip = AppUpdater.assetURL(named: name, tag: tag, assets: [asset])!
        check(AppUpdater.assetURL(named: name, tag: tag, assets: [asset, asset]) == nil)
        check(AppUpdater.assetURL(named: name, tag: "v4.0.2", assets: [asset]) == nil)
        check(AppUpdater.assetURL(named: "SHA256SUMS.txt", tag: tag, assets: [asset]) == nil)
        let sums = URL(string: base + "SHA256SUMS.txt")!
        let offer = AppUpdater.Offer(version: version, download: zip, checksums: sums, digest: digest)
        let body = ["version": version, "assetName": name, "downloadURL": zip.absoluteString, "sha256URL": sums.absoluteString]
        check(offer.matches(body))
        for key in body.keys {
            var tampered = body
            tampered[key] = nil
            check(!offer.matches(tampered))
            tampered[key] = "different"
            check(!offer.matches(tampered))
        }

        for path in AppUpdater.executables {
            let file = app.appendingPathComponent(path)
            try fm.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try header.write(to: file)
            try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: file.path)
        }
        let sample = root.appendingPathComponent("sample")
        try Data("abc".utf8).write(to: sample)
        check(try AppUpdater.sha256Hex(of: sample) == digest)
        try Data("abd".utf8).write(to: sample)
        check(try AppUpdater.sha256Hex(of: sample) != digest)

        let valid = ["LANEBuildChannel": "release", "LANEUpdateTeamID": team,
                     "CFBundleIdentifier": "local.proxypanel.desktop", "CFBundlePackageType": "APPL",
                     "CFBundleExecutable": "ProxyPanel", "CFBundleShortVersionString": version, "CFBundleVersion": "15"]
        let plist = app.appendingPathComponent("Contents/Info.plist")
        func accepts(_ info: [String: String]) throws -> Bool {
            try PropertyListSerialization.data(fromPropertyList: info, format: .xml, options: 0).write(to: plist)
            return AppUpdater.matchesTarget(app, version: version, after: 14, team: team)
        }
        check(try accepts(valid))
        for (key, value) in [("LANEBuildChannel", "development"), ("LANEUpdateTeamID", "FAKE000000"),
                             ("CFBundleIdentifier", "other"), ("CFBundleExecutable", "Other"),
                             ("CFBundleShortVersionString", "4.0.2"), ("CFBundleVersion", "14"),
                             ("CFBundleVersion", "NaN"), ("LANEUpdateTeamID", "")] {
            var info = valid
            info[key] = value
            check(try !accepts(info))
        }
        for path in AppUpdater.executables {
            let file = app.appendingPathComponent(path)
            var wrongArch = header
            wrongArch[4] = 7
            try wrongArch.write(to: file)
            check(try !accepts(valid))
            try header.write(to: file)
            check(try accepts(valid))
        }
        let link = app.appendingPathComponent(AppUpdater.executables.last!)
        try fm.moveItem(at: link, to: root.appendingPathComponent("other"))
        try fm.createSymbolicLink(at: link, withDestinationURL: root.appendingPathComponent("other"))
        check(try !accepts(valid))

        // This test binary is deliberately unbundled, so both requests must stop locally.
        check(Bundle.main.infoDictionary?["LANEBuildChannel"] == nil)
        let updater = AppUpdater()
        for action in ["check", "install"] {
            let error: String = await withCheckedContinuation { continuation in
                updater.request(["action": action], onProgress: { _ in fatalError() },
                                prepareRestart: { _ in fatalError() }, onBeforeRestart: { fatalError() }) { reply in
                    continuation.resume(returning: reply["error"] as? String ?? "")
                }
            }
            check(error.contains("开发版"))
        }
        print("AppUpdaterTests passed \(checks) checks")
    }
}
