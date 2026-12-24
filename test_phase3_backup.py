"""Integration fixtures limited to local temp files, a loopback demo server and memory credentials."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from adapter import AdapterError
from credentials import MemoryCredentialStore
from mihomo_config import build_runtime_config, source_fallback
import routing_backup
import server
import storage


SITE = {"name": "Fixture", "url": "https://fixture.invalid/"}
RULE = {"type": "DOMAIN-SUFFIX", "payload": "school.invalid", "policy": "DIRECT", "enabled": True}
SOURCE = {"id": "sub:11223344", "name": "Test", "url": "https://feed.invalid/private?token=fake", "enabled": True}
OTHER = {**SOURCE, "id": "sub:aa22cc44", "name": "Second"}
MANUAL = {"name": "Remote", "scheme": "http", "host": "first.invalid", "port": 8888}
SCENE = {"name": "测试备份", "choices": {"Codex": "B"}}


class Sandbox(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        files = patch.multiple(server, APP_FILE=self.root / "apps.json", SCENE_FILE=self.root / "scenes.sqlite3")
        files.start()
        self.addCleanup(files.stop)
        self.panel = server.LocalPanel(0, credential_store=MemoryCredentialStore())
        self.addCleanup(self.panel.server_close)
        self.data = dict(format="proxy-panel-backup", version=2, trackedApps={}, directServers=[],
                         scenes=[SCENE], sites=[SITE], settings={"dnsMode": "redir-host"},
                         rules=[RULE], sources=[{"name": SOURCE["name"], "id": SOURCE["id"]}])

    def preview(self, data=None):
        return self.panel.action("/api/preview-backup", {"backup": self.data if data is None else data})

    def commit(self, plan, **extra):
        return self.panel.action("/api/import-backup", dict(token=plan["token"], confirm=True, **extra))

    def files(self):
        return {item.name: item.read_bytes() for item in self.root.iterdir() if item.is_file()}


class BackupTests(Sandbox):
    def test_export_redacted_and_portable(self):
        self.panel.subscriptions = [SOURCE]
        self.panel.custom_rules = [storage.clean_custom_rule(RULE)]
        self.panel.embedded_options.update(allowLan=True, tunEnabled=True, mixedPort=22345,
                                           selections={"Codex": "never-export"})
        storage.save_nettest_prefs(server.APP_FILE, {"auto": True, "sites": [
            SITE, dict(name="private", url="https://fixture.invalid/not-portable")]})
        result = self.panel.export_backup()
        self.assertEqual(result["sites"], [SITE])
        self.assertEqual(result["sources"], self.data["sources"])
        self.assertEqual(result["rules"], [RULE])
        self.assertEqual(set(result["settings"]), set(routing_backup.SETTINGS))
        for term in ("token=fake", "never-export", "not-portable", "allowLan", "22345", "tunEnabled"):
            self.assertNotIn(term, json.dumps(result))
        self.preview(result)

    def test_preview_no_effect_restart_skip_replay(self):
        old = self.files()
        plan = self.preview()
        for text in ("新增情景", "新增站点", "追加规则", "来源待重新", "redir-host"):
            self.assertIn(text, str(plan))
        self.assertEqual(old, self.files())
        result = self.commit(plan)
        self.assertEqual([result[k] for k in ("importedRules", "importedScenes", "importedSites", "changedSettings")],
                         [1, 1, 1, 1])
        with self.assertRaises(ValueError):
            self.commit(plan)
        with server.LocalPanel(0, credential_store=MemoryCredentialStore()) as fresh:
            self.assertEqual(fresh.custom_rules[0]["payload"], RULE["payload"])
            self.assertEqual(fresh.embedded_options["dnsMode"], "redir-host")
            self.assertEqual(fresh.saved_scenes(), [SCENE])
            self.assertEqual(fresh.subscriptions, [])
            self.assertEqual(storage.load_nettest_prefs(server.APP_FILE), dict(auto=False, sites=[SITE]))
        result = self.commit(self.preview())
        self.assertEqual([result[k] for k in ("importedRules", "importedScenes", "importedSites", "changedSettings")],
                         [0, 0, 0, 0])

    def test_legacy_and_empty(self):
        for version in (1, 2):
            data = {k: v for k, v in self.data.items() if k in routing_backup.BASE}
            data.update(version=version, scenes=[])
            if version == 2:
                data.update(sites=[], rules=[], settings={}, sources=[])
            self.assertEqual(self.commit(self.preview(data))["importedScenes"], 0)

    def test_conflicting_manual_target_never_redirects(self):
        self.panel.manage_direct_servers(dict(MANUAL, action="add"))
        self.data.update(directServers=[dict(MANUAL, host="different.invalid")],
                         rules=[dict(RULE, policy="Remote")], scenes=[dict(SCENE, choices={"Codex": "Remote"})])
        result = self.commit(self.preview())
        self.assertEqual(result["importedRules"], 0)
        self.assertEqual(result["skippedScenes"], 1)
        self.assertEqual(self.panel.direct_servers[0]["host"], MANUAL["host"])

    def test_missing_path_does_not_widen_scope(self):
        app = "cli:" + "c" * 24
        self.data.update(trackedApps={app: dict(executable=str(self.root / "missing"), group="Missing")},
                         rules=[dict(RULE, scope=app)])
        plan = self.preview()
        self.assertIn("路径不可用", str(plan))
        self.assertIn("跳过未绑定", str(plan))
        self.assertEqual(self.commit(plan)["importedRules"], 0)
        self.assertEqual(self.panel.custom_rules, [])

    def test_unsaved_default_placeholder_can_restore_its_bundle_and_exception(self):
        path = str(self.root / "Codex.app")
        inspected = dict(id="mac:" + "a" * 24, label="Codex", bundle=path, paths=[path + "/Contents/MacOS/Codex"])
        self.data.update(trackedApps={"Codex": dict(bundle=path, group="Codex 专用")},
                         rules=[dict(RULE, scope="Codex")])
        with patch.object(storage, "inspect_bundle", return_value=inspected):
            plan = self.preview()
            self.assertIn("补全默认应用路径", str(plan))
            result = self.commit(plan)
            self.assertEqual((result["importedApps"], result["importedRules"]), (1, 1))
            self.assertEqual(storage.load_profiles(server.APP_FILE)["Codex"]["paths"], inspected["paths"])
            self.assertNotIn("补全默认应用路径", str(self.preview()))

    def test_persisted_name_only_profile_never_replaced(self):
        self.panel.write_profiles(self.panel.profiles)
        path = str(self.root / "Codex.app")
        inspected = dict(id="mac:" + "a" * 24, label="Codex", bundle=path, paths=[path + "/Contents/MacOS/Codex"])
        self.data.update(trackedApps={"Codex": dict(bundle=path, group="Codex 专用")},
                         rules=[dict(RULE, scope="Codex")])
        with patch.object(storage, "inspect_bundle", return_value=inspected):
            result = self.commit(self.preview())
            self.assertEqual((result["importedApps"], result["importedRules"]), (0, 0))
            self.assertTrue(self.panel.profiles["Codex"]["legacy"])

    def test_scoped_rule_round_trip(self):
        path = self.root / "fakecli"
        path.write_text("fixture")
        path.chmod(0o700)
        app = server.inspect_executable(str(path))["id"]
        self.data.update(trackedApps={app: dict(executable=str(path), group="Group")},
                         rules=[dict(RULE, scope=app), RULE])
        result = self.commit(self.preview())
        self.assertEqual(result["importedRules"], 2)
        self.assertEqual([r.get("scope") for r in self.panel.export_backup()["rules"]], [app, None])
        self.assertEqual(storage.load_custom_rules(server.APP_FILE), self.panel.custom_rules)

    def test_expiry_drift_and_confirmation_body(self):
        plan = self.preview()
        with patch("server.time.monotonic", return_value=float("inf")), self.assertRaises(ValueError):
            self.commit(plan)
        with self.assertRaises(ValueError):
            self.commit(self.preview(), backup={})
        plan = self.preview()
        self.panel.embedded_options["mode"] = "global"
        with self.assertRaisesRegex(ValueError, "变化"):
            self.commit(plan)
        plan = self.preview()
        storage.save_custom_rules(server.APP_FILE, [storage.clean_custom_rule(RULE)])
        with self.assertRaisesRegex(ValueError, "变化"):
            self.commit(plan)
        self.assertEqual(self.panel.saved_scenes(), [])

    def test_unsafe_inputs_fail_before_write(self):
        for change in [dict(settings={key: True}) for key in ("allowLan", "tunEnabled", "mixedPort", "mode")] + [
            dict(settings={"lanDirect": 1}), dict(sites=[dict(SITE, url="https://example.invalid/?foo")]),
            dict(sites=[dict(SITE, url="http://127.0.0.1")]), dict(rules=[dict(RULE, scope="bogus")]),
            dict(sources=[SOURCE]), dict(script="bad"), dict(version=True)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.preview(dict(self.data, **change))
        self.assertEqual(self.files(), {})

    def test_partial_writes_rolled_back(self):
        storage.save_nettest_prefs(server.APP_FILE, {"sites": [], "auto": True})
        original = self.files()
        for kind in ("save_nettest_prefs", "save_panel_settings", "import_scenes"):
            real = getattr(storage, kind)
            def fail(*args, **kwargs):
                if kind != "import_scenes":
                    real(*args, **kwargs)
                raise OSError("fixture")
            with self.subTest(kind=kind), patch.object(storage, kind, fail), self.assertRaises(AdapterError):
                self.commit(self.preview())
            self.assertEqual(self.files(), original)
            self.assertEqual(self.panel.embedded_options["dnsMode"], "fake-ip")
            self.assertEqual(self.panel.custom_rules, [])


class SourceTests(Sandbox):
    def test_limited_fallback_members_and_rename(self):
        name = source_fallback(SOURCE["id"])
        for manual in ([], [MANUAL]):
            for sub in (SOURCE, dict(SOURCE, name="renamed")):
                result = build_runtime_config({}, [sub, OTHER], manual)
                groups = {g["name"]: g for g in result["proxy-groups"]}
                scoped = groups[name]
                real, guard = scoped["use"]
                self.assertEqual(real, sub["name"])
                self.assertEqual(scoped["type"], "fallback")
                self.assertNotIn("proxies", scoped)
                self.assertEqual(result["proxy-providers"][guard]["payload"], [dict(name="REJECT", type="reject")])
                self.assertIn(name, groups["PP-System"]["proxies"])
                self.assertEqual(groups["PP-System"]["proxies"][0], "REJECT")
        result = build_runtime_config({}, [dict(SOURCE, enabled=False), OTHER], [])
        self.assertNotIn(name, [g["name"] for g in result["proxy-groups"]])

    def test_local_proxy_cannot_reuse_a_removed_source_target(self):
        for name in ("Node〔sub:11223344〕", source_fallback(SOURCE["id"])):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "专用后缀"):
                self.panel.manage_direct_servers(dict(MANUAL, action="add", name=name))
            self.assertEqual(self.panel.direct_servers, [])
            with self.assertRaisesRegex(ValueError, "专用后缀"):
                build_runtime_config({"Codex": {"group": name}}, [], [])

    def test_refresh_preflight_matches_specific_source_and_batch(self):
        p = self.panel
        p.subscriptions = [SOURCE, OTHER]
        p.embedded_options["selections"] = {"Codex": source_fallback(SOURCE["id"]), "Antigravity": "DIRECT"}
        storage.import_scenes(server.SCENE_FILE, dict(format="proxy-panel-scenes", version=1,
            scenes=[dict(SCENE, choices={"Codex": "Node〔sub:11223344〕"})]))
        action = p.manage_subscriptions
        proposal = action(dict(action="impact", id=SOURCE["id"]))
        self.assertIn("Codex", str(proposal))
        self.assertIn(SCENE["name"], str(proposal))
        self.assertNotIn("private", str(proposal))
        self.assertNotIn("Codex", str(action(dict(action="impact", id=OTHER["id"]))))
        self.assertFalse(p._mock_subscription_updates)
        for body in (dict(action="refresh", id=SOURCE["id"]), dict(action="refresh")):
            with self.assertRaises(server.RouteImpact) as caught:
                action(body)
            p.embedded_options["selections"]["Antigravity"] = "REJECT"
            with self.assertRaises(ValueError):
                action(dict(body, impactToken=caught.exception.token))
            p.embedded_options["selections"]["Antigravity"] = "DIRECT"
            with self.assertRaises(server.RouteImpact) as caught:
                action(body)
            approved = dict(body, impactToken=caught.exception.token)
            result = action(approved)
            self.assertEqual(len(result["refreshed"]), 1 if "id" in body else 2)
            with self.assertRaises(ValueError):
                action(approved)

    def test_identity_checks_reject_stale_undated_and_duplicate_ids(self):
        p = self.panel
        start = "2026-12-19T00:01:02Z"
        items = [dict(id=name, start=start, metadata={}) for name in ("ok", "gone", "same", "unknown")]
        requested = deepcopy(items)
        items[1]["start"] = "2026-12-19T00:01:03Z"
        items[3]["start"] = requested[3]["start"] = ""
        items.extend([dict(items[2]), dict(id="new", start=start, metadata={})])
        p.adapter.connections = items
        body = dict(confirm=True, connections=requested, source=p.panel.traffic_source)
        with self.assertRaises(ValueError):
            p._api_close_active_connections(dict(body, source="stale"))
        self.assertEqual(p._api_close_active_connections(body), dict(closed=1, failed=0, gone=3))
        self.assertEqual([i["id"] for i in p.adapter.connections], ["gone", "same", "unknown", "same", "new"])
