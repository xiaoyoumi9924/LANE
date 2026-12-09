"""Local-only HTTP entry point. Run with python3 server.py."""
import argparse
import base64
import copy
import json
import os
import plistlib
import secrets
import signal
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, NamedTuple
from urllib.parse import parse_qs, quote, urlsplit

from adapter import AdapterError, MockAdapter, RESERVED, RealAdapter, bindings_for, suggest_bindings
from core import Panel
from credentials import default_credential_store
from desktop_apps import (MAX_TRACKED, SYSTEM, SYSTEM_ID, bundle_icon_png,
                          clean_extra_paths, clean_group, discover, inspect_bundle,
                          inspect_executable, is_app_running, mac_proxy_status, rule_plan)
from direct_proxy import DirectAdapter, clean_server, launch_app_with_proxy, probe_upstream
from mihomo_config import DEFAULT_MIXED_PORT
from mihomo_runtime import EmbeddedMihomoManager
import storage


SCENE_FILE = Path(__file__).with_name(".saved-scenes.sqlite3")
APP_FILE = Path(__file__).with_name(".tracked-apps.json")
SCENE_BACKUP_FORMAT = storage.SCENE_BACKUP_FORMAT
SCENE_BACKUP_LIMIT = storage.SCENE_BACKUP_LIMIT
FULL_BACKUP_FORMAT = storage.FULL_BACKUP_FORMAT
FULL_BACKUP_LIMIT = storage.FULL_BACKUP_LIMIT
DEFAULT_ENDPOINT = storage.DEFAULT_ENDPOINT


def app_build_info():
    source = Path(__file__).resolve()
    for path in (source.parent.parent / "Info.plist", source.with_name("macOS") / "Info.plist"):
        try:
            info = plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        if isinstance(info, dict) and info.get("CFBundleIdentifier") == "local.proxypanel.desktop":
            return {"version": str(info.get("CFBundleShortVersionString", "")),
                    "build": str(info.get("CFBundleVersion", ""))}
    return {"version": "", "build": ""}


class GetRoute(NamedTuple):
    handler: Callable[["LocalPanel"], Any]
    locked: bool = True


class PostRoute(NamedTuple):
    handler: Callable[["LocalPanel", dict[str, Any]], Any]
    locked: bool = True
    max_bytes: int = 16384


def _require_confirm(body, message="请先确认此操作。"):
    if body.get("confirm") is not True:
        raise ValueError(message)


class LocalPanel(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, desktop_session=None, credential_store=None,
                 auto_embedded=False, embedded_manager=None):
        self.desktop_session = desktop_session
        self.desktop_cookie = "panel_" + secrets.token_hex(8)
        self.lock = threading.RLock()
        self._config_gen = 0
        self._watch_epoch = 0
        self._watch_stop = None
        self._watch_sock = None
        self._watch_thread = None
        self.credentials = credential_store or default_credential_store()
        self.profiles = self.load_profiles()
        self.last_endpoint = self.load_last_endpoint()
        self.direct_servers, self.direct_selections = self.load_direct_config()
        self.subscriptions = storage.load_subscriptions(APP_FILE)
        self.custom_rules = storage.load_custom_rules(APP_FILE)
        self.embedded = embedded_manager or EmbeddedMihomoManager(APP_FILE.parent)
        self.embedded_active = False
        self.embedded_runner = "none"
        self.embedded_boot_error = ""
        self.embedded_options = self._load_embedded_options()
        self.adapter = self.mock_adapter()
        self.panel = Panel(self.adapter, mock=True)
        if auto_embedded and self.embedded.available:
            try:
                self._start_embedded(prefer_service=True)
            except (AdapterError, ValueError, OSError) as exc:
                self.embedded_boot_error = str(exc)
        super().__init__(("127.0.0.1", port), Handler)
        self.authority = "127.0.0.1:" + str(self.server_port)
        self.origin = "http://" + self.authority

    def _load_embedded_options(self):
        cfg = storage.load_panel_settings(APP_FILE)
        mixed = cfg.get("embeddedMixedPort", DEFAULT_MIXED_PORT)
        if type(mixed) is not int or not 1024 <= mixed <= 65535:
            mixed = DEFAULT_MIXED_PORT
        mode = cfg.get("embeddedMode", "rule")
        if mode not in ("rule", "global", "direct"):
            mode = "rule"
        tun_stack = str(cfg.get("embeddedTunStack", "mixed")).lower()
        if tun_stack not in ("mixed", "system", "gvisor"):
            tun_stack = "mixed"
        dns_mode = str(cfg.get("embeddedDnsMode", "fake-ip")).lower()
        if dns_mode not in ("fake-ip", "redir-host"):
            dns_mode = "fake-ip"
        selections = cfg.get("embeddedSelections")
        if not isinstance(selections, dict):
            selections = {}
        return {
            "mixedPort": mixed,
            "mode": mode,
            "tunEnabled": bool(cfg.get("embeddedTun", False)),
            "tunStack": tun_stack,
            "dnsMode": dns_mode,
            "allowLan": bool(cfg.get("embeddedAllowLan", False)),
            "lanDirect": bool(cfg.get("embeddedLanDirect", True)),
            "chinaDirect": bool(cfg.get("embeddedChinaDirect", True)),
            "selections": {k: v for k, v in selections.items() if isinstance(k, str) and isinstance(v, str) and v},
        }

    def _save_embedded_options(self):
        try:
            storage.save_panel_settings(APP_FILE, {
                "embeddedMixedPort": self.embedded_options["mixedPort"],
                "embeddedMode": self.embedded_options["mode"],
                "embeddedTun": self.embedded_options["tunEnabled"],
                "embeddedTunStack": self.embedded_options["tunStack"],
                "embeddedDnsMode": self.embedded_options["dnsMode"],
                "embeddedAllowLan": self.embedded_options["allowLan"],
                "embeddedLanDirect": self.embedded_options["lanDirect"],
                "embeddedChinaDirect": self.embedded_options["chinaDirect"],
                "embeddedSelections": self.embedded_options["selections"],
            })
        except OSError:
            pass

    def _embedded_summary(self):
        st = self.embedded.status()
        port = self.embedded_options["mixedPort"]
        return {
            "available": st["available"],
            "active": self.embedded_active and st["active"],
            "runner": self.embedded_runner if self.embedded_active else "none",
            "mixedPort": port,
            "mode": self.embedded_options["mode"],
            "tunStack": self.embedded_options["tunStack"],
            "dnsMode": self.embedded_options["dnsMode"],
            "allowLan": self.embedded_options["allowLan"],
            "lanDirect": self.embedded_options["lanDirect"],
            "chinaDirect": self.embedded_options["chinaDirect"],
            "bootError": self.embedded_boot_error,
            "service": st["service"],
            "subscriptionCount": len(self.subscriptions),
            "customRuleCount": len(self.custom_rules),
            "shellCommand": f"export https_proxy=http://127.0.0.1:{port} http_proxy=http://127.0.0.1:{port} all_proxy=socks5://127.0.0.1:{port}",
        }

    def _decorate_state(self, state):
        if isinstance(state, dict):
            state["embedded"] = self._embedded_summary()
        return state

    def _capture_selections(self, adapter):
        saved = dict(self.embedded_options.get("selections", {}))
        if isinstance(adapter, RealAdapter):
            try:
                proxies = adapter.get_proxies()
                for app, group in adapter.groups.items():
                    now = proxies.get(group, {}).get("now")
                    if isinstance(now, str) and now:
                        saved[app] = now
            except AdapterError:
                pass
        return saved

    def _restore_selections(self, adapter, saved):
        if not isinstance(adapter, RealAdapter) or not saved:
            return
        try:
            proxies = adapter.get_proxies()
        except AdapterError:
            return
        for app, group in adapter.groups.items():
            want = saved.get(app)
            if not want:
                continue
            info = proxies.get(group, {})
            if isinstance(info.get("all"), list) and want in info["all"] and info.get("now") != want:
                try:
                    adapter._request("/proxies/" + quote(group, safe=""), {"name": want})
                except AdapterError:
                    pass

    def _persist_selections_from_state(self, state):
        if not self.embedded_active or not isinstance(state, dict):
            return
        updated = dict(self.embedded_options.get("selections", {}))
        for row in state.get("apps", []):
            if isinstance(row, dict) and row.get("app") and row.get("selected"):
                updated[row["app"]] = row["selected"]
        self.embedded_options["selections"] = updated
        self._save_embedded_options()

    def _stop_embedded(self):
        was = self.embedded_active
        self.embedded_active = False
        self.embedded_runner = "none"
        if was or self.embedded.active_mode:
            self.embedded.stop()

    def _start_embedded(self, options_override=None, prefer_service=True):
        opts = dict(self.embedded_options)
        if isinstance(options_override, dict):
            for key in ("mixedPort", "mode", "tunEnabled", "tunStack", "dnsMode", "allowLan", "lanDirect", "chinaDirect"):
                if key in options_override and options_override[key] is not None:
                    opts[key] = options_override[key]
        svc = self.embedded.service_status()
        # Only request TUN on startup if the privileged service is running and up to date.
        if opts.get("tunEnabled") and (not svc.get("running") or svc.get("outdated")):
            opts["tunEnabled"] = False
        saved_sel = self._capture_selections(self.adapter) if self.embedded_active else dict(opts.get("selections", {}))
        endpoint, runner = self.embedded.start(
            self.profiles, self.subscriptions, self.direct_servers,
            credentials=self.credentials, options={**opts, "customRules": self.custom_rules},
            prefer_service=prefer_service,
        )
        groups = self.groups()
        adapter = RealAdapter(endpoint, "", groups, self.profiles)
        panel = Panel(adapter, mock=False)
        try:
            self._restore_selections(adapter, saved_sel)
            state = panel.state()
        except Exception:
            adapter.close()
            self.embedded.stop()
            raise
        self.stop_watch_stream()
        old_adapter = self.adapter
        self.adapter, self.panel = adapter, panel
        self.embedded_active = True
        self.embedded_runner = runner
        self.embedded_boot_error = ""
        self.embedded_options = {**opts, "selections": saved_sel}
        self._save_embedded_options()
        self._config_gen += 1
        self._close_adapter(old_adapter)
        return self._decorate_state(state)

    def _reload_embedded(self, profiles=None, subscriptions=None, servers=None):
        prof = self.profiles if profiles is None else profiles
        subs = self.subscriptions if subscriptions is None else subscriptions
        srvs = self.direct_servers if servers is None else servers
        saved_sel = self._capture_selections(self.adapter)
        endpoint, runner = self.embedded.reload(
            prof, subs, srvs, credentials=self.credentials,
            options={**self.embedded_options, "customRules": self.custom_rules},
        )
        groups = {app: spec["group"] for app, spec in prof.items()}
        adapter = RealAdapter(endpoint, "", groups, prof)
        panel = Panel(adapter, mock=False)
        try:
            self._restore_selections(adapter, saved_sel)
            state = panel.state()
        except Exception:
            adapter.close()
            raise
        self.stop_watch_stream()
        old_adapter = self.adapter
        self.profiles = prof
        self.subscriptions = subs
        self.direct_servers = srvs
        self.adapter, self.panel = adapter, panel
        self.embedded_active = True
        self.embedded_runner = runner
        self.embedded_options["selections"] = saved_sel
        self._save_embedded_options()
        self._config_gen += 1
        self._close_adapter(old_adapter)
        return self._decorate_state(state)

    def _close_adapter(self, adapter=None):
        target = self.adapter if adapter is None else adapter
        if hasattr(target, "close"):
            target.close()

    def server_close(self):
        self.stop_watch_stream()
        self._close_adapter()
        self._stop_embedded()
        super().server_close()

    def stop_watch_stream(self):
        with self.lock:
            self._watch_epoch += 1
            event = self._watch_stop
            sock = self._watch_sock
            self._watch_stop = None
            self._watch_sock = None
            self._watch_thread = None
        if event is not None:
            event.set()
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def start_watch_stream(self):
        self.stop_watch_stream()
        with self.lock:
            if not isinstance(self.adapter, RealAdapter):
                return {"watching": True, "transport": "poll"}
            stop_event = threading.Event()
            self._watch_epoch += 1
            epoch = self._watch_epoch
            self._watch_stop = stop_event
            adapter = self.adapter
            panel = self.panel

        def on_socket(ws_sock):
            with self.lock:
                if self._watch_stop is stop_event and self._watch_epoch == epoch:
                    self._watch_sock = ws_sock
                else:
                    try:
                        ws_sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

        def on_conns(conns):
            panel.observe_connections(conns, still_valid=lambda: not stop_event.is_set() and self._watch_epoch == epoch)

        def runner():
            try:
                adapter.stream_connections(on_conns, stop_event, max_seconds=65, on_socket=on_socket)
            finally:
                with self.lock:
                    if self._watch_stop is stop_event:
                        self._watch_stop = None
                        self._watch_sock = None
                        self._watch_thread = None

        thread = threading.Thread(target=runner, daemon=True)
        with self.lock:
            if self._watch_stop is stop_event:
                self._watch_thread = thread
                thread.start()
        return {"watching": True, "transport": "ws"}

    # --- Persistence delegates (bound dynamically to SCENE_FILE / APP_FILE) ---

    @staticmethod
    def load_profiles():
        return storage.load_profiles(APP_FILE)

    @staticmethod
    def write_profiles(profiles):
        storage.write_profiles(APP_FILE, profiles)

    @staticmethod
    def load_last_endpoint():
        return storage.load_last_endpoint(APP_FILE)

    @staticmethod
    def save_last_endpoint(endpoint):
        storage.save_last_endpoint(APP_FILE, endpoint)

    @staticmethod
    def load_direct_config():
        return storage.load_direct_config(APP_FILE)

    def save_direct_config(self):
        storage.save_direct_config(APP_FILE, self.direct_servers, self.direct_selections)

    @staticmethod
    def scene_name(name):
        return storage.validate_scene_name(name)

    @staticmethod
    def scene_choices(choices):
        return storage.validate_scene_choices(choices)

    def saved_scenes(self):
        return storage.load_scenes(SCENE_FILE)

    def available_choices(self, choices=None):
        rows = self.panel.state()["apps"]
        available = {row["app"]: row["options"] for row in rows if row["valid"]}
        if choices is None:
            choices = {row["app"]: row["selected"] for row in rows
                       if row["valid"] and row["selected"] in row["options"]}
        if not choices or any(choice not in available.get(app, []) for app, choice in choices.items()):
            raise ValueError("有目标策略不可用，请刷新后重新选择。")
        return choices

    def save_scene(self, name, choices=None):
        name = self.scene_name(name)
        choices = self.available_choices(choices)
        return storage.insert_scene(SCENE_FILE, name, choices)

    def delete_scene(self, name):
        return storage.delete_scene(SCENE_FILE, name)

    def edit_scene(self, name, expected, *, new_name=None, choices=None):
        if (not isinstance(name, str) or not 1 <= len(name) <= 40
                or name in ("工作", "协作")):
            raise ValueError("只能编辑已保存的自定义情景。")
        expected = self.scene_choices(expected)
        if not SCENE_FILE.exists():
            raise ValueError("该情景已不存在，请刷新列表。")
        if choices is not None:
            choices = self.available_choices(choices)
        return storage.update_scene(SCENE_FILE, name, expected, new_name=new_name, choices=choices)

    def import_scenes(self, backup):
        return storage.import_scenes(SCENE_FILE, backup)

    def export_backup(self):
        return storage.export_full_backup(SCENE_FILE, self.profiles, self.direct_servers)

    def import_backup(self, backup):
        parsed = storage.parse_full_backup(backup)
        # 1. Merge tracked apps (skip existing ids, existing bundles/executables, paths, or colliding group names).
        profiles = dict(self.profiles)
        existing_groups = {spec["group"] for spec in profiles.values()}
        existing_bundles = {spec["bundle"] for spec in profiles.values() if spec.get("bundle")}
        existing_exes = {spec["executable"] for spec in profiles.values() if spec.get("executable")}
        existing_paths = {p for spec in profiles.values() for p in spec.get("paths", [])}
        added_apps = []
        skipped_apps = 0
        for app, spec in parsed["trackedApps"].items():
            spec_paths = set(spec.get("paths", []))
            if (app in profiles or spec["group"] in existing_groups
                    or (spec.get("bundle") and spec["bundle"] in existing_bundles)
                    or (spec.get("executable") and spec["executable"] in existing_exes)
                    or (spec_paths & existing_paths)
                    or len(profiles) >= MAX_TRACKED):
                skipped_apps += 1
                continue
            profiles[app] = spec
            existing_groups.add(spec["group"])
            if spec.get("bundle"):
                existing_bundles.add(spec["bundle"])
            if spec.get("executable"):
                existing_exes.add(spec["executable"])
            existing_paths.update(spec_paths)
            added_apps.append((app, spec))

        # 2. Merge direct servers (skip existing server names; never import passwords).
        servers = [dict(s) for s in self.direct_servers]
        existing_srv_names = {s["name"] for s in servers}
        existing_srv_ids = {s["id"] for s in servers}
        imported_servers = 0
        skipped_servers = 0
        for srv in parsed["directServers"]:
            if srv["name"] in existing_srv_names or len(servers) >= 64:
                skipped_servers += 1
                continue
            entry = dict(srv)
            while entry["id"] in existing_srv_ids:
                entry["id"] = "srv:" + secrets.token_hex(8)
            existing_srv_names.add(entry["name"])
            existing_srv_ids.add(entry["id"])
            servers.append(entry)
            imported_servers += 1

        # 3. Persist scenes, servers, and apps cleanly without altering active proxy selections.
        scene_res = storage.import_scenes(SCENE_FILE, {
            "format": SCENE_BACKUP_FORMAT, "version": 1, "scenes": parsed["scenes"],
        })
        if imported_servers:
            storage.save_direct_config(APP_FILE, servers, self.direct_selections)
            self.direct_servers = servers
            self._config_gen += 1
            if isinstance(self.adapter, DirectAdapter):
                self.adapter.update_servers(self.direct_servers, self.direct_selections)
                self.direct_selections = self.adapter.current_selections()
                self.save_direct_config()
                self.panel.invalidate_routing()

        if self.embedded_active and (added_apps or imported_servers):
            if added_apps:
                self.write_profiles(profiles)
            state = self._reload_embedded(profiles=profiles, servers=self.direct_servers)
            return {
                "importedScenes": scene_res["imported"],
                "skippedScenes": scene_res["skipped"],
                "importedApps": len(added_apps),
                "skippedApps": skipped_apps,
                "importedServers": imported_servers,
                "skippedServers": skipped_servers,
                "scenes": scene_res["scenes"],
                "profiles": self.profile_list(),
                "directServers": self.direct_server_list(),
                "state": state,
            }

        if added_apps:
            if isinstance(self.adapter, DirectAdapter):
                new_non_system = []
                try:
                    for app, spec in added_apps:
                        if spec.get("system"):
                            self.adapter.add_system_profile(spec)
                        else:
                            self.adapter.add_profile(app, spec)
                            new_non_system.append(app)
                    self.write_profiles(profiles)
                except Exception:
                    for app in new_non_system:
                        self.adapter.remove_new_profile(app)
                    for app, spec in added_apps:
                        if spec.get("system"):
                            self.adapter.remove_profile(app)
                    raise
                with self.panel.lock:
                    self.panel.pending = None
                    self.panel._last_routing = None
                    self.panel._mutation_epoch += 1
                self.profiles = profiles
                self._config_gen += 1
                self.direct_selections = self.adapter.current_selections()
                self.save_direct_config()
            else:
                new_groups = {app: spec["group"] for app, spec in profiles.items()}
                old_adapter = self.adapter
                if self.panel.mock or not isinstance(old_adapter, RealAdapter):
                    adapter = MockAdapter(profiles, new_groups)
                    if isinstance(old_adapter, MockAdapter):
                        adapter.mode = old_adapter.mode
                        adapter.tun_enabled = old_adapter.tun_enabled
                        adapter.traffic_totals = old_adapter.traffic_totals.copy()
                        adapter.connections = list(old_adapter.connections)
                        for key, prev_group in old_adapter.groups.items():
                            current = old_adapter.proxies[prev_group]["now"]
                            proxy = adapter.proxies[new_groups[key]]
                            if current in proxy["all"]:
                                proxy["now"] = current
                    panel = Panel(adapter, mock=True)
                else:
                    adapter = RealAdapter(old_adapter.endpoint, old_adapter._secret, new_groups, profiles)
                    panel = Panel(adapter, mock=False)
                try:
                    panel.state()
                    self.write_profiles(profiles)
                except Exception:
                    self._close_adapter(adapter)
                    raise
                self.stop_watch_stream()
                self.profiles, self.adapter, self.panel = profiles, adapter, panel
                self._config_gen += 1
                self._close_adapter(old_adapter)

        return {
            "importedScenes": scene_res["imported"],
            "skippedScenes": scene_res["skipped"],
            "importedApps": len(added_apps),
            "skippedApps": skipped_apps,
            "importedServers": imported_servers,
            "skippedServers": skipped_servers,
            "scenes": scene_res["scenes"],
            "profiles": self.profile_list(),
            "directServers": self.direct_server_list(),
            "state": self.panel.state(),
        }

    # --- Domain helpers ---

    def groups(self):
        return {app: spec["group"] for app, spec in self.profiles.items()}

    def mock_adapter(self):
        return MockAdapter(self.profiles, self.groups())

    def profile_list(self):
        return {"items": [{**spec, "id": app} for app, spec in self.profiles.items()],
                "mock": self.panel.mock, "endpoint": self.last_endpoint}

    def direct_server_list(self):
        active = isinstance(self.adapter, DirectAdapter)
        items = [{**srv, "hasPassword": bool(self.credentials.get(srv["id"]))}
                 for srv in self.direct_servers]
        return {
            "servers": items,
            "active": active,
            "credentialStore": getattr(self.credentials, "backend_name", "memory"),
            "credentialPersistent": bool(getattr(self.credentials, "persistent", False)),
            "direct": self.adapter.direct_info() if active else None,
        }

    def manage_direct_servers(self, body):
        command = body.get("action")
        servers = [dict(s) for s in self.direct_servers]
        selections = (self.adapter.current_selections() if isinstance(self.adapter, DirectAdapter)
                      else dict(self.direct_selections))
        deleted_sid = None
        added_pwd_sid = None
        if command == "delete":
            _require_confirm(body, "请先确认删除代理服务器。")
            sid = body.get("id")
            idx = next((i for i, s in enumerate(servers) if s["id"] == sid), None)
            if idx is None:
                raise ValueError("该代理服务器已不存在。")
            servers.pop(idx)
            deleted_sid = sid
        elif command == "bypass":
            sid = body.get("id")
            idx = next((i for i, srv in enumerate(servers) if srv["id"] == sid), None)
            if idx is None or body.get("expected") != servers[idx]["bypass"]:
                raise ValueError("服务器白名单已变化，请重新打开编辑。")
            servers[idx] = clean_server({**servers[idx], "bypass": body.get("bypass")}, existing_id=sid)
            storage.save_direct_config(APP_FILE, servers, selections)
            self.direct_servers = servers
            self._config_gen += 1
            if isinstance(self.adapter, DirectAdapter):
                self.adapter.update_servers(servers)
                return {**self.direct_server_list(), "state": self.panel.state()}
            return self.direct_server_list()
        elif command in ("add", "update"):
            if command == "add":
                if len(servers) >= 64:
                    raise ValueError("最多配置 64 个直连代理服务器。")
                srv = clean_server(body)
                if any(s["name"] == srv["name"] for s in servers):
                    raise ValueError("已有同名的代理服务器。")
                pwd = body.get("password", "")
                if not isinstance(pwd, str):
                    raise ValueError("密码格式无效。")
                if pwd:
                    self.credentials.set(srv["id"], pwd)
                    added_pwd_sid = srv["id"]
                servers.append(srv)
            else:
                sid = body.get("id")
                idx = next((i for i, s in enumerate(servers) if s["id"] == sid), None)
                if idx is None:
                    raise ValueError("该代理服务器已不存在。")
                old_name = servers[idx]["name"]
                srv = clean_server(body, existing_id=sid)
                if any(i != idx and s["name"] == srv["name"] for i, s in enumerate(servers)):
                    raise ValueError("已有同名的代理服务器。")
                if body.get("clearPassword") is True:
                    pass
                elif "password" in body and body["password"] != "":
                    if not isinstance(body["password"], str):
                        raise ValueError("密码格式无效。")
                servers[idx] = srv
                if old_name != srv["name"]:
                    selections = {app: (srv["name"] if val == old_name else val)
                                  for app, val in selections.items()}
        else:
            raise ValueError("无效的代理服务器操作。")

        updated_pwd_sid = None
        old_pwd = None
        if command == "update":
            if body.get("clearPassword") is True:
                pass
            elif "password" in body and body["password"] != "":
                old_pwd = self.credentials.get(sid)
                self.credentials.set(sid, body["password"])
                updated_pwd_sid = sid
        try:
            storage.save_direct_config(APP_FILE, servers, selections)
        except Exception:
            if added_pwd_sid is not None:
                self.credentials.delete(added_pwd_sid)
            if updated_pwd_sid is not None:
                if old_pwd:
                    self.credentials.set(updated_pwd_sid, old_pwd)
                else:
                    self.credentials.delete(updated_pwd_sid)
            raise
        if deleted_sid is not None:
            self.credentials.delete(deleted_sid)
        elif command == "update" and body.get("clearPassword") is True:
            self.credentials.delete(sid)

        self.direct_servers = servers
        self.direct_selections = selections
        self._config_gen += 1
        if isinstance(self.adapter, DirectAdapter):
            self.adapter.update_servers(self.direct_servers, self.direct_selections)
            self.direct_selections = self.adapter.current_selections()
            self.save_direct_config()
            self.panel.invalidate_routing()
            return {**self.direct_server_list(), "state": self._decorate_state(self.panel.state())}
        if self.embedded_active:
            state = self._reload_embedded(servers=self.direct_servers)
            return {**self.direct_server_list(), "state": state}
        return self.direct_server_list()

    def prepare_app(self, body, profiles=None):
        current_profiles = self.profiles if profiles is None else profiles
        app = body.get("app")
        if app == SYSTEM_ID and not body.get("path"):
            item = SYSTEM
        elif body.get("kind") == "cli":
            item = inspect_executable(body.get("path"))
            app = item["id"]
            if any(item["executable"] in p.get("paths", []) for p in current_profiles.values()):
                raise ValueError("该可执行文件路径已经在跟踪列表中。")
        else:
            try:
                item = inspect_bundle(body.get("path"), helpers=True)
            except (OSError, TypeError, plistlib.InvalidFileException):
                raise ValueError("无法在指定位置读取 .app。") from None
            app = item["id"]
            if any(p.get("bundle") == item["bundle"] for p in current_profiles.values()):
                raise ValueError("这个 App 已经在跟踪列表中。")
            stem = Path(item["bundle"]).stem.casefold()
            old = next((key for key, spec in current_profiles.items() if spec.get("legacy") and key.casefold() == stem), None)
            if old:
                app = old
        previous = current_profiles.get(app, {})
        if previous and not previous.get("legacy"):
            raise ValueError("这个条目已经在跟踪列表中。")
        if not previous and len(current_profiles) >= MAX_TRACKED:
            raise ValueError("最多同时跟踪 64 个条目。")
        seed = previous.get("group") or ("PP-System" if app == SYSTEM_ID else "PP-" + app.split(":")[-1])
        return app, {**item, "group": clean_group(body.get("group") or seed)}

    def route_app_options(self, body):
        if body.get("kind") not in ("app", "cli"):
            raise ValueError("请选择应用或命令行工具。")
        with self.lock:
            profiles_snap = copy.deepcopy(self.profiles)
            adapter = self.adapter
            traffic_source = self.panel.traffic_source
            embedded_active = self.embedded_active
        app, spec = self.prepare_app({"path": body.get("path"), "kind": body["kind"]}, profiles=profiles_snap)
        snapshot = adapter.snapshot()
        proxies = snapshot["proxies"]
        group, choices, selected = None, [], None
        available_groups = []
        group_options = {}
        if embedded_active:
            group = spec["group"]
            choices = [
                name for name, item in proxies.items()
                if not isinstance(item.get("all"), list) and name.upper() not in ("COMPATIBLE", "PASS", "REJECT-DROP")
            ]
            for builtin in ("DIRECT", "REJECT"):
                if builtin not in choices:
                    choices.append(builtin)
            available_groups = [group]
            group_options[group] = {"choices": list(choices), "selected": selected}
        elif isinstance(adapter, RealAdapter):
            specs = {**profiles_snap, app: spec}
            groups = {k: v["group"] for k, v in profiles_snap.items()}
            suggested = suggest_bindings(proxies, snapshot["rules"], specs).get(app)
            if suggested:
                groups[app] = suggested
                binding = bindings_for(groups, proxies, snapshot["rules"], snapshot["kernel"]["mode"], specs)[app]
                if binding["valid"]:
                    group = suggested
                    choices, selected = proxies[group]["all"], proxies[group].get("now")
            used_groups = {v["group"] for k, v in profiles_snap.items() if k != app}
            referenced = set()
            for pname, pinfo in proxies.items():
                if pname != "GLOBAL" and isinstance(pinfo, dict):
                    for member in pinfo.get("all") or []:
                        referenced.add(member)
            available_groups = sorted(
                pname for pname, pinfo in proxies.items()
                if pname.upper() not in RESERVED and pname not in used_groups and pname not in referenced
                and isinstance(pinfo, dict) and pinfo.get("type") == "Selector"
                and isinstance(pinfo.get("all"), list)
            )
            if group and group not in available_groups:
                available_groups.insert(0, group)
            for gname in available_groups:
                pinfo = proxies.get(gname) or {}
                if isinstance(pinfo.get("all"), list):
                    group_options[gname] = {"choices": list(pinfo["all"]), "selected": pinfo.get("now")}
        elif isinstance(adapter, DirectAdapter):
            group = spec["group"]
            choices = [name for name, item in proxies.items() if not isinstance(item.get("all"), list)]
            available_groups = [group]
            group_options[group] = {"choices": list(choices), "selected": selected}
        elif snapshot["kernel"]["mode"] == "rule":
            group = spec["group"]
            choices = [name for name, item in proxies.items() if not isinstance(item.get("all"), list)]
            available_groups = [group]
            group_options[group] = {"choices": list(choices), "selected": selected}
        png = bundle_icon_png(spec["bundle"]) if spec.get("bundle") else None
        return {"id": app, "label": spec["label"], "cli": bool(spec.get("cli")), "group": group,
                "availableGroups": available_groups, "groupOptions": group_options,
                "running": is_app_running(spec),
                "choices": choices, "selected": selected,
                "icon": base64.b64encode(png).decode("ascii") if png else None,
                "source": traffic_source}

    def change_profiles(self, body):
        command = body.get("action")
        app = body.get("app")
        profiles = dict(self.profiles)
        if command == "add":
            if "expectedSource" in body and body["expectedSource"] != self.panel.traffic_source:
                raise ValueError("当前接入方式已变化，请重新识别应用。")
            app, profiles_item = self.prepare_app(body)
            if "expectedApp" in body and body["expectedApp"] != app:
                raise ValueError("应用路径已变化，请重新识别。")
            profiles[app] = profiles_item
        elif command in ("add-path", "remove-path"):
            if not isinstance(app, str) or app not in profiles or profiles[app].get("system"):
                raise ValueError("请选择有效的非系统应用条目。")
            raw_path = body.get("path")
            cleaned = clean_extra_paths([raw_path])[0]
            spec = dict(profiles[app])
            current_extra = list(spec.get("extraPaths", []))
            if command == "add-path":
                if cleaned in spec.get("paths", []):
                    raise ValueError("该进程路径已归属于此应用。")
                if any(cleaned in p.get("paths", []) for key, p in profiles.items() if key != app):
                    raise ValueError("该进程路径已归属于其他应用条目。")
                current_extra = clean_extra_paths(current_extra + [cleaned])
                spec["extraPaths"] = current_extra
                spec["paths"] = list(dict.fromkeys(list(spec.get("paths", [])) + [cleaned]))
            else:
                if cleaned not in current_extra:
                    raise ValueError("只能移除手动附加的额外进程路径。")
                current_extra = [p for p in current_extra if p != cleaned]
                spec["extraPaths"] = current_extra
                spec["paths"] = [p for p in spec.get("paths", []) if p != cleaned]
            profiles[app] = spec
        elif command in ("remove", "group"):
            if not isinstance(app, str) or app not in profiles:
                raise ValueError("该条目已经不存在。")
            if command == "remove":
                profiles.pop(app)
            else:
                profiles[app] = {**profiles[app], "group": clean_group(body.get("group"))}
        else:
            raise ValueError("无效的应用列表操作。")
        if len({x["group"] for x in profiles.values()}) != len(profiles):
            raise ValueError("每个条目必须使用不同的策略组。")
        new_groups = {app: spec["group"] for app, spec in profiles.items()}
        old_adapter = self.adapter
        previous_app = self.profiles.get(app)
        if isinstance(old_adapter, DirectAdapter):
            # Apply profile mutations in place so unaffected apps keep their loopback ports and active connections.
            if command == "add":
                if profiles[app].get("system"):
                    self.write_profiles(profiles)
                    old_adapter.add_system_profile(profiles[app])
                elif previous_app:
                    self.write_profiles(profiles)
                    old_adapter.update_profile_spec(app, profiles[app])
                    if previous_app["group"] != new_groups[app]:
                        old_adapter.update_group(app, new_groups[app])
                else:
                    old_adapter.add_profile(app, profiles[app])
                    try:
                        self.write_profiles(profiles)
                    except Exception:
                        old_adapter.remove_new_profile(app)
                        raise
            elif command in ("add-path", "remove-path"):
                self.write_profiles(profiles)
                old_adapter.update_profile_spec(app, profiles[app])
            elif command == "group":
                self.write_profiles(profiles)
                old_adapter.update_group(app, new_groups[app])
            elif command == "remove":
                self.write_profiles(profiles)
                old_adapter.remove_profile(app)
                self.panel.drop_app(app)
            with self.panel.lock:
                self.panel.pending = None
                self.panel._last_routing = None
                if command in ("remove", "group"):
                    self.panel.previous = None
                self.panel._mutation_epoch += 1
            self.profiles = profiles
            self._config_gen += 1
            self.direct_selections = old_adapter.current_selections()
            self.save_direct_config()
            return {"profiles": self.profile_list(), "state": self.panel.state()}
        if self.embedded_active:
            self.write_profiles(profiles)
            state = self._reload_embedded(profiles=profiles)
            return {"profiles": self.profile_list(), "state": state}
        if self.panel.mock or not isinstance(old_adapter, RealAdapter):
            adapter = MockAdapter(profiles, new_groups)
            if isinstance(old_adapter, MockAdapter):
                adapter.mode = old_adapter.mode
                adapter.tun_enabled = old_adapter.tun_enabled
                adapter.traffic_totals = old_adapter.traffic_totals.copy()
                if command in ("add", "add-path", "remove-path", "group"):
                    adapter.connections = list(old_adapter.connections)
                    for key, previous_group in old_adapter.groups.items():
                        if key in new_groups and previous_group in old_adapter.proxies:
                            current = old_adapter.proxies[previous_group]["now"]
                            proxy = adapter.proxies[new_groups[key]]
                            if current in proxy["all"]:
                                proxy["now"] = current
            panel = Panel(adapter, mock=True)
        else:
            adapter = RealAdapter(old_adapter.endpoint, old_adapter._secret, new_groups, profiles)
            panel = Panel(adapter, mock=False)
        try:
            state = panel.state()
            self.write_profiles(profiles)
        except Exception:
            self._close_adapter(adapter)
            raise
        self.stop_watch_stream()
        self.profiles, self.adapter, self.panel = profiles, adapter, panel
        self._config_gen += 1
        self._close_adapter(old_adapter)
        return {"profiles": self.profile_list(), "state": state}

    def mihomo_credentials(self, body):
        endpoint, secret = body.get("endpoint"), body.get("secret", "")
        if not isinstance(endpoint, str) or not isinstance(secret, str):
            raise ValueError("请输入本机控制地址。")
        if body.get("reuseSecret") is True and not secret:
            if not isinstance(self.adapter, RealAdapter) or self.adapter.endpoint != endpoint:
                raise ValueError("当前控制地址已变化，请重新填写控制密钥。")
            secret = self.adapter._secret
        return endpoint, secret

    # --- GET API handlers ---

    def _get_state(self):
        with self.lock:
            panel = self.panel
        return self._decorate_state(panel.state())

    def embedded_status(self):
        return {**self._embedded_summary(), "subscriptions": list(self.subscriptions)}

    def subscription_list(self):
        return {
            "subscriptions": list(self.subscriptions),
            "embedded": self._embedded_summary(),
        }

    def manage_subscriptions(self, body):
        command = body.get("action")
        items = [dict(s) for s in self.subscriptions]
        if command == "add":
            if len(items) >= 32:
                raise ValueError("最多保存 32 条机场订阅。")
            sub = storage.clean_subscription(body)
            base_name = sub["name"]
            suffix = 1
            while any(s["name"] == sub["name"] for s in items):
                suffix += 1
                sub["name"] = f"{base_name[:58]}-{suffix}"
            items.append(sub)
        elif command == "update":
            sid = body.get("id")
            idx = next((i for i, s in enumerate(items) if s["id"] == sid), None)
            if idx is None:
                raise ValueError("该订阅已不存在。")
            sub = storage.clean_subscription({**items[idx], **body}, existing_id=sid)
            if any(i != idx and s["name"] == sub["name"] for i, s in enumerate(items)):
                raise ValueError("已有同名的订阅来源。")
            items[idx] = sub
        elif command == "toggle":
            sid = body.get("id")
            idx = next((i for i, s in enumerate(items) if s["id"] == sid), None)
            if idx is None:
                raise ValueError("该订阅已不存在。")
            items[idx]["enabled"] = not bool(items[idx].get("enabled", True))
        elif command == "delete":
            _require_confirm(body, "请先确认删除该订阅。")
            sid = body.get("id")
            idx = next((i for i, s in enumerate(items) if s["id"] == sid), None)
            if idx is None:
                raise ValueError("该订阅已不存在。")
            items.pop(idx)
        else:
            raise ValueError("无效的订阅操作。")

        storage.save_subscriptions(APP_FILE, items)
        self.subscriptions = items
        self._config_gen += 1
        result = self.subscription_list()
        if self.embedded_active:
            result["state"] = self._reload_embedded(subscriptions=self.subscriptions)
        return result

    def _api_embedded_connect(self, body):
        if not self.panel.mock and not self.embedded_active:
            _require_confirm(body, "请先确认切换到内置 Mihomo 内核。")
        opts = {}
        if "mixedPort" in body:
            opts["mixedPort"] = body["mixedPort"]
        if "tunEnabled" in body:
            opts["tunEnabled"] = bool(body["tunEnabled"])
        if "lanDirect" in body:
            opts["lanDirect"] = bool(body["lanDirect"])
        prefer_service = body.get("preferService", True) is not False
        return self._start_embedded(options_override=opts, prefer_service=prefer_service)

    def _api_embedded_stop(self, body):
        _require_confirm(body, "请先确认停止内置 Mihomo 内核。")
        if "source" in body and body["source"] != self.panel.traffic_source:
            raise ValueError("当前接入方式已变化，请刷新后重试。")
        return self._api_demo({"confirm": True, "source": self.panel.traffic_source})

    def _api_embedded_settings(self, body):
        opts = dict(self.embedded_options)
        if "mixedPort" in body:
            port = body["mixedPort"]
            if type(port) is not int or not 1024 <= port <= 65535:
                raise ValueError("混合端口需为 1024 至 65535 之间的整数。")
            opts["mixedPort"] = port
        if "tunStack" in body:
            stack = str(body["tunStack"]).lower()
            if stack not in ("mixed", "system", "gvisor"):
                raise ValueError("请选择有效的 TUN 协议栈。")
            opts["tunStack"] = stack
        if "dnsMode" in body:
            dns = str(body["dnsMode"]).lower()
            if dns not in ("fake-ip", "redir-host"):
                raise ValueError("请选择有效的 DNS 模式。")
            opts["dnsMode"] = dns
        if "allowLan" in body:
            opts["allowLan"] = bool(body["allowLan"])
        if "lanDirect" in body:
            opts["lanDirect"] = bool(body["lanDirect"])
        if "chinaDirect" in body:
            opts["chinaDirect"] = bool(body["chinaDirect"])
        self.embedded_options = opts
        self._save_embedded_options()
        self._config_gen += 1
        if self.embedded_active:
            return self._reload_embedded()
        return self._decorate_state(self.panel.state())

    def custom_rule_list(self):
        return {"rules": list(self.custom_rules), "chinaDirect": bool(self.embedded_options.get("chinaDirect", True))}

    def manage_custom_rules(self, body):
        command = body.get("action")
        items = [dict(r) for r in self.custom_rules]
        if command == "add":
            if len(items) >= 200:
                raise ValueError("最多保存 200 条自定义分流规则。")
            rule = storage.clean_custom_rule(body)
            if any(r["type"] == rule["type"] and r["payload"].casefold() == rule["payload"].casefold() for r in items):
                raise ValueError("已存在相同的自定义规则。")
            items.insert(0, rule)
        elif command == "toggle":
            rid = body.get("id")
            idx = next((i for i, r in enumerate(items) if r["id"] == rid), None)
            if idx is None:
                raise ValueError("该规则已不存在。")
            items[idx]["enabled"] = not bool(items[idx].get("enabled", True))
        elif command == "delete":
            _require_confirm(body, "请先确认删除该规则。")
            rid = body.get("id")
            idx = next((i for i, r in enumerate(items) if r["id"] == rid), None)
            if idx is None:
                raise ValueError("该规则已不存在。")
            items.pop(idx)
        else:
            raise ValueError("无效的规则操作。")
        storage.save_custom_rules(APP_FILE, items)
        self.custom_rules = items
        self._config_gen += 1
        result = self.custom_rule_list()
        if self.embedded_active:
            result["state"] = self._reload_embedded()
        return result

    def _get_kernel_logs(self):
        with self.lock:
            is_mock = self.panel.mock
            embedded_active = self.embedded_active
            runner = self.embedded_runner
        if embedded_active:
            return self.embedded.get_logs(200)
        if is_mock:
            return {
                "source": "mock",
                "lines": [
                    "level=info msg=\"[模拟模式] 内置 Mihomo 尚未启动，当前展示模拟日志\"",
                    "level=info msg=\"切换到「设置 → 内置内核」后可查看真实内核运行日志\"",
                ],
            }
        return {"source": "external", "lines": ["当前未运行内置内核，实时内核日志仅在内置内核模式提供。"]}

    def _get_traffic(self):
        with self.lock:
            panel = self.panel
        return panel.traffic_summary()

    def _get_connections(self):
        with self.lock:
            panel = self.panel
        return panel.inspect_connections()

    def _get_proxy_providers(self):
        with self.lock:
            adapter = self.adapter
        return adapter.proxy_providers() if isinstance(adapter, (MockAdapter, RealAdapter)) else []

    def _get_rules(self):
        with self.lock:
            panel = self.panel
        return panel.inspect_rules()

    # --- POST API handlers ---

    def _api_discover_apps(self, _body):
        return discover()

    def _api_mac_proxy_status(self, _body):
        return mac_proxy_status()

    def _api_rule_plan(self, body):
        options = {
            "includeBuiltins": body.get("includeBuiltins") is True,
            "lanDirect": body.get("lanDirect") is True,
            "listenerBasePort": body.get("listenerBasePort"),
        }
        return rule_plan(self.profiles, self.groups(), body.get("nodes"), options)

    def _api_import_scenes(self, body):
        _require_confirm(body, "请先确认导入。")
        return self.import_scenes(body.get("backup"))

    def _api_import_backup(self, body):
        _require_confirm(body, "请先确认导入配置备份。")
        return self.import_backup(body.get("backup"))

    def _api_saved_scenes(self, body):
        choices = self.scene_choices(body["choices"]) if "choices" in body else None
        return self.save_scene(body.get("name"), choices)

    def _api_delete_scene(self, body):
        _require_confirm(body, "请先确认删除情景。")
        return self.delete_scene(body.get("name"))

    def _api_rename_scene(self, body):
        _require_confirm(body, "请先确认保存修改。")
        new_name = self.scene_name(body.get("newName"))
        return self.edit_scene(body.get("name"), body.get("expected"), new_name=new_name)

    def _api_update_scene(self, body):
        _require_confirm(body, "请先确认保存修改。")
        return self.edit_scene(body.get("name"), body.get("expected"),
                               choices=self.scene_choices(body.get("choices")))

    def _api_probe_mihomo(self, body):
        _require_confirm(body, "请先确认试探本机 Mihomo。")
        with self.lock:
            endpoint, secret = self.mihomo_credentials(body)
            profiles = dict(self.profiles)
        probe_adapter = RealAdapter(endpoint, secret, {app: "" for app in profiles}, profiles)
        try:
            return probe_adapter.probe()
        finally:
            probe_adapter.close()

    def _api_watch(self, body):
        active = body.get("active")
        if not isinstance(active, bool):
            raise ValueError("无效的观察状态参数。")
        if active:
            return self.start_watch_stream()
        self.stop_watch_stream()
        return {"watching": False, "transport": "poll"}

    def _api_proxy_mode(self, body):
        _require_confirm(body, "请先确认切换代理模式。")
        with self.lock:
            panel = self.panel
            adapter = self.adapter
            if "source" in body and body["source"] != panel.traffic_source:
                raise ValueError("接入方式已变化，请重新确认代理模式。")
            if not isinstance(adapter, (RealAdapter, MockAdapter)):
                raise ValueError("免 Mihomo 转发按应用选择出口。")
        mode, expected = body.get("mode"), body.get("expected")
        supported = ("rule", "global", "direct")
        if mode not in supported or expected not in supported or mode == expected:
            raise ValueError("请重新选择代理模式。")
        self.stop_watch_stream()
        state = panel.switch_proxy_mode(mode, expected)
        with self.lock:
            if self.embedded_active:
                self.embedded_options["mode"] = mode
                self._save_embedded_options()
            return self._decorate_state(state)

    def _api_global_proxy(self, body):
        _require_confirm(body, "请先确认切换全局出口。")
        with self.lock:
            panel = self.panel
            adapter = self.adapter
            if (body.get("source") != panel.traffic_source
                    or not isinstance(adapter, (RealAdapter, MockAdapter))):
                raise ValueError("请刷新当前内核并重新确认全局出口。")
        node, expected = body.get("name"), body.get("expected")
        if node == expected or any(not isinstance(value, str) or not 1 <= len(value) <= 250
                                   for value in (node, expected)):
            raise ValueError("请选择有效的全局出口。")
        return panel.switch_global_proxy(node, expected)

    def _api_tun(self, body):
        _require_confirm(body, "请先确认切换 TUN。")
        with self.lock:
            panel = self.panel
            adapter = self.adapter
            is_embedded = self.embedded_active
            runner = self.embedded_runner
            if (body.get("source") != panel.traffic_source
                    or not isinstance(adapter, (RealAdapter, MockAdapter))):
                raise ValueError("请刷新当前内核并重新确认 TUN 状态。")
        enabled, expected = body.get("enabled"), body.get("expected")
        if type(enabled) is not bool or type(expected) is not bool or enabled == expected:
            raise ValueError("请重新选择 TUN 状态。")
        if is_embedded:
            with self.lock:
                svc = self.embedded.service_status()
                if enabled and runner != "service":
                    if not svc.get("running"):
                        raise ValueError("SERVICE_REQUIRED: 开启 TUN 需要先安装服务模式。")
                    if svc.get("outdated"):
                        raise ValueError("SERVICE_UPGRADE_REQUIRED: 系统服务版本过旧，请先更新服务模式以启用 TUN。")
                    return self._start_embedded(options_override={"tunEnabled": True}, prefer_service=True)
                self.stop_watch_stream()
                if runner == "service":
                    if svc.get("outdated"):
                        raise ValueError("SERVICE_UPGRADE_REQUIRED: 系统服务版本过旧，请先更新服务模式以启用 TUN。")
                    return self._start_embedded(options_override={"tunEnabled": enabled}, prefer_service=True)
                state = self.panel.switch_tun(enabled, expected)
                self.embedded_options["tunEnabled"] = enabled
                self._save_embedded_options()
                return self._decorate_state(state)
        self.stop_watch_stream()
        return self._decorate_state(panel.switch_tun(enabled, expected))

    def _api_system_proxy_target(self, body):
        with self.lock:
            adapter = self.adapter
            if (body.get("source") != self.panel.traffic_source
                    or not isinstance(adapter, RealAdapter)):
                raise ValueError("请先连接本机 Mihomo。")
        return adapter.system_proxy_target()

    def _api_close_connections(self, body):
        _require_confirm(body, "请先确认断开旧连接。")
        with self.lock:
            panel = self.panel
        return panel.close_old_connections(body.get("app"), body.get("ids"))

    def _api_close_active_connections(self, body):
        with self.lock:
            panel = self.panel
            if body.get("confirm") is not True or body.get("source") != panel.traffic_source:
                raise ValueError("请刷新活动连接并重新确认断开。")
        return panel.close_active_connections(body.get("connections"))

    def _api_test_nodes_delay(self, body):
        with self.lock:
            panel = self.panel
            if body.get("confirm") is not True or body.get("source") != panel.traffic_source:
                raise ValueError("请刷新节点并重新确认测速。")
        return panel.test_nodes_delay(body.get("names"))

    def _api_refresh_proxy_provider(self, body):
        name = body.get("name")
        with self.lock:
            adapter = self.adapter
            panel = self.panel
            if (body.get("confirm") is not True or body.get("source") != panel.traffic_source
                    or not isinstance(name, str) or not 1 <= len(name) <= 250
                    or not isinstance(adapter, (MockAdapter, RealAdapter))):
                raise ValueError("请刷新并重新确认当前的订阅来源。")
        adapter.refresh_proxy_provider(name)
        return panel.state()

    def _api_test_delay(self, body):
        _require_confirm(body, "请先确认执行单次节点测速。")
        with self.lock:
            panel = self.panel
        return panel.test_delay(body.get("name"))

    def _api_probe_proxy_server(self, body):
        _require_confirm(body, "请先确认测试服务器连接。")
        server = clean_server({**body, "name": "连接测试", "bypass": []})
        password = body.get("password", "")
        if not isinstance(password, str):
            raise ValueError("密码格式无效。")
        with self.lock:
            if body.get("source") != self.panel.traffic_source:
                raise ValueError("当前接入方式已变化，请重新确认测试。")
            if isinstance(self.adapter, MockAdapter):
                return {"mock": True}
            saved_id = body.get("savedId")
            if body.get("clearPassword") is True:
                password = ""
            elif saved_id and not password:
                saved = next((item for item in self.direct_servers if item["id"] == saved_id), None)
                fields = ("scheme", "host", "port", "username")
                if saved is None or any(saved[key] != server[key] for key in fields):
                    raise ValueError("服务器地址、协议或用户名已变化，请重新填写密码后再测试。")
                password = self.credentials.get(saved_id) or ""
        return {"ms": probe_upstream(server, password)}

    def _api_test_group_delay(self, body):
        _require_confirm(body, "请先确认执行策略组测速。")
        with self.lock:
            panel = self.panel
        return panel.test_group_delay(body.get("group"))

    def _api_direct_connect(self, body):
        _require_confirm(body, "请先确认启用直连转发模式。")
        adapter = DirectAdapter(self.direct_servers, self.credentials, self.profiles, self.direct_selections)
        panel = Panel(adapter, mock=False)
        try:
            state = panel.state()
            new_selections = adapter.current_selections()
            storage.save_direct_config(APP_FILE, self.direct_servers, new_selections)
        except Exception:
            self._close_adapter(adapter)
            raise
        self.stop_watch_stream()
        old_adapter = self.adapter
        self._stop_embedded()
        self.direct_selections = new_selections
        self.adapter, self.panel = adapter, panel
        self._config_gen += 1
        self._close_adapter(old_adapter)
        return self._decorate_state(state)

    def _api_launch_app(self, body):
        _require_confirm(body, "请先确认带代理启动应用。")
        if not isinstance(self.adapter, DirectAdapter):
            raise ValueError("请先启用直连转发模式。")
        app = body.get("app")
        if not isinstance(app, str) or app not in self.profiles:
            raise ValueError("请选择有效的已跟踪应用。")
        info = self.adapter.direct_info()
        listener = info["listeners"].get(app)
        if not listener:
            raise ValueError("该条目未启用本地转发端口。")
        choice = self.adapter.current_selections().get(app)
        srv = next((s for s in self.direct_servers if s["name"] == choice), None)
        return launch_app_with_proxy(self.profiles[app], listener["port"], srv["bypass"] if srv else None)

    def _api_flush_cache(self, body):
        _require_confirm(body, "请先确认清空内核缓存。")
        if "source" in body and body["source"] != self.panel.traffic_source:
            raise ValueError("当前接入方式已变化，请重新确认清理缓存。")
        return self.panel.flush_cache(body.get("kind"))

    def _api_demo(self, body):
        if not self.panel.mock:
            _require_confirm(body, "请先确认断开当前连接并返回模拟模式。")
        if "source" in body and (body.get("confirm") is not True or body["source"] != self.panel.traffic_source):
            raise ValueError("当前接入方式已变化，请刷新并重新确认。")
        adapter = self.mock_adapter()
        panel = Panel(adapter, mock=True)
        state = panel.state()
        self.stop_watch_stream()
        old_adapter = self.adapter
        self._stop_embedded()
        self.adapter, self.panel = adapter, panel
        self._config_gen += 1
        self._close_adapter(old_adapter)
        return self._decorate_state(state)

    def _api_connect(self, body):
        _require_confirm(body)
        with self.lock:
            groups = body.get("groups")
            if not isinstance(groups, dict) or set(groups) != set(self.profiles):
                raise ValueError("请为跟踪条目填写独立策略组。")
            groups = {app: clean_group(value) for app, value in groups.items()}
            if len(set(groups.values())) != len(groups):
                raise ValueError("每个条目必须使用不同的策略组。")
            endpoint, secret = self.mihomo_credentials(body)
            profiles_snap = copy.deepcopy(self.profiles)
            gen = self._config_gen
        adapter = RealAdapter(endpoint, secret, groups, profiles_snap)
        panel = Panel(adapter, mock=False)
        try:
            state = panel.state()
        except Exception:
            adapter.close()
            raise
        try:
            with self.lock:
                if self._config_gen != gen:
                    raise ValueError("应用配置已变化，请重新连接。")
                updated_profiles = {app: {**spec, "group": groups[app]} for app, spec in self.profiles.items()}
                if updated_profiles != self.profiles:
                    self.write_profiles(updated_profiles)
                    self.profiles = updated_profiles
                self.save_last_endpoint(endpoint)
                self.last_endpoint = endpoint
                self.stop_watch_stream()
                old_adapter = self.adapter
                self._stop_embedded()
                self.adapter, self.panel = adapter, panel
                self._config_gen += 1
        except Exception:
            adapter.close()
            raise
        self._close_adapter(old_adapter)
        return self._decorate_state(state)

    def _api_preview(self, body):
        choices = body.get("choices")
        if not isinstance(choices, dict) or not all(isinstance(v, str) for v in choices.values()):
            raise ValueError("请选择每个 App 的目标策略。")
        return self.panel.preview(choices)

    def _api_apply(self, body):
        _require_confirm(body)
        token = body.get("token")
        if not isinstance(token, str) or not token:
            raise ValueError("请先预览变更。")
        state = self.panel.apply(token, close_old=body.get("closeOld") is True)
        if isinstance(self.adapter, DirectAdapter):
            self.direct_selections = self.adapter.current_selections()
            self.save_direct_config()
        elif self.embedded_active:
            self._persist_selections_from_state(state)
        return self._decorate_state(state)

    def _api_undo(self, body):
        _require_confirm(body)
        expected = body.get("expected")
        if not isinstance(expected, list) or not 1 <= len(expected) <= MAX_TRACKED:
            raise ValueError("请重新确认要撤回的变更。")
        state = self.panel.undo(expected=expected)
        if isinstance(self.adapter, DirectAdapter):
            self.direct_selections = self.adapter.current_selections()
            self.save_direct_config()
        elif self.embedded_active:
            self._persist_selections_from_state(state)
        return self._decorate_state(state)

    def _api_scenario(self, body):
        if not isinstance(self.adapter, MockAdapter):
            raise ValueError("演示样本仅适用于模拟环境。")
        app = body.get("app", "Codex")
        if not isinstance(app, str) or app not in self.profiles:
            raise ValueError("请选择有效的 App。")
        name = body.get("scenario")
        if name not in ("match", "mismatch", "old", "missing", "udp", "udp-unknown", "fail", "unattributed", "preempted"):
            raise ValueError("请选择有效的模拟场景。")
        self.adapter.scenario(name, app)
        return self.panel.state()

    def action(self, path, body):
        route = POST_ROUTES.get(path)
        if route is None:
            raise ValueError("路径无效。")
        if route.locked:
            with self.lock:
                return route.handler(self, body)
        return route.handler(self, body)


GET_ROUTES = {
    "/api/saved-scenes": GetRoute(LocalPanel.saved_scenes, locked=True),
    "/api/backup": GetRoute(LocalPanel.export_backup, locked=True),
    "/api/tracked-apps": GetRoute(LocalPanel.profile_list, locked=True),
    "/api/direct-servers": GetRoute(LocalPanel.direct_server_list, locked=True),
    "/api/embedded-status": GetRoute(LocalPanel.embedded_status, locked=True),
    "/api/subscriptions": GetRoute(LocalPanel.subscription_list, locked=True),
    "/api/custom-rules": GetRoute(LocalPanel.custom_rule_list, locked=True),
    "/api/kernel-logs": GetRoute(LocalPanel._get_kernel_logs, locked=False),
    "/api/state": GetRoute(LocalPanel._get_state, locked=False),
    "/api/about": GetRoute(lambda _server: app_build_info(), locked=False),
    "/api/traffic": GetRoute(LocalPanel._get_traffic, locked=False),
    "/api/connections": GetRoute(LocalPanel._get_connections, locked=False),
    "/api/proxy-providers": GetRoute(LocalPanel._get_proxy_providers, locked=False),
    "/api/rules": GetRoute(LocalPanel._get_rules, locked=False),
}

POST_ROUTES = {
    "/api/discover-apps": PostRoute(LocalPanel._api_discover_apps, locked=False),
    "/api/route-app-options": PostRoute(LocalPanel.route_app_options, locked=False),
    "/api/mac-proxy-status": PostRoute(LocalPanel._api_mac_proxy_status, locked=False),
    "/api/tracked-apps": PostRoute(LocalPanel.change_profiles),
    "/api/rule-plan": PostRoute(LocalPanel._api_rule_plan),
    "/api/import-scenes": PostRoute(LocalPanel._api_import_scenes, max_bytes=SCENE_BACKUP_LIMIT),
    "/api/import-backup": PostRoute(LocalPanel._api_import_backup, max_bytes=FULL_BACKUP_LIMIT),
    "/api/saved-scenes": PostRoute(LocalPanel._api_saved_scenes),
    "/api/delete-scene": PostRoute(LocalPanel._api_delete_scene),
    "/api/rename-scene": PostRoute(LocalPanel._api_rename_scene),
    "/api/update-scene": PostRoute(LocalPanel._api_update_scene),
    "/api/probe-mihomo": PostRoute(LocalPanel._api_probe_mihomo, locked=False),
    "/api/watch": PostRoute(LocalPanel._api_watch),
    "/api/proxy-mode": PostRoute(LocalPanel._api_proxy_mode, locked=False),
    "/api/global-proxy": PostRoute(LocalPanel._api_global_proxy, locked=False),
    "/api/tun": PostRoute(LocalPanel._api_tun, locked=False),
    "/api/system-proxy-target": PostRoute(LocalPanel._api_system_proxy_target, locked=False),
    "/api/close-connections": PostRoute(LocalPanel._api_close_connections, locked=False),
    "/api/close-active-connections": PostRoute(LocalPanel._api_close_active_connections, locked=False),
    "/api/test-nodes-delay": PostRoute(LocalPanel._api_test_nodes_delay, locked=False, max_bytes=65536),
    "/api/refresh-proxy-provider": PostRoute(LocalPanel._api_refresh_proxy_provider, locked=False),
    "/api/test-delay": PostRoute(LocalPanel._api_test_delay, locked=False),
    "/api/probe-proxy-server": PostRoute(LocalPanel._api_probe_proxy_server, locked=False, max_bytes=8192),
    "/api/test-group-delay": PostRoute(LocalPanel._api_test_group_delay, locked=False),
    "/api/direct-servers": PostRoute(LocalPanel.manage_direct_servers, max_bytes=65536),
    "/api/direct-connect": PostRoute(LocalPanel._api_direct_connect),
    "/api/subscriptions": PostRoute(LocalPanel.manage_subscriptions, max_bytes=32768),
    "/api/custom-rules": PostRoute(LocalPanel.manage_custom_rules, max_bytes=16384),
    "/api/embedded-settings": PostRoute(LocalPanel._api_embedded_settings, max_bytes=8192),
    "/api/embedded-connect": PostRoute(LocalPanel._api_embedded_connect),
    "/api/embedded-stop": PostRoute(LocalPanel._api_embedded_stop),
    "/api/launch-app": PostRoute(LocalPanel._api_launch_app),
    "/api/flush-cache": PostRoute(LocalPanel._api_flush_cache),
    "/api/demo": PostRoute(LocalPanel._api_demo),
    "/api/connect": PostRoute(LocalPanel._api_connect, locked=False),
    "/api/preview": PostRoute(LocalPanel._api_preview),
    "/api/apply": PostRoute(LocalPanel._api_apply),
    "/api/undo": PostRoute(LocalPanel._api_undo),
    "/api/scenario": PostRoute(LocalPanel._api_scenario),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "ProxyPanel"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, fmt, *args):
        # Do not log headers, URLs, tokens, process paths, or controller payloads.
        pass

    def reply(self, status, data, html=False, nonce="", pair_desktop=False):
        content = data.encode("utf-8") if html else json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if pair_desktop:
            self.send_header("Set-Cookie", f"{self.server.desktop_cookie}={self.server.desktop_session}; "
                             "HttpOnly; SameSite=Strict; Path=/")
        script_policy = f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'" if html else "script-src 'none'; style-src 'none'"
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; "
                         f"img-src 'self' data:; connect-src 'self'; {script_policy}")
        self.end_headers()
        self.wfile.write(content)

    def _cookie_value(self, name):
        for header in self.headers.get_all("Cookie") or []:
            for part in header.split(";"):
                if "=" not in part:
                    continue
                key, value = part.split("=", 1)
                if key.strip() == name:
                    return value.strip().strip('"')
        return None

    def local_request(self):
        if self.headers.get_all("Host") != [self.server.authority]:
            self.reply(403, {"error": "仅接受本机面板地址。"})
            return False
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if fetch_site and fetch_site not in ("same-origin", "none") and self.path.startswith("/api/"):
            self.reply(403, {"error": "仅接受来自本机面板的同源请求。"})
            return False
        token = self.server.desktop_session
        if token and not self.desktop_pairing():
            cookie_val = self._cookie_value(self.server.desktop_cookie)
            if not cookie_val or not secrets.compare_digest(cookie_val.encode(), token.encode()):
                self.reply(403, {"error": "请在代理分配窗口内打开。"})
                return False
        return True

    def desktop_pairing(self):
        token = self.server.desktop_session
        supplied = self.headers.get_all("X-Panel-Desktop") or []
        return (token is not None and self.command == "GET" and self.path == "/"
                and len(supplied) == 1 and secrets.compare_digest(supplied[0].encode(), token.encode()))

    def operation(self, func, locked=True):
        try:
            if locked:
                with self.server.lock:
                    result = func()
            else:
                result = func()
        except (ValueError, AdapterError) as exc:
            # Domain and adapter errors are display-safe, as contracted by both modules.
            self.reply(409, {"error": str(exc)})
        except Exception:
            self.reply(502, {"error": "操作未能确认，请重新读取控制器状态。"})
        else:
            self.reply(200, result)

    def _serve_png(self, parsed):
        if parsed.path != "/api/app-icon":
            try:
                png = Path(__file__).with_name(parsed.path[1:]).read_bytes()
            except OSError:
                png = None
        else:
            params = parse_qs(parsed.query)
            app = (params.get("app") or [""])[0]
            with self.server.lock:
                bundle = self.server.profiles.get(app, {}).get("bundle", "")
            png = bundle_icon_png(bundle)
        if not png:
            self.reply(404, {"error": "未找到应用图标。"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(png)))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        self.wfile.write(png)

    def do_GET(self):
        if not self.local_request():
            return
        parsed = urlsplit(self.path)
        if parsed.path in ("/", "/index.html"):
            nonce = secrets.token_urlsafe(24)
            page = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
            self.reply(200, page.replace("__NONCE__", nonce), html=True, nonce=nonce,
                       pair_desktop=self.desktop_pairing())
            return
        route = GET_ROUTES.get(parsed.path)
        if route is not None:
            self.operation(lambda: route.handler(self.server), locked=route.locked)
            return
        if parsed.path in ("/lane-home-icons.png", "/lane-dark-icons.png", "/api/app-icon"):
            self._serve_png(parsed)
            return
        self.reply(404, {"error": "路径不存在。"})

    def do_POST(self):
        if not self.local_request():
            return
        if (self.headers.get_all("Origin") != [self.server.origin]
                or self.headers.get_all("X-Panel-Request") != ["1"]
                or self.headers.get_content_type() != "application/json"):
            self.reply(403, {"error": "请从本机面板提交操作。"})
            return
        route = POST_ROUTES.get(self.path)
        if route is None:
            self.reply(404, {"error": "路径不存在。"})
            return
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit() or len(lengths[0]) > 6:
            self.reply(400, {"error": "请求长度无效。"})
            return
        length = int(lengths[0])
        if length > route.max_bytes:
            self.reply(413, {"error": "请求内容过长。"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, RecursionError):
            self.reply(400, {"error": "需要有效的 JSON 对象。"})
            return
        self.operation(lambda: route.handler(self.server, body), locked=route.locked)


def main():
    global SCENE_FILE, APP_FILE
    parser = argparse.ArgumentParser(description="代理分配 · 本机控制面板")
    parser.add_argument("--port", default=0, type=int, help="本机面板端口，默认自动选择")
    parser.add_argument("--no-browser", action="store_true", help="仅打印地址")
    parser.add_argument("--demo", action="store_true", help="以模拟模式启动（不自动拉起内置内核）")
    parser.add_argument("--desktop-data", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    desktop_token = None
    if args.desktop_data:
        data_dir = args.desktop_data.absolute()
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        SCENE_FILE = data_dir / SCENE_FILE.name
        APP_FILE = data_dir / APP_FILE.name
        desktop_token = sys.stdin.readline(65).rstrip("\n")
        if len(desktop_token) != 64 or any(c not in "0123456789abcdef" for c in desktop_token):
            parser.error("桌面会话握手失败。")

    try:
        server = LocalPanel(args.port, desktop_token, auto_embedded=not args.demo)
    except (ValueError, OSError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None

    shutdown_done = threading.Event()
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_w, False)

    def trigger_shutdown():
        try:
            os.write(wake_w, b"x")
        except OSError:
            pass

    def shutdown_watcher():
        try:
            os.read(wake_r, 1)
        except OSError:
            return
        if not shutdown_done.is_set():
            server.shutdown()

    threading.Thread(target=shutdown_watcher, daemon=True).start()

    def handle_sigterm(_signum, _frame):
        trigger_shutdown()

    signal.signal(signal.SIGTERM, handle_sigterm)

    if desktop_token:
        def stop_when_window_exits():
            # A closed parent pipe triggers graceful shutdown first, falling back to hard exit if stuck.
            sys.stdin.read()
            trigger_shutdown()
            if not shutdown_done.wait(2.0):
                os._exit(0)

        threading.Thread(target=stop_when_window_exits, daemon=True).start()

    try:
        with server:
            print(server.origin + "/", flush=True)
            if not args.no_browser and not desktop_token:
                webbrowser.open(server.origin + "/")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    finally:
        shutdown_done.set()
        for fd in (wake_w, wake_r):
            try:
                os.close(fd)
            except OSError:
                pass


if __name__ == "__main__":
    main()
