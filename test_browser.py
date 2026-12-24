"""Optional Chromium smoke test for LANE v4 React UI.
Run: python3 test_browser.py [--chromium PATH] [--screenshot PATH]
"""
import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse


def main():
    from playwright.sync_api import sync_playwright, expect

    parser = argparse.ArgumentParser()
    parser.add_argument("--chromium")
    parser.add_argument("--screenshot")
    parser.add_argument("--measure-list", action="store_true", help="Measure an isolated Chromium connections table")
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        for name in (
            "server.py", "storage.py", "core.py", "adapter.py", "desktop_apps.py",
            "credentials.py", "direct_proxy.py", "mihomo_config.py", "mihomo_runtime.py", "routing_backup.py",
            "index.html", "lane-home-icons.png", "lane-dark-icons.png",
        ):
            shutil.copyfile(source / name, scratch / name)
        process = subprocess.Popen(
            [sys.executable, "-B", str(scratch / "server.py"), "--no-browser", "--demo"],
            stdout=subprocess.PIPE,
            text=True,
            cwd=scratch,
        )
        try:
            exercise(process, args, sync_playwright, expect)
        finally:
            process.terminate()
            process.wait(timeout=5)


def exercise(process, args, sync_playwright, expect):
    url = process.stdout.readline().strip()
    assert urlparse(url).hostname == "127.0.0.1"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=args.chromium)
        page = browser.new_page(viewport={"width": 1100, "height": 750}, color_scheme="light")
        page.set_default_timeout(6000)
        errors = []
        requests = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("request", lambda req: requests.append(req.url))
        page.goto(url)

        if args.measure_list:
            measure_list(page, expect)
            assert not errors, errors
            browser.close()
            return

        # 1. Home page & macOS smoke hooks
        expect(page.get_by_role("heading", name="首页", exact=True)).to_be_visible()
        expect(page.locator("#environment")).to_contain_text("模拟")
        expect(page.locator(".hub .quick-row")).to_have_count(2)
        cards = page.locator(".home-card")
        expect(cards.locator("h3")).to_have_text(["订阅", "默认出口", "应用分流", "网络与代理"])
        left, right = cards.nth(2).bounding_box(), cards.nth(3).bounding_box()
        assert left["y"] == right["y"] and left["x"] + left["width"] < right["x"]
        page.get_by_text("展开图表", exact=True).click()
        expect(page.locator(".speedbox")).to_be_visible()
        page.get_by_label("流量时段").select_option("5")
        expect(page.get_by_label("最近 5 分钟流量趋势")).to_be_visible()
        page.get_by_text("收起", exact=True).click()
        expect(page.locator(".speedbox")).to_be_hidden()

        # Theme toggle inside .lane-shell
        shell = page.locator(".lane-shell")
        expect(shell).to_have_attribute("data-theme", "light")
        page.locator(".sidebar-footer .icon-btn").click()
        expect(shell).to_have_attribute("data-theme", "dark")
        page.locator(".sidebar-footer .icon-btn").click()
        expect(shell).to_have_attribute("data-theme", "light")

        # 2. App routing page: 2 mock apps, node switch + undo
        page.locator(".nav-item", has_text="应用分流").click()
        expect(page.get_by_role("heading", name="应用分流", exact=True)).to_be_visible()
        rows = page.locator("#rows .route-item")
        expect(rows).to_have_count(2)

        # Switch Codex node via custom popover and undo via toast
        codex = rows.filter(has_text="Codex").locator(".node-trigger")
        codex.click()
        page.locator(".pop-search").fill("C")
        page.locator(".pop-item").get_by_text("C", exact=True).click()
        expect(codex).to_contain_text("C")
        expect(page.locator(".toast")).to_be_visible()
        page.locator(".toast .toast-btn").click()
        expect(codex).to_contain_text("A")
        assert sum(url.endswith("/api/watch") for url in requests) >= 2
        card = rows.filter(has_text="Codex")
        card.locator(".route-expand-btn").click()
        probes = sum("/api/nettest/" in u for u in requests)
        card.get_by_text("查看新连接", exact=False).click()
        evidence = page.get_by_role("dialog", name="Codex · 新连接证据")
        expect(evidence).to_contain_text("本次尚无样本")
        expect(evidence.get_by_text("测面板出口", exact=True)).to_be_visible()
        assert sum("/api/nettest/" in u for u in requests) == probes
        page.keyboard.press("Escape")

        # 3. Proxies page: nodes / connections / rules
        page.locator(".nav-item", has_text="代理连接").click()
        expect(page.get_by_role("heading", name="代理连接", exact=True)).to_be_visible()
        expect(page.locator(".node-pick")).to_have_count(3)
        page.locator(".node-pick").get_by_text("C", exact=True).click()
        page.locator(".node-app", has_text="Codex").click()
        expect(page.locator(".node-confirm")).to_contain_text("Codex")
        page.locator(".node-confirm").click()
        expect(page.locator(".node-app", has_text="Codex")).to_contain_text("已分配")
        page.locator(".toast .toast-btn").click()
        expect(page.locator(".node-app", has_text="Codex")).not_to_contain_text("已分配")

        # 4. Network test page: mixed-port IP and sites are independent.
        page.locator(".nav-item", has_text="网络测试").click()
        expect(page.get_by_role("heading", name="网络测试", exact=True)).to_be_visible()
        expect(page.locator(".nt-site-card")).to_have_count(6)
        expect(page.get_by_text("IP 归属查询")).to_have_count(0)
        expect(page.get_by_text("应用连接观测")).to_have_count(0)
        page.get_by_label("显示完整 IP").click()
        expect(page.locator(".nt-ipbig")).to_contain_text("203.0.113.")
        page.get_by_label("隐藏 IP").click()
        expect(page.locator(".nt-ipbig")).not_to_contain_text("203.0.113.")
        if args.screenshot:
            expect(page.locator(".toast")).to_have_count(0)
            page.screenshot(path=args.screenshot, full_page=True)

        # 5. Subscriptions & Settings pages
        page.locator(".nav-item", has_text="订阅").click()
        expect(page.get_by_role("heading", name="订阅", exact=True)).to_be_visible()
        page.locator(".nav-item", has_text="设置").click()
        expect(page.get_by_role("heading", name="设置", exact=True)).to_be_visible()

        original_size = page.viewport_size
        page.set_viewport_size({"width": 420, "height": 750})
        rows = page.locator(".settings-group .s-row")
        expect(rows.first).to_be_visible()
        assert rows.evaluate_all("(rows) => rows.every(row => row.scrollWidth <= row.clientWidth + 1)")
        page.set_viewport_size(original_size)
        exercise_backup(page, expect, requests, args.screenshot)
        exercise_recovery(page, expect, requests)
        exercise_evidence(page, expect, requests, args.screenshot)
        page.close()
        rules_page = browser.new_page(viewport={"width": 1100, "height": 750}, color_scheme="light")
        rules_page.set_default_timeout(6000)
        rules_page.on("pageerror", lambda err: errors.append(str(err)))
        rules_page.on("request", lambda req: requests.append(req.url))
        rules_page.goto(url)
        exercise_scoped_rules(rules_page, expect, args.screenshot)

        # Verify zero JS errors and strictly local requests
        assert not errors, f"Page errors: {errors}"
        for req_url in requests:
            parsed = urlparse(req_url)
            if parsed.scheme in ("http", "https"):
                assert parsed.hostname == "127.0.0.1", f"Unexpected external request: {req_url}"
        browser.close()


def exercise_scoped_rules(page, expect, screenshot):
    from desktop_apps import inspect_executable

    def nav(title):
        page.locator(".nav-item", has_text=title).click()

    with tempfile.TemporaryDirectory() as root:
        # Track a fixture path, never execute the file.
        exe = Path(root) / "Campus"
        exe.write_bytes(b"sample")
        exe.chmod(0o700)
        key = inspect_executable(str(exe))["id"]
        data = dict(format="proxy-panel-backup", version=1, scenes=[], directServers=[],
                    trackedApps={key: dict(executable=str(exe), group="Campus 专用")})
        nav("订阅")
        expect(page.get_by_role("button", name="导入节点")).to_be_visible()
        with page.expect_file_chooser() as choose:
            page.get_by_role("button", name="导入配置").click()
        choose.value.set_files(dict(name="app.json", mimeType="application/json", buffer=json.dumps(data).encode()))
        expect(page.get_by_role("heading", name="设置", exact=True)).to_be_visible()
        page.get_by_role("button", name="确认导入", exact=True).click()
        expect(page.locator(".toast")).to_contain_text("应用导入 1 项")
        nav("应用分流")
        row = page.locator("#rows .route-item", has_text="Campus")
        row.locator(".route-expand-btn").click()
        row.get_by_text("域名例外", exact=False).click()
        scope = page.locator('select[name="scope"]')
        expect(scope).to_have_value(key)
        expect(scope).to_be_disabled()
        page.locator('input[name="rulePayload"]').fill("school.invalid")
        page.get_by_role("button", name="+ 添加规则").click()
        expect(page.get_by_role("dialog")).to_contain_text("其他应用和系统兜底不变")
        with page.expect_request("**/api/custom-rules") as add:
            page.get_by_role("button", name="确认保存").click()
        assert add.value.post_data_json["scope"] == key
        expect(page.get_by_role("button", name="撤销上次")).to_be_visible()
        page.get_by_placeholder("输入域名，按顺序查看候选").fill("office.school.invalid")
        expect(page.get_by_role("dialog")).to_contain_text("#1 DOMAIN-SUFFIX")
        if screenshot:
            expect(page.locator(".toast")).to_have_count(0)
            page.screenshot(path=str(Path(screenshot).with_name("exceptions.png")))
        page.keyboard.press("Escape")
        nav("代理连接")
        page.locator(".seg-btn", has_text="分流规则").click()
        page.get_by_role("button", name="编辑自定义规则").click()
        expect(scope).to_have_value("")
        expect(page.get_by_role("dialog")).not_to_contain_text("school.invalid")
        scope.select_option(key)
        expect(page.get_by_role("dialog")).to_contain_text("school.invalid")
        toggle = page.get_by_role("switch", name="停用规则 school.invalid")
        toggle.click()
        page.get_by_role("button", name="确认保存").click()
        expect(page.get_by_role("switch", name="启用规则 school.invalid")).to_be_visible()
        page.get_by_role("button", name="撤销上次").click()
        page.get_by_role("button", name="确认保存").click()
        expect(toggle).to_be_visible()


def exercise_backup(page, expect, requests, screenshot):
    with page.expect_download() as event:
        page.get_by_role("button", name="导出备份").click()
    data = json.loads(event.value.path().read_text())
    assert data["version"] == 2 and "allowLan" not in data["settings"]
    data["settings"]["dnsMode"] = "redir-host"
    data["sites"] = [{"name": "校内门户", "url": "https://campus.example.invalid/"}]
    data["rules"] = [{"payload": "campus.example.invalid", "type": "DOMAIN", "policy": "DIRECT", "enabled": True}]
    upload = dict(name="fixture.json", mimeType="application/json", buffer=json.dumps(data).encode())
    dialog = page.get_by_role("dialog", name="确认导入备份")
    for commit in (False, True):
        with page.expect_file_chooser() as pick:
            page.get_by_role("button", name="导入备份").click()
        pick.value.set_files(upload)
        expect(dialog).to_contain_text("DNS 模式 · fake-ip → redir-host")
        expect(dialog).to_contain_text("新增站点")
        expect(dialog).to_contain_text("追加规则")
        if not commit:
            page.keyboard.press("Escape")
            assert not any(u.endswith("/api/import-backup") for u in requests)
    if screenshot:
        expect(page.locator(".toast")).to_have_count(0)
        page.screenshot(path=str(Path(screenshot).with_name("restore.png")))
    with page.expect_request("**/api/import-backup") as confirmation:
        dialog.get_by_role("button", name="确认导入").click()
    assert set(confirmation.value.post_data_json) == {"token", "confirm"}
    expect(page.locator(".toast")).to_contain_text("新增站点 1 项")
    page.locator(".nav-item", has_text="网络测试").click()
    toggle = page.get_by_role("switch", name="自动探测")
    expect(toggle).to_have_attribute("aria-checked", "false")
    expect(page.locator(".nt-site-card")).to_have_count(7)
    page.get_by_label("移除站点 校内门户").click()
    expect(page.locator(".nt-site-card")).to_have_count(6)
    toggle.click()
    expect(toggle).to_have_attribute("aria-checked", "true")
    page.locator(".nav-item", has_text="设置").click()


def measure_list(page, expect):
    """Render local fake lists. TaskDuration is Chromium main thread work over this interval."""
    session = page.context.new_cdp_session(page)
    session.send("Performance.enable")
    def task_ms():
        metrics = session.send("Performance.getMetrics")["metrics"]
        return next(m["value"] * 1000 for m in metrics if m["name"] == "TaskDuration")

    def populate(route):
        data = route.fetch().json()
        data["items"] = [dict(id=str(i), app="Codex", start="2026-12-18T08:18:03Z",
                              host=f"load-{i}.example.invalid", destinationIP="", port="443",
                              chains=["A", "Codex 专用"], upload=1000, download=1500)
                         for i in range(size)]
        route.fulfill(json=data)

    page.route("**/api/connections", populate)
    page.locator(".nav-item", has_text="代理连接").click()
    rows = page.locator(".conn-cols:not(.t-head)")
    for size in (100, 1000, 5000):
        page.locator(".seg-btn", has_text="节点").click()
        expect(page.locator(".node-pick")).to_have_count(3)
        start = task_ms()
        page.locator(".seg-btn", has_text="活动连接").click()
        expect(rows.first).to_contain_text("load-0.example.invalid")
        expect(page.locator(".seg-btn", has_text="活动连接").locator(".seg-count")).to_have_text(str(size))
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done())))")
        print(f"items={size} taskMs={task_ms()-start:.1f} rows={rows.count()}", flush=True)
        expect(rows).to_have_count(100)
        if size == 5000:
            page.get_by_role("button", name="继续显示", exact=False).click()
            expect(rows).to_have_count(200)
            page.get_by_label("搜索目标主机或节点").fill("load-4999.")
            expect(rows).to_have_count(1)
            expect(rows).to_contain_text("load-4999.example.invalid")
            page.get_by_role("button", name="断开全部").click()
            expect(page.get_by_role("dialog")).to_contain_text("5000 条连接")
            page.keyboard.press("Escape")
            payloads = []
            def capture(route):
                payloads.append(route.request.post_data_json)
                route.fulfill(json=dict(closed=1, failed=0, gone=0))
            page.route("**/api/close-active-connections", capture)
            page.get_by_role("button", name="断开筛选结果").click()
            modal = page.get_by_role("dialog", name="断开筛选结果")
            expect(modal).to_contain_text("load-4999.example.invalid")
            expect(modal).not_to_contain_text("load-4998.example.invalid")
            page.get_by_label("搜索目标主机或节点").fill("load-4998.")
            modal.get_by_text("确认断开").click()
            expect(page.locator(".toast")).to_contain_text("已断开 1 条")
            assert len(payloads) == 1 and payloads[0]["source"]
            assert payloads[0]["connections"] == [{"id": "4999", "start": "2026-12-18T08:18:03Z"}]


def exercise_recovery(page, expect, requests):
    """Exercise the built UI against the temporary demo server, including partial failures."""
    def nav(name):
        page.locator(".nav-item", has_text=name).click()

    def fail(route):
        route.fulfill(status=503, json={"error": "模拟读取失败"})

    nav("首页")
    system = page.get_by_role("switch", name="系统代理")
    tun = page.get_by_role("switch", name="虚拟网卡模式 (TUN)")
    for switch, initial in [(system, "false"), (tun, "true")]:
        expect(switch).to_have_attribute("aria-checked", initial)
        switch.click()
        expect(switch).not_to_have_attribute("aria-checked", initial)
        switch.click()
        expect(switch).to_have_attribute("aria-checked", initial)
    assert not any("/api/mac-proxy" in url or "/api/system-proxy-target" in url for url in requests)

    page.locator(".modepick").get_by_text("全局").click()
    expect(page.locator(".paused")).to_contain_text("全局")
    page.locator(".exit-body .dropdown").click()
    page.locator(".pop-item").get_by_text("C", exact=True).click()
    expect(page.locator(".node-title")).to_have_text("C")
    # Trigger the same callback the macOS menu bar uses, bypassing the home buttons.
    page.evaluate("window.__panelDesktop.switchProxyMode('direct')")
    expect(page.locator(".paused")).to_contain_text("直连")
    expect(page.locator(".location")).to_contain_text(".99")
    page.get_by_text("切回规则模式").click()
    expect(page.locator(".location")).to_contain_text(".36")
    expect(page.locator(".quick-row")).to_have_count(2)

    page.route("**/api/state", fail)
    page.evaluate("window.__panelDesktop.refresh()")
    expect(page.locator(".state-warning")).to_contain_text("模拟读取失败")
    page.unroute("**/api/state", fail)
    page.locator(".state-warning button").click()
    expect(page.locator(".state-warning")).to_have_count(0)

    # Keep the last known routing issue visible until a successful read.
    def warn(route):
        response = route.fetch()
        snapshot = response.json()
        snapshot["embedded"].update(saveError="尚未保存", selectionWarnings=["Codex 已阻断", "全局出口已阻断"])
        route.fulfill(response=response, json=snapshot)
    page.route("**/api/state", warn)
    page.evaluate("window.__panelDesktop.refresh()")
    expect(page.locator(".state-warning")).to_have_count(2)
    page.locator(".state-warning").get_by_text("查看详情").click()
    details = page.get_by_role("dialog", name="选路提醒")
    expect(details).to_contain_text("Codex 已阻断")
    expect(details).to_contain_text("全局出口已阻断")
    details.get_by_label("关闭").click()
    page.unroute("**/api/state", warn)
    with page.expect_response("**/api/retry-save-options"):
        page.get_by_role("button", name="重试保存").click()
    expect(page.locator(".state-warning")).to_have_count(0)

    nav("网络测试")
    expect(page.locator(".nt-sitelist")).to_contain_text("6/6")
    page.route("**/api/nettest/ip", fail)
    page.get_by_text("全部重测", exact=True).click()
    expect(page.locator(".nt-error-card")).to_be_visible()
    expect(page.locator(".nt-sitelist")).to_contain_text("6/6")
    expect(page.locator(".toast")).not_to_contain_text("已完成混合端口全部重测")
    nav("首页")
    expect(page.locator(".location")).to_contain_text("点击测试")
    nav("网络测试")
    expect(page.locator(".nt-error-card")).to_be_visible()
    page.unroute("**/api/nettest/ip", fail)
    page.get_by_role("button", name="重试 IP 检测").click()
    expect(page.locator(".nt-ipbig")).to_contain_text(".36")
    page.route("**/api/nettest/sites", fail)
    page.get_by_text("全部测速", exact=True).click()
    expect(page.locator(".nt-site-card.is-err")).to_have_count(6)
    expect(page.locator(".nt-ipbig")).to_contain_text(".36")
    page.unroute("**/api/nettest/sites", fail)
    page.get_by_label("重试 Apple", exact=True).click()
    expect(page.locator(".nt-site-card.is-err")).to_have_count(5)
    page.get_by_text("全部测速", exact=True).click()
    expect(page.locator(".nt-sitelist")).to_contain_text("6/6")
    page.get_by_text("添加站点", exact=True).click()
    page.get_by_placeholder("例如 Cloudflare").fill("Fixture")
    page.get_by_placeholder("https://www.cloudflare.com/").fill("https://example.invalid/")
    page.get_by_text("添加到测速墙", exact=True).click()
    expect(page.locator(".nt-sitelist")).to_contain_text("7/7")
    page.get_by_label("移除站点 Fixture").click()
    expect(page.locator(".nt-site-card")).to_have_count(6)

    nav("订阅")
    field = page.get_by_placeholder("粘贴订阅链接 (http/https)...")
    field.fill("https://example.invalid/demo")
    field.press("Enter")
    expect(page.locator(".sub-name")).to_have_count(1)
    page.locator('[title="更多操作"]').click()
    page.get_by_role("menuitem", name="查看影响").click()
    expect(page.get_by_role("dialog", name="查看订阅影响")).to_contain_text("预设")
    page.keyboard.press("Escape")
    page.locator('[title="刷新订阅"]').click()
    expect(page.locator(".toast")).to_contain_text("未请求真实订阅")
    confirmations = []
    def check_impact(route):
        data = route.request.post_data_json if route.request.method == "POST" else {}
        if data.get("action") == "toggle" and not data.get("impactToken"):
            route.fulfill(status=409, json={"impactToken": "demo-only", "error": "Codex → 测试节点"})
        elif data.get("impactToken"):
            confirmations.append(data.pop("impactToken"))
            route.continue_(post_data=data)
        else:
            route.continue_()
    page.route("**/api/subscriptions", check_impact)
    page.get_by_role("switch", name="停用订阅").click()
    impact = page.get_by_role("dialog", name="确认受影响的线路")
    expect(impact).to_contain_text("Codex → 测试节点")
    impact.get_by_text("取消").click()
    assert not confirmations
    page.get_by_role("switch", name="停用订阅").click()
    impact.get_by_text("确认继续").click()
    expect(page.locator('[title="刷新订阅"]')).to_be_disabled()
    assert confirmations == ["demo-only"]
    page.unroute("**/api/subscriptions", check_impact)
    page.get_by_role("switch", name="启用订阅").click()
    expect(page.locator('[title="刷新订阅"]')).to_be_enabled()
    page.locator('[title="更多操作"]').click()
    page.get_by_role("menuitem", name="删除订阅").click()
    page.get_by_role("button", name="确认删除", exact=True).click()
    expect(page.locator(".sub-name")).to_have_count(0)

    nav("设置")
    health = dict(managed=True, process="unknown", healthy=False, control=False, listening=False,
                  actualTun=None, actualPort=None, mixedPort=17890, tunEnabled=False,
                  expectedRunner="user", source="demo", canRecover=False, generation=1)
    def mock_health(route):
        route.fulfill(json=health)
    def mock_recover(route):
        assert route.request.post_data_json == {"confirm": True, "expected": health}
        route.fulfill(json={**health, "healthy": True, "process": "running"})
    page.route("**/api/state", fail)
    page.route("**/api/embedded-status", mock_health)
    page.route("**/api/embedded-recover", mock_recover)
    page.evaluate("window.__panelDesktop.refresh()")
    expect(page.get_by_text("进程未知，暂停恢复", exact=False)).to_be_visible()
    recover = page.get_by_role("button", name="恢复内核", exact=True)
    expect(recover).to_have_count(0)
    health.update(canRecover=True, process="exited")
    page.get_by_label("检查内核").click()
    recover.click()
    with page.expect_response("**/api/embedded-recover"):
        page.get_by_role("button", name="确认恢复", exact=True).click()
    page.unroute("**/api/state", fail)
    page.unroute("**/api/embedded-status", mock_health)
    page.unroute("**/api/embedded-recover", mock_recover)
    page.evaluate("window.__panelDesktop.refresh()")
    expect(page.locator(".state-warning")).to_have_count(0)
    page.get_by_text("端口设置", exact=True).click()
    port = page.locator("#settings-mixed-port")
    port.fill("999")
    page.get_by_role("button", name="保存", exact=True).click()
    expect(page.locator(".toast")).to_contain_text("1024")
    port.fill("18987")
    page.get_by_role("button", name="保存", exact=True).click()
    expect(page.locator(".port-copy")).to_contain_text("18987")

    nav("代理连接")
    # A timeout must not be overwritten by the same old history on the next poll.
    page.route("**/api/test-delay", lambda route: route.fulfill(status=503, json={"error": "测速超时"}))
    delay = page.get_by_title("单独测速「A」")
    delay.click()
    expect(delay).to_have_text("超时")
    with page.expect_response("**/api/state"):
        page.evaluate("window.__panelDesktop.refresh()")
    expect(delay).to_have_text("超时")
    page.unroute("**/api/test-delay")
    delay.click()
    expect(delay).to_contain_text("ms")

    nav("首页")
    # Use a synthetic scan result. No installed application is inspected or started.
    page.route("**/api/discover-apps", lambda route: route.fulfill(json=[
        {"id": "mac:" + "a" * 24, "label": "Codex", "bundle": "/Demo/Codex.app", "paths": []}
    ]))
    page.get_by_text("添加应用", exact=True).click()
    candidate = page.locator(".discover-row", has_text="Codex")
    expect(candidate).to_contain_text("补全进程路径")
    candidate.click()
    expect(candidate).to_have_attribute("aria-selected", "true")
    page.get_by_role("button", name="取消", exact=True).click()

    nav("应用分流")
    page.get_by_role("button", name="预设方案").click()
    page.locator(".scene-save-input").fill("回归方案")
    page.get_by_text("保存当前", exact=True).click()
    expect(page.locator(".scene-name")).to_have_text("回归方案")
    page.keyboard.press("Escape")
    codex = page.locator("#rows .route-item", has_text="Codex").locator(".node-trigger")
    codex.click()
    page.locator(".pop-item").get_by_text("C", exact=True).click()
    expect(codex).to_contain_text("C")
    before_preview = sum(u.endswith("/api/preview") for u in requests)
    page.evaluate("window.__panelDesktop.selectScene('回归方案')")
    expect(page.locator(".scene-item")).to_contain_text("确认应用")
    expect(codex).to_contain_text("C")
    with page.expect_request("**/api/apply") as posted:
        page.locator(".scene-item").get_by_text("确认应用", exact=False).click()
    assert set(posted.value.post_data_json) == {"confirm", "token"}
    assert sum(u.endswith("/api/preview") for u in requests) == before_preview + 1
    expect(codex).to_contain_text("A")
    page.get_by_text("撤回上次切换", exact=True).click()
    expect(codex).to_contain_text("C")
    nav("首页")

    # The demo server commits the change, then the client loses the reply.
    # A readback should reconcile immediately, before the next 4s poll.
    def lose_reply(route):
        assert route.fetch().ok
        route.fulfill(status=503, json={"error": "模拟提交后丢失响应"})

    policy = page.get_by_role("button", name="Codex 分流策略")
    def choose_home(node):
        policy.click()
        page.locator(".pop-item").get_by_text(node, exact=True).click()

    page.route("**/api/apply", lose_reply, times=1)
    choose_home("B")
    expect(page.locator(".toast")).to_contain_text("模拟提交后丢失响应")
    expect(policy).to_have_text("B", timeout=1500)
    choose_home("A")
    expect(policy).to_have_text("A")
    page.route("**/api/undo", lose_reply, times=1)
    page.locator(".toast .toast-btn").click()
    expect(page.locator(".toast")).to_contain_text("模拟提交后丢失响应")
    expect(policy).to_have_text("B", timeout=1500)
    choose_home("C")
    expect(policy).to_have_text("C")

    # Release an old IP response only after the new direct-mode result has rendered.
    page.evaluate("""() => {
      const request = window.fetch;
      window.fetch = async (...args) => {
        if (!String(args[0]).endsWith('/nettest/ip')) return request(...args);
        window.fetch = request;
        const response = await request(...args);
        await new Promise(resolve => { window.releaseOldIp = resolve; document.body.dataset.pendingIp = "yes"; });
        return response;
      };
    }""")
    nav("网络测试")
    expect(page.locator("body")).to_have_attribute("data-pending-ip", "yes")
    nav("首页")
    page.locator(".modepick").get_by_text("直连").click()
    expect(page.locator(".location")).to_contain_text(".99")
    page.evaluate("window.releaseOldIp()")
    page.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    expect(page.locator(".location")).to_contain_text(".99")
    page.get_by_text("切回规则模式").click()
    expect(page.locator(".location")).to_contain_text(".36")

    # Fake the native bridge and state response only. The server remains in demo mode.
    handover = {"installed": False, "tun": False, "writes": 0}
    def fake_snapshot(response):
        snapshot = response.json()
        snapshot["mock"] = False
        snapshot["embedded"].update(active=True, runtimeState="running", runner="service" if handover["tun"] else "user", mixedPort=7890)
        snapshot["embedded"]["service"].update(installed=handover["installed"], running=handover["installed"],
                                                outdated=False, mihomoRunning=handover["tun"])
        snapshot["kernel"]["tunEnable"] = handover["tun"]
        return snapshot
    def simulate_desktop(route):
        response = route.fetch()
        route.fulfill(response=response, json=fake_snapshot(response))
    def fake_switch(route):
        assert handover["installed"] and not handover["tun"]
        assert route.request.post_data_json["expected"] is False
        assert route.request.post_data_json["enabled"] is True
        handover.update(tun=True, writes=handover["writes"] + 1)
        route.fulfill(json=fake_snapshot(page.request.get(route.request.url.replace("/tun", "/state"))))
    def install():
        handover["installed"] = True
        return {"installed": True, "running": True}
    page.expose_function("fakeInstall", install)
    page.evaluate("""() => {
      window.proxyActions = [];
      window.fakeStatus = {enabled: true, owned: false, host: '127.0.0.1', port: 45678};
      window.webkit = {messageHandlers: {
        desktop: {postMessage() {}},
        service: {postMessage({action}) { if (action === 'install') return window.fakeInstall(); }},
        systemProxy: {postMessage({action, prepare, snapshot}) {
          window.proxyActions.push(action);
          if (action === 'set') {
            window.sentSnapshot = snapshot;
            return {error: '主网络已变化，未修改。'};
          }
          return {...window.fakeStatus, snapshot: prepare ? 'demo-lease' : undefined};
        }}
      }};
    }""")
    page.route("**/api/state", simulate_desktop)
    page.evaluate("window.__panelDesktop.refresh()")
    expect(page.locator(".network-body")).to_contain_text("其他配置")
    expect(system).to_have_attribute("aria-checked", "false")
    system.click()
    expect(page.locator(".toast")).to_contain_text("未更改")
    assert set(page.evaluate("window.proxyActions")) == {"status"}
    page.evaluate("window.fakeStatus.port = 7890; window.__panelDesktop.refresh()")
    system.click()
    expect(page.locator(".toast")).to_contain_text("归属未确认")
    assert "set" not in page.evaluate("window.proxyActions")
    page.evaluate("window.fakeStatus.owned = true; window.__panelDesktop.refresh()")
    expect(system).to_have_attribute("aria-checked", "true")
    system.click()
    expect(page.locator(".toast")).to_contain_text("主网络已变化")
    assert page.evaluate("window.sentSnapshot") == "demo-lease"
    assert page.evaluate("window.proxyActions").count("set") == 1
    page.route("**/api/tun", fake_switch)
    expect(tun).to_have_attribute("aria-checked", "false")
    tun.click()
    page.get_by_text("安装服务并开启 TUN", exact=True).click()
    expect(tun).to_have_attribute("aria-checked", "true")
    assert handover["writes"] == 1
    assert not any("/api/embedded-connect" in url for url in requests)
    page.unroute("**/api/tun", fake_switch)
    page.evaluate("window.fakeStatus = {enabled: false, otherPending: true}")
    nav("设置")
    page.get_by_role("button", name="停止", exact=True).click()
    page.get_by_role("button", name="确认停止", exact=True).click()
    expect(page.get_by_text("请先核对其他网络的系统代理", exact=True)).to_be_visible()
    assert not any("/api/embedded-stop" in url for url in requests)
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.unroute("**/api/state", simulate_desktop)
    page.evaluate("delete window.webkit; window.__panelDesktop.refresh()")
    expect(page.locator("#environment")).to_contain_text("模拟")


def exercise_evidence(page, expect, requests, screenshot):
    """Verify mixed samples, frozen desktop summary, source selection and offline UI."""
    scene = {"name": "同名测试", "choices": {"Codex": "Japan 01"}}
    leaves = ["Japan 01〔sub:aaaaaaaa〕", "Japan 01〔sub:bbbbbbbb〕"]
    mode = ["running"]
    duplicate = [""]

    def fixture(route):
        data = route.fetch().json()
        data["mock"] = False
        data["embedded"].update(runtimeState=mode[0], active=mode[0] == "running", runner="user")
        if mode[0] != "running":
            data.update(resources=[], apps=[])
            data["kernel"].update(transport="offline", mixedPort=None)
            data["embedded"].update(bootError="隔离启动失败", runner="none")
            route.fulfill(json=data)
            return
        row = next(r for r in data["apps"] if r["app"] == "Codex")
        row["options"].append("🛡 仅此订阅〔sub:aaaaaaaa〕备用")
        data["resources"].append(dict(name=row["options"][-1], type="Fallback", scopeLabel="甲订阅", group=True))
        for leaf, provider in zip(leaves, ("甲订阅", "乙订阅")):
            row["options"].append(leaf)
            data["resources"].append(dict(name=leaf, type="Http", provider=provider, group=False))
        flow = dict(id="main", start="2026-12-18T08:18:03Z", processRole="主进程", process="Demo",
                    processPath="/Demo.app/Contents/MacOS/Demo", status="一致", network="tcp", node=leaves[0],
                    chains=[leaves[0], row["group"]], rule="ProcessPath", ruleIndex=2, provider="甲订阅",
                    destination="main.example.invalid")
        helper = dict(flow, id="helper", processRole="Helper", process="Renderer", status="不一致",
                      processPath="/Demo.app/Contents/Frameworks/Helper (Renderer)", node=leaves[1],
                      chains=[leaves[1], row["group"]], ruleIndex=4, provider="乙订阅", destination="helper.example.invalid")
        row.update(status="一致", observedSince=1797580800000, selected=leaves[0], node=leaves[0], evidence=flow, samples=[flow, helper],
                   processSamples=[flow, helper], evidenceReason="observed", staleCount=0)
        row["check"].update(mixedSamples=True, inconsistentSamples=1)
        if duplicate[0]:
            data["resources"].append(dict(name="Japan 01", group=False, providerSources=["甲订阅", "乙订阅"]))
            row.update(selected="Japan 01", node="Japan 01", status="未验证",
                       evidence={"providerUncertain": True}, samples=[], processSamples=[])
            if duplicate[0] == "verified":
                row.update(status="一致", evidence={"provider": "乙订阅"})
        route.fulfill(json=data)

    page.evaluate("""() => {
        window.reports = [];
        window.webkit = {messageHandlers: {desktop: {postMessage(payload) {
          if (payload.type === 'status') window.reports.push(payload);
        }}}};
    }""")
    page.route("**/api/state", fixture)
    page.route("**/api/saved-scenes", lambda r: r.fulfill(json=[scene]))
    page.locator(".nav-item", has_text="应用分流").click()
    page.evaluate("window.__panelDesktop.refresh()")
    card = page.locator('.route-item[data-app="Codex"]')
    expect(card.locator(".route-status-cell")).to_have_text("需核对")
    expect(card.locator(".node-trigger")).to_contain_text("甲订阅")
    summary = page.evaluate("window.reports.at(-1)")
    assert summary["consistent"] == 0 and summary["sampledAt"]
    assert any(r["label"] == "Codex" and r["status"] == "需核对" for r in summary["apps"])
    card.locator(".route-expand-btn").click()
    card.get_by_text("查看新连接", exact=False).click()
    dialog = page.get_by_role("dialog", name="Codex · 新连接证据")
    for text in ["主进程 · Demo", "Helper · Renderer", "#4", "甲订阅", "乙订阅", "helper.example.invalid"]:
        expect(dialog).to_contain_text(text)
    assert "〔sub:" not in dialog.inner_text()
    if screenshot:
        expect(page.locator(".toast")).to_have_count(0)
        page.screenshot(path=str(Path(screenshot).with_name("evidence.png")))
    page.keyboard.press("Escape")
    page.get_by_role("button", name="预设方案").click()
    page.locator(".scene-item").get_by_text("应用", exact=True).click()
    save = page.get_by_role("button", name="保存来源")
    expect(save).to_be_disabled()
    page.get_by_label("Codex 的订阅来源").select_option(leaves[1])
    expect(save).to_be_enabled()
    changes = []
    def save_fixture(route):
        body = route.request.post_data_json
        changes.append(body)
        route.fulfill(json=[dict(scene, choices=body["choices"])])
    page.route("**/api/update-scene", save_fixture)
    count = sum(u.endswith("/api/apply") for u in requests)
    save.click()
    expect(page.locator(".scene-chip")).to_contain_text("乙订阅")
    assert changes[0]["choices"] == {"Codex": leaves[1]} and changes[0]["expected"] == scene["choices"]
    assert sum(u.endswith("/api/apply") for u in requests) == count
    page.keyboard.press("Escape")
    old_group = "🛡 仅此订阅〔sub:22223333〕备用"
    scene["choices"] = {"Codex": old_group}
    page.get_by_role("button", name="预设方案").click()
    page.locator(".scene-item").get_by_text("应用", exact=True).click()
    candidates = page.get_by_label("Codex 的订阅来源")
    expect(candidates.locator("option")).to_have_count(2)
    expect(candidates).to_contain_text("限定备用 · 甲订阅")
    expect(page.get_by_role("button", name="保存来源")).to_be_disabled()
    page.keyboard.press("Escape")
    # Exercise the external-controller fallback when names cannot be qualified.
    duplicate[0] = "unknown"
    page.route("**/api/subscriptions", lambda r: r.fulfill(json={
        "mock": False, "subscriptions": [
            dict(name=name, id=f"sub:{i:08x}", enabled=True, interval=3600,
                 url=f"https://feed-{i}.example.invalid", nodeCount=1, updatedAt=None, subscriptionInfo=None)
            for i, name in enumerate(["甲订阅", "乙订阅"])]
    }))
    page.evaluate("window.__panelDesktop.refresh()")
    page.locator(".nav-item", has_text="订阅").click()
    expect(page.locator(".sub-foot", has_text="来源待确认")).to_have_count(2)
    duplicate[0] = "verified"
    page.evaluate("window.__panelDesktop.refresh()")
    expect(page.locator(".sub-card", has_text="甲订阅")).to_contain_text("无应用绑定")
    expect(page.locator(".sub-card", has_text="乙订阅")).to_contain_text("1 个应用在用")
    mode[0] = "failed"
    page.evaluate("window.__panelDesktop.refresh()")
    expect(page.locator("#environment")).to_contain_text("启动失败")
    expect(page.locator(".state-warning")).to_contain_text("隔离启动失败")
    page.locator(".nav-item", has_text="订阅").click()
    expect(page.get_by_role("button", name="全部更新")).to_be_disabled()
    expect(page.locator(".sub-foot", has_text="未接入")).to_have_count(2)


if __name__ == "__main__":
    main()
