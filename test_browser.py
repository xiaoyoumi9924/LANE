"""Optional Chromium smoke test. Run python3 test_browser.py [--chromium PATH] [--screenshot PATH]."""
import argparse
import shutil
import subprocess
import tempfile
import sys
from pathlib import Path
from urllib.parse import urlparse

def main():
    from playwright.sync_api import sync_playwright, expect
    parser = argparse.ArgumentParser()
    parser.add_argument("--chromium")
    parser.add_argument("--screenshot")
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        for name in ("server.py", "storage.py", "core.py", "adapter.py", "desktop_apps.py", "credentials.py",
                     "direct_proxy.py", "mihomo_config.py", "mihomo_runtime.py",
                     "index.html", "lane-home-icons.png", "lane-dark-icons.png"):
            shutil.copyfile(source / name, scratch / name)
        process = subprocess.Popen([sys.executable, "-B", str(scratch / "server.py"), "--no-browser", "--demo"],
                                   stdout=subprocess.PIPE, text=True, cwd=scratch)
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
        page = browser.new_page(viewport={"width": 1200, "height": 800})
        page.add_init_script("Object.defineProperty(navigator, 'clipboard', {value: {writeText: () => Promise.reject(new Error('denied'))}})")
        errors = []
        requests = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("request", lambda req: requests.append(req.url))
        page.goto(url)
        expect(page.get_by_role("heading", name="首页", exact=True)).to_be_visible()
        expect(page.locator("#sideEnvironment")).to_have_text("未运行")
        expect(page.locator("#homeIdleBanner")).to_be_visible()

        # Home page: mock system proxy switch & theme toggle
        page.locator("#homeSystemProxy").click()
        expect(page.locator("#homeSystemProxy")).to_have_attribute("aria-checked", "true")
        page.locator("#homeSystemProxy").click()
        expect(page.locator("#homeSystemProxy")).to_have_attribute("aria-checked", "false")

        # Theme toggle (dark / light) with toast recovery
        page.locator("#themeToggle").click()
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")
        expect(page.locator("#toastBar")).to_be_visible()
        page.locator("#themeToggle").click()
        expect(page.locator("html")).to_have_attribute("data-theme", "light")

        page.locator('[data-page="manage"]').click()
        rows = page.locator("#rows .route-item")
        expect(rows).to_have_count(2)
        codex, ag = rows.nth(0), rows.nth(1)

        # Open and close streamlined Add App modal cleanly
        page.locator("#routeAdd").click()
        expect(page.locator("#addRouteDialog")).to_be_visible()
        expect(page.locator("#addModePick")).to_have_attribute("aria-pressed", "true")
        page.locator("#addRouteClose").click()
        expect(page.locator("#addRouteDialog")).to_be_hidden()

        def check(row, selected, observed, status):
            expect(row.locator(".route-picked select")).to_have_value(selected)
            expect(row.locator(".route-outcome")).to_have_text(observed)
            expect(row.locator(".status")).to_have_text(status)

        def simulate(app, case):
            page.locator("#routeDemoTrigger").click()
            expect(page.get_by_role("dialog")).to_be_visible()
            page.locator("#dialogBody select").nth(0).select_option(app)
            page.locator("#dialogBody select").nth(1).select_option(case)
            with page.expect_response(lambda r: r.url.endswith("/api/scenario")):
                page.locator("#accept").click()

        def apply():
            page.locator("#preview").click()
            expect(page.get_by_role("dialog")).to_be_visible()
            page.locator("#accept").click()

        check(codex, "A", "—", "未验证")
        check(ag, "B", "—", "未验证")
        simulate("Codex", "old")
        check(codex, "A", "—", "未验证")
        simulate("Codex", "match")
        simulate("Antigravity", "match")
        check(codex, "A", "A", "一致")
        check(ag, "B", "B", "一致")
        simulate("Codex", "udp")
        check(codex, "A", "B", "不一致")
        expect(page.locator("#routeMismatch")).to_have_text("1")
        page.get_by_role("button", name="Codex 展开证据").click()
        expect(page.locator(".detailcell")).to_contain_text("UDP 命中后续规则")
        if args.screenshot:
            page.screenshot(path=args.screenshot, full_page=True)
        simulate("Codex", "udp-unknown")
        expect(page.locator(".detailcell")).not_to_contain_text("UDP 命中后续规则")

        # Instant single-app route switch with toast undo
        codex.locator(".route-picked select").select_option("C")
        check(codex, "C", "—", "未验证")
        expect(page.locator("#toastBar")).to_contain_text("切换为「C」")
        page.locator("#toastActions").get_by_role("button", name="撤回").click()
        check(codex, "A", "—", "未验证")

        # Batch preset switching, failure recovery, undo & save draft
        page.locator("#routePresetButton").click()
        page.get_by_role("button", name="协作").click()
        page.get_by_label("Codex 目标策略").select_option("C")
        page.get_by_label("Antigravity 目标策略").select_option("A")
        page.locator("#preview").click()
        expect(page.locator("#dialogBody")).to_contain_text("Codex：A → C")
        expect(page.locator("#dialogBody")).to_contain_text("Antigravity：B → A")
        page.locator("#cancel").click()
        simulate("Antigravity", "fail")
        apply()
        expect(page.locator("#message")).to_contain_text("失败")
        check(codex, "A", "—", "未验证")
        check(ag, "B", "—", "未验证")
        apply()
        check(codex, "C", "—", "未验证")
        check(ag, "A", "—", "未验证")
        page.locator("#undo").click()
        page.locator("#accept").click()
        check(codex, "A", "—", "未验证")
        check(ag, "B", "—", "未验证")
        page.locator(".history summary").click()
        expect(page.locator("#history")).to_contain_text("撤回已回读确认")
        page.get_by_label("Codex 目标策略").select_option("C")
        page.locator("#saveDraft").click()
        page.get_by_label("方案名称：").fill("浏览器草案")
        page.locator("#accept").click()
        expect(page.locator("#savedScenes")).to_have_value("浏览器草案")
        page.locator("#targetSearch").fill("no-such-node")
        expect(page.locator("#targetSearchStatus")).to_contain_text("没有匹配")
        expect(page.get_by_label("Codex 目标策略")).to_have_value("C")
        page.locator("#targetSearch").fill("")
        expect(page.locator("#targetSearchStatus")).to_be_hidden()

        def expired_preview(route):
            response = route.fetch()
            payload = response.json()
            payload["expiresIn"] = 0
            route.fulfill(response=response, json=payload)

        page.route("**/api/preview", expired_preview)
        page.locator("#preview").click()
        expect(page.locator("#dialogBody")).to_contain_text("本次涉及")
        expect(page.locator("#accept")).to_be_disabled()
        expect(page.locator("#dialogBody")).to_contain_text("已过期")
        page.locator("#cancel").click()
        page.unroute("**/api/preview", expired_preview)

        # Proxy connections page: nodes, filter chips, add-proxy dialog, active connections & unified rules tab
        page.locator('[data-page="resources"]').click()
        expect(page.locator("#resourceRows .node-card")).to_have_count(3)
        page.locator("#filterUdp").click()
        expect(page.locator("#filterUdp")).to_have_attribute("aria-pressed", "true")
        page.locator("#filterUdp").click()
        page.locator("#nodesList").click()
        expect(page.locator("#resourceRows")).to_have_attribute("data-layout", "list")
        page.locator("#nodesGrid").click()
        page.locator("#proxyAdd").click()
        expect(page.locator("#proxySourcesDialog")).to_be_visible()
        expect(page.locator("#proxySubscriptionURL")).to_be_focused()
        page.locator("#proxySourcesClose").click()
        page.locator("#proxyActiveTab").click()
        expect(page.locator("#connectionView")).to_be_visible()
        page.locator("#proxyRulesTab").click()
        expect(page.locator("#rulesView")).to_be_visible()
        expect(page.locator("#inlineCustomRulesCard")).to_be_visible()
        expect(page.locator("#ruleRows tr")).not_to_have_count(0)

        # Settings page: simplified controls, updater entry, full backup, and direct forwarder adaptive Home
        page.locator('[data-page="settings"]').click()
        expect(page.locator("#embeddedAdvancedFold")).to_have_count(0)
        expect(page.locator("#settingsKeep")).to_have_count(0)
        expect(page.locator("#settingsUpdateRow")).to_be_visible()
        expect(page.locator("#settingsUpdateAction")).to_be_visible()
        with page.expect_download() as full_dl:
            page.locator("#settingsExport").click()
        assert full_dl.value.suggested_filename == "proxy-panel-backup.json"
        page.locator("#settingsBackupFile").set_input_files(full_dl.value.path())
        expect(page.get_by_role("dialog")).to_contain_text("导入完整配置备份")
        page.locator("#accept").click()
        expect(page.locator("#toastBar")).to_contain_text("跳过重复")
        page.locator('[data-settings-mode="direct"]').click()
        page.locator("#enableDirect").click()
        page.locator("#accept").click()
        expect(page.locator("#directSettingsStatus")).to_contain_text("运行中")
        page.locator('[data-page="home"]').click()
        expect(page.locator("#homeDirectTop")).to_be_visible()
        expect(page.locator("#homeKernelTop")).to_be_hidden()
        page.locator('[data-page="resources"]').click()
        page.locator("#proxyRulesTab").click()
        expect(page.locator("#inlineBypassCard")).to_be_visible()
        page.locator('[data-page="settings"]').click()
        page.locator('[data-settings-mode="direct"]').click()
        page.locator("#directToDemo").click()
        page.locator("#accept").click()
        expect(page.locator("#directSettingsStatus")).to_have_text("未运行")

        page.locator('[data-page="manage"]').click()
        page.set_viewport_size({"width": 420, "height": 800})
        expect(page.locator("#rows")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        assert not errors, errors
        assert all(u.startswith((url, "blob:" + url)) for u in requests), requests
        browser.close()
        print("PASS: home, dual-engine, routes, instant-switch, resources, inline-rules, direct-forward, backups, theme")


if __name__ == "__main__":
    main()
