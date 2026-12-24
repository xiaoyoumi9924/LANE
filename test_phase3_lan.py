"""LAN session checks use simulated interfaces, isolated files and loopback TCP only."""
import ipaddress
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import mihomo_config
import mihomo_runtime as runtime
import server
import storage


NETWORK = runtime.LanNetwork("en7", ipaddress.IPv4Interface("192.168.4.12/23"), ("fake", "gw", "one"))
OTHER = NETWORK._replace(identity=("fake", "gw", "two"))


class LanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.replace(server, "APP_FILE", new=Path(temp.name) / "apps.json")
        self.replace(runtime.subprocess, "Popen", side_effect=AssertionError("real process"))
        self.run_command = self.replace(runtime.subprocess, "run", side_effect=AssertionError("real command"))
        self.network = self.replace(server, "current_lan", return_value=NETWORK)
        self.share = self.replace(server, "LanShare")
        self.share.return_value.configure_mock(network=NETWORK, port=17890, trusted="192.168.4.6/32")
        self.share.return_value.stopped.is_set.return_value = False
        p = self.panel = server.LocalPanel.__new__(server.LocalPanel)
        p.desktop_session = "fake"
        p._demo_session = False
        p.embedded_active = True
        p.embedded_runner = "user"
        p.embedded = Mock()
        p.embedded.lan_identity.return_value = ("instance",)
        p.embedded.status.return_value = {"available": True, "active": True, "service": {}}
        p.lock, p._config_gen = threading.RLock(), 1
        p.panel = Mock(mock=False, traffic_source="fake")
        p.panel.state.side_effect = dict
        p.adapter = Mock()
        p.embedded_options = p._load_embedded_options()
        p.embedded_boot_error = p.embedded_save_error = ""
        p.subscriptions, p.custom_rules = [], []

    def replace(self, obj, attr, **kwargs):
        context = patch.object(obj, attr, **kwargs)
        result = context.start()
        self.addCleanup(context.stop)
        return result

    def proposal(self):
        result = self.panel.action("/api/embedded-lan-preview", {"mixedPort": 17890, "lanCidr": "192.168.4.6"})
        self.assertEqual({key: value for key, value in result.items() if key != "token"},
                         {"address": "192.168.4.12", "interface": "en7", "port": 17890, "cidr": "192.168.4.6/32"})
        return dict(allowLan=True, mixedPort=17890, confirmLan=True, lanCidr=result["cidr"], lanToken=result["token"])

    def test_legacy_setting_never_reopens(self):
        storage.save_panel_settings(server.APP_FILE, {"embeddedAllowLan": True, "embeddedLanDirect": False})
        self.assertFalse(self.panel._load_embedded_options()["allowLan"])
        self.assertFalse(self.panel._load_embedded_options()["lanDirect"])
        self.panel._write_embedded_options({**self.panel.embedded_options, "allowLan": True})
        self.assertFalse(storage.load_panel_settings(server.APP_FILE)["embeddedAllowLan"])
        self.share.assert_not_called()

    def test_only_private_current_subnets_or_single_hosts(self):
        self.assertEqual(str(NETWORK.trusted("")), "192.168.4.0/24")
        self.assertEqual(str(NETWORK.trusted("192.168.5.128/25")), "192.168.5.128/25")
        for value in (None, True, 0, "0.0.0.0/0", "10.2.2.2", "192.168.4.0/23", "192.168.4.1/24",
                      "192.168.7.0/24", "127.0.0.1", "::1", "169.254.4.1", "192.168.4.1,192.168.4.2"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                NETWORK.trusted(value)
        for value in ("100.64.0.1/24", "169.254.4.1/16", "172.32.1.1/24", "127.0.0.1/8", "192.168.0.1/8"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                NETWORK._replace(address=ipaddress.IPv4Interface(value)).trusted("")

    def test_mock_network_reader_rejects_unknown_gateway(self):
        primary = "PrimaryInterface : en7\nPrimaryService : fake\nRouter : 192.168.4.1\n"
        raw = """Addresses : <array> {
          0 : 192.168.4.12
        }
        InterfaceName : en7
        Router : 192.168.4.1
        SubnetMasks : <array> {
          0 : 255.255.254.0
        }"""
        with patch.object(runtime.sys, "platform", "darwin"):
            for gateway in ("? (192.168.4.1) at a:b:c:d:e:f on en7 ifscope", "incomplete", "at a:b:c:d:e:f on en9"):
                self.run_command.side_effect = [Mock(stdout=s) for s in (primary, raw, gateway)]
                if "on en7" in gateway:
                    self.assertEqual(runtime.current_lan().address, NETWORK.address)
                else:
                    with self.assertRaises(ValueError):
                        runtime.current_lan()

    def test_confirmation_binds_scope_network_process_port_and_age(self):
        save = self.panel._api_embedded_settings
        for change in ({"confirmLan": 1}, {"allowLan": "true"}, {"lanToken": "x"}, {"mixedPort": 17891},
                       {"lanCidr": "192.168.4.0/24"}, {"lanDirect": False}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                save({**self.proposal(), **change})
        body = self.proposal()
        self.network.return_value = OTHER
        with self.assertRaises(ValueError):
            save(body)
        self.network.return_value = NETWORK
        with self.assertRaises(ValueError):
            save(body)
        body = self.proposal()
        self.panel.embedded.lan_identity.return_value = ("another instance",)
        with self.assertRaises(ValueError):
            save(body)
        body = self.proposal()
        with patch.object(server.time, "monotonic", return_value=float("inf")), self.assertRaises(ValueError):
            save(body)
        self.share.assert_not_called()

    def test_demo_stopped_external_fail_closed(self):
        for attr, value in (("desktop_session", None), ("_demo_session", True), ("embedded_active", False), ("embedded_runner", "none"),
                            ("embedded_boot_error", "failed")):
            with patch.object(self.panel, attr, value), self.assertRaises(ValueError):
                self.proposal()
        self.network.assert_not_called()
        self.share.assert_not_called()

    def test_rejected_bind_does_not_grant_or_retain_consent(self):
        self.share.side_effect = OSError("address busy")
        payload = self.proposal()
        with self.assertRaisesRegex(ValueError, "监听"):
            self.panel._api_embedded_settings(payload)
        self.assertFalse(self.panel._embedded_summary()["allowLan"])
        with self.assertRaisesRegex(ValueError, "预览"):
            self.panel._api_embedded_settings(payload)
        self.share.assert_called_once()

    def test_controller_identity_and_readback(self):
        mgr = runtime.EmbeddedMihomoManager.__new__(runtime.EmbeddedMihomoManager)
        mgr._lock = threading.RLock()
        mgr.ctrl_endpoint, mgr._mixed_port, mgr.transition_id = "unix:///fake", 17890, 1
        mgr.user_runner = Mock(running=True)
        info = Mock(st_mode=runtime.stat.S_IFSOCK, st_dev=1, st_ino=3, st_ctime_ns=5)
        with patch.object(runtime.os, "stat", return_value=info), patch.object(runtime, "RealAdapter") as adapter:
            for runner in ("user", "service"):
                mgr.active_mode = runner
                cfg = {"mixed-port": 17890, "allow-lan": False, "bind-address": "127.0.0.1"}
                adapter.return_value._request.return_value = cfg
                before = mgr.lan_identity(runner, 17890)
                info.st_ino += 1
                self.assertNotEqual(before, mgr.lan_identity(runner, 17890))
                for change in ({"allow-lan": True}, {"bind-address": "*"}, {"mixed-port": 7890}):
                    adapter.return_value._request.return_value = {**cfg, **change}
                    with self.assertRaises(ValueError):
                        mgr.lan_identity(runner, 17890)

    def test_both_runners_and_explicit_revoke(self):
        for runner in ("service", "user"):
            self.panel.embedded_runner = runner
            payload = self.proposal()
            state = self.panel.action("/api/embedded-settings", payload)
            self.assertTrue(state["embedded"]["allowLan"])
            self.assertEqual(state["embedded"]["lanShare"]["cidr"], "192.168.4.6/32")
            self.assertFalse(self.panel.embedded_options["allowLan"])
            with self.assertRaises(ValueError):
                self.panel._api_embedded_settings(payload)
            self.assertFalse(self.panel._api_embedded_settings({"allowLan": False})["embedded"]["allowLan"])
        self.assertEqual(self.share.return_value.close.call_count, 2)
        self.assertEqual(storage.load_panel_settings(server.APP_FILE), {})

    def test_failed_restart_or_reload_revokes_before_any_io(self):
        p = self.panel
        p._capture_selections = Mock(side_effect=ValueError("simulated failure"))
        p.profiles, p.direct_servers = {}, []
        for action in (p._start_embedded, p._reload_embedded):
            p._api_embedded_settings(self.proposal())
            with self.assertRaises(ValueError):
                action()
            self.assertFalse(p._embedded_summary()["allowLan"])
        p._api_embedded_settings(self.proposal())
        p._stop_embedded()
        self.assertEqual(self.share.return_value.close.call_count, 3)

    def test_config_and_service_never_receive_wildcard(self):
        cfg = mihomo_config.build_runtime_config({}, [], [], options={"allowLan": True, "lanDirect": False})
        self.assertEqual((cfg["allow-lan"], cfg["bind-address"], cfg["external-controller"]), (False, "127.0.0.1", ""))
        unsafe = {"allow-lan": True, "bind-address": "*", "external-controller": ":9090",
                  "external-controller-tls": ":9091", "listeners": [{"listen": "*"}], "dns": {"listen": ":53"}}
        local = runtime._local_config(unsafe)
        self.assertEqual(local["dns"]["listen"], "127.0.0.1:0")
        self.assertNotIn("listeners", local)
        self.assertNotIn("external-controller-tls", local)
        runner = runtime.ServiceMihomoRunner(server.APP_FILE.parent)
        runner._ipc = Mock(return_value={"ctrlSocket": "/fake"})
        with patch.object(runtime, "_wait_ctrl_ready", return_value=True):
            runner.start(unsafe)
            runner.reload(unsafe)
        for call in runner._ipc.call_args_list:
            self.assertEqual(call.args[0]["config"], local)

    def test_source_filter_and_same_subnet_router_change_close_listener(self):
        with patch.object(runtime.socket, "socket") as factory, patch.object(runtime.socket, "if_nametoindex", return_value=7), \
                patch.object(runtime.threading, "Thread") as thread, patch.object(runtime.select, "select") as poll, \
                patch.object(runtime, "current_lan", side_effect=[NETWORK, OTHER]):
            listener = factory.return_value
            rejected, accepted = Mock(), Mock()
            listener.accept.side_effect = [(rejected, ("192.168.5.3", 1)), (accepted, ("192.168.4.6", 2)), BlockingIOError()]
            poll.return_value = ([listener], [], [])
            share = runtime.LanShare(NETWORK, "192.168.4.6", 17890, lambda: True)
            listener.bind.assert_called_once_with(("192.168.4.12", 17890))
            share._serve()
            rejected.close.assert_called_once()
            self.assertEqual(thread.call_count, 2)
            self.assertEqual(thread.call_args.kwargs["args"], (accepted,))
            self.assertTrue(share.stopped.is_set())
            listener.close.assert_called_once()

    def test_loopback_forward_and_live_revocation(self):
        with socket.socket() as upstream, socket.socket() as inbound:
            for sock in (upstream, inbound):
                sock.settimeout(2)
                sock.bind(("127.0.0.1", 0))
                sock.listen()
            share = runtime.LanShare.__new__(runtime.LanShare)
            share.stopped, share.slots = threading.Event(), threading.Semaphore(0)
            share.port, share.listener = upstream.getsockname()[1], inbound
            with socket.create_connection(inbound.getsockname(), timeout=2) as client:
                worker = threading.Thread(target=share._forward, args=(inbound.accept()[0],), daemon=True)
                worker.start()
                with upstream.accept()[0] as target:
                    target.settimeout(2)
                    client.sendall(b"test")
                    self.assertEqual(target.recv(4), b"test")
                    target.sendall(b"ok")
                    self.assertEqual(client.recv(2), b"ok")
                    share.close()
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(client.recv(1), b"")
