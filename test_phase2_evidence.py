"""Offline fixtures for route evidence, source identity and the display cache."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import Event, RLock
import unittest
from unittest.mock import Mock, patch

from adapter import AdapterError, RealAdapter, MockAdapter
from core import Panel
from mihomo_config import build_runtime_config
from server import LocalPanel


def codex(state):
    return next(row for row in state["apps"] if row["app"] == "Codex")


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.paths = ["/Demo.app/Contents/MacOS/Demo",
                      "/Demo.app/Contents/Frameworks/Demo Helper (Renderer).app/Contents/MacOS/Renderer"]
        self.demo = MockAdapter({"Codex": {"label": "Demo", "paths": self.paths}})
        self.group = self.demo.groups["Codex"]
        self.panel = Panel(self.demo, mock=True)
        self.panel.state()

    def connection(self, cid, index=0, target="A", offset=0):
        stamp = datetime.now(timezone.utc) + timedelta(seconds=offset)
        return dict(id=cid, start=stamp.isoformat(), metadata=dict(
            processPath=self.paths[index], process="Renderer" if index else "Demo",
            host="example.invalid", network="tcp"), chains=[target, self.group], rule="ProcessPath",
            rulePayload=self.paths[index], upload=100, download=200)

    def controller(self):
        adapter = RealAdapter("http://127.0.0.1:1", "", self.demo.groups, self.demo.app_specs)
        self.addCleanup(adapter.close)
        def read(path, **kwargs):
            self.assertEqual(path, "/connections")
            return dict(connections=deepcopy(self.demo.connections), downloadTotal=500, uploadTotal=200)
        adapter._request = Mock(side_effect=read)
        adapter._routing_state = self.demo.snapshot
        return adapter, Panel(adapter)

    def test_process_samples_keep_helper_even_if_main_opens_many_connections(self):
        self.demo.connections = [self.connection("helper", 1, "B")]
        self.demo.connections.extend(self.connection(str(i), offset=i + 1) for i in range(30))
        row = codex(self.panel.state())
        self.assertEqual(row["status"], "一致")  # most recent flow only
        self.assertTrue(row["check"]["mixedSamples"])
        self.assertEqual(row["check"]["inconsistentSamples"], 1)
        self.assertEqual(len(row["samples"]), 8)
        self.assertEqual([(s["processRole"], s["ruleIndex"]) for s in row["processSamples"]],
                         [("主进程", 1), ("Helper", 2)])
        self.demo.connections = []
        after = codex(self.panel.state())
        self.assertEqual(after["traffic"]["uploadBytes"], 0)
        self.assertTrue(after["check"]["mixedSamples"])
        self.panel.apply(self.panel.preview({"Codex": "C"})["token"])
        self.assertFalse(codex(self.panel.state())["processSamples"])

    def test_sample_with_unknown_leaf_is_not_verified_by_next_good_sample(self):
        self.demo.connections = [self.connection("1", target="unknown"), self.connection("2", offset=1)]
        row = codex(self.panel.state())
        self.assertEqual(row["check"]["uncertainSamples"], 1)
        self.assertEqual(row["check"]["sampleCount"], 2)

    def test_dynamic_group_duplicate_needs_aligned_provider_chain(self):
        self.demo.proxies["A"]["provider-sources"] = ["first", "second"]
        self.demo.proxies["auto"] = {"type": "URLTest", "all": ["A", "B"], "now": "A"}
        self.demo.proxies[self.group]["now"] = "auto"
        self.panel.state()
        item = self.connection("1")
        item["chains"].insert(1, "auto")
        self.demo.connections = [item]
        for providers in (None, ["first"], ["third", "", ""], ["", "first", ""]):
            item["providerChains"] = providers
            row = codex(self.panel.state())
            self.assertEqual(row["status"], "未验证")
            self.assertTrue(row["evidence"]["providerUncertain"])
        item["providerChains"] = ["second", "", ""]
        row = codex(self.panel.state())
        self.assertEqual(row["status"], "一致")
        self.assertEqual(row["evidence"]["provider"], "second")
        self.assertEqual(row["samples"][0]["provider"], "second")

    def test_ambiguous_direct_selection_cannot_be_submitted(self):
        self.demo.proxies["B"]["provider-sources"] = ["first", "second"]
        with self.assertRaisesRegex(ValueError, "同名"):
            self.panel.preview({"Codex": "B"})

    def test_external_catalog_does_not_turn_duplicate_into_first_provider(self):
        adapter, _ = self.controller()
        adapter._request = Mock(side_effect=[{"proxies": {"A": {"type": "Http", "alive": True}}},
                                             {"providers": {n: {"vehicleType": "HTTP", "proxies": [{"name": "A"}]}
                                                            for n in ("one", "two")}}])
        self.assertEqual(adapter.get_proxies()["A"], {"provider-sources": ["one", "two"]})
        with self.assertRaisesRegex(AdapterError, "同名"):
            adapter.test_delay("A")
        self.assertEqual(adapter._request.call_count, 2)

    def test_cached_catalog_after_failure_does_not_verify_or_silently_restore(self):
        adapter, _ = self.controller()
        adapter._request = Mock(side_effect=[
            {"proxies": {}}, {"providers": {"old": {"vehicleType": "HTTP", "proxies": [{"name": "A"}]}}},
            AdapterError("provider offline"), {"proxies": {"A": {"type": "Http"}}},
        ])
        self.assertEqual(adapter.get_proxies()["A"]["provider-name"], "old")
        with self.assertRaises(AdapterError):
            adapter.proxy_providers()
        stale = adapter.get_proxies()["A"]
        self.assertEqual(stale, {"provider-sources": ["old"]})
        self.demo.proxies["A"] = stale
        self.demo.connections = [self.connection("after")]
        self.assertTrue(codex(self.panel.state())["evidence"]["providerUncertain"])
        adapter.get_proxies = Mock(return_value={
            self.group: {"type": "Selector", "now": "REJECT", "all": ["REJECT", "A"]}, "A": stale})
        adapter._request.reset_mock()
        LocalPanel.__new__(LocalPanel)._restore_selections(adapter, {"Codex": "A"})
        adapter._request.assert_not_called()

    def test_same_name_feeds_have_stable_distinct_keys_and_removed_source_blocks(self):
        subs = [{"id": "sub:" + n * 16, "name": "feed" + n, "url": "https://example.invalid/" + n}
                for n in ("a", "b")]
        def key(items, item):
            providers = build_runtime_config({}, items, [])["proxy-providers"]
            return "Japan 01" + providers[item["name"]]["override"]["additional-suffix"]
        first = key(subs, subs[0])
        second = key(subs, subs[1])
        self.assertNotEqual(first, second)
        subs[0]["name"] = "renamed"
        self.assertEqual(first, key(subs[::-1], subs[0]))
        adapter, _ = self.controller()
        adapter.get_proxies = Mock(return_value={
            self.group: {"type": "Selector", "now": second, "all": ["REJECT", second, "DIRECT"]}})
        adapter._request = Mock()
        adapter.get_proxy = Mock(return_value={"now": "REJECT"})
        for original in (first, "Japan 01"):
            saved = {"Codex": original}
            LocalPanel.__new__(LocalPanel)._restore_selections(adapter, saved)
            self.assertEqual(adapter._request.call_args.args[1], {"name": "REJECT"})
            self.assertEqual(saved, {"Codex": original})

    def test_display_coalesces_but_preview_bypasses_and_reads_new_connections(self):
        adapter, panel = self.controller()
        with patch("adapter.time.monotonic", return_value=1):
            state = panel.state()
            self.demo.connections = [self.connection("late")]
            self.assertEqual(panel.traffic_summary()["sampleTime"], state["sampleTime"])
            self.assertEqual(panel.inspect_connections()["items"], [])
            self.assertEqual(adapter._request.call_count, 1)
            plan = panel.preview({"Codex": "B"}, close_old=True)
            self.assertEqual(plan["changes"][0]["closeCount"], 1)
            self.assertEqual(adapter._request.call_count, 2)

    def test_concurrent_requests_and_distinct_adapters(self):
        a, panel = self.controller()
        b, other = self.controller()
        with patch("adapter.time.monotonic", return_value=1):
            with ThreadPoolExecutor(max_workers=5) as pool:
                sources = list(pool.map(lambda _: panel.traffic_summary()["source"], range(20)))
                self.assertEqual(set(sources), {panel.traffic_source})
            self.assertNotEqual(other.traffic_summary()["source"], panel.traffic_source)
            self.assertEqual((a._request.call_count, b._request.call_count), (1, 1))

    def test_traffic_poll_captures_a_short_lived_connection_between_state_reads(self):
        adapter, panel = self.controller()
        with patch("adapter.time.time", return_value=1), patch("adapter.time.monotonic", return_value=1):
            panel.state()
        self.demo.connections = [self.connection("brief")]
        with patch("adapter.time.monotonic", return_value=2.6):
            self.assertEqual(panel.traffic_summary()["active"], 1)
        self.demo.connections = []
        with patch("adapter.time.monotonic", return_value=5):
            row = codex(panel.state())
        self.assertEqual(row["evidence"]["id"], "brief")
        self.assertEqual(row["traffic"]["activeCount"], 0)
        self.assertEqual(adapter._request.call_count, 3)

    def test_watch_accepts_current_frame_and_rejects_late_callback(self):
        adapter, panel = self.controller()
        stamp = panel.state()["sampleTime"] + 100
        srv = LocalPanel.__new__(LocalPanel)
        srv.adapter, srv.panel, srv.lock = adapter, panel, RLock()
        srv._watch_stop = srv._watch_sock = srv._watch_thread = None
        srv._watch_epoch = 0
        srv.embedded_active = False
        ready = Event()
        def stream(callback, stop, **options):
            self.assertEqual(options["max_seconds"], 65)
            self.assertIsNotNone(options["on_socket"])
            callback(dict(connections=[self.connection("current")], sampleTime=stamp,
                          downloadTotal=100, uploadTotal=50))
            ready.set()
            stop.wait(3)
            callback(dict(connections=[self.connection("late", offset=1)], sampleTime=stamp+1))
        adapter.stream_connections = stream
        with self.assertRaises(ValueError):
            srv._api_watch(dict(source="another", active=True))
        self.assertEqual(srv._api_watch(dict(source=panel.traffic_source, active=True))["transport"], "ws")
        thread = srv._watch_thread
        self.assertTrue(ready.wait(2))
        self.assertEqual(panel.traffic_summary()["download"], 100)
        srv.stop_watch_stream()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(codex(panel.state())["evidence"]["id"], "current")
        self.assertEqual(adapter._request.call_count, 1)

    def test_refresh_invalidates_earlier_preview_and_rejects_racing_preview(self):
        plan = self.panel.preview({"Codex": "B"})
        with self.panel.updating_sources():
            with self.assertRaisesRegex(ValueError, "刷新"):
                self.panel.preview({"Codex": "C"})
        with self.assertRaisesRegex(ValueError, "失效"):
            self.panel.apply(plan["token"])
        self.assertEqual(codex(self.panel.state())["selected"], "A")


if __name__ == "__main__":
    unittest.main()
