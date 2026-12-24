"""Isolated mode transitions. Only a loopback panel socket and temporary stores."""
import io
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import server
from adapter import AdapterError, RealAdapter
from credentials import MemoryCredentialStore


class ModeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, value in [
            ("APP_FILE", self.root / ".tracked-apps.json"),
            ("SCENE_FILE", self.root / ".saved-scenes.sqlite3"),
            ("default_credential_store", Mock(side_effect=AssertionError("credentials"))),
            ("_geoip", Mock(side_effect=AssertionError("geoip"))),
            ("_probe_sites", Mock(side_effect=AssertionError("sites"))),
        ]:
            self.replace(server, name, value)
        self.manager = Mock(available=True, active_mode=None, transition_id=0)
        self.manager.start.return_value = ("unix:///fake", "user")
        self.manager.status.return_value = {"available": True, "active": True,
                                            "service": {}, "runner": "user"}
        self.manager.health.return_value = dict(runner="user", process="running",
                                                control=True, healthy=True, listening=True)
        self.replace(server, "EmbeddedMihomoManager", Mock(return_value=self.manager))
        self.adapter = Mock(spec=RealAdapter)
        self.adapter.groups = {}
        self.adapter.get_proxies.return_value = {}
        self.adapter.proxy_providers.return_value = []
        self.adapter.snapshot.return_value = {
            "kernel": {"mode": "rule", "tunEnable": False, "mixedPort": 17890, "transport": "unix"},
            "bindings": {}, "proxies": {}, "connections": [], "rules": [],
        }
        self.replace(server.LocalPanel, "_embedded_adapter", Mock(return_value=self.adapter))

    def replace(self, target, name, value):
        item = patch.object(target, name, value)
        item.start()
        self.addCleanup(item.stop)

    def normal(self):
        srv = server.LocalPanel(0, auto_embedded=True, credential_store=MemoryCredentialStore())
        self.addCleanup(srv.server_close)
        return srv

    def add_subscription(self, srv):
        return srv.manage_subscriptions(dict(action="add", name="Example",
                                             url="https://example.invalid/test"))["subscriptions"][0]

    def assert_offline(self, srv, runtime):
        state = srv._get_state()
        self.assertEqual(state["embedded"]["runtimeState"], runtime)
        self.assertFalse(state["mock"] or state["embedded"]["active"])
        self.assertEqual(state["kernel"]["transport"], "offline")
        self.assertEqual(state["resources"], [])
        self.assertFalse(any(row["valid"] or row["options"] or row["node"] for row in state["apps"]))
        self.assertEqual(srv._get_proxy_providers(), [])
        self.assertIsNone(srv._get_traffic()["upload"])
        self.assertIsNone(srv._get_traffic()["download"])
        for sub in srv.subscription_list()["subscriptions"]:
            for key in ("nodeCount", "subscriptionInfo", "updatedAt"):
                self.assertIsNone(sub[key])
        for path, body in [
            ("subscriptions", {"action": "refresh"}),
            ("refresh-proxy-provider", {"name": "Example"}),
            ("scenario", {"scenario": "match", "app": "Codex"}),
            ("demo", {}),
        ]:
            with self.subTest(path=path), self.assertRaises((ValueError, AdapterError)):
                srv.action("/api/" + path, dict(body, confirm=True, source=state["trafficSource"]))
        self.assert_no_probes(srv)
        self.adapter.refresh_proxy_provider.assert_not_called()
        return state

    def assert_no_probes(self, srv):
        for action in ("ip", "lookup", "sites"):
            with self.subTest(action=action), self.assertRaises(AdapterError):
                srv.action("/api/nettest/" + action, {"ip": "203.0.113.36"})

    def test_missing_binary_keeps_saved_configuration_without_mock_data(self):
        self.manager.available = False
        with patch.object(server.LocalPanel, "mock_adapter", side_effect=AssertionError("demo")):
            srv = self.normal()
            self.manager.start.assert_not_called()
            self.add_subscription(srv)
            srv.change_profiles(dict(action="group", app="Codex", group="saved-only"))
            srv.import_backup(dict(format=server.FULL_BACKUP_FORMAT, version=1, scenes=[],
                                   trackedApps={server.SYSTEM_ID: {"group": "fallback"}}, directServers=[]))
            srv._api_embedded_settings({"mixedPort": 18080})
            state = self.assert_offline(srv, "failed")
            self.assertIn("未找到", state["embedded"]["bootError"])
            self.assertEqual(state["embedded"]["mixedPort"], 18080)
            self.assertEqual(srv.profiles["Codex"]["group"], "saved-only")
            self.assertIn(server.SYSTEM_ID, srv.profiles)
            with self.assertRaisesRegex(AdapterError, "未找到"):
                srv._api_embedded_connect({"confirm": True})
            self.manager.start.assert_not_called()

    def test_failure_retry_stop_and_restart(self):
        self.manager.start.side_effect = AdapterError("启动失败 https://example.invalid/private?token=x")
        srv = self.normal()
        self.add_subscription(srv)
        state = self.assert_offline(srv, "failed")
        self.assertNotIn("private", state["embedded"]["bootError"])
        self.manager.start.side_effect = OSError("port busy")
        with self.assertRaisesRegex(AdapterError, "port busy"):
            srv._api_embedded_connect({"confirm": True})
        self.assertIn("port busy", self.assert_offline(srv, "failed")["embedded"]["bootError"])
        self.manager.start.side_effect = None
        running = srv._api_embedded_connect({"confirm": True})
        self.assertEqual(running["embedded"]["runtimeState"], "running")
        with self.assertRaises(ValueError):
            srv._api_embedded_stop({"confirm": True, "source": "stale"})
        stopped = srv._api_embedded_stop({"confirm": True, "source": running["trafficSource"]})
        self.assertNotEqual(stopped["trafficSource"], running["trafficSource"])
        self.assertEqual(stopped["embedded"]["runtimeState"], "stopped")
        self.assertEqual(stopped["trafficSource"], self.assert_offline(srv, "stopped")["trafficSource"])
        self.assertFalse(stopped["embedded"]["bootError"])
        self.assertTrue(srv._api_embedded_connect({"confirm": True})["embedded"]["active"])

    def test_lost_snapshot_retains_ownership_and_recovers(self):
        srv = self.normal()
        srv.subscriptions = [server.storage.clean_subscription(
            {"name": "Example", "url": "https://example.invalid/test"})]
        self.adapter.proxy_providers.return_value = [
            {"remote": True, "name": "Example", "subscriptionInfo": {"total": 1234}}]
        self.assertEqual(srv.subscription_list()["subscriptions"][0]["subscriptionInfo"]["total"], 1234)
        self.adapter.snapshot.side_effect = AdapterError("control offline")
        lost = self.assert_offline(srv, "disconnected")
        self.assertEqual(lost["embedded"]["runner"], "user")
        self.assertIn("control offline", lost["embedded"]["bootError"])
        with self.assertRaises(ValueError):
            srv._api_embedded_connect({"confirm": True})
        self.manager.start.assert_called_once()
        health = srv.embedded_status()
        self.assertTrue(health["canRecover"])
        self.adapter.snapshot.side_effect = None
        srv._api_embedded_recover({"confirm": True, "expected": health})
        self.assertEqual(srv._get_state()["embedded"]["runtimeState"], "running")
        self.manager.status.return_value.update(active=False, process="exited")
        self.assertIn("退出", self.assert_offline(srv, "disconnected")["embedded"]["bootError"])

    def test_transient_snapshot_loss_clears_after_a_successful_read(self):
        srv = self.normal()
        previous = srv.panel.traffic_source
        srv.panel.pending = object()
        srv.panel.previous = object()
        srv.panel.since["Codex"] = 1
        srv.panel.process_samples["Codex"] = {"main": {"id": "before"}}
        self.adapter.snapshot.side_effect = AdapterError("temporary")
        lost = self.assert_offline(srv, "disconnected")
        self.assertNotEqual(previous, lost["trafficSource"])
        self.assertEqual(lost["trafficSource"], srv._get_state()["trafficSource"])
        self.assertFalse(srv.panel.process_samples)
        self.assertIsNone(srv.panel.pending)
        self.assertIsNone(srv.panel.previous)
        self.adapter.clear_display.assert_called_once()
        with self.assertRaisesRegex(ValueError, "失联"):
            srv.action("/api/preview", {"choices": {"Codex": "B"}})
        with self.assertRaisesRegex(ValueError, "失联"):
            srv.action("/api/watch", {"source": lost["trafficSource"], "active": True})
        self.adapter.snapshot.side_effect = None
        self.assertEqual(srv._get_state()["embedded"]["runtimeState"], "running")
        self.manager.start.assert_called_once()

    def test_late_error_does_not_undo_reconnected_state(self):
        srv = self.normal()
        started, release = threading.Event(), threading.Event()

        def read(**kwargs):
            if started.is_set():
                return self.adapter.snapshot.return_value
            started.set()
            self.assertTrue(release.wait(3))
            raise AdapterError("delayed error")

        self.adapter.snapshot.side_effect = read
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(srv._get_state)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(srv._get_state()["embedded"]["runtimeState"], "running")
            finally:
                release.set()
            with self.assertRaisesRegex(ValueError, "更新的内核快照"):
                first.result(timeout=3)
        self.assertEqual(srv._embedded_summary()["runtimeState"], "running")

    def test_direct_never_returns_simulated_network_results(self):
        self.manager.available = False
        srv = self.normal()
        srv.adapter = Mock(spec=server.DirectAdapter)
        srv.panel = server.Panel(srv.adapter)
        self.assert_no_probes(srv)

    def test_external_snapshot_loss_never_claims_embedded_ownership(self):
        self.manager.available = False
        srv = self.normal()
        srv._stop_embedded()
        srv.adapter = self.adapter
        srv.panel = server.Panel(self.adapter)
        self.assertEqual(srv._get_state()["embedded"]["runtimeState"], "external")
        self.adapter.snapshot.side_effect = AdapterError("external offline")
        lost = self.assert_offline(srv, "disconnected")
        self.assertEqual(lost["embedded"]["runner"], "none")
        self.assertFalse(srv.embedded_status()["canRecover"])
        self.adapter.snapshot.side_effect = None
        self.assertEqual(srv._get_state()["embedded"]["runtimeState"], "external")
        self.manager.start.assert_not_called()

    def test_explicit_demo_is_disposable_even_with_desktop_data(self):
        daily = server.APP_FILE
        daily.write_text("not a demo profile")
        self.replace(server.sys, "argv", ["server.py", "--desktop-data", str(self.root), "--demo"])
        self.replace(server.sys, "stdin", io.StringIO("a" * 64 + "\n"))

        def inspect_demo(srv):
            self.demo_dir = server.APP_FILE.parent
            self.assertNotEqual(server.APP_FILE.parent, self.root)
            self.assertEqual(server.SCENE_FILE.parent, self.demo_dir)
            self.assertIsInstance(srv.credentials, MemoryCredentialStore)
            self.assertEqual(srv._get_state()["embedded"]["runtimeState"], "demo")
            self.assertTrue(srv._get_state()["resources"])
            sub = self.add_subscription(srv)
            self.assertGreater(sub["subscriptionInfo"]["total"], 0)
            result = srv.manage_subscriptions({"action": "refresh"})
            self.assertTrue(result["mock"])
            self.assertEqual(result["refreshed"], [sub["id"]])
            self.assertTrue(srv._api_nettest_ip({})["mock"])
            for path in ("connect", "probe-mihomo", "direct-connect", "launch-app", "mac-proxy-status"):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, "演示模式"):
                    srv.action("/api/" + path, {"confirm": True})
            with self.assertRaises(ValueError):
                srv._api_embedded_connect({"confirm": True})
            self.manager.start.assert_not_called()
            self.manager.status.assert_not_called()

        # Exercise the actual launcher without its process-wide signal handlers.
        def inspect_launch(srv, no_browser, token):
            with srv:
                self.assertEqual(token, "a" * 64)
                inspect_demo(srv)

        with patch.object(server, "_serve_panel", inspect_launch):
            server.main()
        self.assertFalse(self.demo_dir.exists())
        self.assertEqual(daily.read_text(), "not a demo profile")
        self.assertEqual(list(self.root.iterdir()), [daily])


if __name__ == "__main__":
    unittest.main()
