"""Local-only HTTP entry point. Run with python3 server.py."""
import argparse
import base64
import copy
import hashlib
import http.client
import ipaddress
import json
import os
import plistlib
import re
import secrets
import signal
import socket
import ssl
import sys
import tempfile
import threading
import time
import webbrowser
import zlib
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout, wait
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, NamedTuple
from urllib.parse import parse_qs, quote, urlsplit

from adapter import AdapterError, MockAdapter, RESERVED, RealAdapter, bindings_for, suggest_bindings
from core import Panel
from credentials import MemoryCredentialStore, default_credential_store
from desktop_apps import (DEFAULT_APPS, MAX_TRACKED, SYSTEM, SYSTEM_ID, bundle_icon_png,
                          clean_extra_paths, clean_group, discover, inspect_bundle,
                          exception_entry, exception_paths, inspect_executable, is_app_running, mac_proxy_status, rule_plan)
from direct_proxy import DirectAdapter, clean_server, launch_app_with_proxy, probe_upstream
from mihomo_config import (AUTO_GROUP_NAME, FALLBACK_GROUP_NAME, DEFAULT_FALLBACK_GROUP, DEFAULT_MIXED_PORT,
                           InvalidRulePolicy, check_local_name, custom_rule_targets, fallback_group_name, resolve_rule_policy, source_fallback)
from mihomo_runtime import EmbeddedMihomoManager, LanShare, current_lan
import storage
import routing_backup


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


class RouteImpact(ValueError):
    def __init__(self, message, token):
        super().__init__(message)
        self.token = token


class NetTestInputError(ValueError):
    """Invalid probe parameters are HTTP 400, separate from UI state conflicts."""


_LOG_URL = re.compile(r"""(?i)\b([a-z][a-z0-9+.-]*://)[^\s"'<>]+""")
_LOG_SECRET = re.compile(
    r"""(?ix)(\b(?:[\w-]*(?:token|secret|password|passwd|api[_-]?key)|authorization|query)\b"""
    r"""\\?["']?\s*[:=]\s*)(?:\\"[^"]*"|\\'[^']*'|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|"""
    r"""(?:bearer\s+|basic\s+)?[^\s,;&"'}]+)"""
)


def _redact_log_line(line):
    def redact_url(match):
        # Subscription links can contain credentials in userinfo, the path or the query.
        authority = re.split(r"[/#?]", match.group(0)[len(match[1]):], maxsplit=1)[0]
        return match[1] + authority.rsplit("@", 1)[-1] + "/[已脱敏]"

    return _LOG_SECRET.sub(r"\1[已脱敏]", _LOG_URL.sub(redact_url, line))


_NETTEST_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="nettest")
_DEFAULT_SITES = [
    {"id": name.lower(), "name": name, "url": f"https://{host}/"}
    for name, host in (("Apple", "www.apple.com"), ("GitHub", "github.com"),
                       ("Google", "www.google.com"), ("YouTube", "www.youtube.com"),
                       ("OpenAI", "openai.com"), ("Claude", "claude.ai"))
]
_GEO_KEYS = ("ip", "country", "countryCode", "region", "city", "isp", "asn", "timezone", "lat", "lon")
_MOCK_GEO = {
    "HK": ("203.0.113.36", "Hong Kong", "HK", "Hong Kong", "Central", "China Telecom", "AS4134", "Asia/Hong_Kong", 22.28, 114.16),
    "US": ("142.202.1.66", "United States", "US", "California", "Los Angeles", "Cogent", "AS174", "America/Los_Angeles", 34.05, -118.24),
    "JP": ("198.51.100.42", "Japan", "JP", "Tokyo", "Tokyo", "NTT", "AS2914", "Asia/Tokyo", 35.68, 139.69),
    "SG": ("192.0.2.18", "Singapore", "SG", "Central", "Singapore", "Singtel", "AS7473", "Asia/Singapore", 1.29, 103.85),
    "CN": ("203.0.113.99", "China", "CN", "Jilin", "Changchun", "China Unicom", "AS4837", "Asia/Shanghai", 43.82, 125.32),
    "AU": ("1.1.1.1", "Australia", "AU", "New South Wales", "Sydney", "Cloudflare", "AS13335", "Australia/Sydney", -33.87, 151.21),
    "GOOGLE": ("8.8.8.8", "United States", "US", "California", "Mountain View", "Google", "AS15169", "America/Los_Angeles", 37.39, -122.08),
}
_MOCK_IPS = {record[0]: key for key, record in _MOCK_GEO.items()}


def _checked_at():
    return datetime.now(timezone.utc).isoformat()


def _mock_geo(node="", ip=""):
    # The built-in mock adapter uses A/B/C and falls through to B without a system row.
    key = _MOCK_IPS.get(ip) or {"A": "US", "B": "HK", "C": "JP", "DIRECT": "CN"}.get(node)
    if not key:
        for code, labels in (("HK", ("香港", "hong kong", "hk", "🇭🇰")),
                             ("US", ("美国", "洛杉矶", "us", "🇺🇸")),
                             ("JP", ("日本", "东京", "jp", "🇯🇵")),
                             ("SG", ("新加坡", "sg", "🇸🇬"))):
            if any(label in node.casefold() for label in labels):
                key = code
                break
    if not key:
        key = ("US", "HK", "JP", "SG")[zlib.crc32((ip or node).encode()) % 4]
    result = dict(zip(_GEO_KEYS, _MOCK_GEO[key]))
    if ip:
        result["ip"] = ip
    return result


_public_address = storage.nettest_public_address


def _geoip(port, ip):
    # The destination is fixed. Neither panel credentials nor environment proxies are used.
    conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=5)
    try:
        conn.set_tunnel("ipwho.is", 443)
        conn.request("GET", "/" + ip, headers={"Accept": "application/json", "Connection": "close"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw)
    finally:
        conn.close()
    if not isinstance(data, dict) or data.get("success") is not True or not isinstance(data.get("ip"), str):
        raise ValueError
    address = ipaddress.ip_address(data["ip"])
    if not _public_address(address) or (ip and str(address) != ip):
        raise ValueError
    connection = data.get("connection")
    zone = data.get("timezone")
    if not isinstance(connection, dict) or not isinstance(zone, dict):
        raise ValueError
    asn = connection.get("asn")

    def label(value):
        return value[:150] if isinstance(value, str) and value.isprintable() else ""

    def coord(value, maximum):
        return value if type(value) in (int, float) and -maximum <= value <= maximum else None

    return dict(ip=str(address), country=label(data.get("country")), countryCode=label(data.get("country_code")),
                region=label(data.get("region")), city=label(data.get("city")), isp=label(connection.get("isp")),
                asn=f"AS{asn}" if type(asn) is int and asn > 0 else "", timezone=label(zone.get("id")),
                lat=coord(data.get("latitude"), 90), lon=coord(data.get("longitude"), 180))


def _automatic_enabled():
    try:
        return storage.load_nettest_prefs(APP_FILE)["auto"]
    except ValueError:
        return False


def _automatic_probe(body):
    automatic = body.get("automatic", False)
    if type(automatic) is not bool:
        raise NetTestInputError("自动探测参数无效。")
    if automatic and not _automatic_enabled():
        raise NetTestInputError("自动探测已暂停。")
    return automatic


def _geo_result(info, port, ip="", automatic=False):
    if info["mock"]:
        geo = _mock_geo(info.get("actualNode", ""), ip)
    else:
        def query():
            if automatic and not _automatic_enabled():
                raise ValueError
            return _geoip(port, ip)

        future = _NETTEST_POOL.submit(query)
        try:
            geo = future.result(timeout=5)
        except (FutureTimeout, TimeoutError, socket.timeout):
            future.cancel()
            return {**info, "ok": False, "error": "出口 IP 查询超时。", "checkedAt": _checked_at()}
        except ssl.SSLError:
            return {**info, "ok": False, "error": "出口 IP 查询 TLS 验证失败。", "checkedAt": _checked_at()}
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            future.cancel()
            return {**info, "ok": False, "error": "无法获取 IP 归属信息，请检查内核端口或稍后重试。",
                    "checkedAt": _checked_at()}
    return {**info, **geo, "ok": True, "checkedAt": _checked_at()}


class _Site(NamedTuple):
    item: dict
    host: str
    port: int
    tls: bool
    path: str


def _parse_site(item):
    if not isinstance(item, dict) or any(
        not isinstance(item.get(k), str) or not item[k].strip() or not item[k].isprintable()
        or len(item[k]) > limit for k, limit in (("id", 128), ("name", 128), ("url", 2048))
    ):
        raise NetTestInputError("请填写有效的站点标识、名称和地址。")
    try:
        parts, host, port = storage.nettest_url_parts(item["url"])
    except ValueError as exc:
        raise NetTestInputError(str(exc)) from None
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if parts.query:
        path += "?" + quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
    return _Site({k: item[k] for k in ("id", "name", "url")}, host, port, parts.scheme == "https", path)


class _AddressBlocked(NetTestInputError):
    pass


class _FakeIPBlocked(_AddressBlocked):
    pass


def _site_address(site):
    try:
        return str(ipaddress.ip_address(site.host))
    except ValueError:
        pass
    answers = socket.getaddrinfo(site.host, site.port, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(answer[4][0]) for answer in answers]
    if not addresses:
        raise socket.gaierror
    fake_range = ipaddress.ip_network("198.18.0.0/15")
    if any((getattr(addr, "ipv4_mapped", None) or addr) in fake_range for addr in addresses):
        raise _FakeIPBlocked("解析到疑似 Fake-IP 的非公网地址，已停止测试。")
    if not all(_public_address(address) for address in addresses):
        raise _AddressBlocked("域名解析包含非公网地址，已停止测试。")
    return str(addresses[0])


_STAGE_NAMES = {"queue": "排队", "dns": "域名解析", "proxy": "代理连接", "tls": "TLS 握手", "http": "HTTP 响应"}


def _site_failure(site, error, stage="proxy", reason="failed"):
    return {**site.item, "ok": False, "latencyMs": None, "statusCode": None,
            "checkedAt": _checked_at(), "error": error, "stage": stage, "reason": reason, "reachable": False}


def _site_timeout(site, stage):
    return _site_failure(site, _STAGE_NAMES[stage] + "超时。", stage, "timeout")


def _probe_site(site, port, deadline, progress=None, automatic=False):
    start = time.monotonic()
    if progress is None:
        progress = {"stage": "queue"}

    def remaining():
        budget = deadline - time.monotonic()
        if budget <= 0:
            raise TimeoutError
        return min(4, budget)

    try:
        # Pin CONNECT to the checked address. Preserve the original SNI/Host and never follow redirects.
        if automatic and not _automatic_enabled():
            return _site_failure(site, "自动探测已暂停。", "queue", "disabled")
        remaining()
        progress["stage"] = "dns"
        address = _site_address(site)
        remaining()
        if automatic and not _automatic_enabled():
            return _site_failure(site, "自动探测已暂停。", "dns", "disabled")
        progress["stage"] = "proxy"
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=remaining())
        try:
            conn.set_tunnel(address, site.port)
            conn.connect()
            conn.sock.settimeout(remaining())
            if site.tls:
                progress["stage"] = "tls"
                conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=site.host)
            progress["stage"] = "http"
            host = f"[{site.host}]" if ":" in site.host else site.host
            if site.port != (443 if site.tls else 80):
                host += f":{site.port}"
            if automatic and not _automatic_enabled():
                return _site_failure(site, "自动探测已暂停。", "http", "disabled")
            conn.sock.settimeout(remaining())
            conn.request("HEAD", site.path, headers={"Host": host, "Connection": "close"})
            status = conn.getresponse().status
        finally:
            conn.close()
        ok = 200 <= status < 400
        result = {**site.item, "ok": ok, "latencyMs": max(1, round((time.monotonic() - start) * 1000)),
                  "stage": "http", "reachable": True, "statusCode": status, "checkedAt": _checked_at()}
        if not ok:
            detail = {403: "拒绝访问", 405: "不允许 HEAD"}.get(status, "请核对站点响应")
            result.update(reason="http_status", error=f"代理已连接，站点返回 HTTP {status}，{detail}。")
        return result
    except _AddressBlocked as exc:
        return _site_failure(site, str(exc), "dns", "fake_ip" if isinstance(exc, _FakeIPBlocked) else "non_public")
    except (TimeoutError, socket.timeout):
        return _site_timeout(site, progress["stage"])
    except ssl.SSLCertVerificationError:
        return _site_failure(site, "TLS 证书验证失败。", "tls", "certificate")
    except (OSError, http.client.HTTPException, ValueError):
        stage = progress["stage"]
        return _site_failure(site, _STAGE_NAMES[stage] + "失败。", stage)


def _probe_sites(sites, port, automatic=False):
    # A resolver can block beyond a socket timeout. Bound each batch including DNS and queue time.
    results = []
    for offset in range(0, len(sites), 6):
        batch = sites[offset:offset + 6]
        deadline = time.monotonic() + 4
        progress = [{"stage": "queue"} for _ in batch]
        futures = [_NETTEST_POOL.submit(_probe_site, site, port, deadline, step, automatic)
                   for site, step in zip(batch, progress)]
        done, pending = wait(futures, timeout=max(0, deadline - time.monotonic()))
        for future in pending:
            future.cancel()
        results.extend(f.result() if f in done else _site_timeout(site, step["stage"])
                       for site, f, step in zip(batch, futures, progress))
    return results


class _OfflineAdapter:
    """Expose saved app labels without inventing routes, nodes or counters."""

    def __init__(self, profiles):
        self.app_specs = profiles

    def snapshot(self):
        bindings = {
            app: {"group": spec["group"], "label": spec.get("label", app),
                  "system": bool(spec.get("system")), "valid": False,
                  "reason": "未连接内核，暂时无法核对应用分流。"}
            for app, spec in self.app_specs.items()
        }
        return {"proxies": {}, "rules": [], "connections": [], "bindings": bindings,
                "kernel": {"transport": "offline", "mode": "", "processMode": None,
                           "tunEnable": None, "tunStack": "", "mixedPort": None, "dnsMode": None}}

    def traffic_snapshot(self):
        return {"upload": None, "download": None, "active": 0}

    def flush_cache(self, kind):
        raise AdapterError("请先启动或恢复内核。")


class LocalPanel(ThreadingHTTPServer):
    daemon_threads = True
    _snapshot_error = ""
    _lan_preview = None
    _lan_share = None
    demo_only = False

    def __init__(self, port, desktop_session=None, credential_store=None,
                 auto_embedded=False, embedded_manager=None):
        self.desktop_session = desktop_session
        self.desktop_cookie = "panel_" + secrets.token_hex(8)
        self.lock = threading.RLock()
        self._discovered_bundles = {}
        self._config_gen = 0
        self._state_request = 0
        self._state_applied = 0
        self._pending_impact = None
        self._watch_epoch = 0
        self._watch_stop = None
        self._watch_sock = None
        self._watch_thread = None
        self._demo_session = not auto_embedded
        self.credentials = credential_store or (MemoryCredentialStore() if self._demo_session
                                                 else default_credential_store())
        self.profiles = self.load_profiles()
        self.last_endpoint = self.load_last_endpoint()
        self.direct_servers, self.direct_selections = self.load_direct_config()
        self.subscriptions = storage.load_subscriptions(APP_FILE)
        self._mock_subscription_updates = {}
        self.custom_rules = storage.load_custom_rules(APP_FILE)
        self.embedded = embedded_manager or EmbeddedMihomoManager(APP_FILE.parent)
        self.embedded_active = False
        self.embedded_runner = "none"
        self.embedded_boot_error = ""
        self.embedded_save_error = ""
        self.embedded_options = self._load_embedded_options()
        self.adapter = self.mock_adapter() if self._demo_session else _OfflineAdapter(self.profiles)
        self.panel = Panel(self.adapter, mock=self._demo_session)
        if auto_embedded:
            try:
                if not self.embedded.available:
                    raise AdapterError("未找到内置 Mihomo，请检查应用包是否完整。")
                self._start_embedded(prefer_service=True)
            except (AdapterError, ValueError, OSError) as exc:
                self.embedded_boot_error = str(exc) or "无法启动内置 Mihomo。"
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
            "allowLan": False,  # Ignore legacy persisted sharing permissions.
            "lanDirect": bool(cfg.get("embeddedLanDirect", True)),
            "chinaDirect": bool(cfg.get("embeddedChinaDirect", True)),
            "selections": {k: v for k, v in selections.items() if isinstance(k, str) and isinstance(v, str) and v},
        }

    @staticmethod
    def _write_embedded_options(options):
        storage.save_panel_settings(APP_FILE, {
            "embeddedMixedPort": options["mixedPort"],
            "embeddedMode": options["mode"],
            "embeddedTun": options["tunEnabled"],
            "embeddedTunStack": options["tunStack"],
            "embeddedDnsMode": options["dnsMode"],
            "embeddedAllowLan": False,
            "embeddedLanDirect": options["lanDirect"],
            "embeddedChinaDirect": options["chinaDirect"],
            "embeddedSelections": options["selections"],
        })

    def _save_embedded_options(self):
        try:
            self._write_embedded_options(self.embedded_options)
        except (OSError, ValueError):
            self.embedded_save_error = "运行中的内核设置或选路已更改，尚未保存。请检查磁盘空间和配置文件后重试保存。"
        else:
            self.embedded_save_error = ""

    def _retry_save_options(self, body):
        if self.embedded_save_error:
            self._save_embedded_options()
            if self.embedded_save_error:
                raise ValueError(self.embedded_save_error)
        return {"saved": True}

    def _disconnected(self):
        return bool(self._snapshot_error or (self.embedded_active and self.embedded_boot_error))

    def _embedded_summary(self):
        demo = self.panel.mock is True
        if demo:
            st = {"available": False, "active": False,
                  "service": dict(installed=False, running=False, outdated=False, tokenPresent=False,
                                  mihomoRunning=False, tunEnabled=False, version="", ctrlSocket="")}
        else:
            st = self.embedded.status()
        reason = self.embedded_boot_error
        if demo:
            runtime = "demo"
        elif isinstance(self.adapter, _OfflineAdapter):
            runtime = "failed" if reason else "stopped"
        elif self.embedded_active:
            reason = reason or self._snapshot_error
            if not st["active"]:
                reason = reason or ("内核进程已退出。" if st.get("process") == "exited" else "内核进程状态未确认。")
            runtime = "disconnected" if reason else "running"
        elif isinstance(self.adapter, DirectAdapter):
            runtime = "direct"
        else:
            reason = self._snapshot_error
            runtime = "disconnected" if reason else "external"
        port = self.embedded_options["mixedPort"]
        sharing = self._lan_share
        if sharing and (sharing.stopped.is_set() or runtime != "running"):
            sharing.close()
            sharing = None
        return {
            "available": st["available"],
            "runtimeState": runtime,
            "active": runtime == "running",
            "runner": self.embedded_runner if self.embedded_active else "none",
            "mixedPort": port,
            "mode": self.embedded_options["mode"],
            "tunStack": self.embedded_options["tunStack"],
            "dnsMode": self.embedded_options["dnsMode"],
            "allowLan": sharing is not None,
            "lanShare": ({"address": str(sharing.network.address.ip), "interface": sharing.network.interface,
                          "cidr": str(sharing.trusted), "port": sharing.port} if sharing else None),
            "lanDirect": self.embedded_options["lanDirect"],
            "chinaDirect": self.embedded_options["chinaDirect"],
            "bootError": _redact_log_line(reason),
            "saveError": self.embedded_save_error,
            "service": st["service"],
            "subscriptionCount": len(self.subscriptions),
            "customRuleCount": len(self.custom_rules),
            "shellCommand": f"export https_proxy=http://127.0.0.1:{port} http_proxy=http://127.0.0.1:{port} all_proxy=socks5://127.0.0.1:{port}",
        }

    def _decorate_state(self, state):
        if isinstance(state, dict):
            summary = self._embedded_summary()
            if summary["runtimeState"] == "disconnected":
                # Retain the actual adapter and runner for health checks and recovery.
                state = Panel(_OfflineAdapter(self.profiles)).state()
                state["trafficSource"] = self.panel.traffic_source
            state["embedded"] = summary
            if state["embedded"]["active"]:
                scopes = {source_fallback(s["id"]): s["name"] for s in self.subscriptions if s["enabled"]}
                for resource in state.get("resources", []):
                    if resource.get("group") and resource["name"] in scopes:
                        resource["scopeLabel"] = scopes[resource["name"]]
                state["embedded"]["selectionWarnings"] = self._selection_warnings(state)
        return state

    def _selection_warnings(self, state):
        wanted = self.embedded_options["selections"]
        rows = [(r["app"], r["label"], r["selected"]) for r in state.get("apps", []) if r.get("valid")]
        current = (state.get("kernel") or {}).get("globalProxy", {}).get("selected")
        if current:
            rows.append(("GLOBAL", "全局出口", current))
        resources = {r["name"]: r for r in state.get("resources", [])}
        group_apps = {r["group"]: r["app"] for r in state.get("apps", []) if r.get("group")}
        warnings = []
        for app, label, selected in rows:
            target = wanted.get(app)
            if target and target != selected:
                actual = "当前策略组已阻断" if selected == "REJECT" else f"当前选项为「{selected or '未知'}」"
                warnings.append(f"{label} 未使用原线路「{target}」，{actual}。请检查订阅或重新选择线路。")
                continue
            member, seen = selected, set()
            while member and member not in seen:
                seen.add(member)
                resource = resources.get(member, {})
                if resource.get("providerSources"):
                    reason = "在多个订阅中同名" if len(resource["providerSources"]) > 1 else "只有旧的来源记录"
                    warnings.append(f"{label} 使用的「{member}」{reason}，无法确认实际来源。")
                    break
                current = resource.get("current")
                expected = wanted.get(group_apps.get(member))
                if current == "REJECT" and (member in (AUTO_GROUP_NAME, FALLBACK_GROUP_NAME) or resource.get("scopeLabel")):
                    warnings.append(f"{label} 的「{member}」没有可用节点，当前策略组已阻断。")
                elif current == "REJECT" and expected and expected != "REJECT":
                    warnings.append(f"{label} 引用的「{member}」未使用原线路「{expected}」，当前策略组已阻断。")
                member = current
        return warnings

    def _capture_selections(self, adapter):
        saved = dict(self.embedded_options.get("selections", {}))
        if isinstance(adapter, RealAdapter):
            try:
                proxies = adapter.get_proxies()
                for app, group in {**adapter.groups, "GLOBAL": "GLOBAL"}.items():
                    now = proxies.get(group, {}).get("now")
                    if isinstance(now, str) and now and now != "REJECT":
                        saved.setdefault(app, now)
            except AdapterError:
                pass
        return saved

    def _restore_selections(self, adapter, saved):
        if not isinstance(adapter, RealAdapter):
            return
        proxies = adapter.get_proxies()
        for app, group in {**adapter.groups, "GLOBAL": "GLOBAL"}.items():
            want = saved.get(app)
            info = proxies.get(group, {})
            choices = info.get("all")
            if info.get("type") != "Selector" or not isinstance(choices, list):
                if want:
                    raise AdapterError(f"未找到「{group}」的选择器，无法核实原线路。")
                continue
            if not want:
                # Older bundled kernels may ignore default-selected. Only
                # initialize our generated selectors, never other controllers.
                if choices[:1] != ["REJECT"]:
                    continue
                want = AUTO_GROUP_NAME if AUTO_GROUP_NAME in choices and app != "GLOBAL" else "DIRECT"
                saved[app] = want
            ambiguous = proxies.get(want, {}).get("provider-sources")
            target = want if want in choices and not ambiguous else "REJECT"
            if target not in choices:
                raise AdapterError(f"「{group}」原线路不可用，缺少阻断选项。")
            if info.get("now") != target:
                adapter._request("/proxies/" + quote(group, safe=""), {"name": target})
                if adapter.get_proxy(group).get("now") != target:
                    raise AdapterError(f"「{group}」选路恢复未通过回读检查。")

    def _persist_selections_from_changes(self, changes, field):
        # The confirmed changes contain user intent. An unrelated selector's
        # current REJECT can be a temporary fallback while its provider is down.
        self.embedded_options["selections"].update({c["app"]: c[field] for c in changes})
        self._save_embedded_options()

    def _close_lan(self):
        self._lan_preview = None
        if self._lan_share:
            self._lan_share.close()
            self._lan_share = None

    def _stop_embedded(self):
        self._close_lan()
        if self.embedded_active or self.embedded.active_mode:
            self.embedded.stop()
        self.embedded_active = False
        self.embedded_runner = "none"
        self.embedded_boot_error = ""
        self._snapshot_error = ""

    @staticmethod
    def _embedded_adapter(endpoint, profiles, custom_rules=()):
        # The generated MATCH selector exists even without a saved system profile.
        # Expose it through the same binding checks and preview/apply flow as tracked apps.
        groups = {app: spec["group"] for app, spec in profiles.items()}
        if SYSTEM_ID not in groups and not any(spec.get("system") for spec in profiles.values()):
            groups[SYSTEM_ID] = fallback_group_name(set(groups.values()))
            profiles = {**profiles, SYSTEM_ID: {**SYSTEM, "group": groups[SYSTEM_ID]}}
        adapter = RealAdapter(endpoint, "", groups, profiles)
        # Only explicitly configured rules may share the generated MATCH selector.
        system_group = next((groups[a] for a, spec in profiles.items() if spec.get("system")), None)
        adapter.default_rules = tuple(
            (rule["type"].replace("-", "").lower(), rule["payload"])
            for rule in custom_rules if "scope" not in rule and rule.get("enabled", True)
            and rule.get("policy") in ("PROXY", system_group)
        )
        for rule in custom_rules:
            if "scope" in rule and rule.get("enabled", True):
                adapter.domain_exceptions.setdefault(rule["scope"], []).append(dict(rule))
        return adapter

    def _start_embedded(self, options_override=None, prefer_service=True, *, recovering=False,
                        required_runner=None):
        self._close_lan()
        opts = dict(self.embedded_options)
        if isinstance(options_override, dict):
            for key in ("mixedPort", "mode", "tunEnabled", "tunStack", "dnsMode", "lanDirect", "chinaDirect"):
                if key in options_override and options_override[key] is not None:
                    opts[key] = options_override[key]
        # A failed handover can leave the old control socket unusable or attached
        # to a rejected candidate. Recovery uses only the last accepted choices.
        saved_sel = (self._capture_selections(self.adapter) if self.embedded_active and not recovering
                     else dict(opts.get("selections", {})))
        opts["selections"] = saved_sel
        previous = {**self.embedded_options, "selections": dict(saved_sel)}
        old_runner = self.embedded_runner if self.embedded_active else None
        transition = getattr(self.embedded, "transition_id", None)
        try:
            return self._launch_embedded(opts, prefer_service, old_runner if recovering else required_runner,
                                         health_only=recovering)
        except Exception as exc:
            if transition is not None and transition == self.embedded.transition_id:
                # Validation failed before either process was touched.
                raise
            if not old_runner:
                self.embedded.stop()
                raise
            self.stop_watch_stream()
            if not recovering:
                try:
                    self._launch_embedded(previous, old_runner == "service", old_runner)
                except Exception:
                    pass
                else:
                    raise AdapterError("内核切换失败，已恢复原运行方式并回读端口、TUN 和选路。") from exc
            # Keep the last accepted settings and the intended runner for explicit repair.
            # Do not launch another process on an ambiguous IPC timeout.
            self.embedded_options = previous
            self._config_gen += 1
            self.embedded_boot_error = "内核恢复未确认，请到设置中检查内核状态。"
            raise AdapterError(self.embedded_boot_error) from exc

    def _launch_embedded(self, opts, prefer_service, required_runner=None, *, health_only=False):
        saved_sel = opts["selections"]
        runtime_opts = {**opts, "customRules": self.custom_rules}
        if required_runner:
            runtime_opts["requiredRunner"] = required_runner
        endpoint, runner = self.embedded.start(
            self.profiles, self.subscriptions, self.direct_servers,
            credentials=self.credentials, options=runtime_opts,
            prefer_service=prefer_service,
        )
        if required_runner and runner != required_runner:
            raise AdapterError("未能恢复原内核运行方式。")
        adapter = self._embedded_adapter(endpoint, self.profiles, self.custom_rules)
        try:
            panel = Panel(adapter, mock=False)
            self._restore_selections(adapter, saved_sel)
            state = None if health_only else panel.state()
            runtime = self.embedded.status()
            if not runtime["active"] or runtime.get("runner", runner) != runner:
                raise AdapterError("内核进程状态未确认。")
            if state is not None and (self.embedded_active or runtime.get("mixedPort") is not None):
                kernel = state.get("kernel") or {}
                if kernel.get("tunEnable") is not opts["tunEnabled"]:
                    raise AdapterError("内核快照中的 TUN 状态与请求不符。")
                if runtime.get("mixedPort") is not None and kernel.get("mixedPort") != opts["mixedPort"]:
                    raise AdapterError("内核快照中的混合端口与请求不符。")
            self._write_embedded_options(opts)
        except Exception:
            adapter.close()
            raise
        self.stop_watch_stream()
        old_adapter = self.adapter
        self.adapter, self.panel = adapter, panel
        self.embedded_active = True
        self.embedded_runner = runner
        self.embedded_boot_error = ""
        self._snapshot_error = ""
        self.embedded_save_error = ""
        self.embedded_options = opts
        self._config_gen += 1
        self._close_adapter(old_adapter)
        return self.embedded_status() if health_only else self._decorate_state(state)

    def _reload_embedded(self, profiles=None, subscriptions=None, servers=None, *, restore=None):
        self._close_lan()
        prof = self.profiles if profiles is None else profiles
        subs = self.subscriptions if subscriptions is None else subscriptions
        srvs = self.direct_servers if servers is None else servers
        saved_sel = self._capture_selections(self.adapter) if restore is None else dict(restore)
        saved_sel = {k: v for k, v in saved_sel.items() if k in prof or k in (SYSTEM_ID, "GLOBAL")}
        endpoint, runner = self.embedded.reload(
            prof, subs, srvs, credentials=self.credentials,
            options={**self.embedded_options, "selections": saved_sel, "customRules": self.custom_rules},
        )
        adapter = self._embedded_adapter(endpoint, prof, self.custom_rules)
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
        try:
            self._stop_embedded()
        finally:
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

        def on_conns(frame):
            panel.observe_frame(frame, still_valid=lambda: not stop_event.is_set() and self._watch_epoch == epoch)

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
        return routing_backup.export(self, APP_FILE, SCENE_FILE)

    def _restore_plan(self, backup):
        parsed = routing_backup.parse(backup)
        plan = routing_backup.merge(self, parsed, APP_FILE, preview=True)
        # Include normalized paths (a bundle can change between file selection and confirmation).
        context = [backup, self._config_gen, self.panel.traffic_source, self.profiles, self.custom_rules,
                   self.direct_servers, self.subscriptions, self.embedded_options, self.saved_scenes(),
                   parsed["trackedApps"], plan["lines"], storage.load_nettest_prefs(APP_FILE)]
        # Capture changes from a second writer even when the running panel has not reloaded.
        for path in (APP_FILE, storage.settings_file_for(APP_FILE), storage.direct_file_for(APP_FILE),
                     storage.custom_rules_file_for(APP_FILE), storage.subscriptions_file_for(APP_FILE)):
            raw = storage.ConfigSnapshot(path).original
            context.append(hashlib.sha256(raw).hexdigest() if raw is not None else None)
        return parsed, plan, routing_backup.digest(context)

    def _api_preview_backup(self, body):
        backup = body.get("backup")
        parsed, plan, key = self._restore_plan(backup)
        token = secrets.token_urlsafe(24)
        self._pending_backup = (token, key, time.monotonic() + 90, copy.deepcopy(backup))
        return {"token": token, "lines": plan["lines"], "expiresIn": 90}

    def import_backup(self, backup):
        parsed = routing_backup.parse(backup)
        return self._merge_backup(parsed, routing_backup.merge(self, parsed, APP_FILE))

    def _merge_backup(self, parsed, plan):
        added_apps = plan["apps"]
        imported_servers = len(plan["servers"]) - len(self.direct_servers)
        imported_rules = len(plan["rules"]) - len(self.custom_rules) if plan["rules"] is not None else 0
        selections = (self.adapter.current_selections() if isinstance(self.adapter, DirectAdapter)
                      else dict(self.direct_selections))
        direct, state, scene_res = self._commit_proxy_changes(
            plan["profiles"], plan["servers"], selections, added_apps=added_apps,
            servers_changed=bool(imported_servers), scenes=plan["scenes"],
            new_rules=plan["rules"], settings=plan["changes"], nettest=plan["prefs"])
        return {
            "importedScenes": scene_res["imported"], "skippedScenes": len(parsed["scenes"]) - scene_res["imported"],
            "importedApps": len(added_apps), "skippedApps": len(parsed["trackedApps"]) - len(added_apps),
            "importedServers": imported_servers, "skippedServers": len(parsed["directServers"]) - imported_servers,
            "importedRules": imported_rules, "skippedRules": len(parsed.get("rules", [])) - imported_rules,
            "importedSites": plan["site_count"], "changedSettings": len(plan["changes"]),
            "scenes": scene_res["scenes"], "profiles": self.profile_list(), "directServers": direct, "state": state,
        }

    def _backup_adapter(self, profiles):
        old = self.adapter
        if isinstance(old, _OfflineAdapter):
            return _OfflineAdapter(profiles)
        groups = {app: spec["group"] for app, spec in profiles.items()}
        if not self.panel.mock and isinstance(old, RealAdapter):
            return RealAdapter(old.endpoint, old._secret, groups, profiles)
        adapter = MockAdapter(profiles, groups)
        if isinstance(old, MockAdapter):
            adapter.mode = old.mode
            adapter.tun_enabled = old.tun_enabled
            adapter.traffic_totals = old.traffic_totals.copy()
            adapter.connections = list(old.connections)
            for key, prev_group in old.groups.items():
                current = old.proxies[prev_group]["now"]
                proxy = adapter.proxies[groups[key]]
                if current in proxy["all"]:
                    proxy["now"] = current
        return adapter

    def _restore_proxy_runtime(self, saved):
        # Reload may have changed the controller even if reading the new state failed.
        self._reload_embedded(profiles=self.profiles, servers=self.direct_servers, restore=saved)
        self._restore_selections(self.adapter, saved)
        if isinstance(self.adapter, RealAdapter):
            proxies = self.adapter.get_proxies()
            for app, group in {**self.adapter.groups, "GLOBAL": "GLOBAL"}.items():
                info = proxies.get(group, {})
                target = saved.get(app)
                if target and info.get("now") != (target if target in (info.get("all") or []) else "REJECT"):
                    raise AdapterError("内核选路未确认恢复。")

    def _restore_direct_runtime(self, servers, selections, history):
        adapter = self.adapter
        with adapter._lock:
            adapter.update_servers(servers, selections)
            if (adapter.current_selections() != selections
                    or adapter._servers != {srv["name"]: srv for srv in servers}):
                raise AdapterError("本机转发未确认恢复。")
            # update_servers drops the latency history of deleted entries.
            adapter._runtime.update(history)
        self.panel.invalidate_routing()

    def _set_proxy_password(self, key, value):
        if value:
            self.credentials.set(key, value)
        else:
            self.credentials.delete(key)
        if (self.credentials.get(key) or "") != value:
            raise AdapterError("凭据变更未确认。")

    def _commit_proxy_changes(self, profiles, servers, selections, *, added_apps=(),
                              servers_changed=True, scenes=None, password=None, retire=None,
                              new_rules=None, settings=None, nettest=None):
        """Called under the panel lock. SQLite commit or old-key retirement runs last."""
        old_servers, old_selections = self.direct_servers, self.direct_selections
        old_profiles, old_adapter, old_panel = self.profiles, self.adapter, self.panel
        old_options = copy.deepcopy(self.embedded_options)
        old_save_error = self.embedded_save_error
        direct = isinstance(old_adapter, DirectAdapter)
        old_rules = self.custom_rules
        changed = servers_changed or bool(added_apps) or new_rules is not None or bool(settings)
        embedded = self.embedded_active and changed
        write_servers = servers_changed or (direct and bool(added_apps))
        if changed:
            self._validate_rule_targets(profiles=profiles, servers=servers)
        if embedded or settings:
            storage.load_panel_settings(APP_FILE)
        if write_servers:
            storage.load_direct_config(APP_FILE)
        if added_apps:
            storage.load_profiles(APP_FILE)
        if scenes is not None:
            prior_scenes = storage.load_scenes(SCENE_FILE)
        if embedded:
            saved = self._capture_selections(old_adapter)
        undo = []
        state = scene_res = None
        stage = "检查凭据引用"
        try:
            old_ids = {item["id"] for item in old_servers}
            new_ids = {item["id"] for item in servers}
            if len(new_ids) != len(servers) or retire in new_ids:
                raise ValueError
            if any(self.credentials.get(key) for key in new_ids - old_ids):
                raise AdapterError("凭据标识冲突。")
            if password:
                stage = "保存新凭据"
                key, value = password
                if key in old_ids:
                    raise AdapterError("凭据标识冲突。")
                undo.append(("新凭据", self._set_proxy_password, key, ""))
                self._set_proxy_password(key, value)
            if new_rules is not None:
                stage = "保存规则"
                undo.append(("规则文件", storage.ConfigSnapshot(storage.custom_rules_file_for(APP_FILE)).restore))
                storage.save_custom_rules(APP_FILE, new_rules)
                if storage.load_custom_rules(APP_FILE) != new_rules:
                    raise ValueError
                self.custom_rules = new_rules
            if nettest is not None:
                stage = "保存测试站点"
                undo.append(("测速偏好", storage.ConfigSnapshot(storage.nettest_file_for(APP_FILE)).restore))
                storage.save_nettest_prefs(APP_FILE, nettest)
                if storage.load_nettest_prefs(APP_FILE) != nettest:
                    raise ValueError
            if settings:
                stage = "保存内核设置"
                self.embedded_options = {**self.embedded_options, **settings}
                if not embedded:
                    undo.append(("设置文件", storage.ConfigSnapshot(storage.settings_file_for(APP_FILE)).restore))
                    self._write_embedded_options(self.embedded_options)
                    checked = self._load_embedded_options()
                    if any(checked[k] != v for k, v in settings.items()):
                        raise ValueError
            if direct and (servers_changed or added_apps):
                stage = "更新本机转发"
                with old_adapter._lock:
                    active = old_adapter.current_selections()
                    history = dict(old_adapter._runtime)
                undo.append(("本机转发", self._restore_direct_runtime, old_servers, active, history))
                if servers_changed:
                    old_adapter.update_servers(servers, selections)
                for app, spec in added_apps:
                    undo.append(("应用监听", old_adapter.remove_profile, app))
                    if spec.get("system"):
                        old_adapter.add_system_profile(spec)
                    else:
                        old_adapter.add_profile(app, spec)
                selections = old_adapter.current_selections()
                old_panel.invalidate_routing()
            if write_servers:
                stage = "保存手动服务器"
                undo.append(("服务器文件", storage.ConfigSnapshot(storage.direct_file_for(APP_FILE)).restore))
                storage.save_direct_config(APP_FILE, servers, selections)
                if storage.load_direct_config(APP_FILE) != (servers, selections):
                    raise ValueError
            if added_apps:
                stage = "保存应用"
                undo.append(("应用文件", storage.ConfigSnapshot(APP_FILE).restore))
                self.write_profiles(profiles)
                if not APP_FILE.is_file() or storage.load_profiles(APP_FILE).keys() != profiles.keys():
                    raise ValueError
            if embedded:
                stage = "重载内核"
                undo.append(("设置文件", storage.ConfigSnapshot(storage.settings_file_for(APP_FILE)).restore))
                undo.append(("内核与选路", self._restore_proxy_runtime, saved))
                state = self._reload_embedded(profiles=profiles, servers=servers)
                if self.embedded_save_error:
                    stage = "保存内核设置"
                    raise AdapterError(self.embedded_save_error)
            elif added_apps and not direct:
                stage = "加载应用"
                adapter = self._backup_adapter(profiles)
                undo.append(("新连接", self._close_adapter, adapter))
                panel = Panel(adapter, mock=isinstance(adapter, MockAdapter))
                state = panel.state()
                self.stop_watch_stream()
                self.adapter, self.panel = adapter, panel
            if changed:
                self.profiles, self.direct_servers, self.direct_selections = profiles, servers, selections
                self._config_gen += 1
            stage = "回读状态"
            if state is None and (direct or scenes is not None):
                state = self.panel.state()
                if direct and scenes is None:
                    state = self._decorate_state(state)
            result = self.direct_server_list()
            if retire:
                stage = "清理旧凭据"
                previous = self.credentials.get(retire)
                if previous:
                    undo.append(("原凭据", self._set_proxy_password, retire, previous))
                self._set_proxy_password(retire, "")
            if scenes is not None:
                stage = "合并情景"
                scene_res = storage.import_scenes(SCENE_FILE, {
                    "format": SCENE_BACKUP_FORMAT, "version": 1, "scenes": scenes,
                })
        except Exception:
            self.profiles, self.direct_servers, self.direct_selections = old_profiles, old_servers, old_selections
            self.custom_rules = old_rules
            self.embedded_options = copy.deepcopy(old_options)
            if not embedded:
                self.adapter, self.panel = old_adapter, old_panel
            self._config_gen += 1
            restored, uncertain = ["内存配置"], []
            for label, restore, *args in reversed(undo):
                # An unrecovered file or live listener can still reference the staged key.
                if label == "新凭据" and {"服务器文件", "本机转发"}.intersection(uncertain):
                    uncertain.append("新凭据引用（已保留）")
                    continue
                try:
                    restore(*args)
                    restored.append(label)
                except Exception:
                    uncertain.append(label)
            self.embedded_options = old_options
            self.embedded_save_error = old_save_error
            if scenes is not None:
                try:
                    if storage.load_scenes(SCENE_FILE) != prior_scenes:
                        raise ValueError
                    restored.append("情景")
                except Exception:
                    uncertain.append("情景")
            confirmed = [key for key in dict.fromkeys(restored) if key not in uncertain]
            message = f"{stage}失败。已恢复或未更改：" + "、".join(confirmed) + "。"
            if uncertain:
                message += "未确认恢复，请核对：" + "、".join(dict.fromkeys(uncertain)) + "。"
            raise AdapterError(message) from None
        if added_apps and not direct and not embedded:
            self._close_adapter(old_adapter)
        return result, state, scene_res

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
        password = retire = None
        if command == "add":
            if len(servers) >= 64:
                raise ValueError("最多配置 64 个直连代理服务器。")
            srv = clean_server({**body, "id": None})
            if any(s["name"] == srv["name"] for s in servers):
                raise ValueError("已有同名的代理服务器。")
            pwd = body.get("password", "")
            if not isinstance(pwd, str):
                raise ValueError("密码格式无效。")
            if pwd:
                password = (srv["id"], pwd)
            servers.append(srv)
        elif command in ("delete", "update", "bypass"):
            if command == "delete":
                _require_confirm(body, "请先确认删除代理服务器。")
            sid = body.get("id")
            idx = next((i for i, s in enumerate(servers) if s["id"] == sid), None)
            if idx is None:
                raise ValueError("该代理服务器已不存在。")
            if command == "delete":
                servers.pop(idx)
                retire = sid
            elif command == "bypass":
                if body.get("expected") != servers[idx]["bypass"]:
                    raise ValueError("服务器白名单已变化，请重新打开编辑。")
                servers[idx] = clean_server({**servers[idx], "bypass": body.get("bypass")}, existing_id=sid)
            else:
                old_name = servers[idx]["name"]
                srv = clean_server(body, existing_id=sid)
                if any(i != idx and s["name"] == srv["name"] for i, s in enumerate(servers)):
                    raise ValueError("已有同名的代理服务器。")
                clear = body.get("clearPassword") is True
                pwd = "" if clear else body.get("password", "")
                if not isinstance(pwd, str):
                    raise ValueError("密码格式无效。")
                if clear or pwd:
                    # Never overwrite a key still used by the previous runtime.
                    srv["id"] = "srv:" + secrets.token_hex(8)
                    retire = sid
                    if pwd:
                        password = (srv["id"], pwd)
                servers[idx] = srv
                if old_name != srv["name"]:
                    selections = {app: (srv["name"] if val == old_name else val)
                                  for app, val in selections.items()}
        else:
            raise ValueError("无效的代理服务器操作。")

        if command == "delete" or (command == "update" and old_name != srv["name"]):
            self._check_source_impact(body, self.direct_servers[idx], manual=True)
            if command == "delete":
                removed = self.direct_servers[idx]["name"]
                selections = {app: "REJECT" if node == removed else node for app, node in selections.items()}
        result, state, _ = self._commit_proxy_changes(
            self.profiles, servers, selections, password=password, retire=retire)
        return {**result, "state": state} if state is not None else result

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
        if previous.get("extraPaths"):
            extra = list(previous["extraPaths"])
            item = {**item, "extraPaths": extra, "paths": list(dict.fromkeys([*item["paths"], *extra]))}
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
        self._validate_rule_targets(profiles=profiles)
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
            state = self._save_and_reload("profiles", profiles, self.write_profiles)
            return {"profiles": self.profile_list(), "state": state}
        if isinstance(old_adapter, _OfflineAdapter):
            adapter = _OfflineAdapter(profiles)
            panel = Panel(adapter)
        elif self.panel.mock:
            adapter = MockAdapter(profiles, new_groups)
            if isinstance(old_adapter, MockAdapter):
                adapter.mode = old_adapter.mode
                adapter.tun_enabled = old_adapter.tun_enabled
                adapter.traffic_totals = old_adapter.traffic_totals.copy()
                if command != "remove":
                    adapter.connections = list(old_adapter.connections)
                adapter.proxies["GLOBAL"]["now"] = old_adapter.proxies["GLOBAL"]["now"]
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
            can_disconnect = self.embedded_active or isinstance(self.adapter, RealAdapter)
            self._state_request += 1
            request = self._state_request
        try:
            state = panel.state()
            error = ""
        except (AdapterError, OSError, ValueError) as exc:
            if not can_disconnect:
                raise
            error = str(exc) or "无法读取内核快照。"
            state = {}
        with self.lock:
            if panel is not self.panel:
                raise ValueError("内核已切换，请重新读取状态。")
            if request < self._state_applied:
                raise ValueError("已有更新的内核快照，请重新读取状态。")
            self._state_applied = request
            was_lost = bool(self._snapshot_error)
            self._snapshot_error = error
            result = self._decorate_state(state)
            if result["embedded"]["runtimeState"] == "disconnected":
                # Process exit can race a successful final snapshot. Don't serve its data.
                self._snapshot_error = result["embedded"]["bootError"]
                if not was_lost:
                    self.stop_watch_stream()
                    self._preview_context = None
                    panel.lose_source()
                    result["trafficSource"] = panel.traffic_source
            return result

    def embedded_status(self):
        port = self.embedded_options["mixedPort"]
        tun = self.embedded_options["tunEnabled"]
        health = (dict(runner="none", process="exited", control=False, listening=False,
                       actualPort=None, actualTun=None, healthy=False)
                  if self.panel.mock is True else self.embedded.health(port, tun))
        return {
            **health, "managed": self.embedded_active, "expectedRunner": self.embedded_runner,
            "mixedPort": port, "tunEnabled": tun, "source": self.panel.traffic_source,
            "generation": self._config_gen,
            "healthy": (self.embedded_active and health["healthy"]
                        and health["runner"] == self.embedded_runner and not self.embedded_boot_error),
            "canRecover": self.embedded_active and health["process"] != "unknown",
        }

    def _api_embedded_recover(self, body):
        _require_confirm(body, "请先确认恢复内置内核。")
        current = self.embedded_status()
        if body.get("expected") != current:
            raise ValueError("接入方式或内核状态已变化，请重新检查。")
        if not current["canRecover"]:
            raise ValueError("无法确认内核归属或进程状态，已暂停恢复。")
        return self._start_embedded(prefer_service=self.embedded_runner == "service", recovering=True)

    def subscription_list(self):
        providers = {}
        if any(sub["enabled"] for sub in self.subscriptions):
            try:
                providers = {p["name"]: p for p in self._get_proxy_providers() if p["remote"]}
            except AdapterError:
                # Listing saved subscriptions must still work if Mihomo has no provider data.
                pass
        items = []
        for sub in self.subscriptions:
            provider = providers.get(sub["name"], {}) if sub["enabled"] else {}
            items.append({**sub, "subscriptionInfo": provider.get("subscriptionInfo"),
                          "updatedAt": provider.get("updatedAt"),
                          "nodeCount": provider.get("nodeCount", provider.get("count"))})
        return {
            "subscriptions": items,
            "mock": self.panel.mock,
            "embedded": self._embedded_summary(),
        }

    def _refresh_impact(self, body, subscriptions):
        """Summarize all selected sources under one lock and bind one confirmation to the batch."""
        lines = []
        scenes = self.saved_scenes()
        for sub in subscriptions:
            items, presets, unknown = self._check_source_impact(body, sub, scenes=scenes)
            if not items and not presets:
                continue
            lines.append("「" + sub["name"] + "」" + (" · 按本地记录估算" if unknown else ""))
            for label, node in items:
                if node == source_fallback(sub["id"]):
                    node = "限定备用 · " + sub["name"]
                else:
                    node = node.removesuffix("〔" + sub["id"] + "〕")
                lines.append(f"{label} → {node}")
            if presets:
                lines.append("预设 · " + "、".join(presets))
        if body["action"] == "impact":
            return {"lines": lines or ["未找到引用此来源的已保存线路或预设。"]}
        token = body.get("impactToken")
        if not lines and token is None:
            return
        key = routing_backup.digest([self._config_gen, self.panel.traffic_source, subscriptions, lines,
                                     scenes, self.embedded_options["selections"],
                                     {k: v for k, v in body.items() if k != "impactToken"}])
        if token is not None:
            pending, self._pending_impact = self._pending_impact, None
            if not pending or pending[:2] != (token, key) or time.monotonic() >= pending[2]:
                raise ValueError("选路或配置已变化，请重新检查影响范围。")
            return
        token = secrets.token_urlsafe(24)
        self._pending_impact = (token, key, time.monotonic() + 90)
        raise RouteImpact("\n".join(["刷新可能改变以下线路，尚未下载订阅。", *lines,
                                    "固定节点消失后将阻断。限定备用只在所选订阅内切换。预设保持原样。"]), token)

    def _refresh_subscriptions(self, body):
        with self.lock:
            sid = body.get("id")
            items = [s for s in self.subscriptions if s["enabled"] and ("id" not in body or sid == s["id"])]
            if "id" in body and not items:
                raise ValueError("订阅不存在或已停用，请刷新后重试。")
            adapter, generation = self.adapter, self._config_gen
            panel = self.panel
            if ((self.embedded_active or self.panel.mock) and "source" in body
                    and body["source"] != panel.traffic_source):
                raise ValueError("内核已切换，请刷新订阅列表。")
            if body.get("action") == "impact":
                return self._refresh_impact(body, items)
            if self.embedded_active or self.panel.mock:
                self._refresh_impact(body, items)
            if self.panel.mock and isinstance(adapter, MockAdapter):
                if items:
                    panel.invalidate_routing()
                self._mock_subscription_updates.update({s["id"]: _checked_at() for s in items})
                return {**self.subscription_list(), "refreshed": [s["id"] for s in items], "failed": []}
            if self._disconnected():
                raise ValueError("内核已失联，请先恢复内核再刷新订阅。")
            if not isinstance(adapter, RealAdapter):
                raise ValueError("请先连接 Mihomo 内核。")
            if not self.embedded_active and (body.get("confirm") is not True
                                             or body.get("source") != self.panel.traffic_source):
                raise ValueError("请刷新并确认当前外部内核的同名订阅来源。")
        # Provider updates can be slow. Do not block state/traffic requests on the server lock.
        refreshed, failed = [], []
        if items:
            with panel.updating_sources():
                for sub in items:
                    with self.lock:
                        if generation != self._config_gen or adapter is not self.adapter:
                            raise ValueError("订阅或内核已变化，请刷新列表。")
                    try:
                        adapter.refresh_proxy_provider(sub["name"])
                        refreshed.append(sub["id"])
                    except AdapterError:
                        failed.append(sub["id"])
        with self.lock:
            if generation != self._config_gen or adapter is not self.adapter:
                raise ValueError("订阅或内核已变化，请刷新列表。")
            return {**self.subscription_list(), "refreshed": refreshed, "failed": failed}

    def manage_subscriptions(self, body):
        if body.get("action") in ("refresh", "impact"):
            return self._refresh_subscriptions(body)
        with self.lock:
            return self._edit_subscriptions(body)

    def _save_and_reload(self, field, items, save):
        # Called under self.lock. A failed controller read can follow a successful
        # hot reload, so restore the previous runtime as well as the saved list.
        previous = getattr(self, field)
        options, warning = copy.deepcopy(self.embedded_options), self.embedded_save_error
        settings_file = storage.settings_file_for(APP_FILE)
        target = {"profiles": APP_FILE, "subscriptions": storage.subscriptions_file_for(APP_FILE),
                  "custom_rules": storage.custom_rules_file_for(APP_FILE), "embedded_options": settings_file}[field]
        before = [storage.ConfigSnapshot(target)]
        saved = None
        if self.embedded_active:
            storage.load_panel_settings(APP_FILE)
            if target != settings_file:
                before.append(storage.ConfigSnapshot(settings_file))
            saved = self._capture_selections(self.adapter)
        reloading = False
        try:
            save(items)
            setattr(self, field, items)
            self._config_gen += 1
            if field == "embedded_options":
                self.embedded_save_error = ""
            if not self.embedded_active:
                return None
            reloading = True
            state = self._reload_embedded(restore=saved)
            if self.embedded_save_error:
                raise AdapterError("内核设置未能写入磁盘，已取消本次更改。")
            return state
        except Exception as exc:
            setattr(self, field, previous)
            self.embedded_options = copy.deepcopy(options)
            uncertain = []
            if reloading:
                try:
                    self._reload_embedded(restore=saved)
                except Exception:
                    uncertain.append("内核与选路")
            for snapshot in before:
                try:
                    snapshot.restore()
                except OSError:
                    uncertain.append(snapshot.path.name)
            self.embedded_options, self.embedded_save_error = options, warning
            if uncertain:
                raise AdapterError("更改失败，以下项目未确认恢复，请核对：" + "、".join(uncertain)) from exc
            raise

    def _check_source_impact(self, body, source, *, manual=False, scenes=None):
        """Recompute impact under the write lock before accepting a confirmation."""
        selections = self.embedded_options["selections"]
        direct = {}
        if manual and body["action"] == "delete":
            direct = (self.adapter.current_selections() if isinstance(self.adapter, DirectAdapter)
                      else self.direct_selections)
        if scenes is None:
            scenes = self.saved_scenes()
        targets = {source["name"]} if manual else set()
        unknown = False
        if not manual:
            try:
                provider = next((p for p in self.adapter.proxy_providers()
                                 if p["name"] == source["name"] and p.get("remote")), None) if (
                    body["action"] not in ("refresh", "impact") and self.embedded_active
                    and isinstance(self.adapter, RealAdapter)) else None
            except AdapterError:
                provider = None
            if provider and provider.get("nodeCount") is not None:
                targets.update(provider["nodes"])
            else:
                unknown = True
        fixed = {"DIRECT", "REJECT", *self.groups().values(), *(s["name"] for s in self.direct_servers)}

        def affected(name):
            if not manual:
                suffix = re.search(r"〔(sub:[0-9a-f]{8,32})〕(?:备用)?$", name)
                if suffix:
                    return suffix.group(1) == source["id"]
            return (name in targets or name in (AUTO_GROUP_NAME, FALLBACK_GROUP_NAME)
                    or (unknown and name not in fixed))

        labels = {app: spec.get("label", app) for app, spec in self.profiles.items()}
        labels.update({SYSTEM_ID: "默认出口", "GLOBAL": "全局出口"})
        items = [(app, node) for app, node in selections.items() if app in labels and affected(node)]
        items.extend((app, node) for app, node in direct.items() if app in labels and node in targets)
        presets = [scene["name"] for scene in scenes if any(affected(n) for n in scene["choices"].values())]
        if body["action"] in ("impact", "refresh"):
            return [(labels[app], node) for app, node in sorted(set(items))], presets, unknown
        token = body.get("impactToken")
        if not items and not presets and token is None:
            return
        # Bind the confirmation to this exact edit without retaining a URL or password.
        edit = json.dumps({k: v for k, v in body.items() if k != "impactToken"}, sort_keys=True)
        key = (self._config_gen, manual, source["id"], hashlib.sha256(edit.encode()).digest(),
               sorted(items), presets, unknown, routing_backup.digest(scenes), self.panel.traffic_source)
        if token is not None:
            pending, self._pending_impact = self._pending_impact, None
            if not pending or pending[:2] != (token, key) or time.monotonic() >= pending[2]:
                raise ValueError("选路或配置已变化，请重新检查影响范围。")
            return
        detail = [f"更改「{source['name']}」可能影响以下线路。"]
        if unknown:
            detail.append("当前无法核对来源，已列出可能受影响的选项。")
        detail.extend(f"{labels[app]} → {node}" for app, node in sorted(set(items)))
        if presets:
            detail.append("预设 · " + "、".join(presets))
        detail.append("固定线路缺失时将阻断，自动选择和故障转移可能更换节点。预设不会自动改写。")
        token = secrets.token_urlsafe(24)
        self._pending_impact = (token, key, time.monotonic() + 90)
        raise RouteImpact("\n".join(detail), token)

    def _edit_subscriptions(self, body):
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

        self._validate_rule_targets(subscriptions=items)
        if command != "add":
            previous = self.subscriptions[idx]
            removes_source = command == "delete" or not items[idx]["enabled"] or previous["url"] != items[idx]["url"]
            if previous["enabled"] and removes_source:
                self._check_source_impact(body, previous)
            elif "impactToken" in body:
                raise ValueError("订阅状态已变化，请重新检查。")
        state = self._save_and_reload("subscriptions", items, lambda data: storage.save_subscriptions(APP_FILE, data))
        if command in ("update", "delete"):
            self._mock_subscription_updates.pop(sid, None)
        result = self.subscription_list()
        if state is not None:
            result["state"] = state
        return result

    def _api_embedded_connect(self, body):
        if self._demo_session:
            raise ValueError("演示数据已隔离，请正常打开应用以启动内置内核。")
        if self.embedded_active and not self._embedded_summary()["active"]:
            raise ValueError("内核已失联，请先检查内核并使用恢复入口。")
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
        try:
            if not self.embedded.available:
                raise AdapterError("未找到内置 Mihomo，请检查应用包是否完整。")
            return self._start_embedded(options_override=opts, prefer_service=prefer_service)
        except (AdapterError, ValueError, OSError) as exc:
            if isinstance(self.adapter, _OfflineAdapter):
                self.embedded_boot_error = str(exc) or "无法启动内置 Mihomo。"
                raise AdapterError(_redact_log_line(self.embedded_boot_error)) from exc
            raise

    def _api_embedded_stop(self, body):
        _require_confirm(body, "请先确认停止内置 Mihomo 内核。")
        if "source" in body and body["source"] != self.panel.traffic_source:
            raise ValueError("当前接入方式已变化，请刷新后重试。")
        if not self.embedded_active:
            raise ValueError("当前未使用内置内核。")
        self._stop_embedded()
        self.stop_watch_stream()
        old_adapter = self.adapter
        self.adapter = _OfflineAdapter(self.profiles)
        self.panel = Panel(self.adapter)
        self._config_gen += 1
        self._close_adapter(old_adapter)
        return self._decorate_state(self.panel.state())

    def _lan_context(self, port):
        # A shared proxy can reach loopback destinations. Require the paired
        # desktop session so even tunneled clients cannot operate the panel.
        if not self.desktop_session:
            raise ValueError("仅已配对的桌面应用可开启局域网共享。")
        if (self._demo_session or not self.embedded_active or self._disconnected()
                or self.embedded_runner not in ("user", "service") or type(port) is not int
                or port != self.embedded_options["mixedPort"]):
            raise ValueError("请先启动内置内核并保存端口，再单独开启共享。")
        return (self._config_gen, self.panel.traffic_source, self.embedded_runner, port,
                self.embedded.lan_identity(self.embedded_runner, port), current_lan())

    def _api_lan_preview(self, body):
        self._lan_preview = None
        context = self._lan_context(body.get("mixedPort"))
        network = context[-1]
        cidr = str(network.trusted(body.get("lanCidr", "")))
        token = secrets.token_urlsafe(24)
        self._lan_preview = (token, time.monotonic() + 60, context, cidr, time.time() + 60)
        return {"token": token, "interface": network.interface, "address": str(network.address.ip),
                "port": body["mixedPort"], "cidr": cidr}

    def _enable_lan(self, body):
        pending, self._lan_preview = self._lan_preview, None
        if (not pending or body.get("confirmLan") is not True or body.get("lanToken") != pending[0]
                or body.get("lanCidr") != pending[3] or time.monotonic() >= pending[1]
                or set(body) != {"allowLan", "mixedPort", "lanToken", "lanCidr", "confirmLan"}):
            raise ValueError("请单独预览可信来源范围，并明确确认本次共享。")
        context = self._lan_context(body["mixedPort"])
        if context != pending[2] or time.monotonic() >= pending[1] or time.time() >= pending[4]:
            raise ValueError("网络、端口或内核已变化，请重新确认共享。")
        _, _, runner, port, identity, network = context
        self._close_lan()
        try:
            try:
                self._lan_share = LanShare(network, pending[3], port,
                                           lambda: self.embedded.lan_identity(runner, port) == identity)
            except OSError:
                raise ValueError("无法在选定接口监听该端口，请检查端口占用或重新确认网络。") from None
            state = self._decorate_state(self.panel.state())
            if not state["embedded"]["allowLan"]:
                raise ValueError("未能确认局域网共享，已关闭。")
            return state
        except Exception:
            self._close_lan()
            raise

    def _api_embedded_settings(self, body):
        if "allowLan" in body:
            if type(body["allowLan"]) is not bool:
                raise ValueError("请选择是否允许共享。")
            if body["allowLan"]:
                return self._enable_lan(body)
            self._close_lan()
            if len(body) == 1:
                return self._decorate_state(self.panel.state())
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
        if "lanDirect" in body:
            opts["lanDirect"] = bool(body["lanDirect"])
        if "chinaDirect" in body:
            opts["chinaDirect"] = bool(body["chinaDirect"])
        state = self._save_and_reload("embedded_options", opts, self._write_embedded_options)
        return state if state is not None else self._decorate_state(self.panel.state())

    def custom_rule_list(self):
        targets, dedicated = custom_rule_targets(self.profiles, self.subscriptions, self.direct_servers)
        scopes = []
        for app, spec in self.profiles.items():
            if app == SYSTEM_ID or spec.get("system"):
                continue
            scope = {"id": app, "label": spec.get("label") or app, "paths": [], "group": spec.get("group")}
            try:
                scope["paths"] = list(exception_paths(app, self.profiles))
            except ValueError as exc:
                scope["reason"] = str(exc)
            scopes.append(scope)
        result = {"rules": [dict(r) for r in self.custom_rules], "targets": targets, "scopes": scopes,
                  "lanDirect": bool(self.embedded_options.get("lanDirect", True)),
                  "chinaDirect": bool(self.embedded_options.get("chinaDirect", True))}
        result["revision"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        conflicts = [r for r in self.custom_rules if r["policy"] != "PROXY" and r["policy"] in dedicated]
        if conflicts:
            preview = json.dumps([targets["defaultGroup"], conflicts], sort_keys=True).encode()
            result["repair"] = {"ids": [r["id"] for r in conflicts], "token": hashlib.sha256(preview).hexdigest()}
        return result

    def _validate_rule_targets(self, *, rule=None, profiles=None, subscriptions=None, servers=None):
        # A disabled subscription's remembered target must not resolve to a new local proxy.
        for srv in servers or ():
            check_local_name(srv["name"])
        for spec in (profiles or {}).values():
            check_local_name(spec["group"])
        # Validate before any writes, including backup merges while the engine is stopped.
        # A previously saved bundle may acquire an unsupported helper after
        # an update. Keep its known paths usable, but flag new imports upfront.
        for app, spec in (profiles or {}).items():
            unsupported = spec.get("unsafeHelpers")
            if unsupported and unsupported != self.profiles.get(app, {}).get("unsafeHelpers"):
                raise ValueError(f"Helper 路径无法安全写入分流规则，请检查逗号、首尾空格或控制字符：{unsupported[0]!r}")
        if rule is None and not self.custom_rules:
            return
        targets, dedicated = custom_rule_targets(
            self.profiles if profiles is None else profiles,
            self.subscriptions if subscriptions is None else subscriptions,
            self.direct_servers if servers is None else servers,
        )
        for item in [rule] if rule is not None else self.custom_rules:
            if rule is not None or item.get("enabled", True):
                if "scope" in item:
                    exception_paths(item["scope"], self.profiles if profiles is None else profiles)
                    exception_entry(item)
                resolve_rule_policy(item, targets, dedicated)

    def manage_custom_rules(self, body):
        command = body.get("action")
        items = [dict(r) for r in self.custom_rules]
        idx = next((i for i, r in enumerate(items) if r["id"] == body.get("id")), None)
        if command in ("edit", "move", "toggle", "delete") and idx is None:
            raise ValueError("该规则已不存在。")
        # Preserve the original unscoped add/toggle/delete API for older clients.
        scoped = "scope" in body or (idx is not None and "scope" in items[idx])
        if scoped or command in ("edit", "move", "undo") or "revision" in body:
            _require_confirm(body, "请先确认规则变更预览。")
            if body.get("revision") != self.custom_rule_list()["revision"]:
                raise ValueError("规则或应用路径已变化，请重新打开规则管理并确认预览。")
        previous = self.custom_rules
        if command == "undo":
            undo = getattr(self, "_rule_undo", None)
            if not undo or undo[:2] != (body.get("undoToken"), body["revision"]):
                raise ValueError("撤销预览已失效，请刷新规则。")
            items = [dict(r) for r in undo[2]]
            for item in items:
                if item["enabled"]:
                    self._validate_rule_targets(rule=item)
        elif command == "repair":
            _require_confirm(body, "请先确认将冲突规则改为系统默认策略。")
            repair = self.custom_rule_list().get("repair")
            if not repair or body.get("token") != repair["token"]:
                raise ValueError("规则或系统默认组已变化，请重新打开规则管理并确认预览。")
            for item in items:
                if item["id"] in repair["ids"]:
                    item["policy"] = "PROXY"
        elif command in ("add", "edit"):
            if command == "add" and len(items) >= 200:
                raise ValueError("最多保存 200 条自定义分流规则。")
            if not isinstance(body.get("policy"), str) or not body["policy"].strip():
                raise InvalidRulePolicy("请选择有效的分流策略。")
            existing = items[idx] if command == "edit" else None
            rule = storage.clean_custom_rule(body, existing_id=existing and existing["id"])
            if existing:
                if rule.get("scope") != existing.get("scope"):
                    raise ValueError("编辑不能改变规则的作用范围。")
                rule["enabled"] = existing["enabled"]
            self._validate_rule_targets(rule=rule)
            if any(r["id"] != rule["id"] and r.get("scope") == rule.get("scope")
                   and r["type"] == rule["type"] and r["payload"].casefold() == rule["payload"].casefold()
                   for r in items):
                raise ValueError("已存在相同的自定义规则。")
            if existing:
                items[idx] = rule
            else:
                items.insert(0, rule)
        elif command == "move":
            order = [i for i, r in enumerate(items) if r.get("scope") == items[idx].get("scope")]
            delta = body.get("delta")
            if type(delta) is not int or delta not in (-1, 1) or not 0 <= order.index(idx) + delta < len(order):
                raise ValueError("只能在相同作用范围内上移或下移一条。")
            other = order[order.index(idx) + delta]
            items[idx], items[other] = items[other], items[idx]
        elif command == "toggle":
            items[idx]["enabled"] = not bool(items[idx].get("enabled", True))
            if items[idx]["enabled"]:
                self._validate_rule_targets(rule=items[idx])
        elif command == "delete":
            _require_confirm(body, "请先确认删除该规则。")
            items.pop(idx)
        else:
            raise ValueError("无效的规则操作。")
        state = self._save_and_reload("custom_rules", items, lambda data: storage.save_custom_rules(APP_FILE, data))
        result = self.custom_rule_list()
        self._rule_undo = None
        if command not in ("undo", "repair"):
            result["undoToken"] = secrets.token_hex(16)
            self._rule_undo = (result["undoToken"], result["revision"], previous)
        if state is not None:
            result["state"] = state
        return result

    def _get_kernel_logs(self):
        with self.lock:
            is_mock = self.panel.mock
            embedded_active = self.embedded_active
        if embedded_active:
            logs = self.embedded.get_logs(200)
            return {**logs, "lines": [_redact_log_line(line) for line in logs["lines"]]}
        if is_mock:
            return {
                "source": "mock",
                "lines": [
                    "level=info msg=\"[模拟模式] 内置 Mihomo 尚未启动，当前展示模拟日志\"",
                    "level=info msg=\"请正常打开应用以查看真实内核运行日志\"",
                ],
            }
        return {"source": "none" if isinstance(self.adapter, _OfflineAdapter) else "external",
                "lines": ["当前未运行内置内核，实时内核日志仅在内置内核模式提供。"]}

    def _get_traffic(self):
        with self.lock:
            panel = self.panel
            if self._disconnected():
                return {"source": panel.traffic_source, "upload": None, "download": None, "active": 0}
        return panel.traffic_summary()

    def _get_connections(self):
        with self.lock:
            panel = self.panel
        return panel.inspect_connections()

    def _get_proxy_providers(self):
        with self.lock:
            adapter = self.adapter
            if self._disconnected():
                return []
            if self.panel.mock and isinstance(adapter, MockAdapter):
                base = adapter.proxy_providers()[0]
                names = {base["name"]: base["updatedAt"]}
                for sub in self.subscriptions:
                    if sub["enabled"]:
                        names[sub["name"]] = self._mock_subscription_updates.get(sub["id"], base["updatedAt"])
                return [{**base, "name": name, "updatedAt": updated, "nodeCount": base["count"],
                         "subscriptionInfo": {"upload": 3 << 30, "download": 42 << 30,
                                              "total": 200 << 30, "expire": 1893456000}}
                        for name, updated in names.items()]
        return adapter.proxy_providers() if isinstance(adapter, RealAdapter) else []

    def _get_rules(self):
        with self.lock:
            panel = self.panel
        return panel.inspect_rules()

    # --- POST API handlers ---

    def _nettest_panel(self):
        with self.lock:
            panel = self.panel
            if panel.mock and isinstance(panel.adapter, MockAdapter):
                return panel, True
            if not isinstance(panel.adapter, RealAdapter):
                raise AdapterError("网络测试需要已连接的 Mihomo 内核。")
            if self._disconnected() or (self.embedded_active and not self._embedded_summary()["active"]):
                raise AdapterError("内核已失联，请先恢复内核。")
            return panel, False

    def _nettest_channel(self, body):
        channel = body.get("channel", "system")
        node = body.get("node", "")
        if not isinstance(channel, str) or not channel.strip() or not channel.isprintable():
            raise NetTestInputError("请选择有效的测试通道。")
        if not isinstance(node, str) or len(node) > 250 or (node and not node.isprintable()):
            raise NetTestInputError("请选择有效的测试节点。")
        panel, mock = self._nettest_panel()
        state = panel.state()
        kernel = state.get("kernel") or {}
        system = channel in ("system", SYSTEM_ID)
        row = next((r for r in state["apps"] if (system and r["system"]) or r["app"] == channel), None)
        if not row:
            row = next((r for r in state["apps"] if r["group"] == channel), {})
        groups = {r["name"]: r.get("current") for r in state["resources"] if r["group"]}
        if not mock and (not system or node):
            raise NetTestInputError("面板仅能探测混合端口。请在应用分流中查看该进程的新连接。")
        if not system and not row and channel not in groups:
            raise NetTestInputError("该测试通道已不存在，请刷新应用或策略组。")
        expected = row.get("selected") or groups.get(row.get("group", channel))
        if system and not expected:
            expected = groups.get(row.get("group") or DEFAULT_FALLBACK_GROUP)
            if mock and not expected:
                target = next((r["proxy"] for r in panel.inspect_rules()["items"]
                               if r["type"].lower() == "match" and not r["disabled"]), "DIRECT")
                expected = groups.get(target) or target
        if kernel.get("mode") == "global":
            expected = (kernel.get("globalProxy") or {}).get("selected")
        elif kernel.get("mode") == "direct" and not state.get("direct"):
            expected = "DIRECT"
        expected = node or expected or ""
        conflict = row.get("status") == "不一致"
        evidence = row.get("evidence") or {}
        rule = evidence.get("preemptedBy") or (row.get("check") or {}).get("preemptedBy") or {}
        rule_text = ", ".join(filter(None, (rule.get("rule") or evidence.get("rule"),
                                           rule.get("payload") or evidence.get("rulePayload"), rule.get("proxy"))))
        # A real mixed-port request originates in the panel. Only the app's own connection
        # evidence can supply an observed node; never label a selected node as measured.
        actual = (row.get("node") or "") if mock else ""
        if not mock:
            conflict = False
        if mock and not conflict:
            actual = expected
            seen = set()
            while groups.get(actual) and actual not in seen:
                seen.add(actual)
                actual = groups[actual]
        info = dict(mock=mock, channel=channel, channelLabel=row.get("label") or ("系统默认" if system else channel),
                    expectedNode=expected, actualNode=actual, conflict=conflict,
                    conflictRule=rule_text if conflict else "", probeScope="simulation" if mock else "mixedPort")
        return info, self._nettest_port(kernel, mock)

    @staticmethod
    def _nettest_port(kernel, mock):
        if mock:
            return None
        port = kernel.get("mixedPort") or kernel.get("httpPort")
        if type(port) is not int or not 1 <= port <= 65535:
            raise AdapterError("内核未提供可用的本机混合端口或 HTTP 代理端口。")
        return port

    def _api_nettest_prefs(self, body):
        try:
            return storage.save_nettest_prefs(APP_FILE, body)
        except ValueError as exc:
            raise NetTestInputError(str(exc)) from None
        except OSError:
            raise ValueError("无法保存网络测试偏好，请检查目录权限。") from None

    def _api_nettest_ip(self, body):
        automatic = _automatic_probe(body)
        info, port = self._nettest_channel(body)
        return _geo_result(info, port, automatic=automatic)

    def _api_nettest_lookup(self, body):
        automatic = _automatic_probe(body)
        raw = body.get("ip")
        try:
            if not isinstance(raw, str) or "%" in raw:
                raise ValueError
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise NetTestInputError("请输入有效的 IPv4 或 IPv6 地址。") from None
        ip = str(address)
        panel, mock = self._nettest_panel()
        # Only designated documentation addresses have offline fixtures. Never query them online.
        if not _public_address(address) and not (mock and ip in _MOCK_IPS):
            return dict(ok=True, mock=mock, ip=ip, isPrivate=True, country="局域网 / 保留地址", countryCode="LOCAL",
                        region="", city="", isp="", asn="", timezone="", lat=None, lon=None, checkedAt=_checked_at())
        port = None if mock else self._nettest_port(panel.state()["kernel"], False)
        return _geo_result({"mock": mock, "isPrivate": False}, port, ip, automatic)

    def _api_nettest_sites(self, body):
        automatic = _automatic_probe(body)
        raw = body.get("sites", _DEFAULT_SITES)
        if not isinstance(raw, list) or not 1 <= len(raw) <= 12:
            raise NetTestInputError("每次请选择 1 至 12 个站点。")
        sites = [_parse_site(item) for item in raw]
        info, port = self._nettest_channel(body)
        if info["mock"]:
            items = []
            baseline = {"DIRECT": 12, "B": 45, "C": 72, "A": 145}.get(info["actualNode"], 80)
            for site in sites:
                seed = zlib.crc32((info["channel"] + "|" + info["actualNode"] + "|" + site.item["url"]).encode())
                if info["actualNode"] in ("REJECT", "REJECT-DROP"):
                    items.append(_site_failure(site, "模拟策略已拒绝连接。"))
                else:
                    items.append({**site.item, "ok": True, "latencyMs": baseline + seed % 61,
                                  "statusCode": 200, "reachable": True, "stage": "http", "checkedAt": _checked_at()})
        else:
            items = _probe_sites(sites, port, automatic)
        return {**info, "ok": True, "items": items, "checkedAt": _checked_at()}

    def _api_discover_apps(self, _body):
        items = discover()
        # Permit only locally discovered IDs. Never accept a bundle path from the URL.
        with self.lock:
            self._discovered_bundles = {item["id"]: item["bundle"] for item in items}
        return items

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
        pending, self._pending_backup = getattr(self, "_pending_backup", None), None
        if (not pending or body.get("token") != pending[0] or set(body) != {"token", "confirm"}
                or time.monotonic() >= pending[2]):
            raise ValueError("请先预览备份并在 90 秒内确认。")
        parsed, plan, key = self._restore_plan(pending[3])
        if key != pending[1] or time.monotonic() >= pending[2]:
            raise ValueError("配置或路径已变化，请重新预览备份。")
        return self._merge_backup(parsed, plan)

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
        if "source" in body and body["source"] != self.panel.traffic_source:
            raise ValueError("内核来源已变化，请重新核对预设。")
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
        if body.get("source") != self.panel.traffic_source:
            raise ValueError("内核来源已变化，请刷新后重新观察。")
        active = body.get("active")
        if not isinstance(active, bool):
            raise ValueError("无效的观察状态参数。")
        if active:
            if self._disconnected():
                raise ValueError("内核已失联，请先恢复再观察。")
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
        with self.lock:
            if panel is not self.panel:
                raise ValueError("接入方式已变化，请重新确认代理模式。")
            self.stop_watch_stream()
            state = panel.switch_proxy_mode(mode, expected)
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
        with self.lock:
            if panel is not self.panel:
                raise ValueError("接入方式已变化，请重新选择全局出口。")
            state = panel.switch_global_proxy(node, expected)
            if self.embedded_active:
                self.embedded_options["selections"]["GLOBAL"] = node
                self._save_embedded_options()
            return self._decorate_state(state)

    def _api_tun(self, body):
        _require_confirm(body, "请先确认切换 TUN。")
        enabled, expected = body.get("enabled"), body.get("expected")
        if type(enabled) is not bool or type(expected) is not bool or enabled == expected:
            raise ValueError("请重新选择 TUN 状态。")
        with self.lock:
            panel = self.panel
            adapter = self.adapter
            is_embedded = self.embedded_active
            runner = self.embedded_runner
            if (body.get("source") != panel.traffic_source
                    or not isinstance(adapter, (RealAdapter, MockAdapter))):
                raise ValueError("请刷新当前内核并重新确认 TUN 状态。")
            if is_embedded:
                cfg = adapter._request("/configs", timeout=1.5)
                tun = cfg.get("tun") if isinstance(cfg, dict) else None
                if not isinstance(tun, dict) or tun.get("enable") is not expected:
                    raise ValueError("内核 TUN 状态已变化，请刷新后重试。")
                runtime = self.embedded.status()
                if (not runtime["active"] or runtime.get("runner") != runner
                        or expected is not self.embedded_options["tunEnabled"]
                        or (runtime.get("mixedPort") is not None
                            and cfg.get("mixed-port") != self.embedded_options["mixedPort"])):
                    raise ValueError("内核进程或配置已变化，请先在设置中检查内核。")
                svc = runtime["service"]
                use_service = enabled or runner == "service"
                if use_service:
                    if not svc.get("running"):
                        if runner == "service":
                            raise ValueError("无法确认服务进程状态，请先在设置中检查内核。")
                        raise ValueError("SERVICE_REQUIRED: 开启 TUN 需要先安装服务模式。")
                    if svc.get("outdated"):
                        raise ValueError("SERVICE_UPGRADE_REQUIRED: 系统服务版本过旧，请先更新服务模式以启用 TUN。")
                return self._start_embedded(options_override={"tunEnabled": enabled},
                                            prefer_service=use_service,
                                            required_runner="service" if use_service else "user")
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
        result = self.panel.close_old_connections(body.get("app"), body.get("connections"),
                                                  body.get("source"), body.get("operation"))
        result["state"] = self._decorate_state(result["state"])
        return result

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
            if self._disconnected():
                raise ValueError("内核已失联，请先恢复内核再刷新订阅。")
            sub = next((s for s in self.subscriptions if s["enabled"] and s["name"] == name), None)
            if sub and (self.embedded_active or self.panel.mock):
                self._refresh_impact({**body, "action": "refresh"}, [sub])
            if self.panel.mock and isinstance(adapter, MockAdapter):
                if sub:
                    self._mock_subscription_updates[sub["id"]] = _checked_at()
                    panel.invalidate_routing()
                    return panel.state()
        with panel.updating_sources():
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
        if not self._demo_session:
            raise ValueError("请用 --demo 单独启动演示，日常配置不会用于模拟。")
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
        if isinstance(self.adapter, RealAdapter) and self._disconnected():
            raise ValueError("内核已失联，请先恢复再预览。")
        choices = body.get("choices")
        if not isinstance(choices, dict) or not all(isinstance(v, str) for v in choices.values()):
            raise ValueError("请选择每个 App 的目标策略。")
        if "source" in body and body["source"] != self.panel.traffic_source:
            raise ValueError("内核来源已变化，请刷新并重新预览。")
        scene = body.get("scene")
        if scene is not None and (not isinstance(scene, dict) or scene.get("choices") != choices
                                  or scene not in self.saved_scenes()):
            raise ValueError("预设方案已变化，请刷新并重新预览。")
        preview = self.panel.preview(choices, close_old=body.get("closeOld", False))
        self._preview_context = (preview["token"], self._config_gen, copy.deepcopy(scene))
        return preview

    def _api_apply(self, body):
        _require_confirm(body)
        token = body.get("token")
        if not isinstance(token, str) or not token:
            raise ValueError("请先预览变更。")
        context = getattr(self, "_preview_context", None)
        if context and context[0] == token:
            _, generation, scene = context
            if generation != self._config_gen or (scene is not None and scene not in self.saved_scenes()):
                with self.panel.lock:
                    if self.panel.pending and self.panel.pending.token == token:
                        self.panel.pending = None
                raise ValueError("预设方案或来源已变化，请刷新并重新预览。")
        state = self.panel.apply(token, close_old=body.get("closeOld"))
        if isinstance(self.adapter, DirectAdapter):
            self.direct_selections = self.adapter.current_selections()
            self.save_direct_config()
        elif self.embedded_active:
            self._persist_selections_from_changes(state["undoChanges"], "from")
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
            self._persist_selections_from_changes(expected, "to")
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
        state = self.panel.state()
        # Inserting a higher-priority rule can invalidate a previously observed binding.
        # Generate fresh evidence after that reset, just as a new app connection would.
        if name == "preempted" and any(r["app"] == app and not r["evidence"]
                                       for r in state["apps"]):
            self.adapter.scenario(name, app)
            state = self.panel.state()
        return state

    def action(self, path, body):
        route = POST_ROUTES.get(path)
        if route is None:
            raise ValueError("路径无效。")
        if self.demo_only and path in {"/api/connect", "/api/probe-mihomo", "/api/direct-connect",
                                      "/api/launch-app", "/api/mac-proxy-status"}:
            raise ValueError("演示模式不会连接真实内核、启动转发或读取系统代理。")
        if route.locked:
            with self.lock:
                return route.handler(self, body)
        return route.handler(self, body)


GET_ROUTES = {
    "/api/nettest/prefs": GetRoute(lambda _server: storage.load_nettest_prefs(APP_FILE)),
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
    "/api/nettest/prefs": PostRoute(LocalPanel._api_nettest_prefs, max_bytes=65536),
    "/api/nettest/validate": PostRoute(lambda _server, body: _parse_site(body).item),
    "/api/nettest/ip": PostRoute(LocalPanel._api_nettest_ip, locked=False),
    "/api/nettest/lookup": PostRoute(LocalPanel._api_nettest_lookup, locked=False),
    "/api/nettest/sites": PostRoute(LocalPanel._api_nettest_sites, locked=False, max_bytes=65536),
    "/api/discover-apps": PostRoute(LocalPanel._api_discover_apps, locked=False),
    "/api/route-app-options": PostRoute(LocalPanel.route_app_options, locked=False),
    "/api/mac-proxy-status": PostRoute(LocalPanel._api_mac_proxy_status, locked=False),
    "/api/tracked-apps": PostRoute(LocalPanel.change_profiles),
    "/api/rule-plan": PostRoute(LocalPanel._api_rule_plan),
    "/api/import-scenes": PostRoute(LocalPanel._api_import_scenes, max_bytes=SCENE_BACKUP_LIMIT),
    "/api/preview-backup": PostRoute(LocalPanel._api_preview_backup, max_bytes=FULL_BACKUP_LIMIT),
    "/api/import-backup": PostRoute(LocalPanel._api_import_backup, max_bytes=FULL_BACKUP_LIMIT),
    "/api/saved-scenes": PostRoute(LocalPanel._api_saved_scenes),
    "/api/delete-scene": PostRoute(LocalPanel._api_delete_scene),
    "/api/rename-scene": PostRoute(LocalPanel._api_rename_scene),
    "/api/update-scene": PostRoute(LocalPanel._api_update_scene),
    "/api/probe-mihomo": PostRoute(LocalPanel._api_probe_mihomo, locked=False),
    "/api/watch": PostRoute(LocalPanel._api_watch),
    "/api/retry-save-options": PostRoute(LocalPanel._retry_save_options),
    "/api/proxy-mode": PostRoute(LocalPanel._api_proxy_mode, locked=False),
    "/api/global-proxy": PostRoute(LocalPanel._api_global_proxy, locked=False),
    "/api/tun": PostRoute(LocalPanel._api_tun, locked=False),
    "/api/system-proxy-target": PostRoute(LocalPanel._api_system_proxy_target, locked=False),
    "/api/close-connections": PostRoute(LocalPanel._api_close_connections),
    "/api/close-active-connections": PostRoute(LocalPanel._api_close_active_connections, locked=False),
    "/api/test-nodes-delay": PostRoute(LocalPanel._api_test_nodes_delay, locked=False, max_bytes=65536),
    "/api/refresh-proxy-provider": PostRoute(LocalPanel._api_refresh_proxy_provider, locked=False),
    "/api/test-delay": PostRoute(LocalPanel._api_test_delay, locked=False),
    "/api/probe-proxy-server": PostRoute(LocalPanel._api_probe_proxy_server, locked=False, max_bytes=8192),
    "/api/test-group-delay": PostRoute(LocalPanel._api_test_group_delay, locked=False),
    "/api/direct-servers": PostRoute(LocalPanel.manage_direct_servers, max_bytes=65536),
    "/api/direct-connect": PostRoute(LocalPanel._api_direct_connect),
    "/api/subscriptions": PostRoute(LocalPanel.manage_subscriptions, locked=False, max_bytes=32768),
    "/api/custom-rules": PostRoute(LocalPanel.manage_custom_rules, max_bytes=16384),
    "/api/embedded-lan-preview": PostRoute(LocalPanel._api_lan_preview, max_bytes=8192),
    "/api/embedded-settings": PostRoute(LocalPanel._api_embedded_settings, max_bytes=8192),
    "/api/embedded-connect": PostRoute(LocalPanel._api_embedded_connect),
    "/api/embedded-recover": PostRoute(LocalPanel._api_embedded_recover),
    "/api/embedded-stop": PostRoute(LocalPanel._api_embedded_stop),
    "/api/launch-app": PostRoute(LocalPanel._api_launch_app),
    "/api/flush-cache": PostRoute(LocalPanel._api_flush_cache),
    "/api/demo": PostRoute(LocalPanel._api_demo),
    "/api/connect": PostRoute(LocalPanel._api_connect, locked=False),
    # A preview includes the saved scene. Undo echoes the confirmed per-app source and operation.
    "/api/preview": PostRoute(LocalPanel._api_preview, max_bytes=131072),
    "/api/apply": PostRoute(LocalPanel._api_apply),
    "/api/undo": PostRoute(LocalPanel._api_undo, max_bytes=262144),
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
        except RouteImpact as exc:
            self.reply(409, {"error": str(exc), "impactToken": exc.token})
        except (NetTestInputError, InvalidRulePolicy) as exc:
            self.reply(400, {"error": str(exc)})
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
                bundle = (self.server.profiles.get(app, {}).get("bundle")
                          or self.server._discovered_bundles.get(app, ""))
                if not bundle and app in DEFAULT_APPS and self.server.profiles.get(app, {}).get("legacy"):
                    bundle = str(Path("/Applications") / (app + ".app"))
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
        self.operation(lambda: self.server.action(self.path, body), locked=False)


def main():
    parser = argparse.ArgumentParser(description="代理分配 · 本机控制面板")
    parser.add_argument("--port", default=0, type=int, help="本机面板端口，默认自动选择")
    parser.add_argument("--no-browser", action="store_true", help="仅打印地址")
    parser.add_argument("--demo", action="store_true", help="使用临时配置和内存凭据启动模拟演示")
    parser.add_argument("--desktop-data", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    desktop_token = None
    if args.desktop_data:
        desktop_token = sys.stdin.readline(65).rstrip("\n")
        if len(desktop_token) != 64 or any(c not in "0123456789abcdef" for c in desktop_token):
            parser.error("桌面会话握手失败。")

    # One server per process. Never read desktop or source-tree stores in a demo.
    if args.demo:
        with tempfile.TemporaryDirectory(prefix="lane-demo-") as directory:
            _run_panel(args, desktop_token, Path(directory))
    else:
        _run_panel(args, desktop_token, args.desktop_data)


def _run_panel(args, desktop_token, data_dir):
    global SCENE_FILE, APP_FILE
    if data_dir:
        data_dir = data_dir.absolute()
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        SCENE_FILE = data_dir / SCENE_FILE.name
        APP_FILE = data_dir / APP_FILE.name
    try:
        server = LocalPanel(args.port, desktop_token, auto_embedded=not args.demo)
        server.demo_only = args.demo
    except (ValueError, OSError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None

    _serve_panel(server, args.no_browser, desktop_token)


def _serve_panel(server, no_browser, desktop_token):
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
            # A service stop can take five seconds. Don't cut off the normal
            # shutdown path before it has a chance to reap the owned process.
            if not shutdown_done.wait(7.0):
                os._exit(0)

        threading.Thread(target=stop_when_window_exits, daemon=True).start()

    try:
        with server:
            print(server.origin + "/", flush=True)
            if not no_browser and not desktop_token:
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
