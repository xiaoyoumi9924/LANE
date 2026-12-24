"""Portable, explicit routing settings only. Preview never contacts the controller."""
import hashlib
import json
import re
from urllib.parse import urlsplit

import storage
from desktop_apps import DEFAULT_APPS, MAX_TRACKED
from direct_proxy import DirectAdapter

BASE = {"format", "version", "scenes", "directServers", "trackedApps"}
EXTRAS = {"rules", "settings", "sites", "sources"}
SETTINGS = {
    "lanDirect": ("内网直连", (True, False)),
    "chinaDirect": ("国内直连", (True, False)),
    "dnsMode": ("DNS 模式", ("fake-ip", "redir-host")),
    "tunStack": ("TUN 协议栈", ("mixed", "system", "gvisor")),
}


def digest(value):
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        raise ValueError("备份包含无效数据。") from None
    return hashlib.sha256(raw).digest()


def portable_site(site):
    # Never put a request path, signed query or userinfo in a portable backup.
    try:
        parts = urlsplit(site["url"])
        return (parts.scheme in ("http", "https") and parts.hostname and not parts.username
                and "@" not in parts.netloc and parts.path in ("", "/")
                and not parts.query and not parts.fragment)
    except (ValueError, TypeError, KeyError):
        return False


def export(panel, app_file, scene_file):
    backup = storage.export_full_backup(scene_file, panel.profiles, panel.direct_servers)
    prefs = storage.load_nettest_prefs(app_file)
    links = {s["url"].rstrip("/") for s in panel.subscriptions}
    backup.update(
        version=2,
        settings={key: panel.embedded_options[key] for key in SETTINGS},
        rules=[{k: v for k, v in rule.items() if k != "id"} for rule in panel.custom_rules],
        sites=[{"name": site["name"], "url": site["url"]} for site in prefs["sites"] if portable_site(site) and site["url"].rstrip("/") not in links],
        sources=[{"name": sub["name"], "id": sub["id"]} for sub in panel.subscriptions],
    )
    # Even an otherwise valid label, scene, or test site may contain a copied subscription link.
    text = json.dumps(backup, ensure_ascii=False, separators=(",", ":"))
    if any(json.dumps(sub["url"], ensure_ascii=False)[1:-1] in text for sub in panel.subscriptions):
        raise ValueError("备份内容与订阅地址重复，请检查自定义站点或名称后重试。")
    if len(text.encode()) + 100 > storage.FULL_BACKUP_LIMIT or len(backup["scenes"]) > 500:
        raise ValueError("配置超出单份备份的导入上限，请先缩减后再导出。")
    return backup


def parse(backup):
    if not isinstance(backup, dict) or type(backup.get("version")) is not int:
        raise ValueError("无效的配置备份。")
    if backup["version"] == 1:
        return storage.parse_full_backup(backup)
    if backup["version"] != 2 or set(backup) != BASE | EXTRAS:
        raise ValueError("不支持的备份版本或字段。")
    data = storage.parse_full_backup({**{k: backup[k] for k in BASE}, "version": 1})
    settings = backup["settings"]
    if not isinstance(settings, dict) or set(settings) - SETTINGS.keys():
        raise ValueError("备份含不允许恢复的内核设置。")
    for key, value in settings.items():
        allowed = SETTINGS[key][1]
        if type(value) is not type(allowed[0]) or value not in allowed:
            raise ValueError("内核设置无效，请检查备份。")
    for kind, limit in (("sites", 6), ("sources", 32), ("rules", 200)):
        if not isinstance(backup[kind], list) or len(backup[kind]) > limit:
            raise ValueError("备份清单格式无效或项目过多。")
    for source in backup["sources"]:
        if (not isinstance(source, dict) or set(source) != {"name", "id"}
                or not isinstance(source["id"], str) or not re.fullmatch("sub:[0-9a-f]{8,32}", source["id"])
                or not isinstance(source["name"], str) or not 1 <= len(source["name"]) <= 64
                or not source["name"].isprintable()):
            raise ValueError("备份来源清单格式无效。")
    for site in backup["sites"]:
        if (not isinstance(site, dict) or set(site) != {"name", "url"} or not isinstance(site["name"], str)
                or not isinstance(site["url"], str) or not portable_site(site)):
            raise ValueError("备份仅允许添加无查询参数的站点首页。")
    sites = storage.clean_nettest_prefs({"sites": backup["sites"], "auto": False})["sites"]
    rules = []
    for item in backup["rules"]:
        if (not isinstance(item, dict) or set(item) - {"type", "payload", "policy", "enabled", "scope"}
                or any(not isinstance(item.get(k), str) or not item[k].strip() for k in ("type", "payload", "policy"))
                or type(item.get("enabled")) is not bool):
            raise ValueError("备份规则字段不完整或不受支持。")
        rules.append(storage.clean_custom_rule(item))
    return dict(data, settings=settings, sources=backup["sources"], rules=rules, sites=sites)


def merge(panel, data, app_file, *, preview=False):
    """Make one merge decision for both the UI and commit. Never import live selections."""
    lines = []
    profiles = dict(panel.profiles)
    groups = {s["group"] for s in profiles.values()}
    paths = {p for s in profiles.values() for p in s.get("paths", [])}
    locations = {s[k] for s in profiles.values() for k in ("bundle", "executable") if s.get(k)}
    apps = []
    blocked_scopes = set()
    for app, spec in data["trackedApps"].items():
        location = spec.get("bundle") or spec.get("executable")
        label = spec.get("label") or app
        previous = profiles.get(app)
        # On a fresh machine the built-in legacy rows have no saved binding.
        # Only fill an empty placeholder with a verified bundle under its original group.
        fill_default = (app in DEFAULT_APPS and previous is not None and not app_file.exists()
                        and previous.get("legacy") and not previous.get("paths") and not previous.get("bundle")
                        and previous["group"] == spec["group"] and spec.get("bundle") and spec.get("paths")
                        and not spec.get("missing") and not isinstance(panel.adapter, DirectAdapter))
        if previous and not fill_default and location and location not in (
                previous.get("bundle"), previous.get("executable")):
            blocked_scopes.add(app)
        if spec.get("missing"):
            lines.append(f"路径不可用 · {label} · {location}")
        if ((not fill_default and (app in profiles or spec["group"] in groups or len(profiles) >= MAX_TRACKED))
                or location in locations or paths.intersection(spec.get("paths", []))):
            lines.append(f"跳过已有或冲突应用 · {label}")
            continue
        if spec.get("extraPaths"):
            lines.extend(f"附加进程路径 · {label} · {p}" for p in spec["extraPaths"])
        apps.append((app, spec))
        profiles[app] = spec
        groups.add(spec["group"])
        paths.update(spec.get("paths", []))
        if location:
            locations.add(location)
        if fill_default:
            lines.append(f"补全默认应用路径 · {label} · {location} → {spec['group']}")
        else:
            lines.append(f"新增应用 · {label} → {spec['group']}")
    servers = list(panel.direct_servers)
    names = {s["name"] for s in servers}
    blocked_targets = set()
    for srv in data["directServers"]:
        name = srv["name"]
        if name in names or len(servers) >= 64:
            if not any(all(srv[k] == s[k] for k in ("name", "scheme", "host", "port", "username"))
                       for s in servers):
                blocked_targets.add(name)
            lines.append(f"跳过同名或超限服务器 · {name}")
            continue
        servers.append(srv)
        names.add(name)
        lines.append(f"新增服务器 · {name} · {srv['scheme']} · {srv['host']}:{srv['port']}，如需认证请重新填写密码")
    scenes = [scene for scene in data["scenes"]
              if not blocked_targets.intersection(scene["choices"].values())
              and not blocked_scopes.intersection(scene["choices"])]
    if preview:
        existing = {s["name"] for s in panel.saved_scenes()}
        for scene in data["scenes"]:
            name = scene["name"]
            if scene not in scenes:
                lines.append("跳过应用或服务器冲突的情景 · " + name)
                continue
            lines.append(("跳过同名情景" if name in existing else "新增情景") + " · " + name)
    active = {s["id"] for s in panel.subscriptions if s["enabled"]}
    for source in data.get("sources", []):
        if source["id"] not in active:
            lines.append("来源待重新添加或启用 · " + source["name"] + "，旧预设需核对来源")
    rules = list(panel.custom_rules)
    def rule_key(r):
        return r.get("scope"), r["type"], r["payload"].casefold()
    keys = {rule_key(r) for r in rules}
    for rule in data.get("rules", []):
        scope = rule.get("scope")
        scope_label = (profiles.get(scope, {}).get("label") or scope) if scope else "全局"
        name = f"{scope_label} · {rule['type']} · {rule['payload']} → {rule['policy']}"
        if rule_key(rule) in keys or len(rules) >= 200:
            lines.append("跳过重复或超限规则 · " + name)
            continue
        if rule["policy"] in blocked_targets:
            lines.append("跳过服务器冲突的规则 · " + name)
            continue
        if scope and (scope in blocked_scopes or scope not in profiles or profiles[scope].get("missing")):
            lines.append("跳过未绑定应用的例外 · " + name)
            continue
        try:
            panel._validate_rule_targets(rule=rule, profiles=profiles, servers=servers)
        except ValueError:
            lines.append("跳过目标或路径不可用的规则 · " + name)
            continue
        rules.append(rule)
        keys.add(rule_key(rule))
        lines.append(("追加规则 · " if rule["enabled"] else "追加停用规则 · ") + name)
    changes = {}
    for k, v in data.get("settings", {}).items():
        old = panel.embedded_options[k]
        if old != v:
            changes[k] = v
            label = SETTINGS[k][0]
            def show(value):
                return ("开" if value else "关") if type(value) is bool else value
            lines.append(f"{label} · {show(old)} → {show(v)}")
    prefs = None
    site_count = 0
    if data.get("sites"):
        prefs = storage.load_nettest_prefs(app_file)
        sites = list(prefs["sites"])
        for site in data["sites"]:
            try:
                storage.clean_nettest_prefs({"auto": False, "sites": [*sites, site]})
                duplicate = any(s["name"] == site["name"] for s in sites)
            except ValueError:
                duplicate = True
            if duplicate:
                lines.append("跳过同名、同址或超限站点 · " + site["name"])
                continue
            sites.append(site)
            lines.append("新增站点 · " + site["name"] + " · " + site["url"])
            site_count += 1
        if site_count:
            # A restored site cannot initiate a network request without a fresh choice.
            prefs = storage.clean_nettest_prefs({"auto": False, "sites": sites})
            lines.append("恢复站点后使用手动探测，需在网络测试中重新开启自动探测")
    if apps or len(servers) != len(panel.direct_servers) or rules != panel.custom_rules or changes:
        panel._validate_rule_targets(profiles=profiles, servers=servers)
        if panel.embedded_active:
            lines.append("确认后将重载内置内核并关闭本次局域网共享，现有连接可能中断")
    return dict(profiles=profiles, servers=servers, apps=apps, changes=changes, scenes=scenes,
                rules=rules if rules != panel.custom_rules else None, prefs=prefs if site_count else None,
                site_count=site_count, lines=lines)
