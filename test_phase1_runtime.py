"""Isolated lifecycle tests. Never create a server, subprocess, credential store or socket."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import mihomo_runtime as runtime
import server
from adapter import AdapterError, RealAdapter


class EmbeddedTransitions(unittest.TestCase):
    def replace(self, obj, name, **kwargs):
        item = patch.object(obj, name, **kwargs)
        result = item.start()
        self.addCleanup(item.stop)
        return result

    def setUp(self):
        temp_class = tempfile.TemporaryDirectory
        temp = temp_class()
        self.addCleanup(temp.cleanup)
        self.replace(runtime.socket, "socket", side_effect=AssertionError("socket"))
        self.replace(runtime.subprocess, "Popen", side_effect=AssertionError("Popen"))
        self.validation = self.replace(runtime.subprocess, "run", return_value=Mock(returncode=0))
        self.replace(runtime, "find_bundled_mihomo", return_value="/fake/mihomo")
        self.replace(runtime.tempfile, "TemporaryDirectory", wraps=lambda **kw: temp_class(dir=temp.name, **kw))
        self.listener = self.replace(runtime, "_listening", side_effect=self.listening)
        self.probe = self.replace(runtime, "RealAdapter").return_value
        self.probe._request.side_effect = lambda *a, **kw: self.config

        mgr = self.manager = runtime.EmbeddedMihomoManager(temp.name)
        self.user = mgr.user_runner = Mock(running=True)
        self.service = mgr.service_runner = Mock()
        self.svc = dict(installed=True, running=True, outdated=False, mihomoRunning=False,
                        ctrlSocket="/fake/service")
        self.service.status.side_effect = lambda: self.svc.copy()
        self.user.start.side_effect = self.start_user
        self.user.stop.side_effect = lambda: setattr(self.user, "running", False)
        self.service.start.side_effect = self.start_service
        self.service.stop.side_effect = lambda: self.svc.update(mihomoRunning=False)
        self.config = {"mixed-port": 17890, "tun": {"enable": False}}
        mgr.active_mode, mgr.ctrl_endpoint, mgr._mixed_port = "user", "unix:///fake/user", 17890

        srv = self.srv = server.LocalPanel.__new__(server.LocalPanel)
        srv.lock = threading.RLock()
        srv._config_gen = 10
        srv.profiles, srv.direct_servers, srv.custom_rules, srv.credentials = {}, [], [], None
        srv.subscriptions = []
        srv.embedded, srv.embedded_active, srv.embedded_runner = mgr, True, "user"
        srv.embedded_boot_error = ""
        srv.embedded_save_error = ""
        srv.embedded_options = dict(mixedPort=17890, tunEnabled=False, mode="rule", tunStack="mixed",
                                    dnsMode="fake-ip", allowLan=False, lanDirect=True, chinaDirect=True,
                                    selections={"Codex": "A"})
        srv.adapter = self.adapter()
        srv.panel = Mock(traffic_source="old")
        srv._embedded_adapter = Mock(side_effect=lambda *args: self.adapter())
        srv._write_embedded_options = Mock()
        srv.stop_watch_stream = Mock()
        self.panel = self.replace(server, "Panel").return_value
        self.panel.traffic_source = "new"
        self.panel.state.side_effect = self.snapshot
        self.build = self.replace(runtime, "build_runtime_config", wraps=runtime.build_runtime_config)

    def adapter(self):
        adapter = Mock(spec=RealAdapter)
        adapter.groups = {"Codex": "group"}
        adapter._request.side_effect = lambda *a, **kw: self.config
        adapter.get_proxies.return_value = {"group": {"type": "Selector", "now": "A", "all": ["A", "B"]}}
        return adapter

    def snapshot(self):
        return {"kernel": {"tunEnable": self.config["tun"]["enable"], "mixedPort": self.config["mixed-port"]}}

    def listening(self, port):
        return port == 17890 and (self.user.running or self.svc["mihomoRunning"])

    def start_user(self, cfg):
        self.user.running = True
        self.config = cfg
        return "unix:///fake/user"

    def start_service(self, cfg, tun_enabled):
        self.svc["mihomoRunning"] = True
        self.config = cfg
        return "unix:///fake/service"

    def switch(self, expected=False):
        return self.srv.action("/api/tun", dict(enabled=not expected, expected=expected,
                                                source=self.srv.panel.traffic_source, confirm=True))

    def recover(self, expected):
        return self.srv.action("/api/embedded-recover", {"confirm": True, "expected": expected})

    def assert_reverted(self):
        self.assertEqual(self.srv.embedded_runner, "user")
        self.assertTrue(self.srv.embedded_status()["healthy"])
        self.assertFalse(self.svc["mihomoRunning"])
        self.assertEqual(self.srv.embedded_options["selections"]["Codex"], "A")
        self.assertEqual(self.user.start.call_args.args[0]["mixed-port"], 17890)
        for call in self.build.call_args_list:
            self.assertEqual(call.kwargs["options"]["selections"]["Codex"], "A")

    def test_invalid_config_keeps_old_process(self):
        self.validation.return_value.returncode = 1
        with self.assertRaisesRegex(AdapterError, "校验"):
            self.switch()
        self.assertIn("-t", self.validation.call_args.args[0])
        self.assertFalse(Path(self.validation.call_args.args[0][-1]).exists())
        self.user.stop.assert_not_called()
        self.service.start.assert_not_called()
        self.srv._write_embedded_options.assert_not_called()

    def test_unconfirmed_stop_keeps_service_ownership_for_retry(self):
        self.switch()
        self.service.stop.side_effect = AdapterError("timeout")
        with self.assertRaisesRegex(AdapterError, "timeout"):
            self.srv._stop_embedded()
        self.assertTrue(self.srv.embedded_active)
        self.assertEqual(self.manager.active_mode, "service")
        self.assertEqual(self.srv.embedded_runner, "service")
        self.service.stop.side_effect = lambda: self.svc.update(mihomoRunning=False)
        self.srv._stop_embedded()
        self.assertIsNone(self.manager.active_mode)
        self.assertFalse(self.srv.embedded_active)

    def test_reload_must_confirm_listener_and_controller(self):
        self.user.reload.return_value = self.manager.ctrl_endpoint
        self.listener.side_effect = lambda port: False
        with self.assertRaisesRegex(AdapterError, "重载后"):
            self.manager.reload({}, [], [], options={"mixedPort": 17890})
        self.assertEqual(self.manager.active_mode, "user")
        self.user.start.assert_not_called()

    def test_occupied_reload_port_leaves_existing_configuration_in_place(self):
        self.listener.side_effect = lambda port: True
        with self.assertRaisesRegex(AdapterError, "占用"):
            self.manager.reload({}, [], [], options={"mixedPort": 17891})
        self.user.reload.assert_not_called()
        self.assertEqual(self.manager.status()["mixedPort"], 17890)

    def test_stale_tun_confirmation(self):
        with self.assertRaises(ValueError):
            self.switch(expected=True)
        self.validation.assert_not_called()

    def test_service_write_failure_restores_user(self):
        self.service.start.side_effect = AdapterError("write")
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch()
        self.assert_reverted()

    def test_snapshot_failure_rolls_back(self):
        self.panel.state.side_effect = [AdapterError("snapshot"), self.snapshot()]
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch()
        self.assert_reverted()
        self.service.stop.assert_called_once()

    def test_failed_selection_readback_restores_original(self):
        candidate = self.adapter()
        candidate.get_proxies.return_value["group"]["now"] = "B"
        candidate.get_proxy.return_value = {"now": "B"}
        self.srv._embedded_adapter.side_effect = [candidate, self.adapter()]
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch()
        candidate._request.assert_called_once_with("/proxies/group", {"name": "A"})
        self.assert_reverted()

    def test_exit_during_snapshot_does_not_commit(self):
        def exit_during_snapshot():
            if self.svc["mihomoRunning"]:
                self.svc["mihomoRunning"] = False
            return self.snapshot()
        self.panel.state.side_effect = exit_during_snapshot
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch()
        self.assert_reverted()

    def test_persistence_failure_restores_original(self):
        self.srv.embedded_save_error = "old"
        self.srv._write_embedded_options.side_effect = [OSError("disk"), None]
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch()
        self.assert_reverted()
        self.assertEqual(self.srv.embedded_save_error, "")

    def test_recovery_rechecks_confirmation_and_generation(self):
        self.user.running = False
        health = self.srv.embedded_status()
        with self.assertRaises(ValueError):
            self.srv.action("/api/embedded-recover", {"expected": health})
        self.srv._config_gen += 1
        with self.assertRaises(ValueError):
            self.recover(health)
        self.user.start.assert_not_called()

    def test_restart_after_control_timeout_requires_explicit_confirmation(self):
        self.probe._request.side_effect = AdapterError("timeout")
        health = self.srv.embedded_status()
        self.assertFalse(health["control"])
        self.user.start.assert_not_called()
        self.probe._request.side_effect = [AdapterError("timeout"), self.config, self.config]
        self.assertTrue(self.recover(health)["healthy"])
        self.user.start.assert_called_once()

    def test_no_automatic_restart_after_double_failure(self):
        self.service.start.side_effect = AdapterError("service")
        self.user.start.side_effect = AdapterError("user")
        with self.assertRaisesRegex(AdapterError, "未确认"):
            self.switch()
        self.assertTrue(self.srv.embedded_status()["canRecover"])
        self.assertFalse(self.srv.embedded_status()["healthy"])
        self.user.start.assert_called_once()
        self.service.start.assert_called_once()

    def test_service_to_service_failure_restores_tun(self):
        self.switch()
        self.panel.state.side_effect = [AdapterError("snapshot"), self.snapshot()]
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch(expected=True)
        self.assertTrue(self.srv.embedded_options["tunEnabled"])
        self.assertTrue(self.srv.embedded_status()["healthy"])
        self.assertEqual(self.srv.embedded_runner, "service")
        self.user.start.assert_not_called()

    def test_wrong_tun_is_not_success(self):
        self.probe._request.side_effect = lambda *a, **kw: {"mixed-port": 17890, "tun": {"enable": False}}
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch()
        self.assert_reverted()

    def test_wrong_port_is_not_success(self):
        self.probe._request.side_effect = lambda *a, **kw: {
            "mixed-port": 9999 if self.svc["mihomoRunning"] else 17890, "tun": self.config["tun"]}
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch()
        self.assert_reverted()

    def test_port_occupied_before_switch(self):
        self.listener.side_effect = lambda port: True
        with self.assertRaisesRegex(AdapterError, "占用"):
            self.srv._start_embedded({"mixedPort": 17891})
        self.user.stop.assert_not_called()
        self.service.start.assert_not_called()

    def test_missing_listener(self):
        self.listener.side_effect = lambda port: self.user.running
        with self.assertRaisesRegex(AdapterError, "已恢复"):
            self.switch()
        self.assert_reverted()

    def test_ipc_timeout_is_not_exit(self):
        self.switch()
        self.svc.update(running=False, mihomoRunning=False)
        health = self.srv.embedded_status()
        self.assertEqual(health["process"], "unknown")
        self.assertFalse(health["canRecover"])
        self.assertEqual(self.manager.active_mode, "service")
        with self.assertRaises(ValueError):
            self.recover(health)
        self.service.start.assert_called_once()
        self.user.start.assert_not_called()

    def test_exit_recovery_does_not_require_snapshot(self):
        self.user.running = False
        self.srv.subscriptions = [{"enabled": False, "url": "private"}]
        self.panel.state.side_effect = AdapterError("snapshot")
        health = self.srv.embedded_status()
        self.assertEqual(health["process"], "exited")
        self.assertNotIn("private", str(health))
        self.assertNotIn("/fake", str(health))
        self.assertTrue(self.recover(health)["healthy"])
        self.panel.state.assert_not_called()
        with self.assertRaises(ValueError):
            self.recover(health)
        self.user.start.assert_called_once()

    def test_control_timeout_preserves_ownership(self):
        self.probe._request.side_effect = AdapterError("timeout")
        health = self.srv.embedded_status()
        self.assertEqual(health["process"], "running")
        self.assertFalse(health["control"])
        self.assertTrue(health["listening"])
        self.user.start.assert_not_called()

    def test_ambiguous_service_failure_no_second_process(self):
        def disconnect(*args, **kwargs):
            self.svc.update(running=False)
            raise AdapterError("timeout")
        self.service.start.side_effect = disconnect
        with self.assertRaisesRegex(AdapterError, "未确认"):
            self.switch()
        self.assertEqual(self.srv.embedded_status()["process"], "unknown")
        self.user.start.assert_not_called()
        self.service.start.assert_called_once()
