"""Zero-dependency Mihomo runtime configuration synthesizer for embedded mode."""
import json
import re

from desktop_apps import LAN_DIRECT_RULES, SYSTEM_ID, clean_group, exception_paths, process_rules

DEFAULT_MIXED_PORT = 17890
DEFAULT_TUN_STACK = "mixed"
DEFAULT_FALLBACK_GROUP = "PP-System"
AUTO_GROUP_NAME = "⚡ 自动选择"
FALLBACK_GROUP_NAME = "🛡 故障转移"
CUSTOM_RULE_TYPES = ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "IP-CIDR", "IP-CIDR6", "PROCESS-NAME")


def check_local_name(name):
    if re.search(r"〔sub:[0-9a-f]{8,32}〕(?:备用)?$", name):
        raise ValueError("本地节点和应用组不能使用订阅线路专用后缀，请重新命名。")


def source_fallback(sid):
    # A provider appends its suffix at the end of a node name. Keep a distinct namespace.
    return f"🛡 仅此订阅〔{sid}〕备用"


def fallback_group_name(used_group_names):
    name = DEFAULT_FALLBACK_GROUP
    suffix = 1
    while name in used_group_names:
        suffix += 1
        name = f"{DEFAULT_FALLBACK_GROUP}-{suffix}"
    return name


_CHINA_DIRECT_RULES = [
    "DOMAIN-SUFFIX,cn,DIRECT",
    "DOMAIN-SUFFIX,qq.com,DIRECT",
    "DOMAIN-SUFFIX,weixin.qq.com,DIRECT",
    "DOMAIN-SUFFIX,wechat.com,DIRECT",
    "DOMAIN-SUFFIX,tencent.com,DIRECT",
    "DOMAIN-SUFFIX,qcloud.com,DIRECT",
    "DOMAIN-SUFFIX,taobao.com,DIRECT",
    "DOMAIN-SUFFIX,tmall.com,DIRECT",
    "DOMAIN-SUFFIX,alipay.com,DIRECT",
    "DOMAIN-SUFFIX,aliyun.com,DIRECT",
    "DOMAIN-SUFFIX,aliyuncs.com,DIRECT",
    "DOMAIN-SUFFIX,jd.com,DIRECT",
    "DOMAIN-SUFFIX,baidu.com,DIRECT",
    "DOMAIN-SUFFIX,bilibili.com,DIRECT",
    "DOMAIN-SUFFIX,bilivideo.com,DIRECT",
    "DOMAIN-SUFFIX,douyin.com,DIRECT",
    "DOMAIN-SUFFIX,bytedance.com,DIRECT",
    "DOMAIN-SUFFIX,feishu.cn,DIRECT",
    "DOMAIN-SUFFIX,dingtalk.com,DIRECT",
    "DOMAIN-SUFFIX,zhihu.com,DIRECT",
    "DOMAIN-SUFFIX,weibo.com,DIRECT",
    "DOMAIN-SUFFIX,163.com,DIRECT",
    "DOMAIN-SUFFIX,126.com,DIRECT",
    "DOMAIN-SUFFIX,meituan.com,DIRECT",
    "DOMAIN-SUFFIX,mi.com,DIRECT",
    "DOMAIN-SUFFIX,huawei.com,DIRECT",
    "DOMAIN-SUFFIX,icloud.com.cn,DIRECT",
    *LAN_DIRECT_RULES,
]

_FAKE_IP_FILTER = [
    "*.lan",
    "*.local",
    "*.localhost",
    "localhost.ptlogin2.qq.com",
    "localhost.sec.qq.com",
    "+.stun.*.*",
    "+.stun.*.*.*",
    "time.*.com",
    "time.*.gov",
    "time.*.apple.com",
    "ntp.*.com",
    "*.ntp.org.cn",
    "dns.msftncsi.com",
    "www.msftncsi.com",
    "www.msftconnecttest.com",
]


class InvalidRulePolicy(ValueError):
    """A rule cannot refer to this target in the generated configuration."""


def custom_rule_targets(profiles, subscriptions, direct_servers):
    """Return the editor's shareable targets and the exclusive app groups."""
    dedicated = set()
    system_group = None
    for app, spec in (profiles or {}).items():
        if not isinstance(spec, dict):
            continue
        group = clean_group(spec.get("group") or (app + " 专用"))
        if app == SYSTEM_ID or spec.get("system"):
            system_group = group
        else:
            dedicated.add(group)
    default_group = system_group or fallback_group_name(dedicated)
    manual = [srv["name"] for srv in direct_servers or [] if isinstance(srv, dict) and srv.get("name")]
    shared = [default_group]
    if manual or any(isinstance(s, dict) and s.get("enabled", True) for s in subscriptions or []):
        shared.extend([AUTO_GROUP_NAME, FALLBACK_GROUP_NAME])
    reserved = {"DIRECT", "REJECT", "PROXY", "GLOBAL", "PASS", "REJECT-DROP", "COMPATIBLE"}
    return {
        "defaultGroup": default_group,
        "groups": [g for g in shared if g not in dedicated and g not in reserved],
        "manualNodes": [n for n in manual if n not in dedicated and n not in shared and n not in reserved],
    }, dedicated


def resolve_rule_policy(rule, targets, dedicated):
    policy = str(rule.get("policy") or "").strip()
    if policy == "PROXY":
        return targets["defaultGroup"]
    if policy in dedicated:
        raise InvalidRulePolicy(
            f"自定义规则「{rule['payload']}」的目标策略无效。「{policy}」是应用专用组，"
            "请在订阅 → 自定义分流规则 → 管理中预览修复或停用该规则。"
        )
    if policy not in ("DIRECT", "REJECT") and policy not in targets["groups"] and policy not in targets["manualNodes"]:
        raise InvalidRulePolicy(
            f"自定义规则「{rule['payload']}」的目标策略无效。内置内核不能直接引用订阅节点，"
            "请选择 DIRECT、REJECT、PROXY（默认兜底）、共享策略组或手动服务器。"
            "如需移除规则引用的资源，请先停用该规则。"
        )
    return policy


def _manual_proxy_entry(srv, password):
    scheme = srv["scheme"]
    entry = {
        "name": srv["name"],
        "type": "socks5" if scheme == "socks5" else "http",
        "server": srv["host"],
        "port": srv["port"],
        "udp": scheme == "socks5",
    }
    if scheme == "https":
        entry["tls"] = True
    username = srv.get("username") or ""
    if username:
        entry["username"] = username
    if password:
        entry["password"] = password
    return entry


def build_runtime_config(profiles, subscriptions, direct_servers, credentials=None,
                         options=None, ctrl_socket=""):
    """Build a complete, self-contained Mihomo configuration dictionary."""
    opts = options if isinstance(options, dict) else {}
    mixed_port = opts.get("mixedPort", DEFAULT_MIXED_PORT)
    if type(mixed_port) is not int or not 1024 <= mixed_port <= 65535:
        mixed_port = DEFAULT_MIXED_PORT
    mode = str(opts.get("mode", "rule")).lower()
    if mode not in ("rule", "global", "direct"):
        mode = "rule"
    tun_enabled = bool(opts.get("tunEnabled", False))
    tun_stack = str(opts.get("tunStack", DEFAULT_TUN_STACK)).lower()
    if tun_stack not in ("system", "gvisor", "mixed"):
        tun_stack = DEFAULT_TUN_STACK
    lan_direct = bool(opts.get("lanDirect", True))
    china_direct = bool(opts.get("chinaDirect", True))
    dns_mode = str(opts.get("dnsMode", "fake-ip")).lower()
    if dns_mode not in ("fake-ip", "redir-host"):
        dns_mode = "fake-ip"
    custom_rules = opts.get("customRules") if isinstance(opts.get("customRules"), list) else []

    active_subs = [s for s in (subscriptions or []) if isinstance(s, dict) and s.get("enabled", True)]
    provider_names = []
    proxy_providers = {}
    for sub in active_subs:
        pname = sub["name"]
        sid = sub["id"].replace(":", "_")
        provider_names.append(pname)
        proxy_providers[pname] = {
            "type": "http",
            "url": sub["url"],
            "interval": sub.get("interval", 3600),
            "path": f"./providers/{sid}.yaml",
            # Selector membership is keyed by name. A stable, per-source suffix
            # survives a display rename and prevents takeover by another feed.
            "override": {"additional-suffix": f"〔{sub['id']}〕"},
            "header": {
                "User-Agent": ["clash.meta"],
            },
            "health-check": {
                "enable": True,
                "url": "https://www.gstatic.com/generate_204",
                "interval": 600,
                "lazy": True,
            },
        }

    proxies = []
    manual_names = []
    for srv in (direct_servers or []):
        if not isinstance(srv, dict) or not srv.get("name"):
            continue
        pwd = credentials.get(srv["id"]) if (credentials is not None and srv.get("id")) else ""
        proxies.append(_manual_proxy_entry(srv, pwd))
        check_local_name(srv["name"])
        manual_names.append(srv["name"])

    smart_groups = []
    smart_group_names = []
    if provider_names or manual_names:
        auto_grp = {
            "name": AUTO_GROUP_NAME,
            "type": "url-test",
            "empty-fallback": "REJECT",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "tolerance": 50,
            "lazy": True,
        }
        fb_grp = {
            "name": FALLBACK_GROUP_NAME,
            "type": "fallback",
            "empty-fallback": "REJECT",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "lazy": True,
        }
        if manual_names:
            auto_grp["proxies"] = list(manual_names)
            fb_grp["proxies"] = list(manual_names)
        if provider_names:
            smart_sources = list(provider_names)
            # Some kernels use COMPATIBLE for an empty group. Keep a reject-only
            # provider last even when a different source has healthy manual nodes.
            guard = "LANE-empty-guard"
            taken = set(manual_names + provider_names) | {p.get("group") for p in (profiles or {}).values()
                                                         if isinstance(p, dict)}
            while guard in taken:
                guard += "-"
            proxy_providers[guard] = {"type": "inline", "payload": [{"name": "REJECT", "type": "reject"}]}
            if not manual_names:
                smart_sources.append(guard)
            auto_grp["use"] = smart_sources
            fb_grp["use"] = list(smart_sources)
        smart_groups.extend([auto_grp, fb_grp])
        smart_group_names.extend([AUTO_GROUP_NAME, FALLBACK_GROUP_NAME])
        for sub in active_subs:
            name = source_fallback(sub["id"])
            if name in taken or name in smart_group_names:
                raise ValueError("订阅备用组名称冲突，请检查手动节点、应用组和订阅。")
            scoped = {k: v for k, v in fb_grp.items() if k not in ("use", "proxies")}
            scoped.update(name=name, use=[sub["name"], guard])
            smart_groups.append(scoped)
            smart_group_names.append(name)

    selections = opts.get("selections") or {}

    def selector(app, name, other_groups=()):
        # Mihomo falls back to the FIRST member when provider refresh removes
        # the selected name. Keep that path closed even between UI snapshots.
        default = AUTO_GROUP_NAME if smart_groups and app != "GLOBAL" else "DIRECT"
        group = {
            "name": name, "type": "select",
            "proxies": ["REJECT", *smart_group_names, *manual_names, "DIRECT", *other_groups],
            "default-selected": selections.get(app) or default,
        }
        if provider_names:
            group["use"] = list(provider_names)
        return group

    proxy_groups = []
    rules = []
    sub_rules = {}
    seen_paths = set()
    targets, dedicated = custom_rule_targets(profiles, subscriptions, direct_servers)
    fallback_group = None
    exceptions = {}
    for rule in custom_rules:
        if isinstance(rule, dict) and "scope" in rule and rule.get("enabled", True):
            scope = rule["scope"]
            exception_paths(scope, profiles or {})
            exceptions.setdefault(scope, []).append(rule)

    for app, spec in (profiles or {}).items():
        if not isinstance(spec, dict):
            continue
        group = clean_group(spec.get("group") or (app + " 专用"))
        check_local_name(group)
        proxy_groups.append(selector(app, group))

        if spec.get("system") or app == SYSTEM_ID:
            fallback_group = group
            continue

        paths = [p for p in (spec.get("paths") or []) if p not in seen_paths]
        seen_paths.update(paths)
        rules.extend(process_rules(app, spec, group, paths, lan_direct, sub_rules,
                                   exceptions=exceptions.get(app, ())))

    if not fallback_group:
        fallback_group = targets["defaultGroup"]
        proxy_groups.append(selector(SYSTEM_ID, fallback_group))

    proxy_groups.append(selector("GLOBAL", "GLOBAL", [g["name"] for g in proxy_groups]))
    proxy_groups.extend(smart_groups)

    for rule in custom_rules:
        if not isinstance(rule, dict) or "scope" in rule or not rule.get("enabled", True):
            continue
        rtype = str(rule.get("type") or "").upper()
        payload = str(rule.get("payload") or "").strip()
        if rtype not in CUSTOM_RULE_TYPES or not payload or "," in payload or "\n" in payload or "\r" in payload:
            continue
        policy = resolve_rule_policy(rule, targets, dedicated)
        if rtype in ("IP-CIDR", "IP-CIDR6"):
            rules.append(f"{rtype},{payload},{policy},no-resolve")
        else:
            rules.append(f"{rtype},{payload},{policy}")

    if china_direct:
        rules.extend(_CHINA_DIRECT_RULES)

    rules.append(f"MATCH,{fallback_group}")

    config = {
        "mixed-port": mixed_port,
        # LAN is a session-only TCP relay in the unprivileged panel. Neither
        # runner may retain a reachable listener after that panel exits.
        "allow-lan": False,
        "bind-address": "127.0.0.1",
        "mode": mode,
        "log-level": "warning",
        "ipv6": True,
        "unified-delay": True,
        "tcp-concurrent": True,
        "find-process-mode": "strict",
        "external-controller": "",
        "external-ui": "",
        "profile": {
            # Restore by stable application ID. A stale group-name cache can
            # otherwise override a changed selection or a re-used group name.
            "store-selected": False,
            "store-fake-ip": True,
        },
        "dns": {
            "enable": True,
            "ipv6": True,
            "listen": "127.0.0.1:0",
            "enhanced-mode": dns_mode,
            "fake-ip-range": "198.18.0.1/16",
            "fake-ip-filter": list(_FAKE_IP_FILTER),
            "default-nameserver": ["223.5.5.5", "119.29.29.29"],
            "nameserver": [
                "https://doh.pub/dns-query",
                "https://dns.alidns.com/dns-query",
            ],
            "fallback": [
                "https://1.1.1.1/dns-query",
                "https://8.8.8.8/dns-query",
            ],
            "fallback-filter": {
                "geoip": False,
                "ipcidr": ["240.0.0.0/4", "0.0.0.0/32"],
            },
        },
        "tun": {
            "enable": tun_enabled,
            "stack": tun_stack,
            "auto-route": True,
            "auto-detect-interface": True,
            "strict-route": False,
            "dns-hijack": ["any:53", "tcp://any:53"],
        },
        "proxies": proxies,
        "proxy-groups": proxy_groups,
        "rules": rules,
    }
    if ctrl_socket:
        config["external-controller-unix"] = ctrl_socket
    if proxy_providers:
        config["proxy-providers"] = proxy_providers
    if sub_rules:
        config["sub-rules"] = sub_rules
    return config


def _yaml_scalar(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _dump_yaml_node(node, indent=0):
    pad = " " * indent
    if isinstance(node, dict):
        if not node:
            return ["{}"]
        lines = []
        for k, v in node.items():
            key_str = k if (isinstance(k, str) and k.replace("-", "").replace("_", "").isalnum()) else _yaml_scalar(k)
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{key_str}:")
                lines.extend(_dump_yaml_node(v, indent + 2))
            else:
                val = "{}" if isinstance(v, dict) else ("[]" if isinstance(v, list) else _yaml_scalar(v))
                lines.append(f"{pad}{key_str}: {val}")
        return lines
    if isinstance(node, list):
        if not node:
            return ["[]"]
        lines = []
        for item in node:
            if isinstance(item, dict) and item:
                sub = _dump_yaml_node(item, indent + 2)
                lines.append(f"{pad}- " + sub[0].lstrip())
                lines.extend(sub[1:])
            elif isinstance(item, list) and item:
                lines.append(f"{pad}-")
                lines.extend(_dump_yaml_node(item, indent + 2))
            else:
                val = "{}" if isinstance(item, dict) else ("[]" if isinstance(item, list) else _yaml_scalar(item))
                lines.append(f"{pad}- {val}")
        return lines
    return [pad + _yaml_scalar(node)]


def render_yaml(config):
    """Render a Mihomo configuration dictionary into clean, injection-safe YAML."""
    return "\n".join(_dump_yaml_node(config, 0)) + "\n"
