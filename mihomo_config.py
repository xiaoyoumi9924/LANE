"""Zero-dependency Mihomo runtime configuration synthesizer for embedded mode."""
import json

from desktop_apps import DEFAULT_APPS, SYSTEM_ID, _safe_process_path, clean_group, listener_name

DEFAULT_MIXED_PORT = 17890
DEFAULT_TUN_STACK = "mixed"
DEFAULT_FALLBACK_GROUP = "PP-System"
AUTO_GROUP_NAME = "⚡ 自动选择"
FALLBACK_GROUP_NAME = "🛡 故障转移"
CUSTOM_RULE_TYPES = ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "IP-CIDR", "IP-CIDR6", "PROCESS-NAME")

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
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
    "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
    "IP-CIDR,169.254.0.0/16,DIRECT,no-resolve",
    "IP-CIDR6,::1/128,DIRECT,no-resolve",
    "IP-CIDR6,fc00::/7,DIRECT,no-resolve",
    "IP-CIDR6,fe80::/10,DIRECT,no-resolve",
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

_LAN_SUB_RULES = [
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
    "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
    "IP-CIDR,169.254.0.0/16,DIRECT,no-resolve",
    "IP-CIDR6,::1/128,DIRECT,no-resolve",
    "IP-CIDR6,fc00::/7,DIRECT,no-resolve",
    "IP-CIDR6,fe80::/10,DIRECT,no-resolve",
    "MATCH,PASS",
]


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
    allow_lan = bool(opts.get("allowLan", False))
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
        manual_names.append(srv["name"])

    smart_groups = []
    smart_group_names = []
    if provider_names or manual_names:
        auto_grp = {
            "name": AUTO_GROUP_NAME,
            "type": "url-test",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "tolerance": 50,
            "lazy": True,
        }
        fb_grp = {
            "name": FALLBACK_GROUP_NAME,
            "type": "fallback",
            "url": "https://www.gstatic.com/generate_204",
            "interval": 300,
            "lazy": True,
        }
        if manual_names:
            auto_grp["proxies"] = list(manual_names)
            fb_grp["proxies"] = list(manual_names)
        if provider_names:
            auto_grp["use"] = list(provider_names)
            fb_grp["use"] = list(provider_names)
        smart_groups.extend([auto_grp, fb_grp])
        smart_group_names.extend([AUTO_GROUP_NAME, FALLBACK_GROUP_NAME])

    base_proxies = [*smart_group_names, *manual_names, "DIRECT", "REJECT"]
    proxy_groups = []
    rules = []
    sub_rules = {}
    seen_paths = set()
    used_group_names = set(smart_group_names)
    fallback_group = None

    for app, spec in (profiles or {}).items():
        if not isinstance(spec, dict):
            continue
        group = clean_group(spec.get("group") or (app + " 专用"))
        used_group_names.add(group)
        grp_def = {"name": group, "type": "select", "proxies": list(base_proxies)}
        if provider_names:
            grp_def["use"] = list(provider_names)
        proxy_groups.append(grp_def)

        if spec.get("system") or app == SYSTEM_ID:
            fallback_group = group
            continue

        paths = [p for p in (spec.get("paths") or []) if _safe_process_path(p) and p not in seen_paths]
        if paths:
            seen_paths.update(paths)
            iname = listener_name(app)
            sub_name = "sub-" + iname
            has_sub = False
            for path in paths:
                if lan_direct and "(" not in path and ")" not in path:
                    rules.append(f"SUB-RULE,(PROCESS-PATH,{path}),{sub_name}")
                    has_sub = True
                rules.append(f"PROCESS-PATH,{path},{group}")
            if has_sub:
                sub_rules[sub_name] = list(_LAN_SUB_RULES)
        elif spec.get("legacy") or app in DEFAULT_APPS:
            rules.append(f"PROCESS-NAME,{app},{group}")

    if not fallback_group:
        fallback_group = DEFAULT_FALLBACK_GROUP
        suffix = 1
        while fallback_group in used_group_names:
            suffix += 1
            fallback_group = f"{DEFAULT_FALLBACK_GROUP}-{suffix}"
        fb_def = {"name": fallback_group, "type": "select", "proxies": list(base_proxies)}
        if provider_names:
            fb_def["use"] = list(provider_names)
        proxy_groups.append(fb_def)

    proxy_groups.extend(smart_groups)

    valid_policies = {"DIRECT", "REJECT", fallback_group, *used_group_names, *manual_names}
    for rule in custom_rules:
        if not isinstance(rule, dict) or not rule.get("enabled", True):
            continue
        rtype = str(rule.get("type") or "").upper()
        payload = str(rule.get("payload") or "").strip()
        policy = str(rule.get("policy") or "").strip()
        if rtype not in CUSTOM_RULE_TYPES or not payload or "," in payload or "\n" in payload or "\r" in payload:
            continue
        if policy == "PROXY":
            policy = fallback_group
        if not policy or "," in policy or "\n" in policy or "\r" in policy:
            continue
        if policy not in valid_policies:
            policy = fallback_group
        if rtype in ("IP-CIDR", "IP-CIDR6"):
            rules.append(f"{rtype},{payload},{policy},no-resolve")
        else:
            rules.append(f"{rtype},{payload},{policy}")

    if china_direct:
        rules.extend(_CHINA_DIRECT_RULES)

    rules.append(f"MATCH,{fallback_group}")

    config = {
        "mixed-port": mixed_port,
        "allow-lan": allow_lan,
        "bind-address": "*" if allow_lan else "127.0.0.1",
        "mode": mode,
        "log-level": "warning",
        "ipv6": True,
        "unified-delay": True,
        "tcp-concurrent": True,
        "find-process-mode": "strict",
        "external-controller": "",
        "external-ui": "",
        "profile": {
            "store-selected": True,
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
