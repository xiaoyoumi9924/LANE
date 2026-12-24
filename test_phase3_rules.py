"""Scoped domain rules. Only fabricated profiles, memory snapshots and temporary files."""
import ipaddress
import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import server
import storage
from adapter import AdapterError, bindings_for
from core import Panel
from desktop_apps import SYSTEM_ID, listener_name
from mihomo_config import build_runtime_config


APP = "mac:" + "a" * 24
OTHER = "mac:" + "b" * 24
MAIN = "/Sample.app/Contents/MacOS/Sample"
HELPER = "/Sample.app/Frameworks/Helper (GPU) [a]+.x"
BASE = {"scope": APP, "type": "DOMAIN-SUFFIX", "payload": "school.invalid", "policy": "DIRECT"}


def simulate(config, path, host, ip="203.0.113.1"):
    """Interpret generated process, domain, no-resolve LAN and MATCH entries only."""
    def matches(kind, value):
        if kind == "PROCESS-PATH":
            return path == value
        if kind == "PROCESS-PATH-REGEX":
            return re.search(value.replace(r"\z", r"\Z"), path) is not None
        if kind == "PROCESS-NAME":
            return path.split("/")[-1] == value
        if kind == "DOMAIN":
            return host == value
        if kind == "DOMAIN-SUFFIX":
            return host == value or host.endswith("." + value)
        if kind == "DOMAIN-KEYWORD":
            return value in host
        if kind in ("IP-CIDR", "IP-CIDR6"):
            return ipaddress.ip_address(ip) in ipaddress.ip_network(value)
        raise AssertionError(kind)

    def walk(rules):
        for rule in rules:
            if rule.startswith("SUB-RULE,"):
                condition = re.fullmatch(r"SUB-RULE,\(([^,]+),([^(),]+)\),([^,]+)", rule)
                kind, value, sub = condition.groups()
                if matches(kind, value):
                    result = walk(config["sub-rules"][sub])
                    if result != "PASS":
                        return result
            elif rule.startswith("MATCH,"):
                return rule.split(",")[1]
            else:
                kind, value, target, *_ = rule.split(",")
                if matches(kind, value):
                    return target
    return walk(config["rules"])


class ScopedRules(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.app = Path(root.name) / "tracked.json"
        files = patch.multiple(server, APP_FILE=self.app, SCENE_FILE=self.app.with_suffix(".sqlite3"))
        files.start()
        self.addCleanup(files.stop)
        p = self.panel = server.LocalPanel.__new__(server.LocalPanel)
        p.adapter, p.panel = Mock(), Mock()
        p.embedded_options, p.embedded_save_error = {}, ""
        p.embedded_active, p._config_gen = False, 0
        p.profiles = {
            APP: {"label": "Sample", "group": "First", "paths": [MAIN, HELPER, "/extra"]},
            OTHER: {"label": "Sample", "group": "Second", "paths": ["/other/Sample"]},
            "Codex": {"label": "Legacy", "group": "Legacy", "legacy": True, "paths": ["/extra/Codex"]},
        }
        p.custom_rules, p.subscriptions, p.direct_servers = [], [], []
        p._capture_selections = Mock(return_value={})
        p._reload_embedded = Mock(return_value={"mock": True})

    def change(self, action="add", **fields):
        return self.panel.manage_custom_rules(dict(action=action, confirm=True,
                                                   revision=self.panel.custom_rule_list()["revision"], **fields))

    def config(self, lan=False, rules=None):
        return build_runtime_config(self.panel.profiles, [], [], options={
            "customRules": self.panel.custom_rules if rules is None else rules,
            "lanDirect": lan, "chinaDirect": False})

    def test_only_exact_paths_including_helper_and_no_name_leak(self):
        self.change(**BASE)
        self.change(**{**BASE, "scope": "Codex"})
        self.change(**{**BASE, "policy": "REJECT", "type": "DOMAIN", "payload": "api.school.invalid"})
        for lan in (False, True):
            cfg = self.config(lan)
            self.assertFalse(any("school.invalid" in r for r in cfg["rules"]))
            for path in (MAIN, HELPER, "/extra"):
                self.assertEqual(simulate(cfg, path, "api.school.invalid", "fd00::2"), "REJECT")
                self.assertEqual(simulate(cfg, path, "school.invalid"), "DIRECT")
                self.assertEqual(simulate(cfg, path, "x.school.invalid"), "DIRECT")
                self.assertEqual(simulate(cfg, path, "notschool.invalid"), "First")
                for ip in ("fd00::1", "10.1.2.3"):
                    self.assertEqual(simulate(cfg, path, "other.invalid", ip), "DIRECT" if lan else "First")
            for path, target in (("/other/Sample", "Second"), (HELPER + ".copy", "PP-System"),
                                 ("/unknown", "PP-System"), ("/extra/Codex", "DIRECT"),
                                 ("/elsewhere/Codex", "Legacy")):
                self.assertEqual(simulate(cfg, path, "api.school.invalid"), target)

    def test_invalid_or_ambiguous_scope_never_falls_through_to_global(self):
        for update in ({"scope": ""}, {"scope": None}, {"scope": []}, {"scope": SYSTEM_ID},
                       {"scope": "mac:" + "1"*24}, {"policy": "PROXY"}, {"policy": "First"},
                       {"type": "IP-CIDR", "payload": "10.0.0.0/8"}, {"type": "PROCESS-NAME"},
                       {"payload": "abc,REJECT"}, {"payload": "*.example.invalid"}, {"payload": "a..b"}):
            rule = {**BASE, **update}
            with self.subTest(rule=rule):
                with self.assertRaises(ValueError):
                    self.change(**rule)
                with self.assertRaises(ValueError):
                    self.config(rules=[rule])
        for paths in ([], [MAIN], [MAIN.lower()]):
            profiles = {**self.panel.profiles, OTHER: {**self.panel.profiles[OTHER], "paths": paths}}
            with self.assertRaises(ValueError):
                self.panel._validate_rule_targets(rule={**BASE, "scope": OTHER}, profiles=profiles)
        self.assertEqual(self.panel.custom_rules, [])

    def test_scope_local_order_same_domain_reload_disable_edit_delete_and_undo(self):
        first = self.change(**BASE)["rules"][0]
        self.change(type=BASE["type"], payload=BASE["payload"], policy="REJECT")
        self.change(**{**BASE, "scope": OTHER, "policy": "REJECT"})
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.change(**{**BASE, "payload": "SCHOOL.INVALID"})
        second = self.change(**{**BASE, "type": "DOMAIN", "policy": "REJECT"})["rules"][0]
        self.assertEqual(simulate(self.config(), MAIN, "school.invalid"), "REJECT")
        self.change("move", id=first["id"], delta=-1)
        self.assertEqual(simulate(self.config(), MAIN, "school.invalid"), "DIRECT")
        self.assertEqual(simulate(self.config(), "/other/Sample", "school.invalid"), "REJECT")
        self.assertEqual(simulate(self.config(), "/other", "school.invalid"), "REJECT")
        with self.assertRaises(ValueError):
            self.change("move", id=first["id"], delta=-1)
        self.change("toggle", id=first["id"])
        self.assertEqual(simulate(self.config(), MAIN, "school.invalid"), "REJECT")
        self.change("edit", id=second["id"], **{**BASE, "type": "DOMAIN", "payload": "new.invalid", "policy": "REJECT"})
        self.assertEqual(simulate(self.config(), MAIN, "school.invalid"), "First")
        self.assertEqual(storage.load_custom_rules(self.app), self.panel.custom_rules)
        self.assertEqual(json.loads(storage.custom_rules_file_for(self.app).read_text())["version"], 2)
        deleted = self.change("delete", id=second["id"])
        self.assertEqual(simulate(self.config(), MAIN, "new.invalid"), "First")
        self.change("undo", undoToken=deleted["undoToken"])
        self.assertEqual(simulate(self.config(), MAIN, "new.invalid"), "REJECT")
        with self.assertRaises(ValueError):
            self.change("undo", undoToken=deleted["undoToken"])

    def test_confirmation_stale_paths_scope_change_and_app_removal(self):
        p = self.panel
        command = {**BASE, "action": "add", "revision": p.custom_rule_list()["revision"]}
        with self.assertRaisesRegex(ValueError, "确认"):
            p.manage_custom_rules(command)
        p.profiles[APP]["paths"].append("/new")
        with self.assertRaisesRegex(ValueError, "变化"):
            p.manage_custom_rules({**command, "confirm": True})
        item = self.change(**BASE)["rules"][0]
        with self.assertRaisesRegex(ValueError, "作用范围"):
            self.change("edit", id=item["id"], policy="DIRECT", type="DOMAIN", payload="x.invalid")
        profiles = {OTHER: p.profiles[OTHER]}
        with self.assertRaises(ValueError):
            p._validate_rule_targets(profiles=profiles)
        self.change("toggle", id=item["id"])
        p._validate_rule_targets(profiles=profiles)
        p.profiles = profiles
        with self.assertRaises(ValueError):
            self.change("toggle", id=item["id"])
        self.change("delete", id=item["id"])
        self.assertEqual(storage.load_custom_rules(self.app), [])

    def test_failed_reload_does_not_commit_reorder(self):
        first = self.change(**BASE)["rules"][0]
        self.change(**{**BASE, "type": "DOMAIN", "policy": "REJECT"})
        p = self.panel
        p.embedded_active = True
        p._reload_embedded.side_effect = [AdapterError("模拟失败"), {}]
        before = p.custom_rule_list()
        with self.assertRaises(AdapterError):
            self.change("move", id=first["id"], delta=-1)
        self.assertEqual(p.custom_rule_list(), before)
        self.assertEqual(storage.load_custom_rules(self.app), before["rules"])

    def test_evidence_needs_exact_owner_host_rule_and_chain(self):
        self.change(**BASE)
        adapter = self.panel._embedded_adapter("http://127.0.0.1:1", self.panel.profiles, self.panel.custom_rules)
        self.addCleanup(adapter.close)
        panel = Panel(adapter)
        proxies = {"First": {"type": "Selector", "all": ["A"], "now": "A"}}
        rules = [{"type": "SubRule", "payload": "PROCESS-PATH," + HELPER, "proxy": "domains-" + listener_name(APP)},
                 {"type": "ProcessPath", "payload": HELPER, "proxy": "First"},
                 {"type": "DomainSuffix", "payload": "school.invalid", "proxy": "DIRECT"}]
        bindings = bindings_for(adapter.groups, proxies, rules, "rule", adapter.app_specs)
        self.assertTrue(bindings[APP]["valid"])
        for index, (host, payload, chain, expected) in enumerate((
                ("a.school.invalid", "school.invalid", ["DIRECT"], "一致"),
                ("notschool.invalid", "school.invalid", ["DIRECT"], "不一致"),
                ("a.school.invalid", "invalid", ["DIRECT"], "不一致"),
                ("a.school.invalid", "school.invalid", ["REJECT"], "不一致"))):
            connection = dict(id=str(index), start=(datetime.now(timezone.utc)+timedelta(seconds=index+1)).isoformat(),
                              metadata=dict(host=host, processPath=HELPER), rule="DomainSuffix",
                              rulePayload=payload, chains=chain)
            panel._ingest_connections(dict(bindings=bindings, proxies=proxies, rules=rules, connections=[connection]))
            _, _, status, evidence = panel.recent[APP]
            self.assertEqual(status, expected)
            if expected == "一致":
                self.assertIn("域名例外", evidence["note"])
                self.assertNotIn("ruleIndex", evidence)
        # A coincidental global hit cannot verify a missing process sub-rule.
        rules.pop(0)
        bindings = bindings_for(adapter.groups, proxies, rules, "rule", adapter.app_specs)
        connection.update(id="global", chains=["DIRECT"])
        panel._ingest_connections(dict(bindings=bindings, proxies=proxies, rules=rules, connections=[connection]))
        self.assertEqual(panel.recent[APP][2], "未验证")
