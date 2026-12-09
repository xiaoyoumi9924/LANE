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
                          clean_extra_paths, clean_group, inspect_bundle, inspect_executable)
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


def settings_file_for(app_file):
    return app_file.with_name(".panel-settings.json")


def direct_file_for(app_file):
    return app_file.with_name(".direct-proxies.json")


def subscriptions_file_for(app_file):
    return app_file.with_name(".subscriptions.json")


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
    parsed = urlsplit(url)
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
    try:
        data = json.loads(subscriptions_file_for(app_file).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return []
    raw_list = data.get("subscriptions") if isinstance(data, dict) else None
    if not isinstance(raw_list, list):
        return []
    items, seen_ids, seen_names = [], set(), set()
    for entry in raw_list[:32]:
        try:
            sub = clean_subscription(entry, existing_id=entry.get("id") if isinstance(entry, dict) else None)
        except ValueError:
            continue
        if sub["id"] in seen_ids or sub["name"] in seen_names:
            continue
        seen_ids.add(sub["id"])
        seen_names.add(sub["name"])
        items.append(sub)
    return items


def save_subscriptions(app_file, subscriptions):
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


def load_panel_settings(app_file):
    try:
        data = json.loads(settings_file_for(app_file).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_panel_settings(app_file, updates):
    current = load_panel_settings(app_file)
    current.update(updates)
    write_json_atomic(settings_file_for(app_file), ".panel-settings-", current, private=True)


def load_last_endpoint(app_file):
    data = load_panel_settings(app_file)
    endpoint = data.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint:
        return DEFAULT_ENDPOINT
    try:
        RealAdapter(endpoint, "", {}, {})
    except AdapterError:
        return DEFAULT_ENDPOINT
    return endpoint


def save_last_endpoint(app_file, endpoint):
    save_panel_settings(app_file, {"endpoint": endpoint})


def load_direct_config(app_file):
    try:
        data = json.loads(direct_file_for(app_file).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return [], {}
    if not isinstance(data, dict):
        return [], {}
    raw_servers = data.get("servers")
    servers, seen_ids, seen_names = [], set(), set()
    if isinstance(raw_servers, list):
        for item in raw_servers[:64]:
            try:
                srv = clean_server(item, existing_id=item.get("id") if isinstance(item, dict) else None)
            except ValueError:
                continue
            if srv["id"] in seen_ids or srv["name"] in seen_names:
                continue
            seen_ids.add(srv["id"])
            seen_names.add(srv["name"])
            servers.append(srv)
    raw_sel = data.get("selections")
    selections = {}
    if isinstance(raw_sel, dict):
        for app, val in raw_sel.items():
            if isinstance(app, str) and ID_REG.fullmatch(app) and isinstance(val, str) and val:
                selections[app] = val
    return servers, selections


def save_direct_config(app_file, servers, selections):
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


def load_scenes(scene_file):
    if not scene_file.exists():
        return []
    try:
        with closing(sqlite3.connect(scene_file.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT name, choices FROM scenes ORDER BY name").fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise ValueError("本地情景数据库读取失败。") from None
    except sqlite3.Error:
        raise ValueError("本地情景数据库读取失败。") from None
    try:
        return [{"name": name, "choices": json.loads(choices)} for name, choices in rows]
    except (json.JSONDecodeError, TypeError):
        raise ValueError("本地情景数据库内容已损坏。") from None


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
            db.execute("CREATE TABLE IF NOT EXISTS scenes (name TEXT PRIMARY KEY, choices TEXT NOT NULL)")
            for name, choices in prepared.items():
                row = db.execute("INSERT OR IGNORE INTO scenes VALUES (?, ?)", (name, choices))
                imported += row.rowcount
    except (sqlite3.Error, OSError):
        raise ValueError("无法导入到本地情景数据库。") from None
    return {"imported": imported, "skipped": len(prepared) - imported, "scenes": load_scenes(scene_file)}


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
    return {
        "id": rid,
        "type": rtype,
        "payload": payload,
        "policy": policy,
        "enabled": bool(item.get("enabled", True)),
    }


def load_custom_rules(app_file):
    try:
        data = json.loads(custom_rules_file_for(app_file).read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return []
    raw = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    rules, seen_ids = [], set()
    for item in raw[:200]:
        try:
            rule = clean_custom_rule(item, existing_id=item.get("id") if isinstance(item, dict) else None)
        except ValueError:
            continue
        if rule["id"] in seen_ids:
            continue
        seen_ids.add(rule["id"])
        rules.append(rule)
    return rules


def save_custom_rules(app_file, rules):
    write_json_atomic(custom_rules_file_for(app_file), ".custom-rules-", {"version": 1, "rules": rules})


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
        srv = clean_server(item)
        if srv["name"] in seen_names:
            raise ValueError("备份中有同名的代理服务器，未导入任何内容。")
        seen_names.add(srv["name"])
        parsed_servers.append(srv)

    return {"scenes": scenes, "trackedApps": parsed_apps, "directServers": parsed_servers}
