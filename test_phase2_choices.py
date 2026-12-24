"""Phase 2 selection/old connection tests, with in-memory adapters and no server sockets."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from threading import RLock
import unittest
from unittest.mock import patch

from adapter import MockAdapter
from core import Panel
from server import LocalPanel, POST_ROUTES


def row(state, app="Codex"):
    return next(r for r in state["apps"] if r["app"] == app)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.adapter = MockAdapter()
        self.panel = Panel(self.adapter, mock=True)
        self.server = LocalPanel.__new__(LocalPanel)
        self.server.panel = self.panel
        self.server.adapter = self.adapter
        self.server.lock = RLock()
        self.server._config_gen = 1
        self.server.embedded_active = False
        self.server._decorate_state = lambda state: state
        self.scenes = [{"name": "work", "choices": {"Codex": "C", "Antigravity": "B"}}]
        self.server.saved_scenes = lambda: deepcopy(self.scenes)

    def add(self, cid, app="Codex", start="2025-01-01T00:00:00.000000001Z"):
        group = self.adapter.groups[app]
        rule = self.adapter.app_rules[app]
        item = {"id": cid, "start": start, "metadata": {
            "process": app, "processPath": rule["payload"], "network": "tcp", "host": "example.test",
        }, "rule": rule["type"], "rulePayload": rule["payload"],
            "chains": [self.adapter.proxies[group]["now"], group]}
        self.adapter.connections.append(item)
        return item

    def ids(self):
        return {c["id"] for c in self.adapter.connections}

    def close(self, old, **overrides):
        body = dict(confirm=True, app=old["app"], connections=old["staleConnections"],
                    source=old["staleSource"], operation=old["staleOperation"])
        return self.server.action("/api/close-connections", {**body, **overrides})

    def preview(self, close=False):
        scene = deepcopy(self.scenes[0])
        return self.server.action("/api/preview", dict(choices=scene["choices"], scene=scene,
                                                      source=self.panel.traffic_source, closeOld=close))

    def apply(self, preview, **overrides):
        return self.server.action("/api/apply", dict(confirm=True, token=preview["token"], **overrides))

    def test_no_cleanup_from_initial_load_reset_or_reload(self):
        self.add("previous")
        self.assertEqual(row(self.panel.state())["staleCount"], 0)
        old = row(self.apply(self.preview()))
        self.assertEqual(old["staleCount"], 1)
        self.assertEqual(row(Panel(self.adapter, mock=True).state())["staleCount"], 0)
        self.panel.invalidate_routing()
        self.assertEqual(row(self.panel.state())["staleCount"], 0)
        with self.assertRaises(ValueError):
            self.close(old)

    def test_new_traffic_during_both_apply_and_undo_survives(self):
        self.add("a")
        self.add("b", "Antigravity")
        select = self.adapter.select
        emitted = []

        def write(app, node):
            select(app, node)
            cid = f"{app}-{node}"
            self.add(cid, app, datetime.now(timezone.utc).isoformat())
            emitted.append(cid)

        with patch.object(self.adapter, "select", side_effect=write):
            plan = self.panel.preview({"Codex": "B", "Antigravity": "A"})
            after = self.panel.apply(plan["token"])
            for r in after["apps"]:
                self.assertEqual(r["staleCount"], 1)
                self.assertNotIn(r["staleConnections"][0]["id"], emitted)
            before_undo = self.ids()
            restored = self.panel.undo(after["undoChanges"])
        for r in restored["apps"]:
            self.assertEqual(r["staleCount"], 2)
            self.assertTrue({c["id"] for c in r["staleConnections"]} <= before_undo)
            self.assertNotEqual(row(after, r["app"])["staleOperation"], r["staleOperation"])
            with self.assertRaises(ValueError):
                self.close(row(after, r["app"]))
            self.assertEqual(self.close(r)["closed"], 2)
        self.assertEqual(self.ids(), set(emitted[2:]))

    def test_manual_cross_source_replay_missing_or_forged_identity(self):
        self.add("old")
        self.add("other", "Antigravity")
        old = row(self.apply(self.preview()))
        for fields in [dict(confirm=False), dict(source="stale"), dict(operation="stale"),
                       dict(app="Antigravity"), dict(connections=["old"]),
                       dict(connections=[dict(id="old", start="wrong")])]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.close(old, **fields)
        self.assertEqual(self.ids(), {"old", "other"})
        self.assertEqual(self.close(old)["closed"], 1)
        with self.assertRaises(ValueError):
            self.close(old)
        self.assertEqual(self.ids(), {"other"})

    def test_manual_only_intersection_and_nanosecond_start(self):
        for cid in ("ok", "gone", "reused", "moved", "duplicate"):
            self.add(cid)
        old = row(self.apply(self.preview()))
        by_id = {conn["id"]: conn for conn in self.adapter.connections}
        self.adapter.connections.remove(by_id["gone"])
        by_id["reused"]["start"] = "2025-01-01T00:00:00.000000002Z"
        by_id["moved"]["metadata"] = self.add("extra", "Antigravity")["metadata"]
        self.add("duplicate")
        self.add("late-but-backdated")
        result = self.close(old)
        self.assertEqual((result["closed"], result["gone"]), (1, 4))
        self.assertEqual(self.ids(), {"moved", "reused", "duplicate", "extra", "late-but-backdated"})
        self.assertEqual(row(result["state"])["staleCount"], 0)

    def test_linked_freezes_64_and_manual_has_real_total(self):
        for index in range(115):
            self.add(str(index))
        self.add("other", "Antigravity")
        preview = self.preview(True)
        self.assertEqual(preview["changes"][0]["closeCount"], 64)
        self.adapter.connections.pop(0)
        self.add("late")
        applied = self.apply(preview)
        self.assertEqual(self.ids(), {str(i) for i in range(64, 115)} | {"late", "other"})
        old = row(applied)
        self.assertEqual((old["staleCount"], len(old["staleConnections"])), (52, 20))
        remaining = row(self.close(old)["state"])
        self.assertEqual((remaining["staleCount"], len(remaining["staleConnections"])), (32, 20))

    def test_linked_checks_owner_and_start_again_after_write(self):
        reused = self.add("reused")
        moved = self.add("moved")
        self.add("ok")
        preview = self.preview(True)
        select = self.adapter.select

        def write(app, node):
            select(app, node)
            reused["start"] = "2025-03-01T00:00:00Z"
            moved["metadata"] = self.add("other", "Antigravity")["metadata"]
            self.add("new")

        with patch.object(self.adapter, "select", side_effect=write):
            state = self.apply(preview)
        self.assertEqual(self.ids(), {"reused", "moved", "other", "new"})
        self.assertEqual(row(state)["staleCount"], 0)
        self.assertIn("断开 1 条旧连接", state["history"][0]["detail"])

    def test_linked_never_backfills_preview_or_closes_on_failure(self):
        old = self.add("preview")
        preview = self.preview(True)
        old["start"] = "2025-03-01T00:00:00Z"
        self.add("unseen")
        self.assertEqual(row(self.apply(preview))["staleCount"], 2)
        self.assertEqual(self.ids(), {"preview", "unseen"})
        self.adapter.fail_next("Antigravity")
        plan = self.panel.preview({"Codex": "B", "Antigravity": "A"}, close_old=True)
        with self.assertRaises(ValueError):
            self.panel.apply(plan["token"])
        self.assertEqual(self.ids(), {"preview", "unseen"})
        self.assertEqual(row(self.panel.state())["staleCount"], 0)

    def test_freezes_server_diff_even_when_response_mutated(self):
        self.adapter.proxies["C"]["provider-name"] = "One"
        plan = self.preview()
        self.assertEqual(plan["source"], self.panel.traffic_source)
        self.assertEqual([c["app"] for c in plan["changes"]], ["Codex"])
        self.assertEqual(plan["changes"][0]["toSource"], "One")
        plan["changes"][0]["to"] = "B"
        state = self.apply(plan)
        self.assertEqual(row(state)["selected"], "C")
        with self.assertRaises(ValueError):
            self.apply(plan)

    def test_unchanged_row_drift_blocks_entire_transaction(self):
        plan = self.preview(True)
        self.adapter.select("Antigravity", "A")
        with patch.object(self.adapter, "select") as write, self.assertRaisesRegex(ValueError, "重新预览"):
            self.apply(plan)
        write.assert_not_called()
        self.assertEqual(row(self.panel.state())["selected"], "A")

    def test_drift_during_write_prevents_linked_cleanup_and_reverts_only_our_row(self):
        self.add("old")
        preview = self.preview(True)
        select = self.adapter.select

        def write(app, node):
            select(app, node)
            if node == "C":
                select("Antigravity", "A")

        with patch.object(self.adapter, "select", side_effect=write), self.assertRaises(ValueError):
            self.apply(preview)
        state = self.panel.state()
        self.assertEqual(row(state)["selected"], "A")
        self.assertEqual(row(state, "Antigravity")["selected"], "A")
        self.assertEqual(self.ids(), {"old"})
        self.assertEqual(row(state)["staleCount"], 0)

    def test_rejects_scene_mismatch_and_stale_source_before_preview(self):
        scene = self.scenes[0]
        for body in [dict(choices={"Codex": "B"}, scene=scene),
                     dict(choices=scene["choices"], scene=scene, source="old")]:
            with self.assertRaises(ValueError):
                self.server.action("/api/preview", body)
        self.assertIsNone(self.panel.pending)

    def test_64_app_preview_and_undo_fit_route_limits(self):
        specs = {"mac:" + format(index, "024x"): {"label": f"应用 {index}"} for index in range(64)}
        self.server.adapter = self.adapter = MockAdapter(app_specs=specs)
        self.server.panel = self.panel = Panel(self.adapter, mock=True)
        self.scenes[0]["choices"] = {app: "B" for app in specs}
        self.adapter.proxies["B"]["provider-name"] = "订阅" * 20
        preview = self.preview(True)
        state = self.apply(preview)
        undo = dict(confirm=True, expected=state["undoChanges"])
        self.assertEqual(len(undo["expected"]), 64)
        self.assertLess(len(json.dumps(undo, ensure_ascii=False).encode()), POST_ROUTES["/api/undo"].max_bytes)
        restored = self.server.action("/api/undo", undo)
        self.assertTrue(all(r["selected"] == "A" for r in restored["apps"]))

    def test_source_binding_and_saved_scene_drift_consume_token(self):
        for kind in ("provider", "source", "generation", "scene", "binding", "refresh"):
            with self.subTest(kind=kind):
                self.adapter.proxies["C"]["provider-name"] = "original"
                plan = self.preview()
                if kind == "provider":
                    self.adapter.proxies["C"]["provider-name"] = "changed"
                elif kind == "source":
                    self.panel.traffic_source = "changed"
                elif kind == "generation":
                    self.server._config_gen += 1
                elif kind == "scene":
                    self.scenes[0]["name"] = "renamed"
                elif kind == "binding":
                    self.adapter.app_specs["Codex"]["label"] = "changed"
                else:
                    self.panel.invalidate_routing()
                with self.assertRaises(ValueError):
                    self.apply(plan)
                with self.assertRaises(ValueError):
                    self.apply(plan)
                self.assertEqual(row(self.panel.state())["selected"], "A")

    def test_expired_or_expanded_preview_never_writes(self):
        self.add("old")
        preview = self.preview()
        with self.assertRaises(ValueError):
            self.apply(preview, closeOld=True)
        preview = self.preview(True)
        with patch("core.time.monotonic", return_value=self.panel.pending.deadline), self.assertRaises(ValueError):
            self.apply(preview)
        self.assertEqual(self.ids(), {"old"})
        self.assertEqual(row(self.panel.state())["selected"], "A")

    def test_expiry_during_preflight_never_writes(self):
        preview = self.preview(True)
        deadline = self.panel.pending.deadline
        with patch("core.time.monotonic", side_effect=[deadline - 1, deadline]), \
                patch.object(self.adapter, "select") as write, self.assertRaisesRegex(ValueError, "过期"):
            self.apply(preview)
        write.assert_not_called()

    def test_external_selection_change_revokes_manual_close(self):
        self.add("old")
        old = row(self.apply(self.preview()))
        self.adapter.select("Codex", "A")
        with self.assertRaises(ValueError):
            self.close(old)
        self.assertEqual(self.ids(), {"old"})
        self.assertEqual(row(self.panel.state())["staleCount"], 0)

    def test_refresh_blocks_new_previews_and_retires_manual_and_linked_confirmations(self):
        self.add("old")
        old = row(self.apply(self.preview()))
        preview = self.panel.preview({"Codex": "A"}, close_old=True)
        with self.panel.updating_sources():
            with self.assertRaises(ValueError):
                self.panel.preview({"Codex": "B"})
            with self.assertRaises(ValueError):
                self.close(old)
        with self.assertRaises(ValueError):
            self.apply(preview)
        self.assertEqual(self.ids(), {"old"})
        self.assertEqual(row(self.panel.state())["staleCount"], 0)

    def test_undo_same_diff_from_previous_operation_is_rejected(self):
        previous = self.apply(self.preview())["undoChanges"]
        self.panel.undo(previous)
        current = self.apply(self.preview())["undoChanges"]
        self.assertNotEqual(previous, current)
        with self.assertRaises(ValueError):
            self.panel.undo(previous)

    def test_system_match_and_unparseable_starts(self):
        self.adapter = MockAdapter(app_specs={"system": {"label": "系统", "system": True}})
        panel = Panel(self.adapter, mock=True)
        self.add("ok", "system")
        self.add("bad", "system", "unknown")
        self.add("other", "system")["chains"] = ["A"]
        plan = panel.preview({"system": "B"}, close_old=True)
        self.assertEqual(plan["changes"][0]["closeCount"], 1)
        panel.apply(plan["token"])
        self.assertEqual(self.ids(), {"bad", "other"})
