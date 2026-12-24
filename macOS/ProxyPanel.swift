import AppKit
import Darwin
import WebKit
import UniformTypeIdentifiers

private let appName = "代理分配"
private let clashVergeIdentifier = "io.github.clash-verge-rev.clash-verge-rev"

final class DesktopApp: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, WKScriptMessageHandler, WKScriptMessageHandlerWithReply {
    private let defaults = UserDefaults.standard
    private let themeKey = "ProxyPanelAppearance"
    private let pinKey = "ProxyPanelWindowPinned"
    private let systemProxy = SystemProxySettings()
    private let serviceManager = ServiceManager()
    private let appUpdater = AppUpdater()
    private var dataDirectoryURL: URL?
    private let window = NSWindow(
        contentRect: NSRect(x: 0, y: 0, width: 1100, height: 750),
        styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
        backing: .buffered, defer: false
    )
    private var webView: WKWebView?
    private var statusItem: NSStatusItem?
    private var pinMenuItem: NSMenuItem?
    private var isPinned = false
    private var theme = "auto"
    private var lastSummary: [String: Any] = [:]
    private var lastSummarySignature = ""
    private var backend: Process?
    private var input: FileHandle?
    private var output: FileHandle?
    private var errorOutput: FileHandle?
    private var startupOutput = Data()
    private var startupError = Data()
    private var session = UUID().uuidString + UUID().uuidString
    private var panelURL: URL?
    private var ready = false
    private var stopping = false
    private var smokeDirectory: URL?
    private let isolated = CommandLine.arguments.contains("--smoke-directory") || CommandLine.arguments.contains("--demo")
    private var checkedRecovery = false
    private var checkedOfflineRecords = false
    private var restoringForExit = false
    private var updateHandoff = false
    private var updateApproved = false
    private var showingRecovery = false

    private var realSession: Bool {
        ProxyLease.permitsChange(mock: lastSummary["mock"] as? Bool, isolated: isolated)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        if !isolated {
            isPinned = defaults.bool(forKey: pinKey)
            applyTheme(defaults.string(forKey: themeKey) ?? "auto")
        }
        window.level = isPinned ? .floating : .normal
        installMenus()
        installStatusItem()
        window.title = appName
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.contentMinSize = NSSize(width: 420, height: 410)
        window.isReleasedWhenClosed = false
        showStatus("正在启动本地工作台…")
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        startBackend()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag { showMainWindow() }
        return true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if updateApproved { return .terminateNow }
        guard !restoringForExit, !updateHandoff else { return .terminateCancel }
        guard realSession, let directory = dataDirectoryURL else { return .terminateNow }
        restoringForExit = true
        systemProxy.restore(directory) { [self] error in
            var proceed = true
            if let error {
                let alert = NSAlert()
                alert.alertStyle = .warning
                alert.messageText = "系统代理尚未完全恢复"
                alert.informativeText = error + "\n继续退出会停止内核，部分应用可能无法联网。"
                alert.addButton(withTitle: "取消退出")
                alert.addButton(withTitle: "仍然退出")
                proceed = alert.runModal() == .alertSecondButtonReturn
            }
            if !proceed { restoringForExit = false; refreshPanel() }
            sender.reply(toApplicationShouldTerminate: proceed)
        }
        return .terminateLater
    }

    // Called on the main queue before the updater launches its replacement script.
    private func prepareUpdate(_ finish: @escaping (String?) -> Void) {
        guard !restoringForExit, !updateHandoff, !stopping else { finish("应用正在退出。"); return }
        updateHandoff = true
        guard realSession, let directory = dataDirectoryURL else { finish(nil); return }
        systemProxy.restore(directory) { [self] error in
            if let error {
                updateHandoff = false
                refreshPanel()
                finish("系统代理未恢复，已取消更新。\n" + error)
            } else { finish(nil) }
        }
    }

    @objc private func checkNetworkRecovery() { inspectNetwork(onlyPending: false) }

    private func inspectNetwork(onlyPending: Bool) {
        guard smokeDirectory == nil, let directory = dataDirectoryURL, !showingRecovery else { return }
        let live = realSession
        showingRecovery = true
        systemProxy.inspect(directory, live: live) { [self] text, recoverable, pending in
            defer { showingRecovery = false }
            guard !restoringForExit, !updateHandoff, !stopping, live == realSession, !onlyPending || pending else { return }
            let stale = lastSummary["stale"] as? Bool == true
            let kernel = lastSummary["embedded"] as? Bool == true ? "内置内核" : "其他接入"
            let tun = lastSummary["tunEnabled"] as? Bool == true ? "开启" : "关闭"
            let alert = NSAlert()
            alert.messageText = onlyPending ? "发现上次运行的代理记录" : "网络恢复检查"
            alert.informativeText = text + "\n" + (stale ? "内核状态已过期，请刷新核对。" : "最近观测：\(kernel) · TUN \(tun)")
            alert.addButton(withTitle: "关闭")
            if !recoverable.isEmpty { alert.addButton(withTitle: "恢复已确认的配置") }
            guard alert.runModal() == .alertSecondButtonReturn, realSession,
                  !restoringForExit, !updateHandoff else { return }
            systemProxy.restore(directory, inspected: recoverable) { [self] error in
                refreshPanel()
                guard !restoringForExit, !updateHandoff else { return }
                let result = NSAlert()
                result.messageText = error ?? "已核对并恢复代理配置"
                result.runModal()
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) { stopBackend(waitForExit: true) }

    private func installMenus() {
        let menu = NSMenu()
        let applicationItem = NSMenuItem()
        let applicationMenu = NSMenu()
        applicationMenu.addItem(withTitle: "退出代理分配", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        applicationItem.submenu = applicationMenu
        menu.addItem(applicationItem)
        let editItem = NSMenuItem()
        let editMenu = NSMenu(title: "编辑")
        for (title, action, key) in [("剪切", "cut:", "x"), ("复制", "copy:", "c"),
                                     ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")] {
            editMenu.addItem(withTitle: title, action: NSSelectorFromString(action), keyEquivalent: key)
        }
        editItem.submenu = editMenu
        menu.addItem(editItem)
        let viewItem = NSMenuItem()
        let viewMenu = NSMenu(title: "显示")
        viewMenu.addItem(withTitle: "刷新观测", action: #selector(refreshPanel), keyEquivalent: "r")
        viewItem.submenu = viewMenu
        menu.addItem(viewItem)
        let windowItem = NSMenuItem()
        let windowMenu = NSMenu(title: "窗口")
        let pinItem = NSMenuItem(title: "窗口置顶", action: #selector(togglePinWindow), keyEquivalent: "p")
        pinItem.keyEquivalentModifierMask = [.command, .shift]
        pinItem.state = isPinned ? .on : .off
        pinMenuItem = pinItem
        windowMenu.addItem(pinItem)
        windowMenu.addItem(NSMenuItem.separator())
        windowMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windowItem.submenu = windowMenu
        menu.addItem(windowItem)
        NSApp.windowsMenu = windowMenu
        NSApp.mainMenu = menu
    }

    private func installStatusItem() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = item.button {
            if let image = NSImage(systemSymbolName: "arrow.triangle.branch", accessibilityDescription: appName) {
                image.isTemplate = true
                button.image = image
            } else {
                button.title = "分流"
            }
            button.toolTip = appName
        }
        statusItem = item
        rebuildStatusMenu()
    }

    private func rebuildStatusMenu() {
        guard let item = statusItem else { return }
        let menu = NSMenu()
        let mock = (lastSummary["mock"] as? Bool) ?? true
        let stale = (lastSummary["stale"] as? Bool) ?? false
        let direct = (lastSummary["direct"] as? Bool) ?? false
        let embedded = (lastSummary["embedded"] as? Bool) ?? false
        let embeddedService = (lastSummary["embeddedService"] as? Bool) ?? false
        let mixedPort = (lastSummary["mixedPort"] as? Int) ?? 0
        let tunEnabled = (lastSummary["tunEnabled"] as? Bool) ?? false
        let proxyMode = ((lastSummary["proxyMode"] as? String) ?? "rule").lowercased()
        let consistent = (lastSummary["consistent"] as? Int) ?? 0
        let total = (lastSummary["total"] as? Int) ?? 0
        let modeText: String
        let runtime = lastSummary["runtimeState"] as? String
        if runtime == "stopped" {
            modeText = "内核已停止"
        } else if runtime == "failed" {
            modeText = "内核启动失败"
        } else if stale {
            modeText = "控制接口读取失败"
        } else if mock {
            modeText = lastSummary.isEmpty ? "正在读取" : "模拟演示"
        } else if direct {
            modeText = "本机转发"
        } else if embedded {
            modeText = embeddedService ? "内置内核 · 服务模式" : "内置内核"
        } else {
            modeText = "已连接内核"
        }
        let header = NSMenuItem(title: "\(appName) · \(modeText)", action: nil, keyEquivalent: "")
        header.isEnabled = false
        menu.addItem(header)
        if !stale && !direct && mixedPort > 0 {
            let netInfo = "端口 \(mixedPort)" + (tunEnabled ? " · TUN 已开启" : "")
            let netItem = NSMenuItem(title: netInfo, action: nil, keyEquivalent: "")
            netItem.isEnabled = false
            menu.addItem(netItem)
        }
        if let millis = lastSummary["sampledAt"] as? Double, !stale {
            let time = Date(timeIntervalSince1970: millis / 1000)
            let timestamp = NSMenuItem(title: "上次快照 " + DateFormatter.localizedString(
                from: time, dateStyle: .short, timeStyle: .medium), action: nil, keyEquivalent: "")
            timestamp.isEnabled = false
            menu.addItem(timestamp)
        }
        if total > 0 && !stale {
            let summaryItem = NSMenuItem(title: "已验证一致：\(consistent) / \(total) 项", action: nil, keyEquivalent: "")
            summaryItem.isEnabled = false
            menu.addItem(summaryItem)
        }
        if !stale && !direct {
            menu.addItem(NSMenuItem.separator())
            let modeMenu = NSMenu()
            for (key, title) in [("rule", "规则模式"), ("global", "全局模式"), ("direct", "直连模式")] {
                let entry = NSMenuItem(title: title, action: #selector(selectProxyModeFromMenu(_:)), keyEquivalent: "")
                entry.representedObject = key
                entry.state = (proxyMode == key) ? .on : .off
                modeMenu.addItem(entry)
            }
            let modeRoot = NSMenuItem(title: "代理模式", action: nil, keyEquivalent: "")
            modeRoot.submenu = modeMenu
            menu.addItem(modeRoot)
            if mixedPort > 0 {
                let copyCmd = NSMenuItem(title: "复制终端代理命令（端口 \(mixedPort)）", action: #selector(copyShellProxyCommand), keyEquivalent: "")
                menu.addItem(copyCmd)
            }
        }
        if !stale, let apps = lastSummary["apps"] as? [[String: Any]], !apps.isEmpty {
            menu.addItem(NSMenuItem.separator())
            for row in apps {
                let label = (row["label"] as? String) ?? "App"
                let selected = (row["selected"] as? String) ?? "—"
                let status = (row["status"] as? String) ?? "未验证"
                let entry = NSMenuItem(title: "\(label)：\(selected)（\(status)）", action: nil, keyEquivalent: "")
                entry.isEnabled = false
                menu.addItem(entry)
            }
        }
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle: "显示主窗口", action: #selector(showMainWindow), keyEquivalent: "")
        let pinEntry = NSMenuItem(title: "窗口置顶", action: #selector(togglePinWindow), keyEquivalent: "")
        pinEntry.state = isPinned ? .on : .off
        menu.addItem(pinEntry)
        menu.addItem(withTitle: "刷新观测", action: #selector(refreshPanel), keyEquivalent: "")
        if realSession {
            menu.addItem(withTitle: "网络恢复检查…", action: #selector(checkNetworkRecovery), keyEquivalent: "")
        }
        if let scenes = lastSummary["scenes"] as? [String], !scenes.isEmpty {
            let scenesItem = NSMenuItem(title: "快速打开情景", action: nil, keyEquivalent: "")
            let sub = NSMenu()
            for scene in scenes {
                let entry = NSMenuItem(title: scene, action: #selector(selectSceneFromMenu(_:)), keyEquivalent: "")
                entry.representedObject = scene
                sub.addItem(entry)
            }
            scenesItem.submenu = sub
            menu.addItem(scenesItem)
        }
        menu.addItem(NSMenuItem.separator())
        if !isolated {
            let loginItem = NSMenuItem(title: "开机自启（登录时启动）", action: #selector(toggleLaunchAtLogin), keyEquivalent: "")
            loginItem.state = isLaunchAtLoginEnabled() ? .on : .off
            menu.addItem(loginItem)
        }
        menu.addItem(withTitle: "退出代理分配", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = menu
    }

    @objc private func showMainWindow() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    @objc private func togglePinWindow() {
        setPinned(!isPinned)
    }

    private func setPinned(_ enabled: Bool) {
        isPinned = enabled
        window.level = isPinned ? .floating : .normal
        pinMenuItem?.state = isPinned ? .on : .off
        if !isolated { defaults.set(enabled, forKey: pinKey) }
        rebuildStatusMenu()
        sendPreferences()
    }

    private func applyTheme(_ value: String) {
        switch value {
        case "light":
            theme = value
            NSApp.appearance = NSAppearance(named: .aqua)
        case "dark":
            theme = value
            NSApp.appearance = NSAppearance(named: .darkAqua)
        default:
            theme = "auto"
            NSApp.appearance = nil
        }
    }

    private var launchAgentURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents/local.proxypanel.login.plist")
    }

    private func isLaunchAtLoginEnabled() -> Bool {
        !isolated && FileManager.default.fileExists(atPath: launchAgentURL.path)
    }

    private func setLaunchAtLogin(_ enabled: Bool) {
        guard !isolated else { return }
        let fm = FileManager.default
        if enabled {
            let appBundle = Bundle.main.bundleURL
            guard appBundle.pathExtension == "app" else { return }
            let dir = launchAgentURL.deletingLastPathComponent()
            try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
            let plist: [String: Any] = [
                "Label": "local.proxypanel.login",
                "ProgramArguments": ["/usr/bin/open", "-a", appBundle.path],
                "RunAtLoad": true,
                "KeepAlive": false,
            ]
            if let data = try? PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0) {
                try? data.write(to: launchAgentURL, options: .atomic)
            }
        } else {
            try? fm.removeItem(at: launchAgentURL)
        }
        rebuildStatusMenu()
        sendPreferences()
    }

    @objc private func toggleLaunchAtLogin() {
        setLaunchAtLogin(!isLaunchAtLoginEnabled())
    }

    @objc private func copyShellProxyCommand() {
        let port = (lastSummary["mixedPort"] as? Int) ?? 17890
        guard port > 0 && port <= 65535 else { return }
        let cmd = "export https_proxy=http://127.0.0.1:\(port) http_proxy=http://127.0.0.1:\(port) all_proxy=socks5://127.0.0.1:\(port)"
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(cmd, forType: .string)
    }

    @objc private func selectProxyModeFromMenu(_ sender: NSMenuItem) {
        guard let nextMode = sender.representedObject as? String else { return }
        showMainWindow()
        webView?.callAsyncJavaScript(
            "window.__panelDesktop?.switchProxyMode(mode)",
            arguments: ["mode": nextMode], in: nil, in: .page)
    }

    private func sendPreferences() {
        let preferences: [String: Any] = [
            "theme": theme,
            "pinned": isPinned,
            "launchAtLogin": isLaunchAtLoginEnabled(),
        ]
        webView?.callAsyncJavaScript(
            "window.__panelDesktop?.setPreferences(preferences)",
            arguments: ["preferences": preferences], in: nil, in: .page)
    }

    @objc private func refreshPanel() {
        webView?.evaluateJavaScript("window.__panelDesktop?.refresh()")
    }

    @objc private func selectSceneFromMenu(_ sender: NSMenuItem) {
        guard let name = sender.representedObject as? String else { return }
        showMainWindow()
        webView?.callAsyncJavaScript(
            "window.__panelDesktop?.selectScene(name)",
            arguments: ["name": name], in: nil, in: .page)
    }

    private func openClashVerge(subscription: String?, requestID: Int) {
        let workspace = NSWorkspace.shared
        let report: (String) -> Void = { [weak self] outcome in
            DispatchQueue.main.async {
                self?.webView?.callAsyncJavaScript(
                    "window.__panelDesktop?.clashResult(requestID, outcome)",
                    arguments: ["requestID": requestID, "outcome": outcome], in: nil, in: .page)
            }
        }
        guard let app = workspace.urlForApplication(withBundleIdentifier: clashVergeIdentifier) else {
            report("missing")
            return
        }
        let configuration = NSWorkspace.OpenConfiguration()
        if let subscription {
            guard subscription.utf8.count <= 8192, subscription.count <= 2048,
                  let url = URLComponents(string: subscription),
                  ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
                  let host = url.host, !host.isEmpty, url.user == nil, url.password == nil else {
                report("invalid")
                return
            }
            var request = URLComponents()
            request.scheme = "clash"
            request.host = "install-config"
            request.queryItems = [URLQueryItem(name: "url", value: subscription)]
            // Query decoders may treat a literal plus sign as a space.
            request.percentEncodedQuery = request.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
            guard let importURL = request.url else {
                report("invalid")
                return
            }
            workspace.open([importURL], withApplicationAt: app, configuration: configuration) { _, error in
                report(error == nil ? "opened" : "failed")
            }
        } else {
            workspace.openApplication(at: app, configuration: configuration) { _, error in
                report(error == nil ? "opened" : "failed")
            }
        }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard (message.name == "systemProxy" || message.name == "service" || message.name == "updater"),
              message.frameInfo.isMainFrame, message.webView === webView,
              message.frameInfo.request.url == panelURL,
              let body = message.body as? [String: Any] else {
            replyHandler(nil, "无法验证本机系统操作请求。")
            return
        }
        guard !isolated else {
            replyHandler(nil, "演示期间不执行系统操作。")
            return
        }
        if message.name == "updater" {
            let action = body["action"] as? String ?? ""
            if action == "install" && !window.isKeyWindow {
                replyHandler(nil, "请回到代理分配窗口重新确认更新。")
                return
            }
            appUpdater.request(
                body,
                onProgress: { [weak self] payload in
                    self?.webView?.callAsyncJavaScript(
                        "window.__panelDesktop?.updaterProgress(payload)",
                        arguments: ["payload": payload], in: nil, in: .page)
                },
                prepareRestart: { [self] finish in prepareUpdate(finish) },
                onBeforeRestart: { [self] in
                    updateApproved = true
                    NSApp.terminate(nil)
                },
                reply: { [self] response in
                    if action == "install", response["error"] != nil { updateHandoff = false }
                    replyHandler(response, nil)
                }
            )
            return
        }
        if message.name == "service" {
            let action = body["action"] as? String ?? ""
            // Service maintenance temporarily stops the kernel.
            // Keep it separate from the system proxy write gate below.
            if (action == "install" || action == "uninstall") &&
                (!window.isKeyWindow || smokeDirectory != nil || restoringForExit || updateHandoff) {
                replyHandler(nil, "请回到代理分配窗口重新确认。")
                return
            }
            serviceManager.request(body, dataDirectory: dataDirectoryURL) { replyHandler($0, nil) }
            return
        }
        let proxyAction = body["action"] as? String ?? ""
        guard realSession, !restoringForExit, !updateHandoff,
              proxyAction == "status" || (proxyAction == "set" && window.isKeyWindow) else {
            replyHandler(nil, "请在实际接入模式下回到代理分配窗口重新确认。")
            return
        }
        systemProxy.request(body, dataDirectory: dataDirectoryURL) { replyHandler($0, nil) }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, message.webView === webView,
              message.frameInfo.request.url == panelURL,
              let body = message.body as? [String: Any], let kind = body["type"] as? String else { return }
        if kind == "togglePin" {
            togglePinWindow()
        } else if kind == "setPinned", let enabled = body["enabled"] as? Bool {
            setPinned(enabled)
        } else if kind == "setLaunchAtLogin", let enabled = body["enabled"] as? Bool {
            setLaunchAtLogin(enabled)
        } else if kind == "setTheme", let value = body["value"] as? String, ["auto", "light", "dark"].contains(value) {
            applyTheme(value)
            if !isolated { defaults.set(theme, forKey: themeKey) }
            sendPreferences()
        } else if kind == "pasteProxySubscription" {
            if !window.isKeyWindow { showMainWindow() }
            NSApp.sendAction(#selector(NSText.paste(_:)), to: nil, from: nil)
        } else if kind == "openNetworkSettings",
                  let url = URL(string: "x-apple.systempreferences:com.apple.Network-Settings.extension") {
            NSWorkspace.shared.open(url)
        } else if kind == "openClashVerge", let requestID = body["requestID"] as? Int {
            let subscription = body["subscription"] as? String
            if body["subscription"] == nil || subscription != nil {
                openClashVerge(subscription: subscription, requestID: requestID)
            } else {
                webView?.callAsyncJavaScript(
                    "window.__panelDesktop?.clashResult(requestID, outcome)",
                    arguments: ["requestID": requestID, "outcome": "invalid"], in: nil, in: .page)
            }
        } else if kind == "status" {
            let signature: String
            if let data = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys]),
               let text = String(data: data, encoding: .utf8) {
                signature = text
            } else {
                signature = ""
            }
            if signature.isEmpty || signature != lastSummarySignature {
                lastSummarySignature = signature
                lastSummary = body
                rebuildStatusMenu()
                if realSession && !checkedRecovery {
                    checkedRecovery = true
                    inspectNetwork(onlyPending: true)
                } else if !realSession && !checkedOfflineRecords && !checkedRecovery && !isolated {
                    checkedOfflineRecords = true
                    inspectNetwork(onlyPending: true)
                }
            }
        }
    }

    private func showStatus(_ message: String) {
        let root = NSView()
        let title = NSTextField(labelWithString: appName)
        title.font = .systemFont(ofSize: 27, weight: .semibold)
        let detail = NSTextField(wrappingLabelWithString: message)
        detail.alignment = .center
        detail.textColor = .secondaryLabelColor
        detail.font = .systemFont(ofSize: 14)
        let stack = NSStackView(views: [title, detail])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: root.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: root.centerYAnchor),
            stack.widthAnchor.constraint(lessThanOrEqualTo: root.widthAnchor, multiplier: 0.82),
            detail.widthAnchor.constraint(lessThanOrEqualToConstant: 500),
        ])
        window.contentView = root
    }

    private func pythonVersionStatus(_ path: String) -> Int32 {
        let probe = Process()
        probe.executableURL = URL(fileURLWithPath: path)
        probe.arguments = ["-I", "-S", "-B", "-c", """
            import sys
            if sys.version_info < (3, 9):
                sys.exit(39)
            import ssl, zlib, http.server, ctypes, hashlib, socket, plistlib
            """]
        probe.standardInput = FileHandle.nullDevice
        probe.standardOutput = FileHandle.nullDevice
        probe.standardError = FileHandle.nullDevice
        let finished = DispatchSemaphore(value: 0)
        probe.terminationHandler = { _ in finished.signal() }
        do {
            try probe.run()
            if finished.wait(timeout: .now() + 3) == .timedOut {
                if probe.isRunning { probe.terminate() }
                return -1
            }
            return probe.terminationStatus
        } catch {
            return -1
        }
    }

    private func startupErrorHint() -> String? {
        guard !startupError.isEmpty,
              let text = String(data: startupError, encoding: .utf8) else { return nil }
        let prefix = "启动失败："
        for rawLine in text.split(whereSeparator: \.isNewline).reversed() {
            let line = rawLine.trimmingCharacters(in: .whitespacesAndNewlines)
            if line.hasPrefix(prefix) {
                let detail = String(line.dropFirst(prefix.count)).trimmingCharacters(in: .whitespaces)
                if !detail.isEmpty {
                    return String(detail.prefix(120))
                }
            }
        }
        return nil
    }

    private func startBackend() {
        guard let resources = Bundle.main.resourceURL,
              FileManager.default.isReadableFile(atPath: resources.appendingPathComponent("server.py").path) else {
            showStatus("应用缺少后端文件。请从项目重新构建，再打开生成的 App。")
            return
        }
        session = session.replacingOccurrences(of: "-", with: "").lowercased()
        let candidates = [
            "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python3",
            "/Library/Developer/CommandLineTools/usr/bin/python3",
        ]
        let existing = candidates.filter { FileManager.default.isExecutableFile(atPath: $0) }
        var failures = [String]()
        guard let python = existing.first(where: { path in
            let status = pythonVersionStatus(path)
            if status == 0 { return true }
            failures.append(path + (status == 39 ? " 版本过低" : " 无法运行或标准库不完整"))
            return false
        }) else {
            let reason = failures.isEmpty ? "未找到 Python 3。" : failures.joined(separator: "\n")
            showStatus(reason + "\n请从 python.org/downloads/macos/ 安装 Python 3.9 或更新版本，或在终端运行 brew install python。安装后重新打开代理分配。")
            return
        }
        let dataDirectory: URL
        let demo = CommandLine.arguments.contains("--demo")
        do {
            let args = CommandLine.arguments
            if let flag = args.firstIndex(of: "--smoke-directory") {
                guard args.indices.contains(flag + 1) else {
                    showStatus("请指定隔离验收目录。")
                    return
                }
                let location = URL(fileURLWithPath: args[flag + 1], isDirectory: true).resolvingSymlinksInPath()
                let temp = URL(fileURLWithPath: NSTemporaryDirectory(), isDirectory: true).resolvingSymlinksInPath()
                let pathPrefix = temp.path.hasSuffix("/") ? temp.path : temp.path + "/"
                guard location.path.hasPrefix(pathPrefix), location.lastPathComponent.hasPrefix("proxy-panel-smoke.") else {
                    showStatus("验收目录必须位于系统临时目录。")
                    return
                }
                smokeDirectory = location
                dataDirectory = location.appendingPathComponent("state", isDirectory: true)
            } else if demo {
                // The backend creates its own private, disposable data directory.
                dataDirectory = FileManager.default.temporaryDirectory
            } else {
                dataDirectory = try FileManager.default.url(for: .applicationSupportDirectory,
                    in: .userDomainMask, appropriateFor: nil, create: true)
                    .appendingPathComponent("ProxyPanel", isDirectory: true)
            }
            if !demo || smokeDirectory != nil {
                try FileManager.default.createDirectory(at: dataDirectory, withIntermediateDirectories: true,
                                                        attributes: [.posixPermissions: 0o700])
                dataDirectoryURL = dataDirectory
            }
        } catch {
            showStatus("无法创建应用数据目录。请确认当前用户可以写入该目录，再重新打开。")
            return
        }
        let child = Process()
        let stdin = Pipe()
        let stdout = Pipe()
        let stderr = Pipe()
        child.executableURL = URL(fileURLWithPath: python)
        child.currentDirectoryURL = dataDirectory
        var pyArgs = ["-I", "-S", "-B", "-u", "-c", """
            import runpy, sys
            if sys.version_info < (3, 9):
                sys.exit(39)
            script = sys.argv.pop(1)
            sys.path.insert(0, script.rsplit('/', 1)[0])
            runpy.run_path(script, run_name='__main__')
            """, resources.appendingPathComponent("server.py").path, "--port", "0", "--desktop-data", dataDirectory.path]
        if smokeDirectory != nil || demo {
            pyArgs.append("--demo")
        }
        child.arguments = pyArgs
        child.standardInput = stdin
        child.standardOutput = stdout
        child.standardError = stderr
        let errReadHandle = stderr.fileHandleForReading
        child.terminationHandler = { [weak self] process in
            let unsupported = process.terminationStatus == 39
            errReadHandle.readabilityHandler = nil
            var tail = Data()
            var pfd = pollfd(fd: errReadHandle.fileDescriptor, events: Int16(POLLIN), revents: 0)
            if poll(&pfd, 1, 50) > 0 && (pfd.revents & Int16(POLLIN)) != 0 {
                tail = errReadHandle.availableData
            }
            DispatchQueue.main.async {
                guard let self = self, !self.stopping else { return }
                if !self.ready, !tail.isEmpty {
                    let budget = 4096 - self.startupError.count
                    if budget > 0 {
                        self.startupError.append(tail.prefix(budget))
                    }
                }
                if unsupported {
                    self.fail("当前 Python 版本过低。请使用 Python 3.9 或更新版本。")
                } else if !self.ready, let hint = self.startupErrorHint() {
                    self.fail("本地服务无法启动：\(hint)")
                } else {
                    self.fail("本地服务已停止。请退出并重新打开代理分配。")
                }
            }
        }
        output = stdout.fileHandleForReading
        errorOutput = stderr.fileHandleForReading
        input = stdin.fileHandleForWriting
        output?.readabilityHandler = { [weak self] handle in
            let bytes = handle.availableData
            if bytes.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            DispatchQueue.main.async {
                guard let self = self, !self.stopping else { return }
                if self.panelURL == nil {
                    self.readStartup(bytes)
                }
            }
        }
        errorOutput?.readabilityHandler = { [weak self] handle in
            let bytes = handle.availableData
            if bytes.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            DispatchQueue.main.async {
                guard let self = self, !self.stopping else { return }
                self.startupError.append(bytes)
                if self.startupError.count > 4096 {
                    self.startupError = Data(self.startupError.suffix(4096))
                }
            }
        }
        do {
            try child.run()
            backend = child
            try input?.write(contentsOf: Data((session + "\n").utf8))
        } catch {
            fail("无法启动本地服务。请检查 Python 是否可运行，并重新打开代理分配。")
            return
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 12) { [weak self] in
            guard let self = self, !self.ready, !self.stopping else { return }
            self.fail("本地工作台启动超时。请退出后重新打开。")
        }
    }

    private func readStartup(_ bytes: Data) {
        guard panelURL == nil, !stopping else { return }
        startupOutput.append(bytes)
        guard startupOutput.count <= 256 else {
            fail("本地服务返回了无效的启动地址。")
            return
        }
        guard let newline = startupOutput.firstIndex(of: 10) else { return }
        guard let line = String(data: startupOutput.prefix(upTo: newline), encoding: .utf8),
              let url = URL(string: line), let port = url.port, (1...65535).contains(port),
              line == "http://127.0.0.1:\(port)/" else {
            fail("无法确认本地服务地址。")
            return
        }
        panelURL = url
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.userContentController.add(self, name: "desktop")
        configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "systemProxy")
        configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "service")
        configuration.userContentController.addScriptMessageHandler(self, contentWorld: .page, name: "updater")
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = self
        view.uiDelegate = self
        window.contentView = view
        webView = view
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.setValue(session, forHTTPHeaderField: "X-Panel-Desktop")
        view.load(request)
    }

    private func fail(_ message: String) {
        // Losing a WebView must not tear down a port which macOS still uses.
        if !realSession { stopBackend() }
        webView?.stopLoading()
        webView = nil
        if realSession { lastSummary["stale"] = true } else { lastSummary = [:] }
        lastSummarySignature = ""
        rebuildStatusMenu()
        showStatus(message)
    }

    private func stopBackend(waitForExit: Bool = false) {
        stopping = true
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "desktop")
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "systemProxy", contentWorld: .page)
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "service", contentWorld: .page)
        webView?.configuration.userContentController.removeScriptMessageHandler(forName: "updater", contentWorld: .page)
        output?.readabilityHandler = nil
        errorOutput?.readabilityHandler = nil
        let child = backend
        if let child = child, child.isRunning { child.terminate() }
        try? input?.close()
        if waitForExit, let child = child, child.isRunning {
            let deadline = Date().addingTimeInterval(8.0)
            while child.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.02)
            }
            if child.isRunning {
                kill(child.processIdentifier, SIGKILL)
            }
        }
    }

    // WKWebView cancels file input on macOS unless the host supplies a picker.
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard webView === self.webView, frame.isMainFrame, let base = panelURL,
              frame.request.url == base, !stopping else {
            completionHandler(nil)
            return
        }
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.json]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.beginSheetModal(for: window) { result in
            completionHandler(result == .OK ? panel.urls : nil)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let base = panelURL, action.shouldPerformDownload,
           action.sourceFrame.isMainFrame,
           action.request.url?.absoluteString.hasPrefix("blob:" + base.absoluteString) == true {
            decisionHandler(.download)
        } else {
            decisionHandler(action.targetFrame?.isMainFrame == true && action.request.url == panelURL ? .allow : .cancel)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let response = navigationResponse.response as? HTTPURLResponse
        guard navigationResponse.isForMainFrame, response?.url == panelURL,
              response?.statusCode == 200 else {
            decisionHandler(.cancel)
            fail("本地页面未能通过会话检查。请退出后重新打开。")
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if !stopping && (error as NSError).code != NSURLErrorCancelled {
            fail("无法显示本机工作台。请退出后重新打开代理分配。")
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        if !stopping { fail("界面进程已停止。请退出后重新打开代理分配。") }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        let safeName = (!suggestedFilename.isEmpty
            && !suggestedFilename.contains("/")
            && !suggestedFilename.hasPrefix(".")
            && suggestedFilename.lowercased().hasSuffix(".json"))
            ? suggestedFilename : "proxy-panel-scenes.json"
        panel.nameFieldStringValue = safeName
        panel.beginSheetModal(for: window) { result in
            completionHandler(result == .OK ? panel.url : nil)
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        guard !stopping, (error as NSError).code != NSURLErrorCancelled else { return }
        let alert = NSAlert()
        alert.messageText = "未能导出备份文件"
        alert.informativeText = "请选择一个可写位置，或使用尚未存在的文件名后重试。"
        alert.beginSheetModal(for: window)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        ready = true
        startupError.removeAll(keepingCapacity: false)
        sendPreferences()
        if smokeDirectory != nil { checkSmokePage(attempt: 0) }
    }

    private func checkSmokePage(attempt: Int) {
        guard let view = webView, let directory = smokeDirectory, let backend = backend else { return }
        let check = """
        ({ mode: document.querySelector('#environment')?.textContent,
           rows: document.querySelectorAll('.hub .quick-row').length,
           cards: [...document.querySelectorAll('.hub .home-card h3')].map(el => el.textContent) })
        """
        view.evaluateJavaScript(check) { result, _ in
            guard let info = result as? [String: Any], let mode = info["mode"] as? String,
                  mode.contains("模拟"), info["rows"] as? Int == 2, self.window.isVisible,
                  let cards = info["cards"] as? [String], cards.count == 4,
                  cards[2] == "应用分流", cards[3] == "网络与代理" else {
                if attempt < 16 {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self.checkSmokePage(attempt: attempt + 1) }
                }
                return
            }
            Task { @MainActor in
                let groups = try? await view.callAsyncJavaScript(
                    """
                    const response = await fetch('/api/rule-plan', {
                        method: 'POST', headers: {'Content-Type':'application/json','X-Panel-Request':'1'},
                        body: JSON.stringify({nodes:['A','B']})
                    });
                    return response.ok ? (await response.json()).proxyGroups : null;
                    """,
                    arguments: [:], in: nil, contentWorld: .page
                )
                guard let text = groups as? String, !text.isEmpty else { return }
                view.takeSnapshot(with: nil) { image, _ in
                    guard let tiff = image?.tiffRepresentation, let bitmap = NSBitmapImageRep(data: tiff),
                          let png = bitmap.representation(using: .png, properties: [:]) else { return }
                    try? png.write(to: directory.appendingPathComponent("window.png"))
                    let report: [String: Any] = ["mode": mode, "rows": 2, "windowVisible": self.window.isVisible,
                                                 "dockPolicyRegular": NSApp.activationPolicy() == .regular,
                                                 "backendPID": backend.processIdentifier, "appPID": getpid(),
                                                 "port": self.panelURL?.port ?? 0, "localPost": true]
                    if let json = try? JSONSerialization.data(withJSONObject: report, options: [.sortedKeys]) {
                        try? json.write(to: directory.appendingPathComponent("result.json"), options: .atomic)
                    }
                    NSApp.terminate(nil)
                }
            }
        }
    }
}

@main
private enum ProxyPanelMain {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        let desktop = DesktopApp()
        app.delegate = desktop
        app.run()
    }
}
