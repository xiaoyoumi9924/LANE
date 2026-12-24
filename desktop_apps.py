"""Bounded, read-only macOS application inventory and Mihomo rule preparation."""
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

DEFAULT_APPS = {
    "Codex": {"label": "Codex", "bundle": "", "paths": [], "legacy": True},
    "Antigravity": {"label": "Antigravity", "bundle": "", "paths": [], "legacy": True},
}
SYSTEM_ID = "system:default"
SYSTEM = {"label": "系统流量默认策略", "bundle": "", "paths": [], "system": True}
DEFAULT_ROOTS = (Path("/Applications"), Path.home() / "Applications",
                 Path("/System/Applications"), Path("/System/Library/CoreServices/Applications"))
GROUP_RESERVED = {"GLOBAL", "DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE"}
MAX_TRACKED = 64
MAX_EXTRA_PATHS = 16
MAX_DISCOVERY = 600
BUNDLE_REG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
ID_REG = re.compile(r"(?:mac:[0-9a-f]{24}|cli:[0-9a-f]{24}|Codex|Antigravity|system:default)")
_ICON_LOCK = threading.Lock()
_ICON_CACHE = {}


def _safe_process_path(path):
    return isinstance(path, str) and bool(path) and path == path.strip() and "," not in path and path.isprintable()


def listener_name(app_id):
    if not isinstance(app_id, str) or not app_id:
        return "panel-app"
    slug = re.sub(r"[^a-z0-9]+", "-", app_id.lower()).strip("-")
    needs_hash = (not slug or any(ord(c) > 127 for c in app_id)
                  or (not ID_REG.fullmatch(app_id) and len(slug) > 34))
    if not needs_hash and re.fullmatch(r"(?:Codex|Antigravity|mac:[0-9a-f]{24}|cli:[0-9a-f]{24})", app_id):
        return f"panel-{slug}"
    digest = hashlib.sha256(app_id.encode("utf-8")).hexdigest()[:6]
    head = slug[:27] if slug else "app"
    return f"panel-{head}-{digest}"


LAN_DIRECT_RULES = [
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
    "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
    "IP-CIDR,169.254.0.0/16,DIRECT,no-resolve",
    "IP-CIDR6,::1/128,DIRECT,no-resolve",
    "IP-CIDR6,fc00::/7,DIRECT,no-resolve",
    "IP-CIDR6,fe80::/10,DIRECT,no-resolve",
]


def uses_legacy_name(app, spec):
    return bool(spec.get("legacy") or (app in DEFAULT_APPS and not spec.get("paths") and not spec.get("bundle")))


def exception_paths(app, profiles):
    """A process name alone cannot distinguish two copies of the same app."""
    if not isinstance(app, str) or not ID_REG.fullmatch(app) or app == SYSTEM_ID:
        raise ValueError("域名例外必须指定单个已跟踪应用。")
    spec = profiles.get(app) or {}
    paths = spec.get("paths")
    if spec.get("system") or spec.get("missing") or not paths:
        raise ValueError("应用缺失或没有精确进程路径。请先补全路径，或停用、删除该应用的域名例外。")
    others = {p.casefold() for key, other in profiles.items() if key != app
              for p in other.get("paths") or [] if isinstance(p, str)}
    if any(not _safe_process_path(p) or not Path(p).is_absolute() or ".." in Path(p).parts
           or p.casefold() in others for p in paths):
        raise ValueError("应用进程路径无效或与其他应用重复，无法限定域名例外。")
    return paths


def exception_entry(rule):
    kind, value, policy = rule.get("type"), rule.get("payload"), rule.get("policy")
    if (kind not in ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD")
            or policy not in ("DIRECT", "REJECT") or not isinstance(value, str)
            or not 1 <= len(value) <= 253 or not re.fullmatch(r"[A-Za-z0-9_.-]+", value)
            or not value.strip(".") or (kind != "DOMAIN-KEYWORD" and
                                        any(not 1 <= len(label) <= 63 for label in value.split(".")))):
        raise ValueError("应用例外仅支持域名、后缀或关键字（国际域名请用 Punycode），动作仅限直连或拦截。")
    return f"{kind},{value},{policy}"


def process_rules(app, spec, group, paths, lan_direct, sub_rules, exceptions=()):
    """Do not share path exceptions with the legacy process-name fallback."""
    conditions = [("PROCESS-PATH", path) for path in paths]
    if uses_legacy_name(app, spec):
        conditions.append(("PROCESS-NAME", app))
    rules = []
    entries = [exception_entry(rule) for rule in exceptions if rule.get("enabled", True)]
    for kind, value in conditions:
        if not _safe_process_path(value):
            raise ValueError("应用路径或名称无法安全写入 Mihomo 精确进程规则。")
        scoped = entries if kind == "PROCESS-PATH" else []
        if lan_direct or scoped:
            sub_name = ("domains-" if scoped else "sub-") + listener_name(app)
            condition = f"{kind},{value}"
            if "(" in value or ")" in value:
                # The logic parser counts even escaped parentheses. Hex escapes
                # keep them (and every other regex metacharacter) literal.
                literal = re.sub(r"[\\.^$|?*+(){}\[\]]", lambda m: rf"\x{ord(m[0]):02x}", value)
                condition = rf"{kind}-REGEX,\A{literal}\z"
            rules.append(f"SUB-RULE,({condition}),{sub_name}")
            sub_rules.setdefault(sub_name, [*scoped, *(LAN_DIRECT_RULES if lan_direct else ()), "MATCH,PASS"])
        rules.append(f"{kind},{value},{group}")
    return rules


def _versioned_wildcard(path):
    if not isinstance(path, str) or not path or "*" in path or "?" in path:
        return None
    updated = path
    updated = re.sub(r"/app-\d[0-9A-Za-z._-]*(?=/|$)", "/app-*", updated)
    updated = re.sub(r"(/Cellar/[^/]+/)\d[0-9A-Za-z._-]*(?=/|$)", r"\1*", updated)
    updated = re.sub(r"(/Versions/)\d[0-9A-Za-z._-]*(?=/|$)", r"\1*", updated)
    updated = re.sub(r"/v?\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z._-]+)?(?=/|$)", "/*", updated)
    if updated == path or not _safe_process_path(updated):
        return None
    return updated


def clean_group(name):
    if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 120
            or not name.strip().isprintable() or "," in name or name.strip().upper() in GROUP_RESERVED):
        raise ValueError("请输入有效的独立手选策略组名称，不能使用 GLOBAL 或 DIRECT 等保留名。")
    return name.strip()


def _plist(bundle):
    with (bundle / "Contents" / "Info.plist").open("rb") as stream:
        raw = stream.read(512 * 1024 + 1)
    if len(raw) > 512 * 1024:
        raise ValueError("应用 Info.plist 过大。")
    data = plistlib.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("应用 Info.plist 格式无效。")
    return data


def _executable(bundle, data, root, unsafe_helpers=None):
    name = data.get("CFBundleExecutable")
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\x00" in name:
        return None
    path = (bundle / "Contents" / "MacOS" / name).resolve()
    resolved = str(path)
    if not path.is_relative_to(root / "Contents") or not path.is_file() or not os.access(path, os.X_OK):
        return None
    if not _safe_process_path(resolved):
        if unsafe_helpers is not None:
            unsafe_helpers.append(resolved)
        return None
    return resolved


def inspect_bundle(path, helpers=False):
    if not isinstance(path, (str, os.PathLike)) or len(os.fspath(path)) > 2048:
        raise ValueError("请输入有效的 .app 绝对路径。")
    picked = Path(path).expanduser()
    if not picked.is_absolute() or picked.suffix.casefold() != ".app":
        raise ValueError("请输入有效的 .app 绝对路径。")
    bundle = picked.resolve()
    if bundle.suffix.casefold() != ".app" or "," in str(bundle) or not str(bundle).isprintable():
        raise ValueError("此应用路径无法安全写入 Mihomo 精确进程规则。")
    data = _plist(bundle)
    main = _executable(bundle, data, bundle)
    if not main:
        raise ValueError("无法识别该应用的主可执行文件。")
    key = data.get("CFBundleIdentifier")
    key = key if isinstance(key, str) and BUNDLE_REG.fullmatch(key) else ""
    label = next((x.strip() for x in (data.get("CFBundleDisplayName"), data.get("CFBundleName"), bundle.stem)
                  if isinstance(x, str) and x.strip() and x.strip().isprintable()), bundle.stem)
    app_id = "mac:" + hashlib.sha256((key + "|" + str(bundle)).encode("utf-8")).hexdigest()[:24]
    paths = [main]
    unsafe_helpers = []
    if helpers:
        from collections import deque
        roots = deque(bundle / "Contents" / item for item in ("Helpers", "XPCServices", "PlugIns", "Frameworks", "Library"))
        budget = 1000
        while roots and budget > 0 and len(paths) < 48:
            directory = roots.popleft()
            try:
                if directory.is_symlink() or not directory.is_dir():
                    continue
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if budget <= 0 or len(paths) >= 48:
                            break
                        budget -= 1
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        child = Path(entry.path)
                        if not child.resolve().is_relative_to(bundle / "Contents"):
                            continue
                        if child.suffix.casefold() in (".app", ".xpc", ".appex"):
                            try:
                                executable = _executable(child, _plist(child), bundle, unsafe_helpers)
                                if executable:
                                    paths.append(executable)
                            except (OSError, ValueError, TypeError, plistlib.InvalidFileException):
                                continue
                        elif (child.name not in ("Resources", "Headers", "_CodeSignature", "node_modules", "locales")
                              and not child.name.endswith(".lproj")):
                            roots.append(child)
            except (OSError, ValueError):
                continue
    return {"id": app_id, "label": label[:120], "bundle": str(bundle), "bundleId": key,
            "paths": list(dict.fromkeys(paths)), **({"unsafeHelpers": unsafe_helpers} if unsafe_helpers else {})}


def inspect_executable(path):
    if not isinstance(path, (str, os.PathLike)) or len(os.fspath(path)) > 2048:
        raise ValueError("请输入有效的可执行文件绝对路径。")
    picked = Path(path).expanduser()
    if not picked.is_absolute() or ".." in picked.parts:
        raise ValueError("请输入有效的可执行文件绝对路径。")
    resolved = picked.resolve()
    text = str(resolved)
    if not _safe_process_path(text) or not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ValueError("指定位置不是可执行文件，或路径无法安全写入 Mihomo 规则。")
    exec_id = "cli:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]
    return {"id": exec_id, "label": resolved.name[:120], "bundle": "", "executable": text,
            "paths": [text], "cli": True}


def clean_extra_paths(paths):
    if paths is None:
        return []
    if not isinstance(paths, list) or len(paths) > MAX_EXTRA_PATHS:
        raise ValueError(f"附加进程路径最多保留 {MAX_EXTRA_PATHS} 条。")
    cleaned = []
    for item in paths:
        if not isinstance(item, str) or len(item) > 2048 or not _safe_process_path(item):
            raise ValueError("附加进程路径格式无效。")
        p = Path(item)
        if not p.is_absolute() or ".." in p.parts:
            raise ValueError("附加进程路径必须是不含 .. 的绝对路径。")
        cleaned.append(item)
    return list(dict.fromkeys(cleaned))


def bundle_icon_png(bundle_path):
    if sys.platform != "darwin" or not isinstance(bundle_path, str) or not bundle_path:
        return None
    with _ICON_LOCK:
        cached = _ICON_CACHE.get(bundle_path)
    if cached is not None:
        return cached or None
    png = None
    try:
        bundle = Path(bundle_path).resolve()
        if bundle.suffix.casefold() == ".app" and bundle.is_dir():
            resources_dir = (bundle / "Contents" / "Resources").resolve()
            if resources_dir.is_dir():
                data = _plist(bundle)
                candidates = []
                for field in ("CFBundleIconFile", "CFBundleIconName"):
                    icon_name = data.get(field)
                    if isinstance(icon_name, str) and icon_name.strip() and "/" not in icon_name and ".." not in icon_name:
                        name = icon_name.strip()
                        low = name.casefold()
                        if low.endswith((".icns", ".png")):
                            candidates.append(resources_dir / name)
                        else:
                            candidates.append(resources_dir / (name + ".icns"))
                            candidates.append(resources_dir / (name + ".png"))
                if not any(p.is_file() for p in candidates):
                    with os.scandir(resources_dir) as entries:
                        for entry in entries:
                            if entry.name.casefold().endswith(".icns") and entry.is_file(follow_symlinks=False):
                                candidates.append(Path(entry.path))
                                break
                icns = next((p.resolve() for p in candidates if p.exists()), None)
                if icns and icns.is_relative_to(resources_dir) and icns.is_file():
                    with tempfile.TemporaryDirectory() as tmpdir:
                        out = Path(tmpdir) / "icon.png"
                        subprocess.run(["/usr/bin/sips", "-s", "format", "png", "-Z", "128", str(icns), "--out", str(out)],
                                       capture_output=True, check=True, timeout=2)
                        if out.is_file() and out.stat().st_size <= 65536:
                            png = out.read_bytes()
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, plistlib.InvalidFileException):
        png = None
    with _ICON_LOCK:
        if len(_ICON_CACHE) >= 64 and bundle_path not in _ICON_CACHE:
            _ICON_CACHE.pop(next(iter(_ICON_CACHE)), None)
        _ICON_CACHE[bundle_path] = png or b""
    return png


def is_app_running(spec):
    """Best-effort read-only check whether a tracked bundle or CLI executable is currently running."""
    if sys.platform != "darwin" or not isinstance(spec, dict) or spec.get("system"):
        return False
    paths = {p for p in (spec.get("paths") or []) if isinstance(p, str) and p}
    exe = spec.get("executable")
    if isinstance(exe, str) and exe:
        paths.add(exe)
    bundle = spec.get("bundle")
    bundle_prefix = (bundle.rstrip("/") + "/Contents/").casefold() if isinstance(bundle, str) and bundle else ""
    if not paths and not bundle_prefix:
        return False
    paths_cf = {p.casefold() for p in paths}
    try:
        result = subprocess.run(["/bin/ps", "-axo", "comm="], capture_output=True, text=True,
                                check=True, timeout=1.5)
    except (OSError, subprocess.SubprocessError):
        return False
    for raw_line in result.stdout.splitlines():
        comm = raw_line.strip()
        if not comm:
            continue
        comm_cf = comm.casefold()
        if comm_cf in paths_cf or (bundle_prefix and comm_cf.startswith(bundle_prefix)):
            return True
    return False


def discover(roots=None):
    found = {}
    root_list = list(DEFAULT_ROOTS if roots is None else roots)
    per_root_budget = max(500, 2000 // max(1, len(root_list)))
    for root in root_list:
        if len(found) >= MAX_DISCOVERY:
            break
        remaining = per_root_budget
        stack = [(Path(root), 0)]
        while stack and len(found) < MAX_DISCOVERY and remaining > 0:
            directory, depth = stack.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if remaining <= 0 or len(found) >= MAX_DISCOVERY:
                            break
                        remaining -= 1
                        if entry.name.startswith("."):
                            continue
                        path = Path(entry.path)
                        is_app = path.suffix.casefold() == ".app"
                        if is_app:
                            if not entry.is_dir(follow_symlinks=True):
                                continue
                        else:
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            if depth < 2:
                                stack.append((path, depth + 1))
                            continue
                        try:
                            item = inspect_bundle(path)
                            found[item["id"]] = item
                        except (OSError, ValueError, TypeError, plistlib.InvalidFileException):
                            continue
            except OSError:
                continue
    return sorted(found.values(), key=lambda item: (item["label"].casefold(), item["bundle"]))


def mac_proxy_status():
    if sys.platform != "darwin":
        raise ValueError("只有 macOS 才能读取系统代理状态。")
    try:
        result = subprocess.run(["/usr/sbin/scutil", "--proxy"], capture_output=True, text=True,
                                check=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("无法读取 macOS 系统代理状态。") from None
    kinds = {"HTTP": "HTTP", "HTTPS": "HTTPS", "SOCKS": "SOCKS",
             "ProxyAutoConfig": "PAC", "ProxyAutoDiscovery": "自动发现"}
    flags = dict(re.findall(r"(?m)^ {1,4}([A-Za-z]+)Enable\s*:\s*([01])\s*$", result.stdout))
    return {"enabled": [label for key, label in kinds.items() if flags.get(key) == "1"]}


def rule_plan(apps, groups, nodes, options=None):
    if (not isinstance(nodes, list) or not 1 <= len(nodes) <= 128
            or any(not isinstance(node, str) or node != node.strip() or not 1 <= len(node) <= 250
                   or not node.isprintable() or "," in node or node.upper() in GROUP_RESERVED for node in nodes)):
        raise ValueError("请填写 1 至 128 个已存在的非内置节点或策略名称。")
    nodes = list(dict.fromkeys(nodes))
    if set(groups.values()) & set(nodes):
        raise ValueError("节点列表不能引用面板专用组本身。")
    opts = options if isinstance(options, dict) else {}
    include_builtins = opts.get("includeBuiltins") is True
    lan_direct = opts.get("lanDirect") is True
    listener_base_port = opts.get("listenerBasePort")
    if listener_base_port is not None:
        if type(listener_base_port) is not int or not 1024 <= listener_base_port <= 65000:
            raise ValueError("多端口入站起始端口须为 1024 至 65000 之间的整数。")
    group_proxies = list(dict.fromkeys([*nodes, *(["DIRECT", "REJECT"] if include_builtins else [])]))
    selectors, rules, skipped, seen = [], [], [], set()
    sub_rules_map, listeners, listener_rules, env_hints, wildcard_hints = {}, [], [], [], []
    fallback = None
    port_offset = 0
    for app, item in apps.items():
        group = groups.get(app)
        if not group:
            continue
        group = clean_group(group)
        paths = item.get("paths", [])
        if not item.get("system") and not paths and not uses_legacy_name(app, item):
            skipped.append(item["label"])
            continue
        if not item.get("system") and (not isinstance(paths, list)
                                        or any(not _safe_process_path(path) for path in paths)):
            raise ValueError("应用路径无法安全写入 Mihomo 精确进程规则。")
        if seen.intersection(paths):
            raise ValueError("有两个应用条目引用同一个进程路径，请先撤掉重复条目。")
        seen.update(paths)
        selectors.append({"name": group, "type": "select", "proxies": group_proxies})
        if item.get("system"):
            fallback = "MATCH," + group
        else:
            iname = listener_name(app)
            rules.extend(process_rules(app, item, group, paths, lan_direct, sub_rules_map))
            for path in paths:
                wc = _versioned_wildcard(path)
                if wc:
                    wildcard_hints.append(f"PROCESS-PATH-WILDCARD,{wc},{group}")
            if listener_base_port is not None:
                port = listener_base_port + port_offset
                if port > 65535:
                    raise ValueError("生成多端口入站时端口超出 65535 上限，请调小起始端口。")
                port_offset += 1
                listeners.append({"name": iname, "type": "mixed", "port": port, "listen": "127.0.0.1", "udp": True})
                listener_rules.append(f"IN-NAME,{iname},{group}")
                env_hints.append(
                    f"# {item['label']}: export HTTP_PROXY=http://127.0.0.1:{port} "
                    f"HTTPS_PROXY=http://127.0.0.1:{port} ALL_PROXY=socks5://127.0.0.1:{port}"
                )

    sub_lines = []
    if sub_rules_map:
        sub_lines.append("sub-rules:")
        for sub_name, sub_entries in sub_rules_map.items():
            sub_lines.append(f"  {sub_name}:")
            sub_lines.extend("    - " + json.dumps(entry, ensure_ascii=False) for entry in sub_entries)
    sub_rules_yaml = "\n".join(sub_lines)

    listeners_lines = []
    if listeners:
        listeners_lines.append("# 多端口本地入站（无需 TUN 即可按应用分流；把应用或终端指到对应端口）")
        listeners_lines.append("listeners:")
        listeners_lines.extend("  - " + json.dumps(entry, ensure_ascii=False) for entry in listeners)
        listeners_lines.append("")
        listeners_lines.append("# 配合上面的入站名称合并到前置规则（面板也支持通过 IN-NAME 识别绑定与连接归属）：")
        listeners_lines.append("rules:")
        listeners_lines.extend("  - " + json.dumps(rule, ensure_ascii=False) for rule in listener_rules)
        listeners_lines.append("")
        listeners_lines.append("# 终端环境变量示例：")
        listeners_lines.extend(env_hints)
    listeners_yaml = "\n".join(listeners_lines)

    all_prepend_rules = [*rules, *listener_rules]
    merge_lines = ["# Clash Verge Rev / Clash Party Merge 配置（按需合并到配置文件）"]
    if selectors:
        merge_lines.append("prepend-proxy-groups:")
        merge_lines.extend("  - " + json.dumps(item, ensure_ascii=False) for item in selectors)
    if all_prepend_rules:
        merge_lines.append("prepend-rules:")
        merge_lines.extend("  - " + json.dumps(rule, ensure_ascii=False) for rule in all_prepend_rules)
    if sub_rules_map:
        merge_lines.extend(sub_lines)
    if listeners:
        merge_lines.append("listeners:")
        merge_lines.extend("  - " + json.dumps(entry, ensure_ascii=False) for entry in listeners)
    if fallback:
        merge_lines.extend(["# 如需启用系统兜底，请把原配置末尾 MATCH 替换为：", "# - " + json.dumps(fallback, ensure_ascii=False)])

    override_js = "\n".join([
        "// Clash Verge Rev / Clash Party 扩展脚本 (Override JS)",
        "function main(config) {",
        f"  const selectors = {json.dumps(selectors, ensure_ascii=False, indent=2)};",
        f"  const prependRules = {json.dumps(all_prepend_rules, ensure_ascii=False, indent=2)};",
        f"  const subRules = {json.dumps(sub_rules_map, ensure_ascii=False, indent=2)};",
        f"  const listeners = {json.dumps(listeners, ensure_ascii=False, indent=2)};",
        f"  const fallbackRule = {json.dumps(fallback, ensure_ascii=False)};",
        "  config['proxy-groups'] = Array.isArray(config['proxy-groups']) ? config['proxy-groups'] : [];",
        "  const existingNames = new Set(config['proxy-groups'].map(g => g && g.name).filter(Boolean));",
        "  for (const group of selectors) {",
        "    if (!existingNames.has(group.name)) {",
        "      config['proxy-groups'].push(group);",
        "      existingNames.add(group.name);",
        "    }",
        "  }",
        "  if (Object.keys(subRules).length) {",
        "    config['sub-rules'] = Object.assign({}, config['sub-rules'] || {}, subRules);",
        "  }",
        "  if (listeners.length) {",
        "    config.listeners = Array.isArray(config.listeners) ? config.listeners : [];",
        "    const existingListeners = new Set(config.listeners.map(l => l && l.name).filter(Boolean));",
        "    for (const item of listeners) {",
        "      if (!existingListeners.has(item.name)) {",
        "        config.listeners.push(item);",
        "        existingListeners.add(item.name);",
        "      }",
        "    }",
        "  }",
        "  const currentRules = Array.isArray(config.rules) ? config.rules : [];",
        "  const ruleSet = new Set(prependRules);",
        "  const filtered = currentRules.filter(r => !ruleSet.has(r));",
        "  config.rules = [...prependRules, ...filtered];",
        "  // 如需启用系统兜底，可取消下面两行注释以替换末尾 MATCH：",
        "  // if (fallbackRule) config.rules = config.rules.filter(r => !/^(?:MATCH|FINAL),/i.test(String(r))).concat([fallbackRule]);",
        "  return config;",
        "}",
    ])
    return {"proxyGroups": json.dumps(selectors, ensure_ascii=False, indent=2),
            "rules": json.dumps(rules, ensure_ascii=False, indent=2), "fallback": fallback,
            "mergeYaml": "\n".join(merge_lines), "overrideJs": override_js,
            "subRulesYaml": sub_rules_yaml, "listenersYaml": listeners_yaml,
            "wildcardHints": wildcard_hints,
            "skipped": skipped}
