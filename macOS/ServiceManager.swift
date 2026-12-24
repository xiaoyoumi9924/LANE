import AppKit
import Foundation
import Security

final class ServiceManager {
    private struct Failure: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    private let queue = DispatchQueue(label: "local.proxypanel.service-manager")
    private let serviceLabel = "local.proxypanel.service"
    private let serviceRoot = "/Library/Application Support/ProxyPanelService"
    private let plistPath = "/Library/LaunchDaemons/local.proxypanel.service.plist"
    private let serviceSocket = "/var/run/proxypanel-service.sock"
    private let mihomoSocket = "/var/run/proxypanel-mihomo.sock"

    func request(_ body: [String: Any], dataDirectory: URL?, reply: @escaping ([String: Any]) -> Void) {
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
        guard let dataDirectory else {
            throw Failure("应用数据目录尚未初始化。")
        }
        switch body["action"] as? String {
        case "status":
            return status(dataDirectory: dataDirectory)
        case "install":
            try install(dataDirectory: dataDirectory)
            return status(dataDirectory: dataDirectory)
        case "uninstall":
            try uninstall(dataDirectory: dataDirectory)
            return status(dataDirectory: dataDirectory)
        default:
            throw Failure("无效的服务管理操作。")
        }
    }

    private func status(dataDirectory: URL) -> [String: Any] {
        let fm = FileManager.default
        let installed = fm.fileExists(atPath: plistPath)
        let socketExists = fm.fileExists(atPath: serviceSocket)
        let tokenExists = fm.fileExists(atPath: dataDirectory.appendingPathComponent(".service-token").path)
        return [
            "installed": installed,
            "running": installed && socketExists && tokenExists,
            "tokenPresent": tokenExists,
        ]
    }

    private func shellQuote(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    private func runAdminScript(_ scriptBody: String) throws {
        let tmpDir = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true)
        let scriptURL = tmpDir.appendingPathComponent("pp-svc-\(UUID().uuidString).sh")
        try scriptBody.write(to: scriptURL, atomically: true, encoding: .utf8)
        chmod(scriptURL.path, 0o700)
        defer { try? FileManager.default.removeItem(at: scriptURL) }

        let escaped = scriptURL.path.replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
        let appleScript = "do shell script \"/bin/sh \\\"\(escaped)\\\"\" with administrator privileges"
        var errorDict: NSDictionary?
        let runner = NSAppleScript(source: appleScript)
        let output = runner?.executeAndReturnError(&errorDict)
        if output == nil {
            let code = errorDict?[NSAppleScript.errorNumber] as? Int ?? 0
            if code == -128 {
                throw Failure("已取消管理员授权，系统服务未修改。")
            }
            let detail = (errorDict?[NSAppleScript.errorMessage] as? String) ?? "未知错误"
            throw Failure("管理员操作未完成：\(detail)")
        }
    }

    private func generateToken() throws -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            throw Failure("无法生成安全访问令牌。")
        }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

    private func install(dataDirectory: URL) throws {
        guard let resources = Bundle.main.resourceURL else {
            throw Failure("无法定位应用资源目录。")
        }
        let serviceBin = resources.appendingPathComponent("ProxyPanelService").path
        let mihomoBin = resources.appendingPathComponent("mihomo").path
        let fm = FileManager.default
        guard fm.isExecutableFile(atPath: serviceBin) else {
            throw Failure("应用未包含服务二进制（ProxyPanelService），请重新构建。")
        }
        guard fm.isExecutableFile(atPath: mihomoBin) else {
            throw Failure("应用未包含内置 Mihomo 内核二进制，请先打包内核后再安装服务。")
        }

        let token = try generateToken()
        let userTokenURL = dataDirectory.appendingPathComponent(".service-token")
        // Do not invalidate the existing service credential if authorization is cancelled.
        let staged = dataDirectory.appendingPathComponent(".service-token-" + UUID().uuidString)
        guard fm.createFile(atPath: staged.path, contents: Data((token + "\n").utf8),
                            attributes: [.posixPermissions: 0o600]) else {
            throw Failure("无法暂存系统服务授权信息。")
        }
        defer { try? fm.removeItem(at: staged) }

        let uid = getuid()
        let gid = getgid()
        let policyJSON = "{\"allowedUid\":\(uid),\"allowedGid\":\(gid),\"version\":\"1\"}"
        let plistContent = """
        <?xml version="1.0" encoding="UTF-8"?>
        <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
        <plist version="1.0">
        <dict>
            <key>Label</key>
            <string>\(serviceLabel)</string>
            <key>ProgramArguments</key>
            <array>
                <string>\(serviceRoot)/ProxyPanelService</string>
            </array>
            <key>RunAtLoad</key>
            <true/>
            <key>KeepAlive</key>
            <true/>
            <key>StandardErrorPath</key>
            <string>\(serviceRoot)/service.log</string>
        </dict>
        </plist>
        """

        let script = """
        #!/bin/sh
        set -e
        /bin/launchctl bootout system/\(serviceLabel) >/dev/null 2>&1 || true
        /bin/mkdir -p \(shellQuote(serviceRoot + "/runtime/providers"))
        /usr/sbin/chown -R root:wheel \(shellQuote(serviceRoot))
        /bin/chmod 755 \(shellQuote(serviceRoot))
        /bin/chmod 700 \(shellQuote(serviceRoot + "/runtime"))
        /bin/cp -f \(shellQuote(serviceBin)) \(shellQuote(serviceRoot + "/ProxyPanelService"))
        /bin/cp -f \(shellQuote(mihomoBin)) \(shellQuote(serviceRoot + "/mihomo"))
        /usr/sbin/chown root:wheel \(shellQuote(serviceRoot + "/ProxyPanelService")) \(shellQuote(serviceRoot + "/mihomo"))
        /bin/chmod 755 \(shellQuote(serviceRoot + "/ProxyPanelService")) \(shellQuote(serviceRoot + "/mihomo"))
        printf '%s\\n' \(shellQuote(policyJSON)) > \(shellQuote(serviceRoot + "/policy.json"))
        printf '%s\\n' \(shellQuote(token)) > \(shellQuote(serviceRoot + "/token"))
        /usr/sbin/chown root:wheel \(shellQuote(serviceRoot + "/policy.json")) \(shellQuote(serviceRoot + "/token"))
        /bin/chmod 600 \(shellQuote(serviceRoot + "/policy.json")) \(shellQuote(serviceRoot + "/token"))
        cat <<'PLISTEOF' > \(shellQuote(plistPath))
        \(plistContent)
        PLISTEOF
        /usr/sbin/chown root:wheel \(shellQuote(plistPath))
        /bin/chmod 644 \(shellQuote(plistPath))
        /bin/rm -f \(shellQuote(serviceSocket)) \(shellQuote(mihomoSocket))
        /bin/launchctl bootstrap system \(shellQuote(plistPath))
        i=0
        while [ $i -lt 40 ]; do
          if [ -S \(shellQuote(serviceSocket)) ]; then exit 0; fi
          /bin/sleep 0.1
          i=$((i + 1))
        done
        echo "服务进程启动超时" >&2
        exit 1
        """
        try runAdminScript(script)
        guard rename(staged.path, userTokenURL.path) == 0 else {
            throw Failure("未能保存服务授权，请重新安装服务。")
        }
    }

    private func uninstall(dataDirectory: URL) throws {
        let script = """
        #!/bin/sh
        set -e
        /bin/launchctl bootout system/\(serviceLabel) >/dev/null 2>&1 || true
        /bin/rm -f \(shellQuote(plistPath)) \(shellQuote(serviceSocket)) \(shellQuote(mihomoSocket))
        if [ -f \(shellQuote(serviceRoot + "/proxy-backup.json")) ]; then
          /bin/rm -rf \(shellQuote(serviceRoot + "/runtime"))
          for name in ProxyPanelService mihomo token policy.json service.log proxy-receipts-v3.plist; do
            /bin/rm -f \(shellQuote(serviceRoot))/"$name"
          done
        else
          /bin/rm -rf \(shellQuote(serviceRoot))
        fi
        """
        try runAdminScript(script)
        try? FileManager.default.removeItem(at: dataDirectory.appendingPathComponent(".service-token"))
    }
}
