"""Network diagnostics use temporary files, a loopback panel and fake transports only."""
import socket
import ssl
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import server
import storage
from credentials import MemoryCredentialStore


SITE = {"name": "示例", "url": "https://example.invalid/"}
PREFS = {"auto": False, "sites": [SITE]}
ROUTE = "/api/nettest/prefs"


def answers(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]


class NetworkPrefsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.app = root / "tracked.json"
        self.file = storage.nettest_file_for(self.app)
        for stub in (patch.multiple(server, APP_FILE=self.app, SCENE_FILE=root / "scenes.sqlite3"),
                     patch("server.default_credential_store", side_effect=AssertionError),
                     patch("server._geoip", side_effect=AssertionError),
                     patch("server._probe_sites", side_effect=AssertionError)):
            stub.start()
            self.addCleanup(stub.stop)

    def panel(self):
        srv = server.LocalPanel(0, credential_store=MemoryCredentialStore(), embedded_manager=Mock())
        self.addCleanup(srv.server_close)
        return srv

    def test_restart_session_only_and_remove(self):
        read = server.GET_ROUTES[ROUTE].handler
        first = self.panel()
        self.assertEqual(read(first), {"auto": True, "sites": []})
        self.assertEqual(first.action(ROUTE, PREFS), PREFS)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        session = dict(SITE, id="temp", url="https://other.invalid/?token=example")
        with patch("socket.getaddrinfo", side_effect=AssertionError):
            self.assertEqual(first.action("/api/nettest/validate", session), session)
            self.assertTrue(first.action("/api/nettest/sites", {"sites": [session]})["mock"])
        second = self.panel()
        self.assertEqual(read(second), PREFS)
        self.assertNotIn("token", self.file.read_text())
        second.action(ROUTE, {"auto": False, "sites": []})
        self.assertEqual(read(self.panel()), {"auto": False, "sites": []})

    def test_automatic_disabled_but_manual_still_works(self):
        srv = self.panel()
        self.assertTrue(srv.action("/api/nettest/ip", {"automatic": True})["mock"])
        srv.action(ROUTE, PREFS)
        for name, body in [("ip", {}), ("sites", {}), ("lookup", {"ip": "1.1.1.1"})]:
            with self.assertRaisesRegex(server.NetTestInputError, "暂停"):
                srv.action("/api/nettest/" + name, dict(body, automatic=True))
            self.assertTrue(srv.action("/api/nettest/" + name, body)["mock"])
        with self.assertRaises(server.NetTestInputError):
            srv.action("/api/nettest/sites", {"automatic": 1})

    def test_strict_validation_without_io_or_overwrite(self):
        storage.save_nettest_prefs(self.app, PREFS)
        invalid = [None, {}, dict(PREFS, auto=1), dict(PREFS, extra=True), dict(PREFS, sites=""),
                   dict(PREFS, sites=[dict(SITE, name=" ")]), dict(PREFS, sites=[dict(SITE, id="x")]),
                   dict(PREFS, sites=[SITE, SITE]),
                   dict(PREFS, sites=[dict(SITE, url=f"https://s{i}.invalid/") for i in range(7)])]
        for url in ("http://user:secret@example.invalid", "https://example.invalid/?token=secret",
                    "https://example.invalid/#secret", "https://github.com", "file:///tmp", "https://localhost",
                    "https://127.1", "https://[::1]", "https://[::ffff:10.1.1.1]", "https://198.18.0.1",
                    "https://169.254.169.254", "http://10.0.0.1", "http://example.invalid:65536"):
            invalid.append(dict(PREFS, sites=[dict(SITE, url=url)]))
        with patch("socket.getaddrinfo", side_effect=AssertionError):
            for prefs in invalid:
                with self.subTest(prefs=prefs), self.assertRaises(ValueError):
                    storage.save_nettest_prefs(self.app, prefs)
        self.assertEqual(storage.load_nettest_prefs(self.app), PREFS)

    def test_corrupt_file_fails_closed(self):
        raw = '{"auto":true,"sites":[],"auto":false}'
        self.file.write_text(raw)
        with self.assertRaises(ValueError):
            storage.save_nettest_prefs(self.app, PREFS)
        self.assertEqual(self.file.read_text(), raw)
        self.assertFalse(server._automatic_enabled())

    def test_disabled_while_resolving_never_connects(self):
        def disable(*args, **kwargs):
            storage.save_nettest_prefs(self.app, PREFS)
            return answers("1.1.1.1")

        with patch("socket.getaddrinfo", side_effect=disable), patch("server.http.client.HTTPConnection") as conn:
            site = server._parse_site(dict(SITE, id="test"))
            result = server._probe_site(site, 12345, time.monotonic() + 3, automatic=True)
            self.assertEqual(result["reason"], "disabled")
            conn.assert_not_called()


class NetworkDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.site = server._parse_site(dict(SITE, id="test"))
        self.resolve = self.stub("socket.getaddrinfo")
        self.resolve.return_value = answers("1.1.1.1")
        self.connect = self.stub("server.http.client.HTTPConnection")
        self.tunnel = self.connect.return_value
        self.tls = self.stub("server.ssl.create_default_context").return_value.wrap_socket

    def stub(self, name):
        item = patch(name)
        self.addCleanup(item.stop)
        return item.start()

    def probe(self):
        return server._probe_sites([self.site], 12345)[0]

    def test_http_response_without_success(self):
        for status, label in [(403, "拒绝访问"), (405, "HEAD"), (503, "503")]:
            self.tunnel.getresponse.return_value.status = status
            result = self.probe()
            self.assertEqual((result["stage"], result["statusCode"]), ("http", status))
            self.assertTrue(result["reachable"])
            self.assertFalse(result["ok"])
            self.assertIn(label, result["error"])
            self.assertGreater(result["latencyMs"], 0)
        self.assertEqual(self.tunnel.request.call_count, 3)
        self.assertEqual(self.tunnel.request.call_args.args, ("HEAD", "/"))
        self.assertEqual(self.tls.call_args.kwargs["server_hostname"], "example.invalid")
        self.assertEqual(self.tunnel.set_tunnel.call_args.args, ("1.1.1.1", 443))

    def test_all_answers_checked_before_connection(self):
        for ip, reason in [("198.18.0.5", "fake_ip"), ("198.19.255.255", "fake_ip"),
                           ("10.0.0.1", "non_public"), ("::1", "non_public")]:
            self.resolve.return_value = answers("1.1.1.1", ip)
            result = self.probe()
            self.assertEqual((result["stage"], result["reason"]), ("dns", reason))
            self.assertFalse(result["reachable"])
        self.connect.assert_not_called()

    def test_stage_timeouts_and_safe_failures(self):
        for step, stage, error, reason in [
            (self.resolve, "dns", socket.gaierror(), "failed"),
            (self.resolve, "dns", TimeoutError(), "timeout"),
            (self.tunnel.connect, "proxy", socket.timeout(), "timeout"),
            (self.tunnel.connect, "proxy", ConnectionRefusedError(), "failed"),
            (self.tls, "tls", ssl.SSLCertVerificationError("secret"), "certificate"),
            (self.tls, "tls", TimeoutError(), "timeout"),
            (self.tunnel.getresponse, "http", TimeoutError(), "timeout"),
        ]:
            with self.subTest(stage=stage, error=error):
                step.side_effect = error
                result = self.probe()
                step.side_effect = None
                self.assertEqual((result["stage"], result["reason"]), (stage, reason))
                self.assertFalse(result["reachable"])
                self.assertNotIn("secret", result["error"])
        self.assertEqual(self.tunnel.request.call_count, 1)

    def test_expired_task_does_not_resolve(self):
        result = server._probe_site(self.site, 12345, time.monotonic() - 1)
        self.assertEqual((result["stage"], result["reason"]), ("queue", "timeout"))
        self.resolve.assert_not_called()
