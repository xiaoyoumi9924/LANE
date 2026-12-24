"""Isolated persistence regressions. No service, sockets, real credentials or kernel."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import server
import storage
from adapter import AdapterError, MockAdapter
from core import Panel
from credentials import MemoryCredentialStore
from desktop_apps import SYSTEM_ID
from direct_proxy import DirectAdapter, clean_server


SERVER = {"name": "Sample", "scheme": "http", "host": "sample.invalid", "port": 8080}
SUB = {"url": "https://sample.invalid/private"}
RULE = {"type": "DOMAIN", "payload": "sample.invalid"}


class StorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Path(directory.name) / "apps.json"
        self.db = self.app.with_name("scenes.sqlite3")
        paths = patch.multiple(server, APP_FILE=self.app, SCENE_FILE=self.db)
        paths.start()
        self.addCleanup(paths.stop)

    def configs(self):
        return (
            (storage.subscriptions_file_for(self.app), storage.load_subscriptions,
             lambda: storage.save_subscriptions(self.app, []), [], {"subscriptions": [SUB]}),
            (storage.custom_rules_file_for(self.app), storage.load_custom_rules,
             lambda: storage.save_custom_rules(self.app, []), [], {"rules": [RULE]}),
            (storage.direct_file_for(self.app), storage.load_direct_config,
             lambda: storage.save_direct_config(self.app, [], {}), ([], {}), {"servers": [SERVER]}),
            (storage.settings_file_for(self.app), storage.load_panel_settings,
             lambda: storage.save_panel_settings(self.app, {"embeddedTun": True}), {},
             {"endpoint": "http://127.0.0.1:8877"}),
        )

    def test_first_run_and_legacy(self):
        for path, load, _, default, legacy in self.configs():
            with self.subTest(path=path.name):
                self.assertEqual(load(self.app), default)
                path.write_text(json.dumps(legacy))
                self.assertNotEqual(load(self.app), default)

    def test_invalid_or_unreadable_files_block_load_and_save(self):
        for path, load, save, _, _ in self.configs():
            for raw in (b"{", b"[]", b"\xff", b'{"a":1,"a":2}'):
                with self.subTest(path=path.name, raw=raw):
                    path.write_bytes(raw)
                    with self.assertRaisesRegex(ValueError, "阻止覆盖"):
                        load(self.app)
                    with self.assertRaises(ValueError):
                        save()
                    self.assertEqual(path.read_bytes(), raw)
            with patch.object(Path, "read_bytes", side_effect=PermissionError):
                with self.assertRaisesRegex(ValueError, "权限"):
                    save()

    def test_one_bad_item_never_drops_the_rest(self):
        cases = (
            [{"subscriptions": [SUB, {}]}, {"subscriptions": [SUB, SUB]},
             {"subscriptions": [{**SUB, "interval": 20}]}, {"subscriptions": [SUB] * 33}],
            [{"rules": [RULE, {}]}, {"rules": [{**RULE, "enabled": "false"}]},
             {"rules": [RULE] * 201}, {"rules": [{**RULE, "id": "bad"}]}],
            [{"servers": [SERVER, {}]}, {"servers": [SERVER, SERVER]},
             {"servers": [SERVER], "selections": {"Codex": 42}}],
            [{"embeddedSelections": {"Codex": "A", "Antigravity": []}},
             {"embeddedMixedPort": True}, {"embeddedMode": "unknown"}, {"embeddedTun": 1},
             {"endpoint": "https://sample.invalid/private"}],
        )
        for (path, load, save, _, _), bad in zip(self.configs(), cases):
            for obj in bad:
                raw = json.dumps(obj)
                with self.subTest(path=path.name, sample=raw[:50]):
                    path.write_text(raw)
                    with self.assertRaises(ValueError) as err:
                        load(self.app)
                    self.assertNotIn("sample.invalid", str(err.exception))
                    with self.assertRaises(ValueError):
                        save()
                    self.assertEqual(path.read_text(), raw)

    def panel(self):
        p = server.LocalPanel.__new__(server.LocalPanel)
        p.credentials = MemoryCredentialStore()
        p.profiles = storage.load_profiles(self.app)
        p.adapter = MockAdapter(p.profiles)
        p.panel = Panel(p.adapter, mock=True)
        p.last_endpoint = storage.DEFAULT_ENDPOINT
        p.embedded_active = False
        p.embedded_save_error = ""
        p.embedded_options = p._load_embedded_options()
        p._config_gen = 0
        p.subscriptions, p.custom_rules = [], []
        p.direct_servers, p.direct_selections = [], {}
        p.stop_watch_stream = Mock()
        p._decorate_state = lambda state: state
        p.manage_direct_servers({**SERVER, "action": "add", "password": "fake-before"})
        self.sid = p.direct_servers[0]["id"]
        self.direct = storage.direct_file_for(self.app)
        self.before = self.direct.read_bytes()
        return p

    def backup(self):
        return {"format": storage.FULL_BACKUP_FORMAT, "version": 1,
                "scenes": [{"name": "new", "choices": {"Codex": "A"}}],
                "directServers": [{**SERVER, "id": self.sid, "name": "Backup"}],
                "trackedApps": {SYSTEM_ID: {"group": "TestGroup"}}}

    def assert_restored(self, p):
        self.assertEqual(self.direct.read_bytes(), self.before)
        self.assertEqual((p.direct_servers, p.direct_selections), storage.load_direct_config(self.app))
        self.assertEqual(p.credentials._data, {self.sid: "fake-before"})
        self.assertFalse(self.app.exists())
        self.assertEqual(p.profiles, storage.load_profiles(self.app))
        self.assertEqual(storage.load_scenes(self.db), [])

    def test_update_clear_delete_and_bypass_rollback_on_reload_error(self):
        for body in ({"action": "update", "password": "fake-after"},
                     {"action": "update", "clearPassword": True},
                     {"action": "delete", "confirm": True},
                     {"action": "bypass", "expected": clean_server(SERVER)["bypass"], "bypass": []}):
            with self.subTest(action=body):
                p = self.panel()
                p.embedded_active = True
                p._reload_embedded = Mock(side_effect=[AdapterError("fake-before"), {}])
                with self.assertRaisesRegex(AdapterError, "重载内核") as err:
                    p.manage_direct_servers({**SERVER, "id": self.sid, **body})
                self.assertNotIn("fake-before", str(err.exception))
                self.assertEqual(p._reload_embedded.call_count, 2)
                self.assertEqual(p._reload_embedded.call_args.kwargs["servers"], p.direct_servers)
                self.assert_restored(p)

    def test_staged_secret_write_raises_after_setting(self):
        p = self.panel()
        original = p.credentials.set
        def fail(key, value):
            original(key, value)
            raise OSError(value)
        with patch.object(p.credentials, "set", side_effect=fail):
            with self.assertRaisesRegex(AdapterError, "保存新凭据") as err:
                p.manage_direct_servers({**SERVER, "name": "New", "action": "add", "password": "fake-after"})
        self.assertNotIn("fake-after", str(err.exception))
        self.assert_restored(p)

    def test_clear_and_replace_use_new_keys_then_retire_old(self):
        p = self.panel()
        result = p.manage_direct_servers({**SERVER, "action": "update", "id": self.sid, "password": "fake-after"})
        key = result["servers"][0]["id"]
        self.assertNotEqual(key, self.sid)
        self.assertEqual(p.credentials._data, {key: "fake-after"})
        self.assertNotIn(b"fake-after", self.direct.read_bytes())
        p.manage_direct_servers({**SERVER, "action": "update", "id": key, "clearPassword": True})
        self.assertEqual(p.credentials._data, {})

    def test_delete_silent_failure(self):
        p = self.panel()
        with patch.object(p.credentials, "delete", return_value=None):
            with self.assertRaisesRegex(AdapterError, "清理旧凭据"):
                p.manage_direct_servers({"action": "delete", "id": self.sid, "confirm": True})
        self.assert_restored(p)

    def test_backup_second_write_failure_after_replace(self):
        p = self.panel()
        def fail(items):
            storage.write_profiles(self.app, items)
            raise OSError
        p.write_profiles = fail
        with self.assertRaisesRegex(AdapterError, "保存应用"):
            p.import_backup(self.backup())
        self.assert_restored(p)

    def test_backup_sql_readback_failure_rolls_back_all(self):
        p = self.panel()
        old = p.adapter
        with patch.object(storage, "_read_scenes", side_effect=ValueError):
            with self.assertRaisesRegex(AdapterError, "合并情景"):
                p.import_backup(self.backup())
        self.assertIs(old, p.adapter)
        self.assert_restored(p)

    def test_failed_sql_merge_preserves_existing_scenes_and_files(self):
        p = self.panel()
        storage.insert_scene(self.db, "existing", {"Codex": "B"})
        prior = storage.load_scenes(self.db)
        storage.write_profiles(self.app, p.profiles)
        original = self.app.read_bytes()
        read = storage._read_scenes
        def fail_while_merging(db):
            rows = read(db)
            if db.in_transaction:
                raise ValueError
            return rows
        with patch.object(storage, "_read_scenes", fail_while_merging):
            with self.assertRaisesRegex(AdapterError, "合并情景"):
                p.import_backup(self.backup())
        self.assertEqual(storage.load_scenes(self.db), prior)
        self.assertEqual(self.app.read_bytes(), original)
        self.assertEqual(self.direct.read_bytes(), self.before)
        self.assertEqual(p.credentials._data, {self.sid: "fake-before"})

    def test_corruption_after_startup_prevents_credential_or_runtime_mutation(self):
        p = self.panel()
        p.embedded_active = True
        p._reload_embedded = Mock()
        corrupt = json.dumps({"servers": [SERVER, {}]})
        self.direct.write_text(corrupt)
        with patch.object(p.credentials, "set") as write:
            with self.assertRaisesRegex(ValueError, "阻止覆盖"):
                p.manage_direct_servers({**SERVER, "action": "update", "id": self.sid, "password": "fake-after"})
        write.assert_not_called()
        p._reload_embedded.assert_not_called()
        self.assertEqual(self.direct.read_text(), corrupt)

    def test_credential_delete_raises_after_deleting_old_key(self):
        p = self.panel()
        remove = p.credentials.delete
        def fail(key):
            remove(key)
            if key == self.sid:
                raise OSError
        with patch.object(p.credentials, "delete", side_effect=fail):
            with self.assertRaisesRegex(AdapterError, "清理旧凭据"):
                p.manage_direct_servers({**SERVER, "action": "update", "id": self.sid, "password": "fake-after"})
        self.assert_restored(p)

    def test_backup_success_and_duplicate_skips_no_credential_reuse(self):
        p = self.panel()
        result = p.import_backup(self.backup())
        self.assertEqual(result["importedScenes"], 1)
        self.assertNotEqual(p.direct_servers[-1]["id"], self.sid)
        self.assertFalse(result["directServers"]["servers"][-1]["hasPassword"])
        again = p.import_backup(self.backup())
        for key in ("skippedApps", "skippedScenes", "skippedServers"):
            self.assertEqual(again[key], 1)

    def test_uncertain_runtime_still_restores_files_and_memory(self):
        p = self.panel()
        p.embedded_active = True
        def fail(**kwargs):
            p.direct_servers = kwargs["servers"]
            p.profiles = kwargs["profiles"]
            p.embedded_options["selections"] = {"Codex": "A"}
            storage.save_panel_settings(self.app, {"embeddedSelections": {"Codex": "A"}})
            raise OSError("fake-private")
        p._reload_embedded = Mock(side_effect=fail)
        with self.assertRaisesRegex(AdapterError, "未确认恢复.*内核") as err:
            p.import_backup(self.backup())
        self.assertNotIn("fake-private", str(err.exception))
        self.assertFalse(storage.settings_file_for(self.app).exists())
        self.assertEqual(p.embedded_options["selections"], {})
        self.assert_restored(p)

    def test_direct_listener_failure_restores_adapter(self):
        p = self.panel()
        with patch.object(DirectAdapter, "_start_listeners_locked"):
            p.adapter = DirectAdapter(p.direct_servers, p.credentials, p.profiles)
        original = p.adapter.current_selections()
        with patch.object(p.adapter, "add_system_profile", side_effect=OSError):
            with self.assertRaisesRegex(AdapterError, "本机转发"):
                p.import_backup(self.backup())
        self.assertEqual(p.adapter.current_selections(), original)
        self.assertEqual(set(p.adapter._servers), {"Sample"})
        self.assert_restored(p)

    def test_save_error_after_reload_restores_prior_settings_and_key(self):
        p = self.panel()
        p.embedded_active = True
        settings = storage.settings_file_for(self.app)
        original = b'{ "embeddedMixedPort": 9999 }\n'
        settings.write_bytes(original)
        def reload(**kwargs):
            storage.save_panel_settings(self.app, {"embeddedMixedPort": 10000})
            p.embedded_save_error = "fake-error"
            return {}
        p._reload_embedded = Mock(side_effect=reload)
        with self.assertRaisesRegex(AdapterError, "保存内核设置"):
            p.manage_direct_servers({**SERVER, "action": "update", "id": self.sid, "password": "fake-after"})
        self.assertEqual(p._reload_embedded.call_count, 2)
        self.assertEqual(settings.read_bytes(), original)
        self.assertEqual(p.embedded_save_error, "")
        self.assert_restored(p)

    def test_failed_disk_recovery_keeps_both_referenced_keys(self):
        p = self.panel()
        p.embedded_active = True
        p._reload_embedded = Mock(side_effect=[AdapterError("private"), {}])
        restore = storage.ConfigSnapshot.restore
        def fail_direct(snapshot):
            if snapshot.path == self.direct:
                raise OSError
            restore(snapshot)
        with patch.object(storage.ConfigSnapshot, "restore", fail_direct):
            with self.assertRaisesRegex(AdapterError, "未确认恢复.*服务器文件.*新凭据引用"):
                p.manage_direct_servers({**SERVER, "action": "update", "id": self.sid, "password": "fake-after"})
        persisted = storage.load_direct_config(self.app)[0][0]["id"]
        self.assertEqual(p.credentials.get(persisted), "fake-after")
        self.assertEqual(p.credentials.get(self.sid), "fake-before")
        self.assertEqual(p.direct_servers[0]["id"], self.sid)

    def test_failed_rollback_attempt_reports_both_errors_and_cleans_unused_key(self):
        p = self.panel()
        p.embedded_active = True
        p._reload_embedded = Mock(side_effect=OSError("private"))
        with self.assertRaisesRegex(AdapterError, "重载内核失败.*未确认恢复.*内核与选路"):
            p.manage_direct_servers({**SERVER, "action": "update", "id": self.sid, "password": "fake-after"})
        self.assert_restored(p)

    def test_failed_delete_recovers_direct_choice_and_history(self):
        p = self.panel()
        with patch.object(DirectAdapter, "_start_listeners_locked"):
            p.adapter = DirectAdapter(p.direct_servers, p.credentials, p.profiles)
        original = p.adapter.current_selections()
        p.adapter._runtime["Sample"]["history"].append({"delay": 91})
        body = {"action": "delete", "id": self.sid, "confirm": True}
        with self.assertRaises(server.RouteImpact) as impact:
            p.manage_direct_servers(body)
        with patch.object(storage, "save_direct_config", side_effect=OSError):
            with self.assertRaisesRegex(AdapterError, "保存手动服务器"):
                p.manage_direct_servers({**body, "impactToken": impact.exception.token})
        self.assertEqual(p.adapter.current_selections(), original)
        self.assertEqual(p.adapter._runtime["Sample"]["history"], [{"delay": 91}])
        self.assert_restored(p)
