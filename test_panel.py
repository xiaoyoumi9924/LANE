"""Run with python3 -B -m unittest -v test_panel (Python standard library only)."""
import copy
import http.client
import json
import os
import plistlib
import queue
import random
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import Mock, call, patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from adapter import AdapterError, MockAdapter, RealAdapter, bindings_for
from core import Panel
from credentials import MemoryCredentialStore
from desktop_apps import DEFAULT_APPS, SYSTEM_ID, discover, inspect_bundle, listener_name, rule_plan
from direct_proxy import DirectAdapter, clean_server, matches_bypass
from server import LocalPanel


def setUpModule():
    # All integration fixtures use transient loopback listeners or temporary Unix sockets.
    resolve = socket.getaddrinfo

    def loopback_only(host, *args, **kwargs):
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise AssertionError("单元测试禁止访问外网")
        return resolve(host, *args, **kwargs)

    for override in (patch("socket.getaddrinfo", loopback_only),
                     patch("server.default_credential_store", MemoryCredentialStore),
                     patch("mihomo_runtime.find_bundled_mihomo", return_value=None)):
        override.start()
        unittest.addModuleCleanup(override.stop)


def rows(state):
    return {row["app"]: row for row in state["apps"]}


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.adapter = MockAdapter()
        self.panel = Panel(self.adapter, mock=True)

    def choose_other(self, app):
        row = rows(self.panel.state())[app]
        return next(node for node in row["options"] if node != row["selected"])

    def switch(self, choices):
        return self.panel.apply(self.panel.preview(choices)["token"])

    def test_repeated_switch_rollback_undo_and_parallel_readback(self):
        """Repeat a reproducible sequence against fresh, isolated demo sessions."""
        rng = random.Random(20261216)
        statuses = {"match": "一致", "mismatch": "不一致", "old": "未验证", "missing": "未验证"}

        def selections(panel):
            return {app: row["selected"] for app, row in rows(panel.state()).items()}

        with ThreadPoolExecutor(max_workers=8) as pool:
            for session in range(20):
                adapter = MockAdapter()
                panel = Panel(adapter, mock=True)
                for step in range(50):
                    with self.subTest(session=session, step=step):
                        before = selections(panel)
                        target = {app: rng.choice([n for n in "ABC" if n != old])
                                  for app, old in before.items()}
                        plan = panel.preview(target)
                        self.assertEqual(selections(panel), before)
                        if step % 5 == 0:
                            adapter.fail_next("Antigravity")
                            with self.assertRaisesRegex(ValueError, "切换失败，未提交"):
                                panel.apply(plan["token"])
                            self.assertEqual(selections(panel), before)
                            continue
                        changed = panel.apply(plan["token"])
                        self.assertEqual(selections(panel), target)
                        sample = rng.choice(list(statuses))
                        adapter.scenario(sample, "Codex")
                        self.assertEqual(rows(panel.state())["Codex"]["status"], statuses[sample])
                        if step % 2:
                            panel.undo(expected=changed["undoChanges"])
                            self.assertEqual(selections(panel), before)

                expected = selections(panel)
                futures = [pool.submit(selections, panel) for _ in range(40)]
                for future in futures:
                    self.assertEqual(future.result(), expected)

    def test_same_name_provider_evidence_is_not_verification(self):
        self.adapter.proxies["A"]["provider-sources"] = ["One", "Two"]
        self.panel.state()
        self.adapter.scenario("match", "Codex")
        row = rows(self.panel.state())["Codex"]
        self.assertEqual(row["status"], "未验证")
        self.assertIn("同名", row["evidence"]["note"])

    def test_preview_has_no_effect_and_undo_restores_selection(self):
        initial = rows(self.panel.state())
        choices = {"Codex": self.choose_other("Codex")}
        preview = self.panel.preview(choices)
        self.assertEqual(initial["Codex"]["selected"], rows(self.panel.state())["Codex"]["selected"])
        result = self.panel.apply(preview["token"])
        self.assertTrue(result["canUndo"])
        self.assertEqual(rows(result)["Codex"]["selected"], choices["Codex"])
        self.assertEqual(rows(result)["Antigravity"]["selected"], initial["Antigravity"]["selected"])
        self.assertEqual(rows(result)["Codex"]["status"], "未验证")
        restored = self.panel.undo()
        self.assertEqual(rows(restored)["Codex"]["selected"], initial["Codex"]["selected"])
        self.assertFalse(restored["canUndo"])

    def test_simultaneous_different_nodes(self):
        self.switch({"Codex": "B", "Antigravity": "A"})
        for app in ("Codex", "Antigravity"):
            self.adapter.scenario("match", app)
        data = rows(self.panel.state())
        for app, node in (("Codex", "B"), ("Antigravity", "A")):
            self.assertEqual((data[app]["node"], data[app]["status"]), (node, "一致"))

    def test_old_sample_and_missing_sample(self):
        self.switch({"Codex": self.choose_other("Codex")})
        for scenario in ("old", "missing"):
            with self.subTest(scenario=scenario):
                self.adapter.scenario(scenario, "Codex")
                row = rows(self.panel.state())["Codex"]
                self.assertEqual(row["status"], "未验证")
                self.assertFalse(row["node"])

    def test_mismatch_preserves_selected_node(self):
        selected = rows(self.panel.state())["Codex"]["selected"]
        self.adapter.scenario("mismatch", "Codex")
        row = rows(self.panel.state())["Codex"]
        self.assertEqual(row["selected"], selected)
        self.assertNotEqual(row["node"], selected)
        self.assertEqual(row["status"], "不一致")

    def test_apply_failure_rolls_back_preceding_group(self):
        initial = {app: row["selected"] for app, row in rows(self.panel.state()).items()}
        choices = {app: self.choose_other(app) for app in initial}
        preview = self.panel.preview(choices)
        self.adapter.fail_next("Antigravity")
        with self.assertRaises(ValueError):
            self.panel.apply(preview["token"])
        final = self.panel.state()
        self.assertEqual({app: row["selected"] for app, row in rows(final).items()}, initial)
        self.assertFalse(final["canUndo"])

    def test_udp_attribution_requires_rule_and_capability_evidence(self):
        for scenario, expected in (("udp", "UDP 命中后续规则"), ("udp-unknown", "")):
            with self.subTest(scenario=scenario):
                self.adapter.scenario(scenario, "Codex")
                row = rows(self.panel.state())["Codex"]
                self.assertEqual((row["selected"], row["node"], row["status"]), ("A", "B", "不一致"))
                self.assertEqual(row["evidence"]["note"], expected)
        self.adapter.proxies["A"].pop("udp")
        self.adapter.scenario("udp", "Codex")
        self.assertFalse(rows(self.panel.state())["Codex"]["evidence"]["note"])

    def test_chain_mentions_selection_but_exits_at_another_node(self):
        self.adapter.scenario("match", "Codex")
        self.adapter.connections[0]["chains"].insert(0, "B")
        row = rows(self.panel.state())["Codex"]
        self.assertEqual((row["selected"], row["node"], row["status"]), ("A", "B", "不一致"))

    def test_unresolved_chain_is_unverified(self):
        self.adapter.scenario("match", "Codex")
        self.adapter.connections[0]["chains"] = [self.adapter.groups["Codex"]]
        row = rows(self.panel.state())["Codex"]
        self.assertIsNone(row["node"])
        self.assertEqual(row["status"], "未验证")

    def test_write_committed_before_error_is_observed_and_restored(self):
        select = self.adapter.select
        def lose_reply(app, node):
            select(app, node)
            if app == "Antigravity" and node == "A":
                raise AdapterError("模拟写入成功后响应中断")
        self.adapter.select = lose_reply
        with self.assertRaises(ValueError):
            self.switch({"Codex": "B", "Antigravity": "A"})
        final = rows(self.panel.state())
        self.assertEqual((final["Codex"]["selected"], final["Antigravity"]["selected"]), ("A", "B"))

    def test_unattributed_helper_is_never_counted(self):
        self.adapter.scenario("match", "Codex")
        connection = self.adapter.connections[0]
        connection["metadata"]["process"] = "Helper"
        connection["metadata"]["processPath"] = "/Applications/Unrelated.app/Contents/MacOS/Helper"
        for row in self.panel.state()["apps"]:
            self.assertEqual(row["status"], "未验证")
            self.assertIsNone(row["node"])

    def test_single_use_token_and_external_change_conflict(self):
        preview = self.panel.preview({"Codex": "B"})
        self.adapter.select("Codex", "C")
        with self.assertRaises(ValueError):
            self.panel.apply(preview["token"])
        self.assertEqual(rows(self.panel.state())["Codex"]["selected"], "C")
        self.switch({"Codex": "B"})
        with self.assertRaises(ValueError):
            self.panel.apply(preview["token"])

    def test_rollback_failure_is_reported_as_unconfirmed(self):
        select = self.adapter.select
        def fail_when_restoring(app, node):
            if app == "Codex" and node == "A":
                raise AdapterError("模拟恢复失败")
            select(app, node)
        self.adapter.select = fail_when_restoring
        self.adapter.fail_next("Antigravity")
        with self.assertRaisesRegex(ValueError, "未确认.*Codex"):
            self.switch({"Codex": "B", "Antigravity": "A"})
        final = self.panel.state()
        self.assertFalse(final["canUndo"])
        self.assertEqual(rows(final)["Codex"]["selected"], "B")
        self.assertEqual(rows(final)["Antigravity"]["selected"], "B")
        self.assertTrue(all(row["status"] == "未验证" for row in final["apps"]))

    def test_expired_preview_never_writes(self):
        with patch("core.time.monotonic", side_effect=[100.0, 191.0]):
            preview = self.panel.preview({"Codex": "B"})
            with self.assertRaisesRegex(ValueError, "过期"):
                self.panel.apply(preview["token"])
        self.assertEqual(rows(self.panel.state())["Codex"]["selected"], "A")

    def test_preflight_drift_in_later_row_prevents_first_write(self):
        preview = self.panel.preview({"Codex": "B", "Antigravity": "A"})
        self.adapter.select("Antigravity", "C")
        with patch.object(self.adapter, "select", wraps=self.adapter.select) as write:
            with self.assertRaisesRegex(ValueError, "未写入"):
                self.panel.apply(preview["token"])
            write.assert_not_called()
        state = self.panel.state()
        self.assertEqual(state["history"][0]["outcome"], "failed")
        self.assertEqual(rows(state)["Codex"]["selected"], "A")

    def test_undo_rejects_a_stale_confirmation_and_history_tracks_success(self):
        first = self.switch({"Codex": "B"})
        second = self.switch({"Antigravity": "A"})
        with self.assertRaisesRegex(ValueError, "重新确认"):
            self.panel.undo(expected=first["undoChanges"])
        undone = self.panel.undo(expected=second["undoChanges"])
        self.assertEqual([e["action"] for e in undone["history"]], ["undo", "apply", "apply"])
        self.assertEqual(rows(undone)["Codex"]["selected"], "B")
        self.assertEqual(rows(undone)["Antigravity"]["selected"], "B")
        self.assertFalse(undone["canUndo"])

    def test_unrecognized_node_rejected_without_side_effect(self):
        original = rows(self.panel.state())["Codex"]["selected"]
        with self.assertRaises(ValueError):
            self.panel.preview({"Codex": "不存在的节点"})
        self.assertEqual(rows(self.panel.state())["Codex"]["selected"], original)


class FakeController:
    """Protocol fixture. All endpoints bind only to an ephemeral loopback port."""

    def __init__(self):
        snapshot = MockAdapter().snapshot()
        self.proxies = snapshot["proxies"]
        self.rules = snapshot["rules"]
        self.groups = {app: binding["group"] for app, binding in snapshot["bindings"].items()}
        self.connections = []
        self.secret = secrets.token_urlsafe(22)
        self.calls = []
        self.flushed = []
        self.configs = {
            "mode": "rule", "find-process-mode": "strict",
            "tun": {"enable": True, "stack": "mixed"}, "mixed-port": 7890,
            "dns": {"enhanced-mode": "fake-ip"},
        }
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, data):
                encoded = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def authenticated(self):
                fixture.calls.append((self.command, unquote(self.path)))
                if not fixture.secret or self.headers.get("Authorization") == "Bearer " + fixture.secret:
                    return True
                self.reply(401, {"message": "unauthorized"})
                return False

            def do_GET(self):
                if not self.authenticated():
                    return
                path = unquote(urlsplit(self.path).path)
                if path == "/configs":
                    self.reply(200, fixture.configs)
                elif path == "/proxies":
                    self.reply(200, {"proxies": fixture.proxies})
                elif path == "/rules":
                    self.reply(200, {"rules": fixture.rules})
                elif path == "/connections":
                    self.reply(200, {"connections": fixture.connections})
                elif path.startswith("/group/") and path.endswith("/delay"):
                    group = path[7:-6]
                    info = fixture.proxies.get(group)
                    if info and isinstance(info.get("all"), list):
                        members = [m for m in info["all"] if m.upper() not in ("DIRECT", "REJECT", "GLOBAL")]
                        self.reply(200, {m: 55 + idx * 10 for idx, m in enumerate(members)})
                    else:
                        self.reply(404, {})
                elif path.startswith("/proxies/") and path.endswith("/delay"):
                    target = path[9:-6]
                    if target in fixture.proxies:
                        self.reply(200, {"delay": 66})
                    else:
                        self.reply(404, {})
                elif path.startswith("/proxies/") and path[9:] in fixture.proxies:
                    self.reply(200, fixture.proxies[path[9:]])
                else:
                    self.reply(404, {})

            def do_POST(self):
                if not self.authenticated():
                    return
                path = unquote(urlsplit(self.path).path)
                if path in ("/cache/fakeip/flush", "/cache/dns/flush"):
                    kind = path.split("/")[2]
                    fixture.flushed.append(kind)
                    self.send_response(204)
                    self.end_headers()
                else:
                    self.reply(404, {})

            def do_DELETE(self):
                if not self.authenticated():
                    return
                path = unquote(self.path)
                if path.startswith("/connections/"):
                    cid = path[13:]
                    fixture.connections[:] = [c for c in fixture.connections if c.get("id") != cid]
                    self.send_response(204)
                    self.end_headers()
                else:
                    self.reply(404, {})

            def do_PATCH(self):
                if not self.authenticated():
                    return
                path = unquote(urlsplit(self.path).path)
                if path == "/configs":
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0")) or 0) or b"{}")
                    if "mode" in body:
                        fixture.configs["mode"] = body["mode"]
                    if isinstance(body.get("tun"), dict):
                        fixture.configs["tun"] = {**fixture.configs.get("tun", {}), **body["tun"]}
                    self.send_response(204)
                    self.end_headers()
                else:
                    self.reply(404, {})

            def do_PUT(self):
                if not self.authenticated():
                    return
                target = unquote(self.path)[9:]
                name = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["name"]
                if (target not in fixture.groups.values() and target != "GLOBAL") or name not in fixture.proxies[target]["all"]:
                    self.reply(400, {})
                    return
                fixture.proxies[target]["now"] = name
                self.send_response(204)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.endpoint = "http://127.0.0.1:" + str(self.server.server_port)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)


class SavedSceneTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        override = patch.multiple("server", SCENE_FILE=Path(directory.name) / "scenes.sqlite3",
                                  APP_FILE=Path(directory.name) / "tracked.json")
        override.start()
        self.addCleanup(override.stop)
        self.server = LocalPanel(0)
        self.addCleanup(self.server.server_close)
        self.original = self.server.save_scene("我的情景")[0]["choices"]

    def update(self, choices, **kwargs):
        body = {"name": "我的情景", "expected": self.original, "choices": choices,
                "confirm": True, **kwargs}
        return self.server.action("/api/update-scene", body)

    def test_edit_and_delete_persist_without_switching_or_clearing_undo(self):
        panel = self.server.panel
        preview = panel.preview({"Codex": "B"})
        panel.apply(preview["token"])
        choices = {"Codex": "A", "Antigravity": "A"}
        self.assertEqual(self.update(choices), [{"name": "我的情景", "choices": choices}])
        result = self.server.action("/api/rename-scene", {"name": "我的情景", "newName": "写代码",
                                                         "expected": choices, "confirm": True})
        self.assertEqual(result, [{"name": "写代码", "choices": choices}])
        with LocalPanel(0) as reopened:
            self.assertEqual(reopened.saved_scenes(), result)
        self.assertEqual(self.server.action("/api/delete-scene", {"name": "写代码", "confirm": True}), [])
        self.assertEqual(rows(panel.state())["Codex"]["selected"], "B")
        self.assertEqual(rows(panel.state())["Antigravity"]["selected"], "B")
        self.assertTrue(panel.state()["canUndo"])

    def test_update_rejects_unavailable_and_stale_targets(self):
        choices = {"Codex": "B", "Antigravity": "A"}
        with self.assertRaisesRegex(ValueError, "不可用"):
            self.update({"Codex": "不存在", "Antigravity": "A"})
        self.update(choices)
        with self.assertRaisesRegex(ValueError, "已被修改"):
            self.update(self.original)
        self.assertEqual(self.server.saved_scenes()[0]["choices"], choices)

    def test_draft_and_backup_do_not_apply_or_overwrite(self):
        draft = {"Codex": "B", "Antigravity": "A"}
        self.server.action("/api/saved-scenes", {"name": "草案", "choices": draft})
        backup = {"format": "proxy-panel-scenes", "version": 1, "scenes": [
            {"name": "草案", "choices": self.original},
            {"name": "备用", "choices": {"Codex": "未知节点", "Antigravity": "A"}},
        ]}
        result = self.server.action("/api/import-scenes", {"confirm": True, "backup": backup})
        self.assertEqual((result["imported"], result["skipped"]), (1, 1))
        scenes = {scene["name"]: scene["choices"] for scene in result["scenes"]}
        self.assertEqual(scenes["草案"], draft)
        self.assertEqual(scenes["备用"]["Codex"], "未知节点")
        state = self.server.panel.state()
        self.assertEqual({r["app"]: r["selected"] for r in state["apps"]}, self.original)
        self.assertFalse(state["history"])

    def test_invalid_backup_is_rejected_before_any_insert(self):
        backup = {"format": "proxy-panel-scenes", "version": 1, "scenes": [
            {"name": "有效", "choices": self.original}, {"name": "协作", "choices": self.original},
        ]}
        with self.assertRaisesRegex(ValueError, "内置"):
            self.server.action("/api/import-scenes", {"confirm": True, "backup": backup})
        self.assertEqual(self.server.saved_scenes(), [{"name": "我的情景", "choices": self.original}])

    def test_edit_confirmation_and_name_rules(self):
        self.server.save_scene("另一情景")
        with self.assertRaisesRegex(ValueError, "确认"):
            self.update(self.original, confirm=False)
        for new_name, error in (("工作", "内置"), ("另一情景", "同名")):
            with self.subTest(new_name=new_name), self.assertRaisesRegex(ValueError, error):
                self.server.action("/api/rename-scene", {"name": "我的情景", "newName": new_name,
                                                        "expected": self.original, "confirm": True})
        self.assertEqual(len(self.server.saved_scenes()), 2)


class DesktopAppsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = patch.multiple("server", SCENE_FILE=self.root / "scenes.sqlite3",
                                  APP_FILE=self.root / "tracked.json")
        override.start()
        self.addCleanup(override.stop)

    def bundle(self, parent, name, bundle_id, executable):
        bundle = parent / name
        macos = bundle / "Contents" / "MacOS"
        macos.mkdir(parents=True)
        metadata = {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": executable}
        (macos.parent / "Info.plist").write_bytes(plistlib.dumps(metadata))
        binary = macos / executable
        binary.touch()
        binary.chmod(0o700)
        return bundle

    def test_legacy_upgrade_keeps_group_manual_paths_and_only_one_entry(self):
        from mihomo_config import build_runtime_config
        bundle = self.bundle(self.root, "Codex.app", "example.codex", "Codex")
        helper = self.bundle(bundle / "Contents/Frameworks", "Web.app", "example.web", "Web")
        manual = str(self.root / "extra")
        with LocalPanel(0) as srv:
            srv.change_profiles({"action": "add-path", "app": "Codex", "path": manual})
            cfg = build_runtime_config(srv.profiles, [], [])
            self.assertIn("PROCESS-NAME,Codex,Codex 专用", cfg["rules"])
            result = srv.change_profiles({"action": "add", "path": str(bundle)})
            self.assertEqual(len(result["profiles"]["items"]), 2)
            spec = srv.profiles["Codex"]
            self.assertEqual(spec["group"], "Codex 专用")
            self.assertIn(manual, spec["paths"])
            self.assertIn(str(helper.resolve() / "Contents/MacOS/Web"), spec["paths"])
            self.assertNotIn("PROCESS-NAME,Codex,Codex 专用", build_runtime_config(srv.profiles, [], [])["rules"])
        with LocalPanel(0) as srv:
            self.assertEqual(srv.profiles["Codex"]["extraPaths"], [manual])

    def test_mock_removal_preserves_other_selections(self):
        with LocalPanel(0) as srv:
            plan = srv.panel.preview({"Codex": "C"})
            srv.panel.apply(plan["token"])
            srv.adapter.proxies["GLOBAL"]["now"] = "B"
            state = srv.change_profiles({"action": "remove", "app": "Antigravity"})["state"]
            self.assertEqual(rows(state)["Codex"]["selected"], "C")
            self.assertEqual(srv.adapter.proxies["GLOBAL"]["now"], "B")

    def test_icon_available_before_tracking_only_for_known_discovery_ids(self):
        bundle = self.bundle(self.root, "Notes.app", "example.notes", "Notes")
        items = discover([self.root])
        with LocalPanel(0, credential_store=MemoryCredentialStore()) as server, \
                patch("server.discover", side_effect=[items, []]), \
                patch("server.bundle_icon_png", side_effect=lambda path: b"png" if path == items[0]["bundle"] else None):
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def icon(app):
                    with closing(http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)) as conn:
                        conn.request("GET", "/api/app-icon?app=" + app)
                        response = conn.getresponse()
                        return response.status, response.read()

                key = items[0]["id"]
                self.assertEqual(icon(key)[0], 404)
                server.action("/api/discover-apps", {})
                self.assertEqual(icon(key), (200, b"png"))
                self.assertEqual(icon(str(bundle))[0], 404)
                server.action("/api/discover-apps", {})
                self.assertEqual(icon(key)[0], 404)
            finally:
                server.shutdown()
                thread.join(2)

    def test_scan_and_track_desktop_bundle_with_helper(self):
        bundle = self.bundle(self.root, "Notes.app", "example.notes", "Notes")
        helper = self.bundle(bundle / "Contents" / "Helpers", "Sync.app", "example.notes.sync", "sync")
        self.assertEqual(len(discover([self.root])), 1)
        item = inspect_bundle(bundle, helpers=True)
        self.assertIn(str((helper / "Contents/MacOS/sync").resolve()), item["paths"])
        with LocalPanel(0) as server:
            result = server.action("/api/tracked-apps", {"action": "add", "path": str(bundle)})
            self.assertTrue(rows(result["state"])[item["id"]]["valid"])
            preview = server.panel.preview({item["id"]: "C"})
            self.assertEqual(preview["changes"][0]["label"], "Notes")
            server.panel.apply(preview["token"])
            server.adapter.scenario("match", item["id"])
            self.assertEqual(rows(server.panel.state())[item["id"]]["status"], "一致")
            server.action("/api/saved-scenes", {"name": "仅笔记", "choices": {item["id"]: "C"}})
            self.assertEqual(server.saved_scenes()[0]["choices"], {item["id"]: "C"})
        with LocalPanel(0) as reopened:
            self.assertIn(item["id"], reopened.profiles)

    def test_exact_app_binding_rejects_unrelated_and_conflicting_rules(self):
        bundle = self.bundle(self.root, "Notes.app", "example.notes", "Notes")
        spec = inspect_bundle(bundle)
        app = spec["id"]
        proxy = {"NotesGroup": {"type": "Selector", "all": ["A"], "now": "A"}}
        path_rule = {"type": "ProcessPath", "payload": spec["paths"][0], "proxy": "NotesGroup"}
        name_rule = {"type": "ProcessName", "payload": "Notes", "proxy": "NotesGroup"}
        def valid(rules):
            return bindings_for({app: "NotesGroup"}, proxy, rules, "rule", {app: spec})[app]["valid"]
        self.assertTrue(valid([path_rule]))
        self.assertFalse(valid([name_rule]))
        self.assertFalse(valid([path_rule, {**path_rule, "proxy": "DIRECT"}]))

    def test_fallback_verifies_only_match_and_plan_does_not_write_configuration(self):
        with LocalPanel(0) as server:
            server.action("/api/tracked-apps", {"action": "add", "app": SYSTEM_ID})
            before = server.panel.state()
            plan = server.action("/api/rule-plan", {"nodes": ["US", "JP"]})
            self.assertEqual(plan["fallback"], "MATCH,PP-System")
            self.assertEqual(json.loads(plan["proxyGroups"])[0]["proxies"], ["US", "JP"])
            after = server.panel.state()
            self.assertGreaterEqual(after.pop("sampleTime"), before.pop("sampleTime"))
            self.assertEqual(after, before)
            server.adapter.scenario("match", "Codex")
            self.assertEqual(rows(server.panel.state())[SYSTEM_ID]["status"], "未验证")
            server.adapter.scenario("match", SYSTEM_ID)
            self.assertEqual(rows(server.panel.state())[SYSTEM_ID]["status"], "一致")


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.controller = FakeController()
        self.addCleanup(self.controller.close)

    def test_mihomo_get_and_put_use_only_bound_selector(self):
        adapter = RealAdapter(self.controller.endpoint, self.controller.secret, self.controller.groups)
        state = adapter.snapshot()
        self.assertTrue(all(item["valid"] for item in state["bindings"].values()))
        group = self.controller.groups["Codex"]
        selector = self.controller.proxies[group]
        choice = next(node for node in selector["all"] if node != selector["now"])
        adapter.select("Codex", choice)
        self.assertEqual(self.controller.proxies[group]["now"], choice)
        self.assertEqual([path for verb, path in self.controller.calls if verb == "PUT"], ["/proxies/" + group])

    def test_missing_process_binding_cannot_write(self):
        self.controller.rules = []
        adapter = RealAdapter(self.controller.endpoint, self.controller.secret, self.controller.groups)
        self.assertFalse(adapter.snapshot()["bindings"]["Codex"]["valid"])
        with self.assertRaises(AdapterError):
            adapter.select("Codex", "B")
        self.assertFalse(any(verb == "PUT" for verb, _ in self.controller.calls))

    def test_shared_or_global_group_cannot_write(self):
        group = self.controller.groups["Codex"]
        cases = ({"Codex": group, "Antigravity": group},
                 {"Codex": "GLOBAL", "Antigravity": self.controller.groups["Antigravity"]})
        for bindings in cases:
            with self.subTest(bindings=bindings):
                adapter = RealAdapter(self.controller.endpoint, self.controller.secret, bindings)
                self.assertFalse(adapter.snapshot()["bindings"]["Codex"]["valid"])
                with self.assertRaises(AdapterError):
                    adapter.select("Codex", "B")
        self.assertFalse(any(verb == "PUT" for verb, _ in self.controller.calls))

    def test_controller_validation(self):
        for url in ("http://example.invalid:9090", "http://0.0.0.0:9090", "http://127.0.0.1:9090/path", "http://user@127.0.0.1:9090"):
            with self.subTest(url=url), self.assertRaises(AdapterError):
                RealAdapter(url, "", self.controller.groups)

    def test_desktop_session_pairs_only_on_root_and_keeps_origin_check(self):
        token = secrets.token_hex(32)
        with tempfile.TemporaryDirectory() as scratch, patch("server.APP_FILE", Path(scratch) / "tracked.json"):
            with LocalPanel(0, desktop_session=token) as server:
                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                thread.start()
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)

                def request(path, headers, body=None):
                    connection.request("GET" if body is None else "POST", path, body=body, headers=headers)
                    reply = connection.getresponse()
                    reply.read()
                    return reply

                try:
                    self.assertEqual(request("/", {}).status, 403)
                    self.assertEqual(request("/api/state", {"X-Panel-Desktop": token}).status, 403)
                    paired = request("/", {"X-Panel-Desktop": token})
                    self.assertEqual(paired.status, 200)
                    cookie = paired.getheader("Set-Cookie")
                    self.assertIn("HttpOnly; SameSite=Strict", cookie)
                    headers = {"Cookie": cookie.split(";", 1)[0]}
                    self.assertEqual(request("/api/state", headers).status, 200)
                    headers.update({"X-Panel-Request": "1", "Content-Type": "application/json"})
                    self.assertEqual(request("/api/rule-plan", headers, '{"nodes":["A"]}').status, 403)
                    headers["Origin"] = server.origin
                    self.assertEqual(request("/api/rule-plan", headers, '{"nodes":["A"]}').status, 200)
                finally:
                    connection.close()
                    server.shutdown()
                    thread.join()

    def test_launcher_and_consent_gates(self):
        command = [sys.executable, "-B", "-u", "server.py", "--demo", "--no-browser", "--port", "0"]
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        source = Path(__file__).resolve().parent
        for name in ("server.py", "storage.py", "core.py", "adapter.py", "desktop_apps.py", "credentials.py",
                     "direct_proxy.py", "mihomo_config.py", "mihomo_runtime.py", "routing_backup.py",
                     "index.html", "lane-home-icons.png", "lane-dark-icons.png"):
            shutil.copyfile(source / name, Path(scratch.name) / name)
        with subprocess.Popen(command, cwd=scratch.name, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}) as child:
            try:
                output = queue.Queue()
                def read_lines():
                    for line in child.stdout:
                        output.put(line)
                reader = threading.Thread(target=read_lines, daemon=True)
                reader.start()
                line = output.get(timeout=7)
                base = line[line.index("http://"):].strip().rstrip("/")
                url = urlsplit(base)
                def request(method, path, data=None, extra=None):
                    headers = {"Origin": base, "Content-Type": "application/json", "X-Panel-Request": "1"}
                    headers.update(extra or {})
                    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=3)
                    try:
                        conn.request(method, path, json.dumps(data) if data is not None else None, headers)
                        response = conn.getresponse()
                        return response.status, response.read().decode()
                    finally:
                        conn.close()
                status, html = request("GET", "/")
                self.assertEqual(status, 200)
                self.assertIn("应用分流", html)
                self.assertEqual(request("GET", "/api/state")[0], 200)
                config = {"endpoint": self.controller.endpoint, "secret": self.controller.secret,
                          "groups": self.controller.groups}
                self.assertGreaterEqual(request("POST", "/api/connect", config)[0], 400)
                config["confirm"] = True
                self.assertGreaterEqual(request("POST", "/api/connect", config, {"Origin": "http://example.invalid"})[0], 400)
                self.assertGreaterEqual(request("GET", "/api/state", extra={"Host": "example.invalid"})[0], 400)
                self.assertEqual(self.controller.calls, [])
                status, body = request("POST", "/api/connect", config)
                self.assertEqual(status, 409)
                self.assertIn("演示模式", body)
                self.assertEqual(self.controller.calls, [])
                # Exercise the separate external-controller path with temporary stores.
                files = patch.multiple("server", APP_FILE=Path(scratch.name) / "tracked.json",
                                       SCENE_FILE=Path(scratch.name) / "scenes.sqlite3")
                files.start()
                self.addCleanup(files.stop)
                panel = LocalPanel(0, credential_store=MemoryCredentialStore())
                self.addCleanup(panel.server_close)
                thread = threading.Thread(target=panel.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
                thread.start()
                self.addCleanup(thread.join)
                self.addCleanup(panel.shutdown)
                base = panel.origin
                url = urlsplit(base)
                self.assertGreaterEqual(request("POST", "/api/connect", {**config, "confirm": False})[0], 400)
                self.assertGreaterEqual(request("POST", "/api/connect", config, {"Origin": "http://example.invalid"})[0], 400)
                self.assertEqual(self.controller.calls, [])
                status, body = request("POST", "/api/connect", config)
                self.assertEqual(status, 200, body)
                self.assertNotIn(self.controller.secret, body)
                state = json.loads(body)
                row = rows(state)["Codex"]
                choice = next(name for name in row["options"] if name != row["selected"])
                status, body = request("POST", "/api/preview", {"choices": {"Codex": choice}})
                self.assertEqual(status, 200, body)
                token = json.loads(body)["token"]
                self.assertGreaterEqual(request("POST", "/api/apply", {"token": token})[0], 400)
                self.assertFalse(any(verb == "PUT" for verb, _ in self.controller.calls))
                status, body = request("POST", "/api/apply", {"token": token, "confirm": True})
                self.assertEqual(status, 200, body)
                self.assertEqual(rows(json.loads(body))["Codex"]["status"], "未验证")
                changes = json.loads(body)["undoChanges"]
                status, body = request("POST", "/api/undo", {"confirm": True, "expected": changes})
                self.assertEqual(status, 200, body)
                self.assertEqual(rows(json.loads(body))["Codex"]["selected"], row["selected"])
            finally:
                child.terminate()
                child.wait(timeout=5)


class V240EnhancementTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = patch.multiple("server", SCENE_FILE=self.root / "scenes.sqlite3",
                                  APP_FILE=self.root / "tracked.json")
        override.start()
        self.addCleanup(override.stop)

    def test_close_old_connections_only_closes_owned_pre_switch_connections(self):
        from datetime import datetime, timedelta, timezone
        adapter = MockAdapter()
        panel = Panel(adapter, mock=True)
        adapter.scenario("old", "Codex")
        old_codex_conn = dict(adapter.connections[0])
        old_codex_id = old_codex_conn["id"]
        adapter.scenario("old", "Antigravity")
        old_ag_id = adapter.connections[-1]["id"]
        self.assertEqual(rows(panel.state())["Codex"]["staleCount"], 0)
        panel.apply(panel.preview({"Codex": "B"})["token"])
        new_codex_id = "new-codex-conn-1"
        adapter.connections.append({
            **old_codex_conn,
            "id": new_codex_id,
            "start": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(),
        })
        state = rows(panel.state())["Codex"]
        self.assertEqual(state["staleCount"], 1)
        self.assertEqual(state["staleConnections"][0]["id"], old_codex_id)
        def close(items):
            return panel.close_old_connections("Codex", items, state["staleSource"], state["staleOperation"])
        with self.assertRaisesRegex(ValueError, "没有可关闭"):
            close(adapter.connections[1:])
        result = close(adapter.connections)
        self.assertEqual((result["closed"], result["failed"]), (1, 0))
        remaining = {c["id"] for c in adapter.connections}
        self.assertNotIn(old_codex_id, remaining)
        self.assertIn(old_ag_id, remaining)
        self.assertIn(new_codex_id, remaining)

    def test_multi_sample_aggregation_and_mixed_inconsistency(self):
        adapter = MockAdapter()
        panel = Panel(adapter, mock=True)
        adapter.scenario("match", "Codex")
        ok_conn = copy_conn = dict(adapter.connections[0])
        ok_conn["id"] = "conn-ok"
        bad_conn = {
            **copy_conn,
            "id": "conn-bad",
            "chains": ["B", adapter.groups["Codex"]],
        }
        adapter.connections[:] = [ok_conn, bad_conn]
        row = rows(panel.state())["Codex"]
        self.assertEqual(row["check"]["sampleCount"], 2)
        self.assertEqual(row["check"]["inconsistentSamples"], 1)
        self.assertTrue(row["check"]["mixedSamples"])
        self.assertEqual(len(row["samples"]), 2)

    def test_unattributed_processes_and_extra_paths_and_cli_tracking(self):
        cli_bin = self.root / "codex-helper"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        extra_bin = self.root / "extra-worker"
        extra_bin.write_text("#!/bin/sh\nexit 0\n")
        extra_bin.chmod(0o700)
        extra_path = str(extra_bin.resolve())
        with LocalPanel(0) as server:
            server.adapter.scenario("unattributed")
            state = server.panel.state()
            self.assertTrue(any(u["processPath"] == "/opt/homebrew/bin/codex-helper" for u in state["unattributed"]))
            server.action("/api/tracked-apps", {"action": "add-path", "app": "Codex", "path": extra_path})
            res = server.action("/api/tracked-apps", {"action": "add", "kind": "cli", "path": str(cli_bin)})
            cli_id = next(item["id"] for item in res["profiles"]["items"] if item["id"].startswith("cli:"))
            self.assertIn(extra_path, server.profiles["Codex"]["paths"])
        with LocalPanel(0) as reopened:
            self.assertIn(cli_id, reopened.profiles)
            self.assertIn(extra_path, reopened.profiles["Codex"]["extraPaths"])

    def test_unix_socket_controller_and_probe_suggestions(self):
        controller = FakeController()
        controller.secret = ""
        self.addCleanup(controller.close)
        sock_path = self.root / "mihomo.sock"

        class UnixFakeServer(ThreadingHTTPServer):
            address_family = socket.AF_UNIX

        Handler = controller.server.RequestHandlerClass
        unix_server = UnixFakeServer(str(sock_path), Handler)
        t = threading.Thread(target=unix_server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (unix_server.shutdown(), unix_server.server_close(), t.join(2)))

        adapter = RealAdapter(f"unix://{sock_path}", "", controller.groups)
        probed = adapter.probe()
        self.assertEqual(probed["kernel"]["transport"], "unix")
        self.assertTrue(probed["kernel"]["tunEnable"])
        self.assertEqual(probed["suggestions"]["Codex"], controller.groups["Codex"])
        self.assertEqual(adapter.test_delay("A"), 66)

    def test_rule_plan_includes_merge_yaml_and_override_js(self):
        cli_bin = self.root / "demo-tool"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        with LocalPanel(0) as server:
            server.action("/api/tracked-apps", {"action": "add", "kind": "cli", "path": str(cli_bin)})
            server.action("/api/tracked-apps", {"action": "add", "app": SYSTEM_ID})
            plan = server.action("/api/rule-plan", {"nodes": ["A", "B"]})
            self.assertIn("prepend-proxy-groups:", plan["mergeYaml"])
            self.assertIn("prepend-rules:", plan["mergeYaml"])
            self.assertIn("function main(config)", plan["overrideJs"])

    def test_single_node_delay_check_updates_snapshot(self):
        with LocalPanel(0) as server:
            res = server.action("/api/test-delay", {"name": "A", "confirm": True})
            self.assertGreater(res["delay"], 0)
            a_res = next(r for r in res["state"]["resources"] if r["name"] == "A")
            self.assertEqual(a_res["lastDelay"]["ms"], res["delay"])


class V250ClashAlignmentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = patch.multiple("server", SCENE_FILE=self.root / "scenes.sqlite3",
                                  APP_FILE=self.root / "tracked.json")
        override.start()
        self.addCleanup(override.stop)

    def test_apply_with_close_old_only_closes_switched_app_connections(self):
        adapter = MockAdapter()
        panel = Panel(adapter, mock=True)
        adapter.scenario("old", "Codex")
        old_codex_id = adapter.connections[0]["id"]
        adapter.scenario("old", "Antigravity")
        old_ag_id = adapter.connections[-1]["id"]
        preview = panel.preview({"Codex": "B"}, close_old=True)
        self.assertEqual(preview["changes"][0]["activeConnections"], 1)
        state = panel.apply(preview["token"], close_old=True)
        remaining = {c["id"] for c in adapter.connections}
        self.assertNotIn(old_codex_id, remaining)
        self.assertIn(old_ag_id, remaining)
        self.assertIn("断开 1 条旧连接", state["history"][0]["detail"])

    def test_flush_cache_and_group_delay_require_confirm_and_work_live(self):
        controller = FakeController()
        self.addCleanup(controller.close)
        with LocalPanel(0) as server:
            server.action("/api/connect", {
                "endpoint": controller.endpoint,
                "secret": controller.secret,
                "groups": controller.groups,
                "confirm": True,
            })
            with self.assertRaisesRegex(ValueError, "先确认"):
                server.action("/api/flush-cache", {"kind": "fakeip"})
            res = server.action("/api/flush-cache", {"kind": "fakeip", "confirm": True})
            self.assertEqual(res["kind"], "fakeip")
            self.assertEqual(controller.flushed, ["fakeip"])
            self.assertEqual(res["state"]["kernel"]["dnsMode"], "fake-ip")

            with self.assertRaisesRegex(ValueError, "先确认"):
                server.action("/api/test-group-delay", {"group": controller.groups["Codex"]})
            g_res = server.action("/api/test-group-delay", {"group": controller.groups["Codex"], "confirm": True})
            self.assertEqual(g_res["count"], 3)
            self.assertEqual(g_res["delays"], {"A": 55, "B": 65, "C": 75})

    def test_preempted_rule_pinpointing(self):
        adapter = MockAdapter()
        panel = Panel(adapter, mock=True)
        adapter.scenario("preempted", "Codex")
        row = rows(panel.state())["Codex"]
        self.assertEqual(row["status"], "不一致")
        preempted = row["check"]["preemptedBy"]
        self.assertIsNotNone(preempted)
        self.assertEqual(preempted["index"], 1)
        self.assertEqual(preempted["rule"], "DomainSuffix")
        self.assertEqual(preempted["payload"], "api.openai.com")

    def test_rule_plan_listeners_subrules_builtins_and_wildcard_hints(self):
        apps = {
            "Codex": {"label": "Codex", "paths": ["/opt/homebrew/Cellar/codex/1.2.3/bin/codex"]},
            "Antigravity": {"label": "Antigravity", "paths": ["/Applications/Antigravity.app/Contents/MacOS/Antigravity"]},
        }
        groups = {"Codex": "Codex 专用", "Antigravity": "AG 专用"}
        plan = rule_plan(apps, groups, ["A", "B"], {
            "includeBuiltins": True,
            "lanDirect": True,
            "listenerBasePort": 17891,
        })
        parsed_groups = json.loads(plan["proxyGroups"])
        self.assertEqual(parsed_groups[0]["proxies"], ["A", "B", "DIRECT", "REJECT"])
        parsed_rules = json.loads(plan["rules"])
        self.assertTrue(any(r.startswith("SUB-RULE,(PROCESS-PATH,/opt/homebrew/Cellar/codex/1.2.3/bin/codex),sub-panel-codex") for r in parsed_rules))
        self.assertIn("192.168.0.0/16,DIRECT,no-resolve", plan["subRulesYaml"])
        self.assertIn('"port": 17891', plan["listenersYaml"])
        self.assertIn("IN-NAME,panel-codex,Codex 专用", plan["listenersYaml"])
        self.assertTrue(any("PROCESS-PATH-WILDCARD,/opt/homebrew/Cellar/codex/*/bin/codex,Codex 专用" == h for h in plan["wildcardHints"]))

    def test_in_name_attribution_and_traffic_host_breakdown(self):
        from datetime import datetime, timedelta, timezone
        adapter = MockAdapter()
        cname = listener_name("Codex")
        adapter.rules.insert(0, {"type": "InName", "payload": cname, "proxy": adapter.groups["Codex"]})
        panel = Panel(adapter, mock=True)
        adapter.connections.append({
            "id": "conn-in-name-1",
            "metadata": {"inboundName": cname, "network": "tcp", "host": "api.openai.com"},
            "start": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(),
            "chains": ["A", adapter.groups["Codex"]],
            "upload": 1200,
            "download": 4800,
            "rule": "InName",
            "rulePayload": cname,
        })
        row = rows(panel.state())["Codex"]
        self.assertEqual(row["check"]["inNameCount"], 1)
        self.assertEqual(row["status"], "一致")
        self.assertEqual(row["traffic"]["activeCount"], 1)
        self.assertEqual(row["traffic"]["uploadBytes"], 1200)
        self.assertEqual(row["traffic"]["downloadBytes"], 4800)
        self.assertEqual(row["traffic"]["topHosts"][0]["host"], "api.openai.com")


class V251FunctionalFixTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = patch.multiple("server", SCENE_FILE=self.root / "scenes.sqlite3",
                                  APP_FILE=self.root / "tracked.json")
        override.start()
        self.addCleanup(override.stop)

    def _start_panel_http(self):
        server = LocalPanel(0)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))
        return server

    def _post(self, server, path, body):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        headers = {
            "Origin": server.origin,
            "X-Panel-Request": "1",
            "Content-Type": "application/json",
        }
        try:
            conn.request("POST", path, json.dumps(body).encode("utf-8"), headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_http_custom_rules_reject_unusable_policy_before_save(self):
        import storage

        server = self._start_panel_http()
        server.subscriptions = [{"id": "sub:1", "name": "测试订阅", "url": "https://example.invalid/list"}]
        body = {"action": "add", "type": "DOMAIN", "payload": "example.org"}
        for policy in ("订阅节点 01", "测试订阅", "", None, False):
            with self.subTest(policy=policy):
                status, reply = self._post(server, "/api/custom-rules", {**body, "policy": policy, "enabled": False})
                self.assertEqual(status, 400)
                self.assertIn("策略", reply["error"])
        self.assertFalse(server.custom_rules)
        self.assertFalse(storage.custom_rules_file_for(self.root / "tracked.json").exists())

    def test_http_nettest_validation_and_origin(self):
        server = self._start_panel_http()
        for path, body in (("/api/nettest/ip", {"channel": 1}),
                           ("/api/nettest/lookup", {"ip": "999.0.0.1"}),
                           ("/api/nettest/sites", {"sites": []})):
            status, result = self._post(server, path, body)
            self.assertEqual(status, 400)
            self.assertTrue(result["error"])
        self.assertEqual(self._post(server, "/api/nettest/ip", {})[0], 200)
        for headers in ({"Origin": server.origin},
                        {"Origin": "https://example.invalid", "X-Panel-Request": "1"}):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
            try:
                conn.request("POST", "/api/nettest/ip", "{}", {**headers, "Content-Type": "application/json"})
                self.assertEqual(conn.getresponse().status, 403)
            finally:
                conn.close()

    def test_http_post_routes_for_group_delay_and_flush_cache(self):
        controller = FakeController()
        self.addCleanup(controller.close)
        server = self._start_panel_http()
        status, _ = self._post(server, "/api/connect", {
            "endpoint": controller.endpoint,
            "secret": controller.secret,
            "groups": controller.groups,
            "confirm": True,
        })
        self.assertEqual(status, 200)

        status, body = self._post(server, "/api/test-group-delay", {"group": controller.groups["Codex"]})
        self.assertEqual(status, 409)
        self.assertIn("确认", body["error"])
        status, body = self._post(server, "/api/test-group-delay", {
            "group": controller.groups["Codex"], "confirm": True,
        })
        self.assertEqual(status, 200)
        self.assertEqual(body["delays"], {"A": 55, "B": 65, "C": 75})

        status, body = self._post(server, "/api/flush-cache", {"kind": "fakeip"})
        self.assertEqual(status, 409)
        status, body = self._post(server, "/api/flush-cache", {"kind": "fakeip", "confirm": True})
        self.assertEqual(status, 200)
        self.assertEqual(controller.flushed, ["fakeip"])

    def test_lan_direct_sub_rule_remains_compatible_with_bindings_for(self):
        apps = {"Codex": {"label": "Codex", "paths": ["/Applications/Codex.app/Contents/MacOS/Codex"]}}
        groups = {"Codex": "Codex 专用"}
        plan = rule_plan(apps, groups, ["A", "B"], {"lanDirect": True})
        self.assertIn("MATCH,PASS", plan["subRulesYaml"])
        parsed_rules = json.loads(plan["rules"])
        self.assertEqual(parsed_rules[0], "SUB-RULE,(PROCESS-PATH,/Applications/Codex.app/Contents/MacOS/Codex),sub-panel-codex")
        self.assertEqual(parsed_rules[1], "PROCESS-PATH,/Applications/Codex.app/Contents/MacOS/Codex,Codex 专用")
        mihomo_rules = []
        for raw in parsed_rules:
            kind, payload, target = raw.split(",", 2)
            rtype = "SubRule" if kind == "SUB-RULE" else "ProcessPath"
            mihomo_rules.append({"type": rtype, "payload": payload, "proxy": target})
        proxies = {"Codex 专用": {"type": "Selector", "all": ["A", "B"], "now": "A"}}
        result = bindings_for(groups, proxies, mihomo_rules, "rule", apps)
        self.assertTrue(result["Codex"]["valid"])

    def test_listeners_included_in_merge_yaml_and_override_js(self):
        apps = {"Codex": {"label": "Codex", "paths": ["/Applications/Codex.app/Contents/MacOS/Codex"]}}
        groups = {"Codex": "Codex 专用"}
        plan = rule_plan(apps, groups, ["A"], {"listenerBasePort": 17891})
        self.assertIn("listeners:", plan["mergeYaml"])
        self.assertIn("IN-NAME,panel-codex,Codex 专用", plan["mergeYaml"])
        self.assertIn("const listeners =", plan["overrideJs"])
        self.assertIn("IN-NAME,panel-codex,Codex 专用", plan["overrideJs"])

    def test_live_mode_allows_mounting_unattributed_and_adding_cli(self):
        controller = FakeController()
        self.addCleanup(controller.close)
        cli_bin = self.root / "live-helper"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        extra_bin = self.root / "codex-sub"
        extra_bin.write_text("#!/bin/sh\nexit 0\n")
        extra_bin.chmod(0o700)
        extra_path = str(extra_bin.resolve())
        with LocalPanel(0) as server:
            server.action("/api/connect", {
                "endpoint": controller.endpoint,
                "secret": controller.secret,
                "groups": controller.groups,
                "confirm": True,
            })
            self.assertFalse(server.panel.mock)
            res = server.action("/api/tracked-apps", {"action": "add-path", "app": "Codex", "path": extra_path})
            self.assertFalse(res["profiles"]["mock"])
            self.assertFalse(res["state"]["mock"])
            self.assertIn(extra_path, server.profiles["Codex"]["paths"])
            res = server.action("/api/tracked-apps", {"action": "add", "kind": "cli", "path": str(cli_bin)})
            self.assertFalse(res["profiles"]["mock"])
            res = server.action("/api/tracked-apps", {"action": "remove-path", "app": "Codex", "path": extra_path})
            self.assertNotIn(extra_path, server.profiles["Codex"]["paths"])

    def test_reconnect_remembers_endpoint_and_groups_without_saving_secret(self):
        controller = FakeController()
        self.addCleanup(controller.close)
        controller.proxies["Custom Codex"] = dict(controller.proxies[controller.groups["Codex"]], name="Custom Codex")
        for rule in controller.rules:
            if rule.get("proxy") == controller.groups["Codex"]:
                rule["proxy"] = "Custom Codex"
        custom_groups = {**controller.groups, "Codex": "Custom Codex"}
        with LocalPanel(0) as server:
            server.action("/api/connect", {
                "endpoint": controller.endpoint,
                "secret": controller.secret,
                "groups": custom_groups,
                "confirm": True,
            })
        with LocalPanel(0) as reopened:
            self.assertTrue(reopened.panel.mock)
            plist = reopened.profile_list()
            self.assertEqual(plist["endpoint"], controller.endpoint)
            self.assertEqual(reopened.profiles["Codex"]["group"], "Custom Codex")
        settings_text = (self.root / ".panel-settings.json").read_text(encoding="utf-8")
        tracked_text = (self.root / "tracked.json").read_text(encoding="utf-8")
        self.assertNotIn(controller.secret, settings_text)
        self.assertNotIn(controller.secret, tracked_text)


class _LoopbackTarget:
    """Tiny local HTTP server & slow socket target for proxy forwarding tests."""

    def __init__(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                outer.requests.append((self.path, dict(self.headers)))
                if self.path == "/hold":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(b"held")
                    self.wfile.flush()
                    try:
                        while self.rfile.read(1):
                            pass
                    except OSError:
                        pass
                    return
                body = ("echo:" + self.path).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)


class _FakeAuthHTTPProxy:
    """Loopback HTTP proxy requiring Basic auth, supporting CONNECT and absolute-URI GET."""

    def __init__(self, username, password):
        import base64
        self.expected_auth = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        self.calls = []
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        self._sock.close()
        self._thread.join(2)

    def _serve(self):
        while not self._stop.is_set():
            try:
                client, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client):
        import select
        upstream = None
        try:
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = client.recv(4096)
                if not chunk:
                    return
                buf.extend(chunk)
            idx = buf.index(b"\r\n\r\n") + 4
            head = bytes(buf[:idx]).decode("latin1")
            extra = bytes(buf[idx:])
            lines = head.split("\r\n")
            method, target, version = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            if headers.get("proxy-authorization") != self.expected_auth:
                client.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\nConnection: close\r\n\r\n")
                return
            self.calls.append((method, target))
            if method == "CONNECT":
                host, p = target.rsplit(":", 1)
                upstream = socket.create_connection((host, int(p)), timeout=5)
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                parsed = urlsplit(target)
                upstream = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=5)
                rel = parsed.path or "/"
                if parsed.query:
                    rel += "?" + parsed.query
                upstream.sendall(f"{method} {rel} {version}\r\nHost: {parsed.netloc}\r\nConnection: close\r\n\r\n".encode())
            if extra:
                upstream.sendall(extra)
            socks = [client, upstream]
            while socks:
                r, _, _ = select.select(socks, [], [], 0.2)
                if self._stop.is_set():
                    break
                for src in r:
                    dst = upstream if src is client else client
                    data = src.recv(16384)
                    if not data:
                        socks.remove(src)
                        try:
                            dst.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        continue
                    dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (upstream, client):
                if s:
                    try:
                        s.close()
                    except OSError:
                        pass


class _FakeAuthSOCKS5Proxy:
    """Loopback SOCKS5 proxy requiring username/password auth and resolving domain aliases."""

    def __init__(self, username, password, domain_map=None):
        self.username = username
        self.password = password
        self.domain_map = domain_map or {}
        self.calls = []
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        self._sock.close()
        self._thread.join(2)

    def _serve(self):
        while not self._stop.is_set():
            try:
                client, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _recv_n(self, sock, n):
        buf = bytearray()
        while len(buf) < n:
            c = sock.recv(n - len(buf))
            if not c:
                raise OSError()
            buf.extend(c)
        return bytes(buf)

    def _handle(self, client):
        import select, struct
        upstream = None
        try:
            ver, nmethods = self._recv_n(client, 2)
            methods = self._recv_n(client, nmethods)
            if ver != 5 or 2 not in methods:
                client.sendall(b"\x05\xff")
                return
            client.sendall(b"\x05\x02")
            aver, ulen = self._recv_n(client, 2)
            user = self._recv_n(client, ulen).decode()
            plen = self._recv_n(client, 1)[0]
            pwd = self._recv_n(client, plen).decode()
            if aver != 1 or user != self.username or pwd != self.password:
                client.sendall(b"\x01\x01")
                return
            client.sendall(b"\x01\x00")
            _, cmd, _, atyp = self._recv_n(client, 4)
            if cmd != 1:
                return
            if atyp == 1:
                host = socket.inet_ntop(socket.AF_INET, self._recv_n(client, 4))
            elif atyp == 3:
                dlen = self._recv_n(client, 1)[0]
                host = self._recv_n(client, dlen).decode()
            else:
                host = socket.inet_ntop(socket.AF_INET6, self._recv_n(client, 16))
            port = struct.unpack("!H", self._recv_n(client, 2))[0]
            self.calls.append((atyp, host, port))
            dial_host = self.domain_map.get(host, host)
            upstream = socket.create_connection((dial_host, port), timeout=5)
            client.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            socks = [client, upstream]
            while socks:
                r, _, _ = select.select(socks, [], [], 0.2)
                if self._stop.is_set():
                    break
                for src in r:
                    dst = upstream if src is client else client
                    data = src.recv(16384)
                    if not data:
                        socks.remove(src)
                        try:
                            dst.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        continue
                    dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (upstream, client):
                if s:
                    try:
                        s.close()
                    except OSError:
                        pass


class DirectForwardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = patch.multiple("server", SCENE_FILE=self.root / "scenes.sqlite3",
                                  APP_FILE=self.root / "tracked.json")
        override.start()
        self.addCleanup(override.stop)

    def test_matches_bypass_rules(self):
        rules = ["localhost", "127.0.0.1", "10.0.0.0/8", "*.internal.test", ".corp.local", "<local>", "192.168.*"]
        self.assertEqual(matches_bypass("localhost:8080", rules), "localhost")
        self.assertEqual(matches_bypass("10.24.1.5", rules), "10.0.0.0/8")
        self.assertEqual(matches_bypass("internal.test", rules), "*.internal.test")
        self.assertEqual(matches_bypass("api.internal.test", rules), "*.internal.test")
        self.assertEqual(matches_bypass("git.corp.local", rules), ".corp.local")
        self.assertEqual(matches_bypass("intranet", rules), "<local>")
        self.assertEqual(matches_bypass("192.168.5.9", rules), "192.168.*")
        self.assertEqual(matches_bypass("example.com", rules), "")

    def test_http_connect_plain_http_socks5_bypass_and_hot_switch(self):
        target = _LoopbackTarget()
        self.addCleanup(target.close)
        http_up = _FakeAuthHTTPProxy("alice", "secret-pw")
        self.addCleanup(http_up.close)
        socks_up = _FakeAuthSOCKS5Proxy("bob", "socks-pw", domain_map={"remote.test": "127.0.0.1"})
        self.addCleanup(socks_up.close)

        creds = MemoryCredentialStore()
        s1 = clean_server({
            "name": "S-HTTP", "scheme": "http", "host": "127.0.0.1", "port": http_up.port,
            "username": "alice", "bypass": ["localhost"],
        })
        s2 = clean_server({
            "name": "S-SOCKS", "scheme": "socks5", "host": "127.0.0.1", "port": socks_up.port,
            "username": "bob", "proxyDns": True, "bypass": ["127.0.0.1"],
        })
        creds.set(s1["id"], "secret-pw")
        creds.set(s2["id"], "socks-pw")

        adapter = DirectAdapter([s1, s2], creds, probe_target=("127.0.0.1", target.port))
        self.addCleanup(adapter.close)
        panel = Panel(adapter, mock=False)
        initial = panel.state()
        self.assertEqual(initial["kernel"]["transport"], "direct")
        listen_port = initial["direct"]["listeners"]["Codex"]["port"]

        # 1) Plain HTTP proxy request through S-HTTP
        conn = http.client.HTTPConnection("127.0.0.1", listen_port, timeout=3)
        conn.request("GET", f"http://127.0.0.1:{target.port}/plain")
        resp = conn.getresponse()
        self.assertEqual(resp.read(), b"echo:/plain")
        conn.close()
        self.assertTrue(any(m == "GET" and "/plain" in t for m, t in http_up.calls))

        # 2) HTTP CONNECT tunnel through S-HTTP
        tunnel = socket.create_connection(("127.0.0.1", listen_port), timeout=3)
        tunnel.sendall(f"CONNECT 127.0.0.1:{target.port} HTTP/1.1\r\nHost: 127.0.0.1:{target.port}\r\n\r\n".encode())
        self.assertIn(b"200 Connection Established", tunnel.recv(4096))
        tunnel.sendall(f"GET /tunnel HTTP/1.1\r\nHost: 127.0.0.1:{target.port}\r\nConnection: close\r\n\r\n".encode())
        raw = b""
        while True:
            chunk = tunnel.recv(4096)
            if not chunk:
                break
            raw += chunk
        tunnel.close()
        self.assertIn(b"echo:/tunnel", raw)
        self.assertTrue(any(m == "CONNECT" for m, _ in http_up.calls))

        row = rows(panel.state())["Codex"]
        self.assertEqual((row["node"], row["status"]), ("S-HTTP", "一致"))

        # 3) Bypass rule matches `localhost` and dials target directly while staying "一致"
        before_proxy_calls = len(http_up.calls)
        bypass_conn = http.client.HTTPConnection("127.0.0.1", listen_port, timeout=3)
        bypass_conn.request("GET", f"http://localhost:{target.port}/bypassed")
        self.assertEqual(bypass_conn.getresponse().read(), b"echo:/bypassed")
        bypass_conn.close()
        self.assertEqual(len(http_up.calls), before_proxy_calls)
        row = rows(panel.state())["Codex"]
        self.assertEqual((row["node"], row["status"]), ("DIRECT", "一致"))
        self.assertIn("不代理", row["evidence"]["note"])

        # 4) Hot-switch to S-SOCKS without restarting listener, connect via SOCKS5 inbound with remote DNS
        preview = panel.preview({"Codex": "S-SOCKS"})
        panel.apply(preview["token"])
        s5 = socket.create_connection(("127.0.0.1", listen_port), timeout=3)
        s5.sendall(b"\x05\x01\x00")
        self.assertEqual(s5.recv(2), b"\x05\x00")
        domain = b"remote.test"
        import struct
        s5.sendall(bytes([5, 1, 0, 3, len(domain)]) + domain + struct.pack("!H", target.port))
        reply = s5.recv(10)
        self.assertEqual(reply[:2], b"\x05\x00")
        s5.sendall(b"GET /via-socks HTTP/1.1\r\nHost: remote.test\r\nConnection: close\r\n\r\n")
        s5_raw = b""
        while True:
            chunk = s5.recv(4096)
            if not chunk:
                break
            s5_raw += chunk
        s5.close()
        self.assertIn(b"echo:/via-socks", s5_raw)
        self.assertIn((3, "remote.test", target.port), socks_up.calls)
        row = rows(panel.state())["Codex"]
        self.assertEqual((row["node"], row["status"]), ("S-SOCKS", "一致"))

        # 5) Delay checks against real loopback upstreams
        self.assertGreater(panel.test_delay("S-HTTP")["delay"], 0)
        self.assertGreater(panel.test_delay("S-SOCKS")["delay"], 0)

        # 6) REJECT blocks connections and records REJECT evidence
        panel.apply(panel.preview({"Codex": "REJECT"})["token"])
        rej = http.client.HTTPConnection("127.0.0.1", listen_port, timeout=3)
        rej.request("GET", f"http://127.0.0.1:{target.port}/blocked")
        self.assertEqual(rej.getresponse().status, 403)
        rej.close()
        row = rows(panel.state())["Codex"]
        self.assertEqual((row["node"], row["status"]), ("REJECT", "一致"))

    def test_active_connection_and_close_old_connections(self):
        target = _LoopbackTarget()
        self.addCleanup(target.close)
        creds = MemoryCredentialStore()
        adapter = DirectAdapter([], creds, selections={"Codex": "DIRECT"})
        self.addCleanup(adapter.close)
        panel = Panel(adapter, mock=False)
        port = panel.state()["direct"]["listeners"]["Codex"]["port"]

        held = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.addCleanup(held.close)
        held.sendall(f"CONNECT 127.0.0.1:{target.port} HTTP/1.1\r\nHost: 127.0.0.1:{target.port}\r\n\r\n".encode())
        self.assertIn(b"200 Connection Established", held.recv(4096))
        held.sendall(f"GET /hold HTTP/1.1\r\nHost: 127.0.0.1:{target.port}\r\n\r\n".encode())
        buf = b""
        while b"held" not in buf:
            chunk = held.recv(4096)
            if not chunk:
                break
            buf += chunk
        self.assertIn(b"held", buf)

        mid = rows(panel.state())["Codex"]
        self.assertEqual(mid["traffic"]["activeCount"], 1)
        preview = panel.preview({"Codex": "REJECT"}, close_old=True)
        after = rows(panel.apply(preview["token"], close_old=True))["Codex"]
        self.assertEqual(after["traffic"]["activeCount"], 0)
        self.assertEqual(held.recv(1024), b"")

    def test_http_api_direct_servers_connect_and_persistence_without_plaintext_secret(self):
        creds = MemoryCredentialStore()
        server = LocalPanel(0, credential_store=creds)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(2)))

        def call(method, path, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            headers = {"Origin": server.origin, "X-Panel-Request": "1", "Content-Type": "application/json"}
            try:
                conn.request(method, path, json.dumps(body).encode() if body is not None else None, headers)
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read().decode())
            finally:
                conn.close()

        st, res = call("POST", "/api/direct-servers", {
            "action": "add", "name": "MyServer", "scheme": "socks5",
            "host": "proxy.example.com", "port": 1080,
            "username": "u1", "password": "top-secret-password",
            "proxyDns": True, "bypass": "127.0.0.1\n*.lan",
        })
        self.assertEqual(st, 200)
        self.assertEqual(len(res["servers"]), 1)
        self.assertTrue(res["servers"][0]["hasPassword"])
        self.assertNotIn("top-secret-password", json.dumps(res))
        raw_disk = (self.root / ".direct-proxies.json").read_text(encoding="utf-8")
        self.assertNotIn("top-secret-password", raw_disk)

        # Direct connect requires confirm gate
        st, _ = call("POST", "/api/direct-connect", {})
        self.assertEqual(st, 409)
        st, state = call("POST", "/api/direct-connect", {"confirm": True})
        self.assertEqual(st, 200)
        self.assertEqual(state["kernel"]["transport"], "direct")
        self.assertTrue(state["direct"]["active"])

        # Can track a new CLI binary while in direct mode
        cli_bin = self.root / "my-cli"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        st, tracked = call("POST", "/api/tracked-apps", {"action": "add", "kind": "cli", "path": str(cli_bin)})
        self.assertEqual(st, 200)
        self.assertTrue(tracked["state"]["direct"]["active"])
        self.assertEqual(len(tracked["state"]["direct"]["listeners"]), 3)

        # Switching back to demo mode requires confirmation and stops listeners
        st_unconfirmed, _ = call("POST", "/api/demo", {})
        self.assertEqual(st_unconfirmed, 409)
        st, demo_state = call("POST", "/api/demo", {"confirm": True, "source": tracked["state"]["trafficSource"]})
        self.assertEqual(st, 200)
        self.assertTrue(demo_state["mock"])
        self.assertIsNone(demo_state["direct"])

        # Reopening restores server definitions & password presence from credential store
        with LocalPanel(0, credential_store=creds) as reopened:
            listed = reopened.direct_server_list()
            self.assertEqual(listed["servers"][0]["name"], "MyServer")
            self.assertTrue(listed["servers"][0]["hasPassword"])


class V261HardeningTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = patch.multiple("server", SCENE_FILE=self.root / "scenes.sqlite3",
                                  APP_FILE=self.root / "tracked.json")
        override.start()
        self.addCleanup(override.stop)

    def test_mac_keychain_negative_cache_and_stderr_failure(self):
        from credentials import MacKeychainStore
        store = MacKeychainStore()
        not_found = subprocess.CompletedProcess(args=[], returncode=44, stdout="", stderr="")
        with patch("credentials.subprocess.run", return_value=not_found) as mocked:
            self.assertEqual(store.get("srv:0011223344556677"), "")
            self.assertEqual(store.get("srv:0011223344556677"), "")
            self.assertEqual(mocked.call_count, 1)

        transient = subprocess.CompletedProcess(args=[], returncode=36, stdout="", stderr="locked")
        with patch("credentials.subprocess.run", return_value=transient) as mocked:
            self.assertEqual(store.get("srv:8899aabbccddeeff"), "")
            self.assertEqual(store.get("srv:8899aabbccddeeff"), "")
            self.assertEqual(mocked.call_count, 2)

        silent_fail = subprocess.CompletedProcess(args=[], returncode=0, stdout="",
                                                  stderr="security: SecKeychainItemCreateFromContent: User interaction is not allowed.")
        with patch("credentials.subprocess.run", return_value=silent_fail):
            with self.assertRaisesRegex(ValueError, "钥匙串"):
                store.set("srv:0011223344556677", "pw")

    def test_direct_target_validation_blocks_crlf_and_invalid_port(self):
        from direct_proxy import _validate_target
        self.assertEqual(_validate_target("example.com", 443), ("example.com", 443))
        self.assertEqual(_validate_target("::1", 8080), ("::1", 8080))
        for bad_host, bad_port in (
            ("evil.com\r\nProxy-Authorization: x", 80),
            ("bad host", 443),
            ("example.com", 0),
            ("example.com", 70000),
            ("", 443),
        ):
            with self.subTest(host=bad_host, port=bad_port), self.assertRaises(ValueError):
                _validate_target(bad_host, bad_port)

    def test_direct_profile_mutations_preserve_other_app_ports(self):
        cli_bin = self.root / "direct-cli"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        extra_bin = self.root / "direct-extra"
        extra_bin.write_text("#!/bin/sh\nexit 0\n")
        extra_bin.chmod(0o700)
        creds = MemoryCredentialStore()
        with LocalPanel(0, credential_store=creds) as server:
            initial = server.action("/api/direct-connect", {"confirm": True})
            codex_port = initial["direct"]["listeners"]["Codex"]["port"]
            ag_port = initial["direct"]["listeners"]["Antigravity"]["port"]

            added = server.action("/api/tracked-apps", {"action": "add", "kind": "cli", "path": str(cli_bin)})
            cli_id = next(item["id"] for item in added["profiles"]["items"] if item["id"].startswith("cli:"))
            self.assertEqual(added["state"]["direct"]["listeners"]["Codex"]["port"], codex_port)
            self.assertEqual(added["state"]["direct"]["listeners"]["Antigravity"]["port"], ag_port)

            sys_added = server.action("/api/tracked-apps", {"action": "add", "app": SYSTEM_ID})
            self.assertEqual(sys_added["state"]["direct"]["listeners"]["Codex"]["port"], codex_port)

            path_added = server.action("/api/tracked-apps", {"action": "add-path", "app": "Codex", "path": str(extra_bin.resolve())})
            self.assertEqual(path_added["state"]["direct"]["listeners"]["Codex"]["port"], codex_port)
            self.assertEqual(path_added["state"]["direct"]["listeners"]["Antigravity"]["port"], ag_port)

            grouped = server.action("/api/tracked-apps", {"action": "group", "app": "Codex", "group": "Codex 新组"})
            self.assertEqual(grouped["state"]["direct"]["listeners"]["Codex"]["port"], codex_port)
            self.assertEqual(grouped["state"]["direct"]["listeners"]["Antigravity"]["port"], ag_port)
            self.assertEqual(rows(grouped["state"])["Codex"]["group"], "Codex 新组")

            removed = server.action("/api/tracked-apps", {"action": "remove", "app": cli_id})
            self.assertEqual(removed["state"]["direct"]["listeners"]["Codex"]["port"], codex_port)
            self.assertEqual(removed["state"]["direct"]["listeners"]["Antigravity"]["port"], ag_port)
            self.assertNotIn(cli_id, removed["state"]["direct"]["listeners"])

    def test_switch_proxy_mode_failure_preserves_evidence_and_undo(self):
        adapter = MockAdapter()
        panel = Panel(adapter, mock=True)
        panel.apply(panel.preview({"Codex": "B"})["token"])
        adapter.scenario("match", "Codex")
        before = rows(panel.state())["Codex"]
        self.assertEqual(before["status"], "一致")
        with self.assertRaises(AdapterError):
            panel.switch_proxy_mode("global", expected="direct")
        after_fail = panel.state()
        self.assertEqual(rows(after_fail)["Codex"]["status"], "一致")
        self.assertTrue(after_fail["canUndo"])

        switched = panel.switch_proxy_mode("global", expected="rule")
        self.assertEqual(switched["kernel"]["mode"], "global")
        self.assertFalse(switched["canUndo"])
        self.assertEqual(rows(switched)["Codex"]["status"], "未验证")

    def test_preempting_rule_detects_rule_between_main_and_helper(self):
        from datetime import datetime, timedelta, timezone
        adapter = MockAdapter()
        helper_path = "/Applications/Codex.app/Contents/Helpers/Sync.app/Contents/MacOS/Sync"
        adapter.app_specs["Codex"] = {
            **adapter.app_specs["Codex"],
            "legacy": False,
            "paths": ["/Applications/Codex.app/Contents/MacOS/Codex", helper_path],
        }
        group = adapter.groups["Codex"]
        adapter.rules = [
            {"type": "ProcessPath", "payload": "/Applications/Codex.app/Contents/MacOS/Codex", "proxy": group},
            {"type": "DomainSuffix", "payload": "helper.example.com", "proxy": "B"},
            {"type": "ProcessPath", "payload": helper_path, "proxy": group},
            {"type": "Match", "payload": "", "proxy": "B"},
        ]
        panel = Panel(adapter, mock=True)
        adapter.connections.append({
            "id": "helper-preempt-1",
            "metadata": {"process": "Sync", "processPath": helper_path, "network": "tcp", "host": "helper.example.com"},
            "start": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(),
            "chains": ["B"],
            "upload": 100,
            "download": 200,
            "rule": "DomainSuffix",
            "rulePayload": "helper.example.com",
        })
        row = rows(panel.state())["Codex"]
        self.assertEqual(row["status"], "不一致")
        preempted = row["check"]["preemptedBy"]
        self.assertIsNotNone(preempted)
        self.assertEqual(preempted["index"], 2)
        self.assertEqual(preempted["beforeIndex"], 3)

    def test_real_adapter_batch_routing_reduces_rules_fetches(self):
        controller = FakeController()
        self.addCleanup(controller.close)
        adapter = RealAdapter(controller.endpoint, controller.secret, controller.groups)
        self.addCleanup(adapter.close)
        panel = Panel(adapter, mock=False)
        preview = panel.preview({"Codex": "B", "Antigravity": "A"})
        controller.calls.clear()
        result = panel.apply(preview["token"])
        self.assertEqual(rows(result)["Codex"]["selected"], "B")
        self.assertEqual(rows(result)["Antigravity"]["selected"], "A")
        rules_gets = [path for verb, path in controller.calls if verb == "GET" and path == "/rules"]
        self.assertEqual(len(rules_gets), 2)


class V262HardeningTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        override = patch.multiple("server", SCENE_FILE=self.root / "scenes.sqlite3",
                                  APP_FILE=self.root / "tracked.json")
        override.start()
        self.addCleanup(override.stop)

    def test_direct_bypass_trailing_dot_and_ipv4_mapped_ipv6(self):
        rules = ["localhost", "127.0.0.0/8", "*.internal.test", "<local>"]
        self.assertEqual(matches_bypass("localhost.", rules), "localhost")
        self.assertEqual(matches_bypass("api.internal.test.", rules), "*.internal.test")
        self.assertEqual(matches_bypass("intranet.", rules), "<local>")
        self.assertEqual(matches_bypass("::ffff:127.0.0.1", rules), "127.0.0.0/8")

    def test_direct_host_and_port_strict_validation(self):
        from direct_proxy import _parse_host_port, _validate_target
        with self.assertRaises(ValueError):
            clean_server({"name": "BadHost", "scheme": "http", "host": "proxy.example.com:8080", "port": 8080})
        self.assertEqual(clean_server({"name": "V6", "scheme": "socks5", "host": "[::1]", "port": 1080})["host"], "::1")
        with self.assertRaises(ValueError):
            _validate_target("example.com:abc", 443)
        with self.assertRaises(ValueError):
            _parse_host_port("example.com:abc", 443)
        with self.assertRaises(ValueError):
            _parse_host_port("[::1]:notaport", 443)
        self.assertEqual(_parse_host_port("[::1]:8443", 443), ("::1", 8443))

    def test_direct_server_rename_preserves_selection_and_runtime(self):
        creds = MemoryCredentialStore()
        with LocalPanel(0, credential_store=creds) as server:
            s1 = server.action("/api/direct-servers", {
                "action": "add", "name": "Alpha", "scheme": "http", "host": "127.0.0.1", "port": 8081,
            })["servers"][0]
            server.action("/api/direct-servers", {
                "action": "add", "name": "Beta", "scheme": "http", "host": "127.0.0.1", "port": 8082,
            })
            server.action("/api/direct-connect", {"confirm": True})
            preview = server.panel.preview({"Codex": "Beta"})
            server.panel.apply(preview["token"])
            self.assertEqual(rows(server.panel.state())["Codex"]["selected"], "Beta")

            beta_id = next(item["id"] for item in server.direct_servers if item["name"] == "Beta")
            server.adapter._runtime["Beta"] = {"alive": True, "history": [{"time": "2026-01-01T00:00:00Z", "delay": 42}]}
            updated = server.action("/api/direct-servers", {
                "action": "update", "id": beta_id, "name": "Beta-Renamed",
                "scheme": "http", "host": "127.0.0.1", "port": 8082,
            })
            self.assertEqual(rows(updated["state"])["Codex"]["selected"], "Beta-Renamed")
            self.assertEqual(server.adapter._runtime["Beta-Renamed"]["history"][0]["delay"], 42)
            self.assertEqual(s1["name"], "Alpha")

    def test_direct_remove_and_readd_app_does_not_resurrect_stale_evidence(self):
        cli_bin = self.root / "readd-cli"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        creds = MemoryCredentialStore()
        with LocalPanel(0, credential_store=creds) as server:
            server.action("/api/direct-connect", {"confirm": True})
            added = server.action("/api/tracked-apps", {"action": "add", "kind": "cli", "path": str(cli_bin)})
            cli_id = next(item["id"] for item in added["profiles"]["items"] if item["id"].startswith("cli:"))
            group = rows(added["state"])[cli_id]["group"]
            from datetime import datetime, timedelta, timezone
            server.panel.observe_connections([{
                "id": "old-sample-1",
                "metadata": {"inboundName": listener_name(cli_id), "network": "tcp", "host": "example.com"},
                "start": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(),
                "chains": ["DIRECT", group],
                "upload": 10, "download": 20, "rule": "InName", "rulePayload": listener_name(cli_id),
            }])
            self.assertEqual(rows(server.panel.state())[cli_id]["status"], "一致")
            server.action("/api/tracked-apps", {"action": "remove", "app": cli_id})
            readded = server.action("/api/tracked-apps", {"action": "add", "kind": "cli", "path": str(cli_bin)})
            self.assertEqual(rows(readded["state"])[cli_id]["status"], "未验证")

    def test_direct_closed_adapter_rejects_late_connection_registration(self):
        creds = MemoryCredentialStore()
        adapter = DirectAdapter([], creds)
        adapter.close()
        ok = adapter._register_connection("late-1", {"upload": 0, "download": 0}, threading.Event(), None, None)
        self.assertFalse(ok)
        self.assertNotIn("late-1", adapter._active)

    def test_legacy_process_name_attribution_is_case_insensitive(self):
        from datetime import datetime, timedelta, timezone
        adapter = MockAdapter()
        group = adapter.groups["Codex"]
        adapter.rules = [
            {"type": "ProcessName", "payload": "codex", "proxy": group},
            {"type": "Match", "payload": "", "proxy": "B"},
        ]
        panel = Panel(adapter, mock=True)
        adapter.connections.append({
            "id": "case-conn-1",
            "metadata": {"process": "Codex", "processPath": "/Applications/codex.app/Contents/MacOS/Codex",
                         "network": "tcp", "host": "example.com"},
            "start": (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(),
            "chains": ["A", group], "upload": 10, "download": 20, "rule": "ProcessName", "rulePayload": "codex",
        })
        row = rows(panel.state())["Codex"]
        self.assertEqual((row["node"], row["status"]), ("A", "一致"))

    def test_delay_checks_use_lightweight_proxies_endpoint_without_rules(self):
        controller = FakeController()
        self.addCleanup(controller.close)
        adapter = RealAdapter(controller.endpoint, controller.secret, controller.groups)
        self.addCleanup(adapter.close)
        panel = Panel(adapter, mock=False)
        controller.calls.clear()
        res = panel.test_delay("A")
        self.assertEqual(res["delay"], 66)
        rules_gets = [path for verb, path in controller.calls if verb == "GET" and path == "/rules"]
        # Only the trailing self.state() fetches /rules; validation before test_delay uses /proxies only.
        self.assertEqual(len(rules_gets), 1)

    def test_storage_corrupt_profiles_and_empty_scene_db_errors_are_clean(self):
        import storage
        bad_json = self.root / "bad.json"
        bad_json.write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "损坏"):
            storage.load_profiles(bad_json)
        empty_db = self.root / "empty.sqlite3"
        empty_db.touch()
        self.assertEqual(storage.load_scenes(empty_db), [])

    def test_route_app_options_returns_available_groups_and_running_flag(self):
        controller = FakeController()
        self.addCleanup(controller.close)
        controller.proxies["FreeSelector"] = {"name": "FreeSelector", "type": "Selector", "all": ["A", "B"], "now": "A"}
        cli_bin = self.root / "opt-cli"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        with LocalPanel(0) as server:
            server.action("/api/connect", {
                "endpoint": controller.endpoint, "secret": controller.secret,
                "groups": controller.groups, "confirm": True,
            })
            opts = server.action("/api/route-app-options", {"kind": "cli", "path": str(cli_bin)})
            self.assertIn("FreeSelector", opts["availableGroups"])
            self.assertEqual(opts["groupOptions"]["FreeSelector"]["choices"], ["A", "B"])
            self.assertIsInstance(opts["running"], bool)

    def test_full_backup_export_and_import_skips_duplicates_without_secrets(self):
        cli_bin = self.root / "backup-cli"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        creds = MemoryCredentialStore()
        with LocalPanel(0, credential_store=creds) as source:
            source.action("/api/tracked-apps", {"action": "add", "kind": "cli", "path": str(cli_bin)})
            source.action("/api/direct-servers", {
                "action": "add", "name": "BackupSrv", "scheme": "socks5", "host": "127.0.0.1", "port": 1088,
                "username": "u", "password": "never-exported-password", "bypass": "localhost\n*.lan",
            })
            source.action("/api/saved-scenes", {"name": "备份情景", "choices": {"Codex": "B", "Antigravity": "A"}})
            backup = source.export_backup()

        self.assertEqual(backup["format"], "proxy-panel-backup")
        self.assertEqual(backup["version"], 2)
        self.assertNotIn("never-exported-password", json.dumps(backup, ensure_ascii=False))
        self.assertEqual(len(backup["directServers"]), 1)
        self.assertEqual(backup["directServers"][0]["name"], "BackupSrv")

        with tempfile.TemporaryDirectory() as other_dir:
            other_root = Path(other_dir)
            with patch.multiple("server", SCENE_FILE=other_root / "scenes.sqlite3",
                                APP_FILE=other_root / "tracked.json"):
                target_creds = MemoryCredentialStore()
                with LocalPanel(0, credential_store=target_creds) as target:
                    with self.assertRaisesRegex(ValueError, "确认"):
                        target.action("/api/import-backup", {"backup": backup})
                    preview = target.action("/api/preview-backup", {"backup": backup})
                    res = target.action("/api/import-backup", {"token": preview["token"], "confirm": True})
                    self.assertEqual(res["importedScenes"], 1)
                    self.assertEqual(res["importedServers"], 1)
                    self.assertEqual(res["importedApps"], 1)
                    self.assertEqual(res["skippedApps"], 2)  # Codex & Antigravity already tracked
                    # Re-importing the exact same backup skips everything cleanly
                    preview = target.action("/api/preview-backup", {"backup": backup})
                    res2 = target.action("/api/import-backup", {"token": preview["token"], "confirm": True})
                    self.assertEqual((res2["importedScenes"], res2["importedServers"], res2["importedApps"]), (0, 0, 0))
                    self.assertEqual((res2["skippedScenes"], res2["skippedServers"], res2["skippedApps"]), (1, 1, 3))

    def test_launch_app_uses_socks5_all_proxy_and_devnull_stdio(self):
        from direct_proxy import launch_app_with_proxy
        cli_bin = self.root / "launch-cli"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        spec = {"label": "launch-cli", "executable": str(cli_bin), "paths": [str(cli_bin)], "cli": True}
        with patch("direct_proxy.subprocess.Popen") as mocked_popen:
            mocked_popen.return_value.wait.return_value = 0
            res = launch_app_with_proxy(spec, 18123, ["localhost"])
            self.assertEqual(res["port"], 18123)
            _, kwargs = mocked_popen.call_args
            self.assertEqual(kwargs["env"]["ALL_PROXY"], "socks5h://127.0.0.1:18123")
            self.assertEqual(kwargs["env"]["HTTP_PROXY"], "http://127.0.0.1:18123")
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)


class V264AuditFixesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        patcher = patch.multiple("server", SCENE_FILE=self.root / "scenes.sqlite3",
                                 APP_FILE=self.root / "tracked.json")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_core_parses_rfc3339nano_timestamps(self):
        from core import _start
        samples = [
            "2026-12-08T14:07:31.123456789+08:00",
            "2026-12-08T14:07:31.1234567Z",
            "2026-12-08T14:07:31.1Z",
            "2026-12-08T14:07:31.12345+00:00",
            "2026-12-08T14:07:31Z",
        ]
        for raw in samples:
            self.assertGreater(_start({"start": raw}), 0, msg=f"Failed to parse {raw}")
        self.assertEqual(_start({"start": "2026-12-08T14:07:31"}), 0)

    def test_real_adapter_connection_pool_reuses_and_bounds_sockets(self):
        class KeepAliveHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_GET(self):
                body = (json.dumps({"proxies": {"A": {"name": "A", "type": "Shadowsocks"}}}).encode()
                        if self.path == "/proxies" else json.dumps({"providers": {}}).encode())
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class PooledServer(ThreadingHTTPServer):
            request_queue_size = 32
            daemon_threads = True

        srv = PooledServer(("127.0.0.1", 0), KeepAliveHandler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), thread.join(2)))

        adapter = RealAdapter(f"http://127.0.0.1:{srv.server_port}", "", {"Codex": "Codex 专用"})
        self.addCleanup(adapter.close)

        def fetch_once(_):
            return adapter.get_proxies()

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(fetch_once, range(32)))
        self.assertEqual(len(results), 32)
        self.assertGreater(len(adapter._pool), 0)
        self.assertLessEqual(len(adapter._pool), 16)
        self.assertEqual(len(adapter._active_conns), 0)
        adapter.close()
        self.assertEqual(len(adapter._pool), 0)
        with self.assertRaisesRegex(AdapterError, "已关闭"):
            adapter.get_proxies()

    def test_legacy_app_with_extra_paths_stays_valid_and_attributes(self):
        from adapter import bindings_for
        from desktop_apps import DEFAULT_APPS
        extra = "/opt/homebrew/bin/codex-helper"
        specs = copy.deepcopy(DEFAULT_APPS)
        specs["Codex"] = {**specs["Codex"], "paths": [extra], "extraPaths": [extra]}
        groups = {"Codex": "Codex 专用", "Antigravity": "Antigravity 专用"}
        proxies = {
            "A": {"name": "A", "type": "Shadowsocks", "udp": True},
            "Codex 专用": {"name": "Codex 专用", "type": "Selector", "all": ["A"], "now": "A"},
            "Antigravity 专用": {"name": "Antigravity 专用", "type": "Selector", "all": ["A"], "now": "A"},
        }
        rules = [
            {"type": "ProcessPath", "payload": extra, "proxy": "Codex 专用"},
            {"type": "ProcessPath", "payload": "/Applications/Antigravity.app/Contents/MacOS/Antigravity",
             "proxy": "Antigravity 专用"},
        ]
        bindings = bindings_for(groups, proxies, rules, "rule", specs)
        self.assertTrue(bindings["Codex"]["valid"], bindings["Codex"])
        self.assertIn(extra, bindings["Codex"]["recognizedPaths"])

    def test_non_dict_rule_extra_does_not_crash_or_wipe_rules(self):
        from adapter import bindings_for
        from core import _preempting_rule
        groups = {"Codex": "Codex 专用"}
        proxies = {
            "A": {"name": "A", "type": "Shadowsocks"},
            "B": {"name": "B", "type": "Shadowsocks"},
            "Codex 专用": {"name": "Codex 专用", "type": "Selector", "all": ["A", "B"], "now": "A"},
        }
        rules = [
            {"type": "Domain", "payload": "example.com", "proxy": "B", "extra": "unexpected-str"},
            {"type": "ProcessPath", "payload": "/Applications/Codex.app/Contents/MacOS/Codex",
             "proxy": "Codex 专用", "extra": None},
        ]
        bindings = bindings_for(groups, proxies, rules, "rule", {"Codex": copy.deepcopy(DEFAULT_APPS["Codex"])})
        self.assertTrue(bindings["Codex"]["valid"])
        hit = _preempting_rule({"rules": rules}, "Codex 专用", 2,
                               {"rule": "Domain", "rulePayload": "example.com", "chains": ["B"]}, 2)
        self.assertIsNotNone(hit)
        self.assertEqual(hit["index"], 1)

    def test_udp_reason_supports_group_and_direct_fallback(self):
        from core import _udp_reason
        snapshot = {
            "proxies": {
                "A": {"name": "A", "type": "Shadowsocks", "udp": False},
                "B": {"name": "B", "type": "Shadowsocks", "udp": True},
                "DIRECT": {"name": "DIRECT", "type": "Direct"},
                "Codex 专用": {"name": "Codex 专用", "type": "Selector", "all": ["A", "B"], "now": "A"},
                "PP-System": {"name": "PP-System", "type": "Selector", "all": ["B", "DIRECT"], "now": "B"},
            },
            "rules": [
                {"type": "ProcessName", "payload": "codex", "proxy": "Codex 专用"},
                {"type": "Match", "payload": "", "proxy": "PP-System"},
            ],
        }
        rec = {"network": "udp", "process": "Codex", "processPath": "", "rule": "Match",
               "rulePayload": "", "chains": ["B", "PP-System"]}
        self.assertEqual(_udp_reason(snapshot, "Codex 专用", "A", rec, "B"), "UDP 命中后续规则")
        rec_direct = {**rec, "chains": ["DIRECT", "PP-System"]}
        self.assertEqual(_udp_reason(snapshot, "Codex 专用", "A", rec_direct, "DIRECT"), "UDP 命中后续规则")

    def test_rule_plan_preserves_lan_for_parentheses_path_and_valid_listeners_yaml(self):
        apps = {
            "mac:beta": {
                "label": "App (Beta)",
                "paths": ["/Applications/App (Beta).app/Contents/MacOS/App"],
            }
        }
        plan = rule_plan(apps, {"mac:beta": "Beta 组"}, ["US"],
                         options={"lanDirect": True, "listenerBasePort": 18200})
        rules = json.loads(plan["rules"])
        self.assertTrue(rules[0].startswith("SUB-RULE,(PROCESS-PATH-REGEX,"))
        self.assertIn(r"\x28Beta\x29", rules[0])
        self.assertEqual(rules[1], "PROCESS-PATH,/Applications/App (Beta).app/Contents/MacOS/App,Beta 组")
        self.assertIn("\nrules:\n  - \"IN-NAME,", plan["listenersYaml"])

    def test_direct_proxy_http_ipv6_upgrade_idn_bypass_and_port_zero(self):
        from direct_proxy import (_ascii_host, _build_direct_http_request,
                                  _validate_target, matches_bypass)
        req = _build_direct_http_request("GET", "http://[::1]/path", "HTTP/1.1", b"", "::1", 80)
        self.assertIn(b"Host: [::1]\r\n", req)
        self.assertIn(b"Connection: close\r\n", req)
        ws_req = _build_direct_http_request("GET", "http://example.com/ws", "HTTP/1.1",
                                            b"Host: example.com\r\nUpgrade: websocket\r\nConnection: Upgrade",
                                            "example.com", 80)
        self.assertIn(b"Connection: Upgrade\r\n", ws_req)
        self.assertEqual(_ascii_host("例子.测试"), "xn--fsqu00a.xn--0zwm56d")
        with self.assertRaises(ValueError):
            _validate_target("fe80::1%en0", 443)
        self.assertEqual(matches_bypass("localhost", ["localhost."]), "localhost.")
        self.assertEqual(matches_bypass("::1", ["[::1]"]), "[::1]")

    def test_full_backup_rejects_malformed_paths_and_duplicate_paths_and_sqlite_mode(self):
        import stat
        import storage
        bad_backup = {
            "format": "proxy-panel-backup",
            "version": 1,
            "scenes": [],
            "trackedApps": {
                "cli:111111111111111111111111": {
                    "label": "Bad", "bundle": "", "executable": "/tmp/../etc/passwd", "group": "Bad组"
                }
            },
            "directServers": [],
        }
        with self.assertRaises(ValueError):
            storage.parse_full_backup(bad_backup)

        cli_bin = self.root / "dup-cli"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o700)
        dup_path = str(cli_bin.resolve())
        dup_backup = {
            "format": "proxy-panel-backup",
            "version": 1,
            "scenes": [],
            "trackedApps": {
                "Codex": {"label": "Codex", "bundle": "", "group": "G1", "extraPaths": [dup_path]},
                "Antigravity": {"label": "Antigravity", "bundle": "", "group": "G2", "extraPaths": [dup_path]},
            },
            "directServers": [],
        }
        with self.assertRaisesRegex(ValueError, "共享了同一进程路径"):
            storage.parse_full_backup(dup_backup)

        db_path = self.root / "private-scenes.sqlite3"
        storage.insert_scene(db_path, "私密情景", {"Codex": "A"})
        mode = stat.S_IMODE(db_path.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_server_security_headers_and_cookie_parsing_resilience(self):
        token = "desktop-secret-token-123456"
        with LocalPanel(0, desktop_session=token, credential_store=MemoryCredentialStore()) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                try:
                    # Pair first
                    conn.request("GET", "/", headers={"Host": server.authority, "X-Panel-Desktop": token})
                    resp = conn.getresponse()
                    resp.read()
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.getheader("Cross-Origin-Resource-Policy"), "same-origin")
                    # Send sibling malformed cookie alongside valid desktop cookie
                    cookie_header = f'bad[key]=1; {server.desktop_cookie}={token}; other="x"'
                    conn.request("GET", "/api/state", headers={"Host": server.authority, "Cookie": cookie_header})
                    resp2 = conn.getresponse()
                    resp2.read()
                    self.assertEqual(resp2.status, 200)
                    self.assertIn("script-src 'none'", resp2.getheader("Content-Security-Policy") or "")
                    # Cross-site Sec-Fetch-Site should be rejected on /api/*
                    conn.request("GET", "/api/state", headers={
                        "Host": server.authority, "Cookie": cookie_header, "Sec-Fetch-Site": "cross-site",
                    })
                    resp3 = conn.getresponse()
                    resp3.read()
                    self.assertEqual(resp3.status, 403)
                finally:
                    conn.close()
            finally:
                server.shutdown()
                thread.join()


class V300EmbeddedMihomoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = patch.multiple(
            "server",
            SCENE_FILE=self.root / "scenes.sqlite3",
            APP_FILE=self.root / "tracked.json",
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_generated_groups_block_first_on_old_kernel_even_if_defaults_ignored(self):
        from mihomo_config import build_runtime_config, AUTO_GROUP_NAME, FALLBACK_GROUP_NAME
        app = {"Codex": {"group": "App"}}
        selections = {"Codex": "A", SYSTEM_ID: "DIRECT", "GLOBAL": "REJECT"}
        source = {"id": "sub:11223344", "name": "LANE-empty-guard", "url": "https://example.invalid/list"}
        for sources in ([], [source]):
            config = build_runtime_config(app, sources, [], options={"selections": selections})
            self.assertFalse(config["profile"]["store-selected"])
            groups = {g["name"]: g for g in config["proxy-groups"]}
            for name, key in (("App", "Codex"), ("PP-System", SYSTEM_ID), ("GLOBAL", "GLOBAL")):
                group = groups[name]
                self.assertEqual(group["default-selected"], selections[key])
                self.assertEqual(group["proxies"][0], "REJECT")
                self.assertIn("DIRECT", group["proxies"])
            if sources:
                self.assertEqual(groups["App"]["use"], [source["name"]])
                for group in (AUTO_GROUP_NAME, FALLBACK_GROUP_NAME):
                    real, guard = groups[group]["use"]
                    self.assertEqual(real, source["name"])
                    self.assertEqual(config["proxy-providers"][guard],
                                     {"type": "inline", "payload": [{"name": "REJECT", "type": "reject"}]})

    def test_missing_app_choice_survives_unrelated_apply_undo_and_reload(self):
        fake = FakeController()
        self.addCleanup(fake.close)
        fake.secret = ""
        fake.configs["tun"]["enable"] = False
        group = fake.proxies["Codex 专用"]
        group.update(now="DIRECT", all=["REJECT", "B", "DIRECT"])
        manager = Mock()
        manager.start.return_value = manager.reload.return_value = (fake.endpoint, "user")
        manager.status.return_value = {"available": True, "active": True, "service": {}, "runner": "user"}
        srv = LocalPanel(0, embedded_manager=manager)
        self.addCleanup(srv.server_close)
        srv.embedded_options["selections"] = {"Codex": "A", "Antigravity": "B"}
        state = srv._start_embedded()
        self.assertEqual(rows(state)["Codex"]["selected"], "REJECT")
        self.assertIn("Codex", state["embedded"]["selectionWarnings"][0])
        plan = srv.panel.preview({"Antigravity": "C"})
        changed = srv.action("/api/apply", {"confirm": True, "token": plan["token"]})
        self.assertEqual(srv._load_embedded_options()["selections"], {"Codex": "A", "Antigravity": "C"})
        srv.action("/api/undo", {"confirm": True, "expected": changed["undoChanges"]})
        self.assertEqual(srv._load_embedded_options()["selections"], {"Codex": "A", "Antigravity": "B"})
        group["all"].append("A")
        state = srv._reload_embedded()
        self.assertEqual(manager.reload.call_args.kwargs["options"]["selections"]["Codex"], "A")
        self.assertEqual(rows(state)["Codex"]["selected"], "A")
        self.assertEqual(state["embedded"]["selectionWarnings"], [])
        srv.adapter.close()

    def test_restore_verifies_block_and_respects_intentional_direct_or_reject(self):
        srv = LocalPanel(0)
        self.addCleanup(srv.server_close)
        adapter = Mock(spec=RealAdapter)
        adapter.groups = {"Codex": "g"}
        info = {"type": "Selector", "all": ["REJECT", "DIRECT"], "now": "DIRECT"}
        adapter.get_proxies.return_value = {"g": info}
        adapter.get_proxy.return_value = info
        srv._restore_selections(adapter, {"Codex": "DIRECT"})
        adapter._request.assert_not_called()
        with self.assertRaisesRegex(AdapterError, "回读"):
            srv._restore_selections(adapter, {"Codex": "gone"})
        adapter._request.assert_called_once_with("/proxies/g", {"name": "REJECT"})
        info["all"] = ["DIRECT"]
        with self.assertRaisesRegex(AdapterError, "缺少阻断"):
            srv._restore_selections(adapter, {"Codex": "gone"})
        info.update(now="REJECT", all=["REJECT", "DIRECT"])
        srv._restore_selections(adapter, {"Codex": "REJECT"})
        adapter._request.assert_called_once()

    def test_impact_is_specific_expires_and_is_rechecked_before_disk_write(self):
        import server
        import storage
        srv = LocalPanel(0)
        self.addCleanup(srv.server_close)
        source = srv.manage_subscriptions({"action": "add", "name": "One",
                                           "url": "https://example.invalid/secret"})["subscriptions"][0]
        srv.embedded_options["selections"] = {"Codex": "node", "GLOBAL": "node", SYSTEM_ID: "DIRECT"}
        srv.saved_scenes = Mock(return_value=[{"name": "办公", "choices": {"Codex": "node"}}])
        request = {"action": "delete", "id": source["id"], "confirm": True}
        def prepare():
            with self.assertRaises(server.RouteImpact) as caught:
                srv.manage_subscriptions(request)
            for label in ("Codex", "全局出口", "办公"):
                self.assertIn(label, str(caught.exception))
            self.assertNotIn("secret", str(caught.exception))
            self.assertNotIn("默认出口", str(caught.exception))
            return {**request, "impactToken": caught.exception.token}
        prepared = prepare()
        with patch("server.time.monotonic", return_value=float("inf")), self.assertRaisesRegex(ValueError, "已变化"):
            srv.manage_subscriptions(prepared)
        with self.assertRaisesRegex(ValueError, "已变化"):
            srv.manage_subscriptions(prepare() | {"action": "toggle"})
        prepared = prepare()
        srv.embedded_options["selections"]["Codex"] = "DIRECT"
        with self.assertRaisesRegex(ValueError, "已变化"):
            srv.manage_subscriptions(prepared)
        self.assertEqual(storage.load_subscriptions(server.APP_FILE), srv.subscriptions)
        self.assertEqual(srv.subscriptions[0]["id"], source["id"])
        srv.embedded_options["selections"]["Codex"] = "node"
        self.assertEqual(srv.manage_subscriptions(prepare())["subscriptions"], [])

    def test_unsaved_runtime_warning_is_redacted_and_retry_persists(self):
        srv = LocalPanel(0)
        self.addCleanup(srv.server_close)
        srv.embedded_options["mode"] = "global"
        with patch.object(srv, "_write_embedded_options", side_effect=OSError("private-value")):
            srv._save_embedded_options()
            warning = srv._get_state()["embedded"]["saveError"]
            self.assertIn("尚未保存", warning)
            self.assertNotIn("private-value", warning)
            with self.assertRaisesRegex(ValueError, "尚未保存"):
                srv.action("/api/retry-save-options", {})
        self.assertTrue(srv.action("/api/retry-save-options", {})["saved"])
        self.assertEqual(srv._load_embedded_options()["mode"], "global")
        self.assertFalse(srv._get_state()["embedded"]["saveError"])

    def test_direct_missing_choice_never_moves_to_first_server(self):
        server = clean_server({"name": "Other", "host": "127.0.0.1", "port": 9999, "scheme": "http"})
        with patch.object(DirectAdapter, "_start_listeners_locked"):
            adapter = DirectAdapter([server], MemoryCredentialStore(), selections={"Codex": "Gone"})
        self.addCleanup(adapter.close)
        self.assertEqual(adapter.current_selections()["Codex"], "REJECT")
        self.assertEqual(adapter._route_decision("Codex", "g", "in", "example.invalid")[0], "REJECT")
        adapter.update_servers([], {"Codex": "DIRECT"})
        self.assertEqual(adapter._route_decision("Codex", "g", "in", "example.invalid")[0], "DIRECT")

    def test_rollback_restores_original_bytes_even_if_runtime_rollback_fails(self):
        import server
        import storage
        srv = LocalPanel(0)
        self.addCleanup(srv.server_close)
        path = storage.subscriptions_file_for(server.APP_FILE)
        before = b'{  "subscriptions" : [] }\n'
        path.write_bytes(before)
        with patch.object(srv, "embedded_active", True), patch.object(
                srv, "_reload_embedded", side_effect=AdapterError("mock")) as reload:
            with self.assertRaisesRegex(AdapterError, "未确认恢复.*内核"):
                srv.manage_subscriptions({"action": "add", "url": "https://example.invalid/a"})
            self.assertEqual(reload.call_count, 2)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(srv.subscriptions, [])

    def test_nested_global_choice_warns_about_block_and_ambiguous_origin(self):
        srv = LocalPanel(0)
        self.addCleanup(srv.server_close)
        srv.embedded_options["selections"] = {"GLOBAL": "group", "Codex": "A"}
        group = {"name": "group", "current": "REJECT", "group": True}
        state = {"kernel": {"globalProxy": {"selected": "group"}},
                 "resources": [group, {"name": "A", "providerSources": ["One", "Two"]}],
                 "apps": [{"app": "Codex", "group": "group", "valid": False}]}
        self.assertIn("已阻断", srv._selection_warnings(state)[0])
        group["current"] = "A"
        self.assertIn("无法确认实际来源", srv._selection_warnings(state)[0])

    def test_user_candidate_write_failure_keeps_old_control_socket(self):
        import mihomo_runtime as runtime
        runner = runtime.UserMihomoRunner("/fake", self.root)
        runner.ctrl_socket = str(self.root / "still-active.sock")
        with patch("os.access", return_value=True), patch.object(runner, "stop") as stop, patch.object(
                runtime, "_write_text_atomic", side_effect=OSError), patch.object(runtime.subprocess, "Popen") as start:
            with self.assertRaises(OSError):
                runner.start({"mixed-port": 17890})
            stop.assert_not_called()
            start.assert_not_called()
        self.assertEqual(runner.ctrl_socket, str(self.root / "still-active.sock"))

    def test_global_choice_survives_embedded_restart_and_missing_target(self):
        fake = FakeController()
        self.addCleanup(fake.close)
        fake.secret = ""
        fake.configs["mode"] = "global"
        manager = Mock()
        manager.start.return_value = fake.endpoint, "user"
        manager.status.return_value = {"available": True, "active": True, "service": {}}
        manager.service_status.return_value = {}
        def start():
            srv = LocalPanel(0, auto_embedded=True, embedded_manager=manager)
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.adapter.close)
            return srv
        srv = start()
        changed = srv.action("/api/global-proxy", {"confirm": True, "expected": "A",
                             "name": "C", "source": srv.panel.traffic_source})
        self.assertEqual(changed["kernel"]["globalProxy"]["selected"], "C")
        fake.proxies["GLOBAL"]["now"] = "A"
        restarted = start()
        self.assertEqual(restarted._get_state()["kernel"]["globalProxy"]["selected"], "C")
        fake.proxies["GLOBAL"].update(now="B", all=["REJECT", "A", "B", "DIRECT"])
        protected = start()
        state = protected._get_state()
        self.assertEqual(state["kernel"]["globalProxy"]["selected"], "REJECT")
        self.assertIn("全局出口", state["embedded"]["selectionWarnings"][0])
        self.assertEqual(protected._load_embedded_options()["selections"]["GLOBAL"], "C")
        fake.proxies["GLOBAL"]["all"].append("C")
        self.assertEqual(start()._get_state()["kernel"]["globalProxy"]["selected"], "C")

    def test_subscription_reload_failure_rolls_back_saved_change(self):
        import storage
        import server
        srv = LocalPanel(0)
        self.addCleanup(srv.server_close)
        srv.manage_subscriptions({"action": "add", "url": "https://example.invalid/one"})
        original = copy.deepcopy(srv.subscriptions)
        with patch.object(srv, "embedded_active", True), patch.object(
                srv, "_reload_embedded", side_effect=[AdapterError("模拟重载失败"), {}]):
            with self.assertRaisesRegex(AdapterError, "模拟重载失败"):
                srv.manage_subscriptions({"action": "delete", "id": original[0]["id"], "confirm": True})
        self.assertEqual(srv.subscriptions, original)
        self.assertEqual(storage.load_subscriptions(server.APP_FILE), original)

    def test_settings_rules_and_profiles_rollback_on_rejected_reload(self):
        import storage
        import server
        srv = LocalPanel(0)
        self.addCleanup(srv.server_close)
        profiles = copy.deepcopy(srv.profiles)
        port = srv.embedded_options["mixedPort"]
        for path, change in [
            ("/api/embedded-settings", {"mixedPort": port + 1}),
            ("/api/custom-rules", {"action": "add", "type": "DOMAIN", "payload": "demo.invalid", "policy": "DIRECT"}),
            ("/api/tracked-apps", {"action": "remove", "app": "Codex"}),
        ]:
            with self.subTest(path=path), patch.object(srv, "embedded_active", True), patch.object(
                    srv, "_reload_embedded", side_effect=[AdapterError("模拟拒绝"), {}]) as reload:
                with self.assertRaisesRegex(AdapterError, "模拟拒绝"):
                    srv.action(path, change)
                self.assertEqual(reload.call_count, 2)
                self.assertEqual(srv.embedded_options["mixedPort"], port)
                self.assertEqual(srv._load_embedded_options()["mixedPort"], port)
                self.assertEqual(srv.custom_rules, [])
                self.assertEqual(storage.load_custom_rules(server.APP_FILE), [])
                self.assertEqual(srv.load_profiles(), profiles)

    def test_embedded_declared_proxy_rule_does_not_disable_default_selector(self):
        fake = FakeController()
        self.addCleanup(fake.close)
        fake.secret = ""
        fake.groups[SYSTEM_ID] = "PP-System"
        fake.proxies["PP-System"] = {"type": "Selector", "all": ["A", "B"], "now": "A"}
        fake.rules = [{"type": "DomainSuffix", "payload": "example.org", "proxy": "PP-System"},
                      {"type": "Match", "payload": "", "proxy": "PP-System"}]
        custom = [{"type": "DOMAIN-SUFFIX", "payload": "example.org", "policy": "PROXY", "enabled": True}]
        adapter = LocalPanel._embedded_adapter(fake.endpoint, {}, custom)
        self.addCleanup(adapter.close)
        panel = Panel(adapter)
        plan = panel.preview({SYSTEM_ID: "B"})
        self.assertEqual(rows(panel.apply(plan["token"]))[SYSTEM_ID]["selected"], "B")
        self.assertEqual(rows(panel.undo())[SYSTEM_ID]["selected"], "A")
        fake.rules[0]["payload"] = "undeclared.example"
        self.assertFalse(rows(panel.state())[SYSTEM_ID]["valid"])

    def test_implicit_fallback_selector_uses_normal_binding_and_undo(self):
        fake = FakeController()
        self.addCleanup(fake.close)
        fake.secret = ""
        fake.groups[SYSTEM_ID] = "PP-System-2"
        fake.proxies["PP-System-2"] = {"type": "Selector", "all": ["A", "B"], "now": "A"}
        fake.rules = [{"type": "Match", "payload": "", "proxy": "PP-System-2"}]
        profiles = {"custom": {"label": "Example", "group": "PP-System", "paths": []}}
        adapter = LocalPanel._embedded_adapter(fake.endpoint, profiles)
        self.addCleanup(adapter.close)
        self.assertNotIn(SYSTEM_ID, profiles)
        panel = Panel(adapter)
        before = rows(panel.state())[SYSTEM_ID]
        self.assertTrue(before["valid"], before["reason"])
        plan = panel.preview({SYSTEM_ID: "B"})
        self.assertEqual(rows(panel.apply(plan["token"]))[SYSTEM_ID]["selected"], "B")
        self.assertEqual(rows(panel.undo())[SYSTEM_ID]["selected"], "A")
        fake.rules.append({"type": "Domain", "payload": "example.org", "proxy": "PP-System-2"})
        self.assertFalse(rows(panel.state())[SYSTEM_ID]["valid"])

    def test_mihomo_config_synthesizes_subscriptions_manual_and_app_rules(self):
        import mihomo_config
        from desktop_apps import SYSTEM_ID
        creds = MemoryCredentialStore()
        creds.set("srv:manual1", "s3cr3t")
        profiles = {
            "Codex": {"label": "Codex", "group": "Codex 专用", "paths": [], "legacy": True},
            "app:chrome": {
                "label": "Chrome", "group": "PP-Chrome",
                "paths": ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"],
            },
            SYSTEM_ID: {"label": "系统默认", "group": "PP-System", "paths": [], "system": True},
        }
        subs = [
            {"id": "sub:1", "name": "Airport A", "url": "https://example.com/sub.yaml", "interval": 1800, "enabled": True},
            {"id": "sub:2", "name": "Disabled Sub", "url": "https://example.com/off.yaml", "interval": 3600, "enabled": False},
        ]
        servers = [{
            "id": "srv:manual1", "name": "HK Direct", "scheme": "socks5",
            "host": "198.51.100.10", "port": 1080, "username": "alice", "hasPassword": True,
        }]
        cfg = mihomo_config.build_runtime_config(
            profiles, subs, servers, credentials=creds,
            options={"mixedPort": 17899, "mode": "rule", "tunEnabled": True, "lanDirect": True},
            ctrl_socket="/tmp/test-mihomo.sock",
        )
        self.assertEqual(cfg["mixed-port"], 17899)
        self.assertEqual(cfg["bind-address"], "127.0.0.1")
        self.assertFalse(cfg["allow-lan"])
        self.assertEqual(cfg["external-controller-unix"], "/tmp/test-mihomo.sock")
        self.assertTrue(cfg["tun"]["enable"])
        self.assertIn("Airport A", cfg["proxy-providers"])
        self.assertNotIn("Disabled Sub", cfg["proxy-providers"])
        self.assertEqual(len(cfg["proxies"]), 1)
        self.assertEqual(cfg["proxies"][0]["password"], "s3cr3t")
        group_map = {g["name"]: g for g in cfg["proxy-groups"]}
        self.assertIn("Codex 专用", group_map)
        self.assertIn("PP-Chrome", group_map)
        self.assertIn("PP-System", group_map)
        self.assertEqual(group_map["PP-Chrome"]["use"], ["Airport A"])
        self.assertIn("HK Direct", group_map["PP-Chrome"]["proxies"])
        self.assertIn("DIRECT", group_map["PP-Chrome"]["proxies"])
        # Exact path + SUB-RULE + legacy PROCESS-NAME + MATCH fallback
        self.assertTrue(any(r.startswith("SUB-RULE,(PROCESS-PATH,/Applications/Google Chrome.app/") for r in cfg["rules"]))
        self.assertIn("PROCESS-PATH,/Applications/Google Chrome.app/Contents/MacOS/Google Chrome,PP-Chrome", cfg["rules"])
        self.assertIn("PROCESS-NAME,Codex,Codex 专用", cfg["rules"])
        self.assertEqual(cfg["rules"][-1], "MATCH,PP-System")
        yaml_text = mihomo_config.render_yaml(cfg)
        self.assertIn("mixed-port: 17899", yaml_text)
        self.assertIn("external-controller-unix:", yaml_text)
        self.assertIn("proxy-providers:", yaml_text)

    def test_storage_subscriptions_validation_permissions_and_backup_exclusion(self):
        import stat
        import storage
        app_file = self.root / "tracked.json"
        with self.assertRaises(ValueError):
            storage.clean_subscription({"name": "Bad", "url": "ftp://example.com/sub"})
        with self.assertRaises(ValueError):
            storage.clean_subscription({"name": "Cred", "url": "https://user:pass@example.com/sub"})
        sub = storage.clean_subscription({"name": "主力机场", "url": "https://sub.example.com/api/v1/client/subscribe?token=abc"})
        storage.save_subscriptions(app_file, [sub])
        sub_path = storage.subscriptions_file_for(app_file)
        self.assertEqual(stat.S_IMODE(sub_path.stat().st_mode), 0o600)
        loaded = storage.load_subscriptions(app_file)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["name"], "主力机场")
        # Full JSON backup must NEVER include subscription URLs
        backup = storage.export_full_backup(self.root / "scenes.sqlite3", {}, [])
        self.assertNotIn("subscriptions", backup)
        self.assertNotIn("sub.example.com", json.dumps(backup))

    def test_service_runner_unix_ipc_protocol_and_token_validation(self):
        import mihomo_runtime
        sock_dir = Path(tempfile.mkdtemp(prefix="ppsvc-", dir="/tmp"))
        self.addCleanup(lambda: shutil.rmtree(sock_dir, ignore_errors=True))
        sock_path = sock_dir / "svc.sock"
        ctrl_sock_path = sock_dir / "mihomo.sock"
        token_file = self.root / ".service-token"
        token_file.write_text("secret-token-value\n", encoding="utf-8")
        os.chmod(token_file, 0o600)

        # Tiny mock Unix-socket HTTP endpoint for /version so _wait_ctrl_ready succeeds
        ctrl_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        ctrl_sock.bind(str(ctrl_sock_path))
        ctrl_sock.listen(5)
        stop_evt = threading.Event()

        def serve_ctrl():
            ctrl_sock.settimeout(0.2)
            while not stop_evt.is_set():
                try:
                    conn, _ = ctrl_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    conn.recv(4096)
                    body = b'{"version":"1.19.0"}'
                    conn.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                        + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body
                    )

        ctrl_thread = threading.Thread(target=serve_ctrl, daemon=True)
        ctrl_thread.start()
        self.addCleanup(lambda: (stop_evt.set(), ctrl_sock.close(), ctrl_thread.join(2)))

        received = []
        srv_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv_sock.bind(str(sock_path))
        srv_sock.listen(5)

        def serve():
            srv_sock.settimeout(0.2)
            while not stop_evt.is_set():
                try:
                    conn, _ = srv_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    data = b""
                    while not data.endswith(b"\n"):
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                    req = json.loads(data.decode("utf-8"))
                    received.append(req)
                    if req.get("token") != "secret-token-value":
                        resp = {"ok": False, "error": "unauthorized"}
                    elif req.get("action") == "status":
                        resp = {"ok": True, "running": True, "mihomoRunning": False, "ctrlSocket": str(ctrl_sock_path)}
                    elif req.get("action") in ("start", "reload"):
                        resp = {"ok": True, "running": True, "mihomoRunning": True, "ctrlSocket": str(ctrl_sock_path)}
                    elif req.get("action") == "stop":
                        resp = {"ok": True, "running": True, "mihomoRunning": False}
                    else:
                        resp = {"ok": False, "error": "unknown"}
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(lambda: (stop_evt.set(), srv_sock.close(), thread.join(2)))

        fake_plist = self.root / "local.proxypanel.service.plist"
        fake_plist.write_text("<plist/>", encoding="utf-8")
        runner = mihomo_runtime.ServiceMihomoRunner(self.root, service_socket=str(sock_path), plist_path=str(fake_plist))
        st = runner.status()
        self.assertTrue(st["installed"])
        self.assertTrue(st["running"])
        ep = runner.start({"mixed-port": 17890})
        self.assertEqual(ep, "unix://" + str(ctrl_sock_path))
        ep2 = runner.reload({"mixed-port": 17890, "tun": {"enable": True}})
        self.assertEqual(ep2, "unix://" + str(ctrl_sock_path))
        runner.stop()
        self.assertEqual([r["action"] for r in received], ["status", "start", "reload", "stop"])

        # Wrong token should fail cleanly
        token_file.write_text("wrong-token-value-123456\n", encoding="utf-8")
        with self.assertRaisesRegex(AdapterError, "unauthorized"):
            runner.start({"mixed-port": 17890})

    def test_server_embedded_lifecycle_subscriptions_auto_reload_and_tun_service_gate(self):
        fake_ctrl = FakeController()
        fake_ctrl.secret = ""
        fake_ctrl.configs["tun"]["enable"] = False
        self.addCleanup(fake_ctrl.close)
        fake_ctrl.proxies["HK Direct"] = {"name": "HK Direct", "type": "Socks5", "udp": True, "alive": True}
        fake_ctrl.proxies["Codex 专用"]["all"] = ["A", "B", "HK Direct", "DIRECT", "REJECT"]
        fake_ctrl.proxies["Antigravity 专用"]["all"] = ["A", "B", "HK Direct", "DIRECT", "REJECT"]

        class StubEmbeddedManager:
            def __init__(self, endpoint):
                self.endpoint = endpoint
                self.available = True
                self.active_mode = None
                self.service_running = False
                self.starts = []
                self.reloads = []
                self.stops = 0

            def service_status(self):
                return {"installed": self.service_running, "running": self.service_running}

            def status(self):
                return {
                    "available": self.available,
                    "active": self.active_mode is not None,
                    "runner": self.active_mode or "none",
                    "endpoint": self.endpoint if self.active_mode else "",
                    "service": self.service_status(),
                }

            def start(self, profiles, subscriptions, servers, *, credentials=None, options=None, prefer_service=True):
                self.starts.append({
                    "profiles": list(profiles.keys()),
                    "subs": len(subscriptions),
                    "servers": len(servers),
                    "options": dict(options or {}),
                    "prefer_service": prefer_service,
                })
                self.active_mode = "service" if (prefer_service and self.service_running) else "user"
                if options and "tunEnabled" in options:
                    fake_ctrl.configs["tun"]["enable"] = bool(options["tunEnabled"])
                return self.endpoint, self.active_mode

            def reload(self, profiles, subscriptions, servers, *, credentials=None, options=None):
                self.reloads.append({
                    "profiles": list(profiles.keys()),
                    "subs": len(subscriptions),
                    "servers": len(servers),
                    "options": dict(options or {}),
                })
                return self.endpoint, (self.active_mode or "user")

            def stop(self):
                self.stops += 1
                self.active_mode = None

        mgr = StubEmbeddedManager(fake_ctrl.endpoint)
        srv = LocalPanel(0, credential_store=MemoryCredentialStore(), auto_embedded=True, embedded_manager=mgr)
        self.addCleanup(srv.server_close)

        # Auto-booted into embedded user mode
        self.assertTrue(srv.embedded_active)
        self.assertEqual(srv.embedded_runner, "user")
        state = srv._get_state()
        self.assertTrue(state["embedded"]["active"])
        self.assertEqual(state["embedded"]["runner"], "user")
        self.assertFalse(state["mock"])

        # Add subscription -> persists & triggers hot reload
        sub_res = srv.manage_subscriptions({
            "action": "add", "name": "主力订阅", "url": "https://example.com/sub.yaml",
        })
        self.assertEqual(len(sub_res["subscriptions"]), 1)
        self.assertEqual(len(mgr.reloads), 1)
        self.assertEqual(mgr.reloads[-1]["subs"], 1)

        # Toggle subscription -> hot reload
        sub_id = sub_res["subscriptions"][0]["id"]
        from server import RouteImpact
        request = {"action": "toggle", "id": sub_id}
        with self.assertRaises(RouteImpact) as check:
            srv.manage_subscriptions(request)
        self.assertTrue(srv.subscriptions[0]["enabled"])
        self.assertIn("当前无法核对来源", str(check.exception))
        self.assertEqual(len(mgr.reloads), 1)
        toggled = srv.manage_subscriptions({**request, "impactToken": check.exception.token})
        self.assertFalse(toggled["subscriptions"][0]["enabled"])
        self.assertEqual(len(mgr.reloads), 2)

        # Add manual server -> hot reload in embedded mode
        srv_res = srv.manage_direct_servers({
            "action": "add", "name": "HK Direct", "scheme": "socks5", "host": "198.51.100.2", "port": 1080,
        })
        self.assertEqual(len(srv_res["servers"]), 1)
        self.assertEqual(len(mgr.reloads), 3)
        self.assertEqual(mgr.reloads[-1]["servers"], 1)

        # Route app options in embedded mode returns auto-generated group + choices
        cli_bin = self.root / "mytool"
        cli_bin.write_text("#!/bin/sh\nexit 0\n")
        cli_bin.chmod(0o755)
        opt = srv.route_app_options({"kind": "cli", "path": str(cli_bin)})
        self.assertTrue(opt["group"].startswith("PP-"))
        self.assertIn("DIRECT", opt["choices"])
        self.assertIn("HK Direct", opt["choices"])

        # Enabling TUN in user mode without service running must fail with SERVICE_REQUIRED
        source = srv.panel.traffic_source
        with self.assertRaisesRegex(ValueError, "SERVICE_REQUIRED"):
            srv._api_tun({"enabled": True, "expected": False, "source": source, "confirm": True})

        # Once service is running, enabling TUN seamlessly upgrades to service mode and enables TUN
        mgr.service_running = True
        tun_state = srv._api_tun({"enabled": True, "expected": False, "source": source, "confirm": True})
        self.assertEqual(srv.embedded_runner, "service")
        self.assertTrue(tun_state["kernel"]["tunEnable"])

        # Stop embedded -> returns to mock mode
        stopped = srv._api_embedded_stop({"confirm": True})
        self.assertFalse(srv.embedded_active)
        self.assertFalse(stopped["mock"])
        self.assertEqual(stopped["embedded"]["runtimeState"], "stopped")
        self.assertGreaterEqual(mgr.stops, 1)

    def test_custom_rule_proxy_resolves_actual_fallback_without_rewriting_other_targets(self):
        import mihomo_config

        server = LocalPanel(0)
        self.addCleanup(server.server_close)
        server.profiles = {"Codex": {"group": "PP-System"}}
        server.direct_servers = [{"id": "srv:test", "name": "手动代理", "scheme": "http",
                                  "host": "192.0.2.5", "port": 1080}]
        base = {"action": "add", "type": "DOMAIN"}
        with self.assertRaises(ValueError):
            server.manage_custom_rules({**base, "payload": "reserved.example.org", "policy": "PP-System"})
        targets = ["PROXY", "PP-System-2", "手动代理", "DIRECT", "REJECT", mihomo_config.AUTO_GROUP_NAME]
        for i, target in enumerate(targets):
            server.manage_custom_rules({**base, "payload": f"{i}.example.org", "policy": target})

        def synthesize():
            return mihomo_config.build_runtime_config(
                server.profiles, [], server.direct_servers, options={"customRules": server.custom_rules})

        cfg = synthesize()
        self.assertEqual(cfg["rules"][-1], "MATCH,PP-System-2")
        for i, target in enumerate(targets):
            expected = "PP-System-2" if target == "PROXY" else target
            self.assertIn(f"DOMAIN,{i}.example.org,{expected}", cfg["rules"])
        self.assertEqual(server.custom_rules[-1]["policy"], "PROXY")
        server.direct_servers = []
        with self.assertRaisesRegex(ValueError, "目标策略无效"):
            synthesize()
        stale = server.custom_rules[0]
        toggle = {"action": "toggle", "id": stale["id"]}
        server.manage_custom_rules(toggle)
        with self.assertRaisesRegex(ValueError, "目标策略无效"):
            server.manage_custom_rules(toggle)
        self.assertFalse(server.custom_rules[0]["enabled"])

    def test_active_rule_target_removal_fails_before_persistence(self):
        import mihomo_config

        server = LocalPanel(0)
        self.addCleanup(server.server_close)
        server.profiles = {"Codex": {"group": "应用策略"}}
        server.direct_servers = [{"id": "srv:test", "name": "手动代理", "scheme": "http",
                                  "host": "192.0.2.5", "port": 1080}]
        with self.assertRaises(ValueError):
            server.manage_custom_rules({"action": "add", "type": "DOMAIN",
                                        "payload": "reserved.example.org", "policy": "应用策略"})
        for idx, target in enumerate(("手动代理", mihomo_config.AUTO_GROUP_NAME)):
            server.manage_custom_rules({"action": "add", "type": "DOMAIN",
                                        "payload": f"{idx}.example.org", "policy": target})
        # An old reference to the default group cannot become an app-only target.
        server.manage_custom_rules({"action": "add", "type": "DOMAIN",
                                    "payload": "fallback.example.org", "policy": "PP-System"})
        with patch.object(server, "embedded_active", True), patch.object(server, "_reload_embedded") as reload:
            with self.assertRaisesRegex(ValueError, "目标策略无效"):
                server.manage_direct_servers({"action": "delete", "id": "srv:test", "confirm": True})
            with self.assertRaises(ValueError):
                server.change_profiles({"action": "group", "app": "Codex", "group": "PP-System"})
            self.assertEqual(server.direct_servers[0]["name"], "手动代理")
            self.assertEqual(server.profiles["Codex"]["group"], "应用策略")
            server.custom_rules = [next(rule for rule in server.custom_rules
                                        if rule["policy"] == mihomo_config.AUTO_GROUP_NAME)]
            server.direct_servers = []
            server.subscriptions = [{"id": "sub:1", "name": "订阅", "url": "https://example.invalid", "enabled": True}]
            with self.assertRaisesRegex(ValueError, "目标策略无效"):
                server.manage_subscriptions({"action": "toggle", "id": "sub:1"})
            self.assertTrue(server.subscriptions[0]["enabled"])
            reload.assert_not_called()
        self.assertFalse((self.root / "tracked.json").exists())

    def test_kernel_logs_redact_credentials_before_display_or_copy(self):
        raw = [
            'level=warn msg="GET https://user:private@example.test:443/sub/hidden?q=private&k=hidden"',
            'http://example.test?code=hidden#private token=hidden SECRET: private password="hidden value"',
            '{"access_token": "private", "api-key":"hidden", "password":"private"}',
            r'msg="token=\"hidden value\" Authorization: Bearer private"',
            "query=private client_secret='hidden value' refresh_token=private",
            'level=info msg="DNS ready on 127.0.0.1:1053"',
        ]
        server = LocalPanel(0)
        self.addCleanup(server.server_close)
        with patch.object(server, "embedded_active", True), patch.object(
                server.embedded, "get_logs", return_value={"source": "service", "lines": raw}):
            result = server._get_kernel_logs()
        self.assertEqual(result["source"], "service")
        self.assertEqual(len(result["lines"]), len(raw))
        self.assertEqual(result["lines"][-1], raw[-1])
        self.assertIn("example.test:443", result["lines"][0])
        self.assertIn("private", raw[0])
        for line in result["lines"][:-1]:
            self.assertIn("[已脱敏]", line)
            self.assertNotRegex(line, r"private|hidden|user:|\?")
        server.embedded_boot_error = raw[0]
        self.assertEqual(server._embedded_summary()["bootError"], result["lines"][0])

    def test_v310_smart_groups_custom_rules_embedded_settings_and_logs(self):
        import mihomo_config
        import storage

        # 1. Verify smart groups (url-test / fallback), UA header, customRules, chinaDirect, allowLan
        subs = [{"id": "sub:1", "name": "Airport A", "url": "https://example.com/sub.yaml", "interval": 3600, "enabled": True}]
        custom = [
            storage.clean_custom_rule({"type": "DOMAIN-SUFFIX", "payload": "openai.com", "policy": "⚡ 自动选择"}),
            storage.clean_custom_rule({"type": "IP-CIDR", "payload": "10.20.0.0/16", "policy": "DIRECT"}),
        ]
        cfg = mihomo_config.build_runtime_config(
            {}, subs, [],
            options={"mixedPort": 17901, "allowLan": True, "chinaDirect": True, "tunStack": "gvisor", "dnsMode": "redir-host", "customRules": custom},
        )
        self.assertFalse(cfg["allow-lan"])
        self.assertEqual(cfg["bind-address"], "127.0.0.1")
        self.assertEqual(cfg["tun"]["stack"], "gvisor")
        self.assertEqual(cfg["dns"]["enhanced-mode"], "redir-host")
        self.assertEqual(cfg["proxy-providers"]["Airport A"]["header"]["User-Agent"], ["clash.meta"])
        gmap = {g["name"]: g for g in cfg["proxy-groups"]}
        self.assertEqual(gmap[mihomo_config.AUTO_GROUP_NAME]["type"], "url-test")
        self.assertEqual(gmap[mihomo_config.FALLBACK_GROUP_NAME]["type"], "fallback")
        self.assertIn(mihomo_config.AUTO_GROUP_NAME, gmap["PP-System"]["proxies"])
        self.assertIn("DOMAIN-SUFFIX,openai.com,⚡ 自动选择", cfg["rules"])
        self.assertIn("IP-CIDR,10.20.0.0/16,DIRECT,no-resolve", cfg["rules"])
        self.assertIn("DOMAIN-SUFFIX,cn,DIRECT", cfg["rules"])
        self.assertLess(cfg["rules"].index("DOMAIN-SUFFIX,openai.com,⚡ 自动选择"), cfg["rules"].index("DOMAIN-SUFFIX,cn,DIRECT"))

        # 2. Verify custom rules validation & server endpoints
        with self.assertRaises(ValueError):
            storage.clean_custom_rule({"type": "IP-CIDR", "payload": "not-a-cidr", "policy": "DIRECT"})
        with self.assertRaises(ValueError):
            storage.clean_custom_rule({"type": "DOMAIN", "payload": "bad,comma.com", "policy": "DIRECT"})

        srv = LocalPanel(0, credential_store=MemoryCredentialStore(), auto_embedded=False)
        self.addCleanup(srv.server_close)
        added = srv.manage_custom_rules({"action": "add", "type": "DOMAIN-SUFFIX", "payload": "claude.ai", "policy": "PROXY"})
        self.assertEqual(len(added["rules"]), 1)
        rid = added["rules"][0]["id"]
        toggled = srv.manage_custom_rules({"action": "toggle", "id": rid})
        self.assertFalse(toggled["rules"][0]["enabled"])
        deleted = srv.manage_custom_rules({"action": "delete", "id": rid, "confirm": True})
        self.assertEqual(len(deleted["rules"]), 0)

        with self.assertRaises(ValueError):
            srv._api_embedded_settings({"allowLan": True})
        updated_state = srv._api_embedded_settings({
            "mixedPort": 17905, "tunStack": "system", "dnsMode": "redir-host", "chinaDirect": False,
        })
        self.assertEqual(updated_state["embedded"]["mixedPort"], 17905)
        self.assertEqual(updated_state["embedded"]["tunStack"], "system")
        self.assertEqual(updated_state["embedded"]["dnsMode"], "redir-host")
        self.assertFalse(updated_state["embedded"]["allowLan"])
        self.assertFalse(updated_state["embedded"]["chinaDirect"])

        logs = srv._get_kernel_logs()
        self.assertEqual(logs["source"], "mock")
        self.assertGreater(len(logs["lines"]), 0)

    def test_v311_tun_yaml_escaping_service_version_and_manual_proxy_flags(self):
        import mihomo_config
        import mihomo_runtime

        # 1. TUN config uses strict-route: False for macOS Tailscale/LAN compatibility
        cfg = mihomo_config.build_runtime_config(DEFAULT_APPS, [], [], options={"tunEnabled": True})
        self.assertTrue(cfg["tun"]["enable"])
        self.assertFalse(cfg["tun"]["strict-route"])

        # 2. ProxyPanelService.swift must write JSON with .withoutEscapingSlashes so Mihomo YAML never sees \/
        project_root = Path(__file__).resolve().parent
        svc_swift = (project_root / "macOS" / "ProxyPanelService.swift").read_text(encoding="utf-8")
        self.assertIn(".withoutEscapingSlashes", svc_swift)
        self.assertIn('serviceVersion = "4"', svc_swift)
        self.assertIn('case "setSystemProxy":', svc_swift)

        # 3. SystemProxy.swift manualFlags must not conflate PAC/WPAD auto-discovery with manual proxy ON
        sys_swift = (project_root / "macOS" / "SystemProxy.swift").read_text(encoding="utf-8")
        self.assertIn('manualFlags = ["HTTPEnable", "HTTPSEnable", "SOCKSEnable"]', sys_swift)
        self.assertIn('case "set":', sys_swift)

        # 4. Only the service that supports guarded proxy changes is current.
        sock_dir = Path(tempfile.mkdtemp(prefix="pp-ver-"))
        self.addCleanup(lambda: shutil.rmtree(sock_dir, ignore_errors=True))
        sock_path = sock_dir / "svc.sock"
        token_file = self.root / ".service-token"
        token_file.write_text("secret-token-value\n", encoding="utf-8")
        fake_plist = self.root / "local.proxypanel.service.plist"
        fake_plist.write_text("<plist/>", encoding="utf-8")

        reported_version = ["1"]
        stop_evt = threading.Event()
        srv_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv_sock.bind(str(sock_path))
        srv_sock.listen(5)
        srv_sock.settimeout(0.2)

        def serve():
            while not stop_evt.is_set():
                try:
                    conn, _ = srv_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    data = b""
                    while not data.endswith(b"\n"):
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    resp = {"ok": True, "version": reported_version[0], "mihomoRunning": False, "tunEnabled": False, "ctrlSocket": ""}
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(lambda: (stop_evt.set(), srv_sock.close(), thread.join(2)))

        runner = mihomo_runtime.ServiceMihomoRunner(self.root, service_socket=str(sock_path), plist_path=str(fake_plist))
        st1 = runner.status()
        self.assertTrue(st1["running"])
        self.assertTrue(st1["outdated"])
        reported_version[0] = "2"
        self.assertTrue(runner.status()["outdated"])
        reported_version[0] = "3"
        self.assertTrue(runner.status()["outdated"])
        reported_version[0] = mihomo_runtime.SERVICE_PROTOCOL_VERSION
        st2 = runner.status()
        self.assertTrue(st2["running"])
        self.assertFalse(st2["outdated"])


class NetworkAndSubscriptionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        override = patch.multiple("server", APP_FILE=self.root / "tracked.json",
                                  SCENE_FILE=self.root / "scenes.sqlite3")
        override.start()
        self.addCleanup(override.stop)
        self.server = LocalPanel(0, credential_store=MemoryCredentialStore())
        self.addCleanup(self.server.server_close)
        self.post = self.server.action

    def _stub_adapter(self):
        # Exercise the real JSON parsing and port selection, with every IO boundary stubbed.
        state = self.server.panel.state()
        state["mock"] = False
        adapter = RealAdapter("http://127.0.0.1:1", "", self.server.groups())
        adapter._request = Mock(side_effect=AssertionError("不得连接真实控制器"))
        self.server.adapter = adapter
        self.server.panel = Panel(adapter)
        self.server.panel.state = Mock(return_value=state)
        return adapter

    def test_nettest_ip_system_selection_and_node_preview(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError), patch("socket.create_connection", side_effect=AssertionError):
            default = self.post("/api/nettest/ip", {})
            self.assertTrue(default["ok"] and default["mock"])
            self.assertEqual((default["channel"], default["expectedNode"], default["actualNode"]), ("system", "B", "B"))
            self.assertEqual((default["ip"], default["city"], default["asn"]), ("203.0.113.36", "Central", "AS4134"))
            self.post("/api/tracked-apps", {"action": "add", "app": SYSTEM_ID})
            self.server.adapter.select(SYSTEM_ID, "C")
            self.assertEqual(self.post("/api/nettest/ip", {})["countryCode"], "JP")
            hk = self.post("/api/nettest/ip", {"node": "香港 01"})
            self.assertEqual((hk["countryCode"], hk["lat"], hk["lon"]), ("HK", 22.28, 114.16))
            self.assertEqual(self.post("/api/nettest/ip", {"channel": "PP-System"})["actualNode"], "C")
            self.post("/api/proxy-mode", {"confirm": True, "mode": "global", "expected": "rule"})
            self.assertEqual(self.post("/api/nettest/ip", {})["expectedNode"], "A")
            with self.assertRaises(ValueError):
                self.post("/api/nettest/ip", {"channel": "missing"})

    def test_nettest_ip_uses_observed_mismatch_and_preempting_rule(self):
        for scenario in ("mismatch", "preempted"):
            state = self.post("/api/scenario", {"app": "Codex", "scenario": scenario})
            row = rows(state)["Codex"]
            result = self.post("/api/nettest/ip", {"channel": row["group"]})
            self.assertTrue(result["conflict"])
            self.assertEqual((result["expectedNode"], result["actualNode"]), (row["selected"], row["node"]))
            self.assertEqual(result["ip"], "203.0.113.36")
            self.assertEqual(result["channelLabel"], "Codex")
        self.assertIn("api.openai.com", result["conflictRule"])
        self.post("/api/scenario", {"app": "Codex", "scenario": "match"})
        matched = self.post("/api/nettest/ip", {"channel": "Codex"})
        self.assertFalse(matched["conflict"])
        self.assertEqual(matched["conflictRule"], "")

    def test_nettest_lookup_mock_public_and_invalid(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError), patch("socket.create_connection", side_effect=AssertionError):
            for ip, code in (("1.1.1.1", "AU"), ("8.8.8.8", "US"), ("203.0.113.36", "HK"), ("142.202.1.66", "US")):
                result = self.post("/api/nettest/lookup", {"ip": ip})
                self.assertTrue(result["ok"] and result["mock"])
                self.assertEqual((result["ip"], result["countryCode"]), (ip, code))
            for ip in ("9.9.9.9", "2606:4700:4700::1111"):
                first, second = [self.post("/api/nettest/lookup", {"ip": ip}) for _ in range(2)]
                self.assertEqual(first["ip"], ip)
                self.assertEqual(first["city"], second["city"])
                self.assertFalse(first["isPrivate"])
            for bad in ("", "1.2.3", "http://1.1.1.1", "10.0.0.1/8", "fe80::1%en0", 1, None, []):
                with self.subTest(ip=bad), self.assertRaisesRegex(ValueError, "IPv4"):
                    self.post("/api/nettest/lookup", {"ip": bad})

    def test_nettest_lookup_private_never_probes(self):
        for real_branch in (False, True):
            if real_branch:
                self._stub_adapter()
                self.server.panel.state.side_effect = AssertionError
            with patch("server._geoip", side_effect=AssertionError):
                for ip in ("127.0.0.1", "192.168.1.2", "10.1.2.3", "169.254.1.1", "100.64.0.1",
                           "224.0.0.1", "::", "::1", "fe80::1", "fd00::1", "::ffff:127.0.0.1"):
                    item = self.post("/api/nettest/lookup", {"ip": ip})
                    self.assertTrue(item["isPrivate"])
                    self.assertEqual((item["country"], item["countryCode"]), ("局域网 / 保留地址", "LOCAL"))
        self.assertTrue(self.post("/api/nettest/lookup", {"ip": "203.0.113.36"})["isPrivate"])

    def test_nettest_sites_default_custom_and_invalid(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError), patch("socket.create_connection", side_effect=AssertionError):
            result = self.post("/api/nettest/sites", {})
            self.assertEqual([i["name"] for i in result["items"]], ["Apple", "GitHub", "Google", "YouTube", "OpenAI", "Claude"])
            self.assertTrue(all(i["ok"] and i["latencyMs"] > 0 and i["checkedAt"] for i in result["items"]))
            custom = {"id": "site", "name": "示例", "url": "https://example.com:8443/测试?q=1"}
            body = {"sites": [custom], "channel": "Codex"}
            first = self.post("/api/nettest/sites", body)["items"][0]
            self.assertEqual((first["name"], first["statusCode"]), ("示例", 200))
            self.assertEqual(self.post("/api/nettest/sites", body)["items"][0]["latencyMs"], first["latencyMs"])
            for bad in ([custom] * 13, "string", [None], [], [{"url": "https://example.com/"}]):
                with self.assertRaises(ValueError):
                    self.post("/api/nettest/sites", {"sites": bad})
            for url in ("file:///etc", "ftp://example.com", "http://", "https://localhost./", "http://foo.localhost",
                        "http://127.8.0.1", "http://[::1]", "http://[::ffff:127.0.0.1]", "http://192.168.0.1",
                        "http://10.0.0.1:80", "http://169.254.169.254", "http://0x7f000001", "http://127.1",
                        "http://2130706433", "http://example.com:99999", "http://user:pass@example.com"):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    self.post("/api/nettest/sites", {"sites": [custom, {**custom, "url": url}]})

    def test_nettest_geoip_tunnel_and_safe_errors(self):
        self._stub_adapter()
        data = {"success": True, "ip": "8.8.8.8", "country_code": "US", "country": "United States",
                "city": "Mountain View", "connection": {"asn": 15169, "isp": "Google"},
                "timezone": {"id": "America/Los_Angeles"}, "latitude": 37.39, "longitude": -122.08}
        with patch("server.http.client.HTTPSConnection") as connect:
            tunnel = connect.return_value
            response = tunnel.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(data).encode()
            with self.assertRaisesRegex(ValueError, "面板"):
                self.post("/api/nettest/ip", {"channel": "Codex"})
            connect.assert_not_called()
            result = self.post("/api/nettest/ip", {"channel": "system"})
            self.assertFalse(result["mock"])
            self.assertEqual(result["probeScope"], "mixedPort")
            self.assertEqual(result["actualNode"], "")
            self.assertEqual((result["ip"], result["asn"]), ("8.8.8.8", "AS15169"))
            connect.assert_called_once_with("127.0.0.1", 7890, timeout=5)
            tunnel.set_tunnel.assert_called_once_with("ipwho.is", 443)
            result = self.post("/api/nettest/lookup", {"ip": "8.8.8.8"})
            self.assertTrue(result["ok"])
            self.assertEqual(tunnel.request.call_args.args, ("GET", "/8.8.8.8"))
            response.read.return_value = b"not json"
            self.assertFalse(self.post("/api/nettest/ip", {})["ok"])
            tunnel.request.side_effect = TimeoutError("sensitive detail")
            failed = self.post("/api/nettest/ip", {})
            self.assertFalse(failed["ok"])
            self.assertNotIn("sensitive", failed["error"])
            self.assertEqual(tunnel.close.call_count, 4)

    def test_nettest_sites_pin_dns_and_block_private_answers(self):
        self._stub_adapter()
        site = {"id": "web", "name": "Example", "url": "https://example.com/path?q=1"}
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ("1.1.1.1", "127.0.0.1")]
        with patch("server.socket.getaddrinfo", return_value=answers) as resolve, \
                patch("server.http.client.HTTPConnection") as connect, patch("server.ssl.create_default_context") as tls:
            failed = self.post("/api/nettest/sites", {"sites": [site]})["items"][0]
            self.assertFalse(failed["ok"])
            self.assertIn("非公网", failed["error"])
            connect.assert_not_called()
            resolve.return_value = answers[:1]
            tunnel = connect.return_value
            tunnel.getresponse.return_value.status = 302
            item = self.post("/api/nettest/sites", {"sites": [site]})["items"][0]
            self.assertEqual(item["statusCode"], 302)
            self.assertLessEqual(connect.call_args.kwargs["timeout"], 4)
            tunnel.set_tunnel.assert_called_once_with("1.1.1.1", 443)
            self.assertEqual(tls.return_value.wrap_socket.call_args.kwargs["server_hostname"], "example.com")
            self.assertEqual(tunnel.request.call_count, 1)
            self.assertEqual(tunnel.request.call_args.args, ("HEAD", "/path?q=1"))
            self.assertEqual(tunnel.request.call_args.kwargs["headers"]["Host"], "example.com")

    def test_subscriptions_crud_refresh_and_ephemeral_quota(self):
        path = "/api/subscriptions"
        added = self.post(path, {"action": "add", "name": "Demo", "url": "https://example.invalid/sub", "interval": 900})
        sub = added["subscriptions"][0]
        self.assertEqual((sub["nodeCount"], sub["interval"]), (3, 900))
        self.assertGreater(sub["subscriptionInfo"]["total"], sub["subscriptionInfo"]["download"])
        self.assertTrue(sub["updatedAt"])
        sid = sub["id"]
        edited = self.post(path, {"action": "update", "id": sid, "name": "New", "url": "https://example.invalid/new",
                                  "interval": 1200})["subscriptions"][0]
        self.assertEqual((edited["name"], edited["interval"], edited["url"]), ("New", 1200, "https://example.invalid/new"))
        self.assertEqual(self.post(path, {"action": "refresh", "id": sid})["refreshed"], [sid])
        other = self.post(path, {"action": "add", "name": "Other", "url": "https://example.invalid/two"})["subscriptions"][1]
        self.assertEqual(self.post(path, {"action": "refresh"})["refreshed"], [sid, other["id"]])
        off = self.post(path, {"action": "toggle", "id": sid})["subscriptions"][0]
        self.assertFalse(off["enabled"])
        self.assertIsNone(off["subscriptionInfo"])
        self.assertEqual(self.post(path, {"action": "refresh"})["refreshed"], [other["id"]])
        with self.assertRaises(ValueError):
            self.post(path, {"action": "refresh", "id": sid})
        with self.assertRaises(ValueError):
            self.post(path, {"action": "delete", "id": sid})
        self.assertEqual(len(self.post(path, {"action": "delete", "id": sid, "confirm": True})["subscriptions"]), 1)
        self.assertNotIn("subscriptionInfo", (self.root / ".subscriptions.json").read_text())

    def test_provider_quota_parsing_nullable_metadata_and_refresh(self):
        path = "/api/subscriptions"
        for name in ("Demo", "Missing", "Unknown"):
            self.post(path, {"action": "add", "name": name, "url": "https://example.invalid/sub"})
        adapter = self._stub_adapter()
        adapter._request.side_effect = None
        adapter._request.return_value = {"providers": {
            "Demo": {"vehicleType": "HTTP", "updatedAt": "2026-01-01T01:02:03Z", "proxies": [{"name": "Node"}],
                     "subscriptionInfo": {"Upload": 10, "Download": 20, "Total": 100, "Expire": 999}},
            "Missing": {"vehicleType": "HTTP"},
        }}
        providers = self.server._get_proxy_providers()
        sub, missing, unknown = self.server.subscription_list()["subscriptions"]
        self.assertEqual(sub["subscriptionInfo"], {"upload": 10, "download": 20, "total": 100, "expire": 999})
        self.assertEqual(sub["subscriptionInfo"], providers[0]["subscriptionInfo"])
        self.assertEqual((sub["updatedAt"], sub["nodeCount"]), ("2026-01-01T01:02:03Z", 1))
        for item in (missing, unknown):
            self.assertTrue(all(item[k] is None for k in ("subscriptionInfo", "updatedAt", "nodeCount")))
        adapter._request.return_value["providers"]["Missing"] = {
            "vehicleType": "HTTP", "proxies": [], "subscriptionInfo": {"total": 0, "upload": False, "Expire": -1}}
        partial = self.server.subscription_list()["subscriptions"][1]
        self.assertEqual(partial["nodeCount"], 0)
        self.assertEqual(partial["subscriptionInfo"], {"upload": None, "download": None, "total": 0, "expire": None})
        with patch.object(adapter, "refresh_proxy_provider") as refresh:
            request = {"action": "refresh", "id": sub["id"], "confirm": True, "source": "stale"}
            with self.assertRaisesRegex(ValueError, "外部内核"):
                self.post(path, request)
            refresh.assert_not_called()
            self.post(path, {**request, "source": self.server.panel.traffic_source})
            refresh.assert_called_once_with("Demo")
        self.server.embedded_active = True
        self.addCleanup(setattr, self.server, "embedded_active", False)
        with patch.object(self.server.embedded, "status", return_value={"active": True, "available": True, "service": {}}), \
                patch.object(adapter, "refresh_proxy_provider", side_effect=[None, None, AdapterError("失败")]) as refresh:
            result = self.post(path, {"action": "refresh"})
            self.assertEqual(refresh.call_args_list, [call("Demo"), call("Missing"), call("Unknown")])
            self.assertEqual(result["failed"], [unknown["id"]])
            self.assertEqual(result["refreshed"], [sub["id"], missing["id"]])
        adapter._request.side_effect = AdapterError("不可用")
        self.assertIsNone(self.server.subscription_list()["subscriptions"][0]["subscriptionInfo"])


if __name__ == "__main__":
    unittest.main()
