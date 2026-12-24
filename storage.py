"""Local JSON and SQLite persistence for ProxyPanel. No network IO."""
import json
import os
import plistlib
import re
import secrets
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from adapter import AdapterError, RealAdapter
from desktop_apps import (DEFAULT_APPS, ID_REG, MAX_TRACKED, SYSTEM, SYSTEM_ID,
                          clean_extra_paths, clean_group, exception_entry, inspect_bundle, inspect_executable)
from direct_proxy import clean_server


SCENE_BACKUP_FORMAT = "proxy-panel-scenes"
SCENE_BACKUP_LIMIT = 262144
FULL_BACKUP_FORMAT = "proxy-panel-backup"
FULL_BACKUP_LIMIT = 524288
DEFAULT_ENDPOINT = "http://127.0.0.1:9090"


def write_json_atomic(target, prefix, payload, private=False):
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         prefix=prefix, delete=False)
    tmp = Path(handle.name)
    try:
        if private:
            _ensure_private_file(tmp)
        with handle:
            json.dump(payload, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        if private:
            _ensure_private_file(target)
    finally:
        tmp.unlink(missing_ok=True)


def _ensure_private_file(path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class ConfigSnapshot:
    """Save exact pre-edit bytes, including the distinction between missing and empty."""

    def __init__(self, path):
        self.path = path
        self.original = self._read()

    def _read(self):
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            if self.path.is_symlink():
                raise
            return None

    def restore(self):
        if self._read() == self.original:
            return
        if self.original is None:
            self.path.unlink(missing_ok=True)
        else:
            handle = tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".rollback-", delete=False)
            tmp = Path(handle.name)
            try:
                with handle:
                    handle.write(self.original)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, self.path)
            finally:
                tmp.unlink(missing_ok=True)
        if self._read() != self.original:
            raise OSError("未能确认配置回滚。")


def settings_file_for(app_file):
    return app_file.with_name(".panel-settings.json")


def direct_file_for(app_file):
    return app_file.with_name(".direct-proxies.json")


def subscriptions_file_for(app_file):
    return app_file.with_name(".subscriptions.json")


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read_config(path, label, default, parse):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        if not path.is_symlink():
            return default
        raise ValueError(f"{label}文件链接失效，请修复 {path.name}。") from None
    except OSError:
        raise ValueError(f"无法读取{label}文件 {path.name}，请检查文件与权限。") from None
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        if not isinstance(data, dict):
            raise ValueError
        # Also reject non-finite numbers and unpaired surrogates before a later save.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        return parse(data)
    except (ValueError, TypeError, RecursionError, AdapterError):
        # Neither decoder errors nor validator messages may expose subscription URLs.
        raise ValueError(f"{label}文件 {path.name} 已损坏或含无效条目，已阻止覆盖，请修复或恢复原文件。") from None


def _entries(data, key, limit, clean):
    entries = data.get(key)
    if (not isinstance(entries, list) or len(entries) > limit
            or type(data.get("version", 1)) is not int or data.get("version", 1) != 1):
        raise ValueError
    result, ids, names = [], set(), set()
    for item in entries:
        if not isinstance(item, dict) or type(item.get("enabled", True)) is not bool:
            raise ValueError
        entry = clean(item, existing_id=item.get("id"))
        if ("id" in item and item["id"] != entry["id"]) or entry["id"] in ids:
            raise ValueError
        ids.add(entry["id"])
        if "name" in entry:
            if entry["name"] in names:
                raise ValueError
            names.add(entry["name"])
        result.append(entry)
    return result


_SUB_ID_REG = re.compile(r"^sub:[0-9a-f]{8,32}$")
_SUB_RESERVED = {"GLOBAL", "DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE"}


def clean_subscription(raw, existing_id=None):
    if not isinstance(raw, dict):
        raise ValueError("订阅配置格式无效。")
    url = raw.get("url")
    if (not isinstance(url, str) or not 8 <= len(url.strip()) <= 2048
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url.strip())):
        raise ValueError("请输入有效的 HTTP 或 HTTPS 订阅链接。")
    url = url.strip()
    try:
        parsed = urlsplit(url)
        if parsed.port == 0:
            raise ValueError
    except ValueError:
        raise ValueError("订阅链接格式无效。") from None
    if (parsed.scheme.lower() not in ("http", "https")
            or not parsed.hostname or parsed.username is not None or parsed.password is not None):
        raise ValueError("订阅链接必须为不含内嵌账密的 HTTP 或 HTTPS 地址。")
    raw_name = raw.get("name")
    if isinstance(raw_name, str) and raw_name.strip():
        name = raw_name.strip()
    else:
        name = parsed.hostname
    if (not 1 <= len(name) <= 64 or not name.isprintable()
            or "," in name or "/" in name or "\\" in name
            or name.upper() in _SUB_RESERVED):
        raise ValueError("订阅名称须为 1 至 64 个字符，不能含逗号、斜杠或内置策略名。")
    interval = raw.get("interval", 3600)
    if type(interval) is not int or not 300 <= interval <= 604800:
        interval = 3600
    enabled = raw.get("enabled", True)
    if type(enabled) is not bool:
        enabled = True
    sid = existing_id if (isinstance(existing_id, str) and _SUB_ID_REG.fullmatch(existing_id)) else ("sub:" + secrets.token_hex(8))
    return {"id": sid, "name": name, "url": url, "interval": interval, "enabled": enabled}


def load_subscriptions(app_file):
    def parse(data):
        items = _entries(data, "subscriptions", 32, clean_subscription)
        for raw, item in zip(data["subscriptions"], items):
            if (not isinstance(raw.get("name", ""), str)
                    or type(raw.get("interval", 3600)) is not int
                    or raw.get("interval", 3600) != item["interval"]):
                raise ValueError
        return items
    return _read_config(subscriptions_file_for(app_file), "订阅", [], parse)


def save_subscriptions(app_file, subscriptions):
    load_subscriptions(app_file)  # Detect corruption since startup, even for a full replacement.
    write_json_atomic(subscriptions_file_for(app_file), ".subscriptions-",
                      {"subscriptions": subscriptions}, private=True)


def _validate_raw_path(value, label="路径"):
    if (not isinstance(value, str) or not 1 <= len(value) <= 2048
            or not value.startswith("/") or "," in value or not value.isprintable()
            or ".." in Path(value).parts):
        raise ValueError(f"{label}格式无效。")
    return value


def _clean_fallback_label(value, fallback):
    if isinstance(value, str):
        text = value.strip()
        if text and text.isprintable():
            return text[:120]
    return str(fallback)[:120]


def _precreate_private_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    _ensure_private_file(path)


def load_profiles(app_file):
    try:
        data = json.loads(app_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {app: {**spec, "group": app + " 专用"} for app, spec in DEFAULT_APPS.items()}
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("本地应用列表文件已损坏。") from None
    if not isinstance(data, dict) or len(data) > MAX_TRACKED:
        raise ValueError("本地应用列表格式无效。")
    profiles = {}
    for app, item in data.items():
        if not isinstance(app, str) or not ID_REG.fullmatch(app) or not isinstance(item, dict):
            raise ValueError("本地应用列表格式无效。")
        group = clean_group(item.get("group"))
        if app == SYSTEM_ID:
            spec = SYSTEM
        elif app.startswith("cli:"):
            exe = _validate_raw_path(item.get("executable"), "本地命令行应用可执行路径")
            try:
                spec = inspect_executable(exe)
            except (OSError, ValueError):
                spec = {"label": _clean_fallback_label(item.get("label"), app), "bundle": "", "executable": exe,
                        "paths": [], "cli": True, "missing": True}
            else:
                if app != spec["id"]:
                    spec = {**spec, "paths": [], "missing": True}
        elif item.get("bundle"):
            bundle_path = _validate_raw_path(item.get("bundle"), "本地应用路径")
            try:
                spec = inspect_bundle(bundle_path, helpers=True)
            except (OSError, ValueError, plistlib.InvalidFileException):
                spec = {"label": _clean_fallback_label(item.get("label"), app), "bundle": bundle_path, "paths": [], "missing": True}
            else:
                legacy_slot = app in DEFAULT_APPS and Path(spec["bundle"]).stem.casefold() == app.casefold()
                if app != spec["id"] and not legacy_slot:
                    spec = {**spec, "paths": [], "missing": True}
        elif app in DEFAULT_APPS:
            spec = DEFAULT_APPS[app]
        else:
            raise ValueError("本地应用缺少位置。")
        extra_paths = clean_extra_paths(item.get("extraPaths"))
        if extra_paths and not spec.get("system"):
            merged = list(dict.fromkeys(list(spec.get("paths", [])) + extra_paths))
            spec = {**spec, "paths": merged, "extraPaths": extra_paths}
        elif extra_paths:
            spec = {**spec, "extraPaths": []}
        profiles[app] = {**spec, "group": group}
    if len({item["group"] for item in profiles.values()}) != len(profiles):
        raise ValueError("本地应用列表中的策略组不能重复。")
    return profiles


def write_profiles(app_file, profiles):
    payload = {}
    for app, spec in profiles.items():
        entry = {k: spec[k] for k in ("label", "bundle", "group")}
        if spec.get("executable"):
            entry["executable"] = spec["executable"]
        if spec.get("extraPaths"):
            entry["extraPaths"] = spec["extraPaths"]
        payload[app] = entry
    write_json_atomic(app_file, ".tracked-apps-", payload)


def _check_selections(values, *, apps=False):
    if not isinstance(values, dict) or any(
            not key.strip() or (apps and not ID_REG.fullmatch(key))
            or not isinstance(value, str) or not value.strip() for key, value in values.items()):
        raise ValueError
    return values


def _parse_settings(data):
    if "endpoint" in data:
        if not isinstance(data["endpoint"], str):
            raise ValueError
        RealAdapter(data["endpoint"], "", {}, {})
    port = data.get("embeddedMixedPort", 1024)
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError
    for key in ("embeddedTun", "embeddedAllowLan", "embeddedLanDirect", "embeddedChinaDirect"):
        if key in data and type(data[key]) is not bool:
            raise ValueError
    if data.get("embeddedMode", "rule") not in ("rule", "global", "direct"):
        raise ValueError
    for key, options in (("embeddedTunStack", ("mixed", "system", "gvisor")),
                         ("embeddedDnsMode", ("fake-ip", "redir-host"))):
        if key in data and (not isinstance(data[key], str) or data[key].lower() not in options):
            raise ValueError
    _check_selections(data.get("embeddedSelections", {}))
    return data


def load_panel_settings(app_file):
    return _read_config(settings_file_for(app_file), "面板设置", {}, _parse_settings)


def save_panel_settings(app_file, updates):
    current = load_panel_settings(app_file)
    current.update(updates)
    _parse_settings(current)
    write_json_atomic(settings_file_for(app_file), ".panel-settings-", current, private=True)


def load_last_endpoint(app_file):
    return load_panel_settings(app_file).get("endpoint", DEFAULT_ENDPOINT)


def save_last_endpoint(app_file, endpoint):
    save_panel_settings(app_file, {"endpoint": endpoint})


def load_direct_config(app_file):
    def parse(data):
        return (_entries(data, "servers", 64, clean_server),
                _check_selections(data.get("selections", {}), apps=True))
    return _read_config(direct_file_for(app_file), "手动服务器", ([], {}), parse)


def save_direct_config(app_file, servers, selections):
    load_direct_config(app_file)
    write_json_atomic(direct_file_for(app_file), ".direct-proxies-",
                      {"servers": servers, "selections": selections})


def validate_scene_name(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
        raise ValueError("请输入 1 至 40 个字符的情景名称。")
    name = name.strip()
    if name in ("工作", "协作"):
        raise ValueError("该名称已用于内置情景，请换一个名称。")
    if not name.isprintable():
        raise ValueError("情景名称不能包含不可见字符。")
    return name


def validate_scene_choices(choices):
    if (not isinstance(choices, dict) or not 1 <= len(choices) <= MAX_TRACKED
            or not all(ID_REG.fullmatch(app) and isinstance(value, str) and value
                       for app, value in choices.items())):
        raise ValueError("请为至少一个应用或系统条目指定目标策略。")
    try:
        for value in choices.values():
            value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("目标策略包含无效字符。") from None
    return choices


def _read_scenes(db):
    rows = db.execute("SELECT name, choices FROM scenes ORDER BY name").fetchall()
    try:
        return [{"name": name, "choices": json.loads(choices)} for name, choices in rows]
    except (ValueError, TypeError, RecursionError):
        raise ValueError("本地情景数据库内容已损坏。") from None


def load_scenes(scene_file):
    if not scene_file.exists():
        return []
    try:
        with closing(sqlite3.connect(scene_file.as_uri() + "?mode=ro", uri=True)) as db:
            return _read_scenes(db)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise ValueError("本地情景数据库读取失败。") from None
    except sqlite3.Error:
        raise ValueError("本地情景数据库读取失败。") from None


def insert_scene(scene_file, name, choices):
    created = not scene_file.exists()
    try:
        if created:
            _precreate_private_file(scene_file)
        with closing(sqlite3.connect(scene_file)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS scenes (name TEXT PRIMARY KEY, choices TEXT NOT NULL)")
            try:
                db.execute("INSERT INTO scenes VALUES (?, ?)", (name, json.dumps(choices)))
            except sqlite3.IntegrityError as exc:
                raise ValueError("已有同名情景，请换一个名称。") from exc
    except (sqlite3.Error, OSError):
        raise ValueError("无法写入本地情景数据库。") from None
    return load_scenes(scene_file)


def delete_scene(scene_file, name):
    if (not isinstance(name, str) or not 1 <= len(name) <= 40
            or name in ("工作", "协作")):
        raise ValueError("只能删除已保存的自定义情景。")
    if not scene_file.exists():
        raise ValueError("该情景已不存在，请刷新列表。")
    try:
        with closing(sqlite3.connect(scene_file.as_uri() + "?mode=rw", uri=True)) as db, db:
            deleted = db.execute("DELETE FROM scenes WHERE name = ?", (name,))
            if deleted.rowcount != 1:
                raise ValueError("该情景已不存在，请刷新列表。")
    except sqlite3.Error:
        raise ValueError("无法更新本地情景数据库。") from None
    return load_scenes(scene_file)


def update_scene(scene_file, name, expected, *, new_name=None, choices=None):
    if not scene_file.exists():
        raise ValueError("该情景已不存在，请刷新列表。")
    try:
        with closing(sqlite3.connect(scene_file.as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT choices FROM scenes WHERE name = ?", (name,)).fetchone()
            try:
                stored = json.loads(row[0]) if row is not None else None
            except (json.JSONDecodeError, TypeError):
                raise ValueError("本地情景数据库内容已损坏。") from None
            if row is None or stored != expected:
                raise ValueError("该情景已被修改或删除，请刷新列表后重试。")
            if choices is not None:
                db.execute("UPDATE scenes SET choices = ? WHERE name = ?", (json.dumps(choices), name))
            else:
                try:
                    db.execute("UPDATE scenes SET name = ? WHERE name = ?", (new_name, name))
                except sqlite3.IntegrityError as exc:
                    raise ValueError("已有同名情景，请换一个名称。") from exc
    except sqlite3.Error:
        raise ValueError("无法更新本地情景数据库。") from None
    return load_scenes(scene_file)


def import_scenes(scene_file, backup):
    if (not isinstance(backup, dict) or backup.get("format") != SCENE_BACKUP_FORMAT
            or type(backup.get("version")) is not int or backup["version"] != 1
            or set(backup) != {"format", "version", "scenes"}):
        raise ValueError("不是受支持的情景备份文件。")
    scenes = backup.get("scenes")
    if not isinstance(scenes, list) or len(scenes) > 500:
        raise ValueError("备份最多可包含 500 个情景。")
    prepared = {}
    for scene in scenes:
        if not isinstance(scene, dict) or set(scene) != {"name", "choices"}:
            raise ValueError("备份中的情景格式无效。")
        name = validate_scene_name(scene["name"])
        choices = validate_scene_choices(scene["choices"])
        if any(not target.strip() for target in choices.values()):
            raise ValueError("备份中的策略不能为空。")
        if name in prepared:
            raise ValueError("备份中有重复的情景名，未导入任何情景。")
        prepared[name] = json.dumps(choices, ensure_ascii=True)
    if not prepared:
        return {"imported": 0, "skipped": 0, "scenes": load_scenes(scene_file)}
    created = not scene_file.exists()
    imported = 0
    try:
        if created:
            _precreate_private_file(scene_file)
        with closing(sqlite3.connect(scene_file)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS scenes (name TEXT PRIMARY KEY, choices TEXT NOT NULL)")
            for name, choices in prepared.items():
                row = db.execute("INSERT OR IGNORE INTO scenes VALUES (?, ?)", (name, choices))
                imported += row.rowcount
            # A readback failure must abort the INSERTs, not follow their commit.
            merged = _read_scenes(db)
    except (sqlite3.Error, OSError):
        raise ValueError("无法导入到本地情景数据库。") from None
    return {"imported": imported, "skipped": len(prepared) - imported, "scenes": merged}


def export_full_backup(scene_file, profiles, direct_servers):
    """Build a non-sensitive full routing backup JSON object (no secrets, passwords, or subscriptions)."""
    tracked = {}
    for app, spec in profiles.items():
        entry = {"label": spec.get("label", app), "bundle": spec.get("bundle", ""), "group": spec["group"]}
        if spec.get("executable"):
            entry["executable"] = spec["executable"]
        if spec.get("extraPaths"):
            entry["extraPaths"] = list(spec["extraPaths"])
        tracked[app] = entry
    servers = [
        {k: srv[k] for k in ("name", "scheme", "host", "port", "username", "proxyDns", "bypass")}
        for srv in direct_servers
    ]
    return {
        "format": FULL_BACKUP_FORMAT,
        "version": 1,
        "scenes": load_scenes(scene_file),
        "trackedApps": tracked,
        "directServers": servers,
    }


def custom_rules_file_for(app_file):
    return app_file.with_name(".custom-rules.json")


def clean_custom_rule(item, existing_id=None):
    if not isinstance(item, dict):
        raise ValueError("自定义规则格式无效。")
    rtype = str(item.get("type") or "").strip().upper()
    if rtype not in ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "IP-CIDR", "IP-CIDR6", "PROCESS-NAME"):
        raise ValueError("请选择有效的规则类型。")
    payload = str(item.get("payload") or "").strip()
    if not payload or len(payload) > 253 or any(c in payload for c in (",", "\n", "\r", "\x00")) or not payload.isprintable():
        raise ValueError("请输入有效的匹配目标（不含逗号或换行）。")
    if rtype in ("IP-CIDR", "IP-CIDR6"):
        import ipaddress
        try:
            net = ipaddress.ip_network(payload, strict=False)
            if rtype == "IP-CIDR" and net.version != 4:
                raise ValueError("IP-CIDR 需要有效的 IPv4 网段。")
            if rtype == "IP-CIDR6" and net.version != 6:
                raise ValueError("IP-CIDR6 需要有效的 IPv6 网段。")
            payload = str(net)
        except ValueError:
            raise ValueError("请输入有效的 CIDR 网段（例如 192.168.1.0/24）。") from None
    policy = str(item.get("policy") or "DIRECT").strip()
    if not policy or len(policy) > 120 or any(c in policy for c in (",", "\n", "\r", "\x00")) or not policy.isprintable():
        raise ValueError("请选择有效的分流动作或策略组。")
    rid = existing_id if (isinstance(existing_id, str) and existing_id.startswith("rule:")) else ("rule:" + secrets.token_hex(8))
    if "scope" in item:
        scope = item["scope"]
        if (not isinstance(scope, str) or not ID_REG.fullmatch(scope) or scope == SYSTEM_ID
                or not isinstance(item.get("payload"), str) or type(item.get("enabled", True)) is not bool
                or item.get("policy") not in ("DIRECT", "REJECT")):
            raise ValueError("应用域名例外的作用范围、匹配目标或动作无效。")
        payload = payload.lower()
        exception_entry({"type": rtype, "payload": payload, "policy": policy})
    return {
        "id": rid,
        **({"scope": item["scope"]} if "scope" in item else {}),
        "type": rtype,
        "payload": payload,
        "policy": policy,
        "enabled": bool(item.get("enabled", True)),
    }


def load_custom_rules(app_file):
    def parse(data):
        # Older readers must reject scoped files instead of discarding scope.
        if type(data.get("version")) is int and data["version"] == 2:
            data = {**data, "version": 1}
        rules = _entries(data, "rules", 200, clean_custom_rule)
        matches = {(rule.get("scope"), rule["type"], rule["payload"].casefold()) for rule in rules}
        if len(matches) != len(rules):
            raise ValueError
        for item in data["rules"]:
            if (not isinstance(item.get("payload"), str)
                    or ("id" in item and not item["id"].removeprefix("rule:").strip())
                    or not isinstance(item.get("policy", "DIRECT"), str)
                    or not item.get("policy", "DIRECT").strip()):
                raise ValueError
        return rules
    return _read_config(custom_rules_file_for(app_file), "自定义规则", [], parse)


def save_custom_rules(app_file, rules):
    load_custom_rules(app_file)
    version = 2 if any("scope" in rule for rule in rules) else 1
    write_json_atomic(custom_rules_file_for(app_file), ".custom-rules-", {"version": version, "rules": rules})


def parse_full_backup(backup):
    """Strictly validate a full backup payload before any state or disk mutation."""
    if (not isinstance(backup, dict) or backup.get("format") != FULL_BACKUP_FORMAT
            or type(backup.get("version")) is not int or backup["version"] != 1
            or set(backup) != {"format", "version", "scenes", "trackedApps", "directServers"}):
        raise ValueError("不是受支持的完整配置备份文件。")
    scenes = backup.get("scenes")
    if not isinstance(scenes, list) or len(scenes) > 500:
        raise ValueError("备份中的情景列表格式无效。")
    seen_scenes = set()
    for scene in scenes:
        if not isinstance(scene, dict) or set(scene) != {"name", "choices"}:
            raise ValueError("备份中的情景格式无效。")
        name = validate_scene_name(scene["name"])
        choices = validate_scene_choices(scene["choices"])
        if any(not target.strip() for target in choices.values()):
            raise ValueError("备份中的策略不能为空。")
        if name in seen_scenes:
            raise ValueError("备份中有重复的情景名，未导入任何内容。")
        seen_scenes.add(name)

    raw_apps = backup.get("trackedApps")
    if not isinstance(raw_apps, dict) or len(raw_apps) > MAX_TRACKED:
        raise ValueError("备份中的应用列表格式无效。")
    parsed_apps = {}
    seen_groups = set()
    seen_paths = set()
    for app, item in raw_apps.items():
        if not isinstance(app, str) or not ID_REG.fullmatch(app) or not isinstance(item, dict):
            raise ValueError("备份中的应用条目格式无效。")
        group = clean_group(item.get("group"))
        if group in seen_groups:
            raise ValueError("备份中的应用策略组名称不能重复。")
        seen_groups.add(group)
        if app == SYSTEM_ID:
            spec = SYSTEM
        elif app.startswith("cli:"):
            exe = _validate_raw_path(item.get("executable"), "备份中的命令行可执行路径")
            try:
                spec = inspect_executable(exe)
            except (OSError, ValueError):
                spec = {"label": _clean_fallback_label(item.get("label"), app), "bundle": "", "executable": exe,
                        "paths": [], "cli": True, "missing": True}
            else:
                if app != spec["id"]:
                    spec = {**spec, "paths": [], "missing": True}
        elif item.get("bundle"):
            bundle_path = _validate_raw_path(item.get("bundle"), "备份中的应用路径")
            try:
                spec = inspect_bundle(bundle_path, helpers=True)
            except (OSError, ValueError, plistlib.InvalidFileException):
                spec = {"label": _clean_fallback_label(item.get("label"), app), "bundle": bundle_path, "paths": [], "missing": True}
            else:
                legacy_slot = app in DEFAULT_APPS and Path(spec["bundle"]).stem.casefold() == app.casefold()
                if app != spec["id"] and not legacy_slot:
                    spec = {**spec, "paths": [], "missing": True}
        elif app in DEFAULT_APPS:
            spec = DEFAULT_APPS[app]
        else:
            raise ValueError("备份中的应用条目缺少位置。")
        extra_paths = clean_extra_paths(item.get("extraPaths"))
        if extra_paths and not spec.get("system") and not spec.get("missing"):
            merged = list(dict.fromkeys(list(spec.get("paths", [])) + extra_paths))
            spec = {**spec, "paths": merged, "extraPaths": extra_paths}
        elif extra_paths and not spec.get("system"):
            spec = {**spec, "extraPaths": extra_paths}
        elif extra_paths:
            spec = {**spec, "extraPaths": []}
        for p in spec.get("paths", []):
            if p in seen_paths:
                raise ValueError("备份中有多个条目共享了同一进程路径，未导入任何内容。")
            seen_paths.add(p)
        parsed_apps[app] = {**spec, "group": group}

    raw_servers = backup.get("directServers")
    if not isinstance(raw_servers, list) or len(raw_servers) > 64:
        raise ValueError("备份中的代理服务器列表格式无效。")
    parsed_servers, seen_names = [], set()
    for item in raw_servers:
        # A backup must never bind a new server to an existing credential key.
        srv = clean_server({**item, "id": None} if isinstance(item, dict) else item)
        if srv["name"] in seen_names:
            raise ValueError("备份中有同名的代理服务器，未导入任何内容。")
        seen_names.add(srv["name"])
        parsed_servers.append(srv)

    return {"scenes": scenes, "trackedApps": parsed_apps, "directServers": parsed_servers}


def nettest_public_address(address):
    import ipaddress

    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return nettest_public_address(address.ipv4_mapped)
        if address.is_site_local or address.sixtofour or address.teredo:
            return False
    return address.is_global and not address.is_multicast and not address.is_reserved


def nettest_url_parts(url):
    """Validate without DNS. Check every DNS answer again at probe time."""
    import ipaddress

    if not isinstance(url, str) or not url.isprintable() or not 1 <= len(url) <= 2048:
        raise ValueError("站点地址无效或过长。")
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                or "\\" in url or "%" in parts.netloc or any(c.isspace() for c in url)
                or parts.port == 0 or parts.netloc.endswith(":")):
            raise ValueError
        host = parts.hostname.encode("idna").decode("ascii").lower().removesuffix(".")
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise ValueError("站点地址必须是有效的 HTTP 或 HTTPS 公网地址，不能含账号密码。") from None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # Reject alternative numeric spellings and local names even in offline mode.
        labels = host.split(".")
        if (len(labels) < 2 or len(host) > 253 or labels[-1] in ("localhost", "local", "internal")
                or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)", labels[-1])
                or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in labels)):
            raise ValueError("请使用有效的公网域名，禁止测试本机或内网地址。") from None
    else:
        if not nettest_public_address(address):
            raise ValueError("禁止测试本机、内网或保留地址。")
    return parts, host, port


def nettest_file_for(app_file):
    return app_file.with_name(".nettest-prefs.json")


def clean_nettest_prefs(prefs):
    if (not isinstance(prefs, dict) or set(prefs) != {"auto", "sites"} or type(prefs["auto"]) is not bool
            or not isinstance(prefs["sites"], list) or len(prefs["sites"]) > 6):
        raise ValueError("网络测试偏好格式无效，最多保存 6 个自定义站点。")
    sites = []
    seen = {("https", host, 443, "/") for host in
            ("www.apple.com", "github.com", "www.google.com", "www.youtube.com", "openai.com", "claude.ai")}
    for item in prefs["sites"]:
        if (not isinstance(item, dict) or set(item) != {"name", "url"}
                or not isinstance(item["name"], str) or not item["name"].isprintable()
                or not 1 <= len(item["name"].strip()) <= 40):
            raise ValueError("请检查站点名称和地址。")
        url = item["url"]
        parts, host, port = nettest_url_parts(url)
        if "?" in url or "#" in url:
            raise ValueError("查询参数或片段可能含敏感信息，请选择仅本次使用。")
        key = (parts.scheme, host, port, (parts.path or "/").casefold())
        if key in seen:
            raise ValueError("测试站点地址重复。")
        seen.add(key)
        sites.append({"name": item["name"].strip(), "url": url})
    return {"auto": prefs["auto"], "sites": sites}


def load_nettest_prefs(app_file):
    return _read_config(nettest_file_for(app_file), "网络测试偏好", {"auto": True, "sites": []},
                        clean_nettest_prefs)


def save_nettest_prefs(app_file, prefs):
    clean = clean_nettest_prefs(prefs)
    load_nettest_prefs(app_file)  # Never overwrite a corrupt existing file.
    write_json_atomic(nettest_file_for(app_file), ".nettest-", clean, private=True)
    return clean
