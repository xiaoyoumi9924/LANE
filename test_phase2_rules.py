"""Phase 2 rule regressions. Only generated data, temporary files and mock reloads."""
import ipaddress
import json
import plistlib
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import server
import storage
from desktop_apps import DEFAULT_APPS, SYSTEM, SYSTEM_ID, clean_extra_paths, inspect_bundle, rule_plan
from direct_proxy import clean_server
from mihomo_config import AUTO_GROUP_NAME, FALLBACK_GROUP_NAME, InvalidRulePolicy, build_runtime_config


def rule(policy, host="example.invalid", enabled=True):
    return storage.clean_custom_rule({"type": "DOMAIN", "payload": host, "policy": policy, "enabled": enabled})


class RuleTargetTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.app = Path(root.name) / "tracked.json"
        files = patch.multiple(server, APP_FILE=self.app, SCENE_FILE=self.app.with_suffix(".sqlite3"))
        files.start()
        self.addCleanup(files.stop)
        p = self.p = server.LocalPanel.__new__(server.LocalPanel)
        p.adapter, p.panel = Mock(), Mock()
        p.embedded_options, p.embedded_save_error = {}, ""
        p.embedded_active, p._config_gen = False, 0
        p.profiles = {"Codex": {**DEFAULT_APPS["Codex"], "group": "PP-System"}}
        p.custom_rules, p.subscriptions, p.direct_servers, p.direct_selections = [], [], [], {}
        p._capture_selections = Mock(return_value={})
        p._reload_embedded = Mock(return_value={"mock": True})

    def test_targets_match_generated_config_without_dedicated_groups(self):
        p = self.p
        self.assertEqual(p.custom_rule_list()["targets"]["groups"], ["PP-System-2"])
        p.direct_servers = [clean_server({"scheme": "http", "host": "proxy.invalid", "name": "Manual", "port": 80})]
        self.assertEqual(p.custom_rule_list()["targets"], {
            "defaultGroup": "PP-System-2", "groups": ["PP-System-2", AUTO_GROUP_NAME, FALLBACK_GROUP_NAME],
            "manualNodes": ["Manual"]})
        for policy in ("PP-System", "GLOBAL", "Missing"):
            with self.assertRaises(InvalidRulePolicy):
                p.manage_custom_rules({**rule(policy), "action": "add"})
            with self.assertRaises(InvalidRulePolicy):
                build_runtime_config(p.profiles, [], p.direct_servers, options={"customRules": [rule(policy)]})
        self.assertFalse(storage.custom_rules_file_for(self.app).exists())
        for i, policy in enumerate(("PROXY", "PP-System-2", AUTO_GROUP_NAME, FALLBACK_GROUP_NAME,
                                    "Manual", "DIRECT", "REJECT")):
            p.manage_custom_rules({**rule(policy, f"{i}.invalid"), "action": "add"})
        cfg = build_runtime_config(p.profiles, [], p.direct_servers, options={"customRules": p.custom_rules})
        self.assertIn("DOMAIN,0.invalid,PP-System-2", cfg["rules"])
        self.assertIn("DOMAIN,1.invalid,PP-System-2", cfg["rules"])
        self.assertEqual(cfg["rules"][-1], "MATCH,PP-System-2")

    def test_preview_stale_confirmation_and_atomic_repair(self):
        p = self.p
        p.custom_rules = [rule("PP-System"), rule("DIRECT", "keep.invalid"), rule("PP-System", "off.invalid", False)]
        storage.save_custom_rules(self.app, p.custom_rules)
        before = p.custom_rule_list()
        self.assertEqual(before["rules"], storage.load_custom_rules(self.app))
        self.assertEqual(before["repair"]["ids"], [p.custom_rules[0]["id"], p.custom_rules[2]["id"]])
        with self.assertRaisesRegex(InvalidRulePolicy, "专用组"):
            p.manage_custom_rules({"action": "toggle", "id": p.custom_rules[2]["id"]})
        command = {"action": "repair", "token": before["repair"]["token"]}
        with self.assertRaisesRegex(ValueError, "确认"):
            p.manage_custom_rules(command)
        p.profiles[SYSTEM_ID] = {**SYSTEM, "group": "Default"}
        with self.assertRaisesRegex(ValueError, "变化"):
            p.manage_custom_rules({**command, "confirm": True})
        self.assertEqual(before["rules"], storage.load_custom_rules(self.app))
        p.embedded_active = True
        repair = p.custom_rule_list()["repair"]
        result = p.manage_custom_rules({"action": "repair", "token": repair["token"], "confirm": True})
        p._reload_embedded.assert_called_once_with(restore={})
        self.assertNotIn("repair", result)
        expected = [{**r, "policy": "PROXY"} if r["policy"] == "PP-System" else r for r in before["rules"]]
        self.assertEqual(result["rules"], expected)
        self.assertEqual(storage.load_custom_rules(self.app), expected)
        cfg = build_runtime_config(p.profiles, [], [], options={"customRules": expected})
        self.assertIn("DOMAIN,example.invalid,Default", cfg["rules"])
        self.assertNotIn("DOMAIN,off.invalid,Default", cfg["rules"])

    def test_failed_repair_restores_original_disk_and_memory(self):
        p = self.p
        p.custom_rules = [rule("PP-System")]
        storage.save_custom_rules(self.app, p.custom_rules)
        path = storage.custom_rules_file_for(self.app)
        raw = path.read_bytes()
        p.embedded_active = True
        p._reload_embedded.side_effect = [RuntimeError("mock failure"), {}]
        before = p.custom_rule_list()
        with self.assertRaisesRegex(RuntimeError, "mock failure"):
            p.manage_custom_rules({"action": "repair", "confirm": True, "token": before["repair"]["token"]})
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(p.custom_rule_list(), before)
        self.assertEqual(p._reload_embedded.call_count, 2)

    def test_backup_cannot_take_over_default_target_even_while_offline(self):
        p = self.p
        p.profiles = {}
        p.custom_rules = [rule("PP-System")]
        backup = {"format": storage.FULL_BACKUP_FORMAT, "version": 1, "scenes": [], "directServers": [],
                  "trackedApps": {"Codex": {"group": "PP-System"}}}
        for p.embedded_active in (False, True):
            with self.assertRaisesRegex(InvalidRulePolicy, "专用组"):
                p.import_backup(backup)
            p._reload_embedded.assert_not_called()
            self.assertEqual(p.profiles, {})
            self.assertFalse(list(self.app.parent.iterdir()))

    def test_unsafe_helper_reported_before_new_profile_or_backup_write(self):
        def fake_bundle(bundle, name):
            folder = bundle / "Contents" / "MacOS"
            folder.mkdir(parents=True)
            (folder.parent / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": name}))
            exe = folder / name
            exe.touch(mode=0o700)

        bundle = self.app.parent / "Sample.app"
        fake_bundle(bundle, "Sample")
        fake_bundle(bundle / "Contents" / "Helpers" / "Worker.app", "Worker, unsafe")
        fake_bundle(bundle / "Contents" / "Helpers" / "Good.app", "Good (Renderer)")
        spec = inspect_bundle(bundle, helpers=True)
        self.assertEqual(len(spec["paths"]), 2)
        with self.assertRaisesRegex(ValueError, "Worker, unsafe"):
            self.p.change_profiles({"action": "add", "path": str(bundle)})
        with self.assertRaisesRegex(ValueError, "Worker, unsafe"):
            self.p.import_backup({"format": storage.FULL_BACKUP_FORMAT, "version": 1, "scenes": [],
                                  "directServers": [], "trackedApps": {spec["id"]: {"group": "Sample",
                                                                                     "bundle": str(bundle)}}})
        self.assertFalse(self.app.exists())
        storage.write_profiles(self.app, {spec["id"]: {**spec, "group": "Sample"}})
        loaded = storage.load_profiles(self.app)
        self.assertEqual(loaded[spec["id"]]["paths"], spec["paths"])
        cfg = build_runtime_config(loaded, [], [])
        self.assertTrue(any("Good (Renderer),Sample" in r for r in cfg["rules"]))

    def test_forward_only_fields_stay_local_to_server(self):
        srv = clean_server({"scheme": "socks5", "host": "proxy.invalid", "name": "Manual", "port": 1080,
                            "proxyDns": False, "bypass": ["special.invalid", "fd00::/8"]})
        storage.save_direct_config(self.app, [srv], {})
        [loaded], _ = storage.load_direct_config(self.app)
        self.assertEqual(loaded, srv)
        cfg = build_runtime_config({}, [], [loaded])
        self.assertNotIn("special.invalid", json.dumps(cfg))
        self.assertNotIn("proxyDns", cfg["proxies"][0])
        self.assertNotIn("bypass", cfg["proxies"][0])


def simulate(rules, sub_rules, path, address):
    """Interpret only the generated process, LAN CIDR and fallback rules in order."""
    ip = ipaddress.ip_address(address)

    def matches(kind, payload):
        if kind == "PROCESS-PATH-REGEX":
            return re.search(payload.replace(r"\z", r"\Z"), path, re.IGNORECASE) is not None
        if kind == "PROCESS-PATH":
            return path == payload
        return kind == "PROCESS-NAME" and path.rsplit("/", 1)[-1] == payload

    for entry in rules:
        if entry.startswith("SUB-RULE,"):
            match = re.fullmatch(r"SUB-RULE,\(([^,]+),([^(),]+)\),([^,]+)", entry)
            if not match:
                raise AssertionError(f"unparseable condition {entry}")
            kind, payload, sub = match.groups()
            if matches(kind, payload):
                for child in sub_rules[sub]:
                    if child == "MATCH,PASS":
                        break
                    _, net, target, flag = child.split(",")
                    if flag != "no-resolve":
                        raise AssertionError(child)
                    if ip in ipaddress.ip_network(net):
                        return target
        elif entry.startswith("MATCH,"):
            return entry.split(",")[1]
        else:
            kind, payload, target = entry.split(",", 2)
            if matches(kind, payload):
                return target


class LanRuleTests(unittest.TestCase):
    main = "/Example.app/Contents/MacOS/Example"
    helper = r"/Example.app/Helper (GPU) [a]+.x$|\b"
    profiles = {
        "mac:sample": {"label": "Example", "group": "ExampleOnly", "paths": [main, helper]},
        "Codex": {**DEFAULT_APPS["Codex"], "group": "LegacyOnly", "paths": ["/extra/tool"]},
        "Antigravity": {**DEFAULT_APPS["Antigravity"], "group": "NameOnly"},
    }

    def test_scoped_lan_then_exact_process_then_fallback(self):
        cfg = build_runtime_config(self.profiles, [], [], options={"lanDirect": True, "chinaDirect": False})
        plan = rule_plan(self.profiles, {a: s["group"] for a, s in self.profiles.items()}, ["Node"],
                         {"lanDirect": True})
        self.assertEqual(json.loads(plan["rules"]), cfg["rules"][:-1])
        for name, entries in cfg["sub-rules"].items():
            self.assertIn(name, plan["subRulesYaml"])
            self.assertEqual(entries[-1], "MATCH,PASS")
        for path, group in [(self.main, "ExampleOnly"), (self.helper, "ExampleOnly"), ("/extra/tool", "LegacyOnly"),
                            ("/other/Codex", "LegacyOnly"), ("/other/Antigravity", "NameOnly"),
                            (self.helper + "-other", "PP-System"), ("/unrelated", "PP-System")]:
            for addr in ("127.0.0.1", "192.168.3.4", "172.16.2.3", "10.1.2.3", "169.254.1.2",
                         "::1", "fd00::1", "fe80::3", "203.0.113.4", "2001:db8::1"):
                with self.subTest(path=path, addr=addr):
                    route = simulate(cfg["rules"], cfg["sub-rules"], path, addr)
                    lan = addr not in ("203.0.113.4", "2001:db8::1")
                    self.assertEqual(route, "DIRECT" if lan and group != "PP-System" else group)

    def test_lan_off_and_unsafe_path(self):
        cfg = build_runtime_config(self.profiles, [], [], options={"lanDirect": False})
        self.assertNotIn("sub-rules", cfg)
        self.assertEqual(simulate(cfg["rules"], {}, self.helper, "fd00::1"), "ExampleOnly")
        self.assertEqual(simulate(cfg["rules"], {}, "/other/Codex", "10.0.0.1"), "LegacyOnly")
        for path in ("/unsafe,entry", "/unsafe\nentry", "/unsafe "):
            with self.assertRaises(ValueError):
                clean_extra_paths([path])
            with self.assertRaises(ValueError):
                build_runtime_config({"app": {"paths": [path]}}, [], [])


if __name__ == "__main__":
    unittest.main()
