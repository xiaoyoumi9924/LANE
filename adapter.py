"""Local Mihomo controller and deterministic in-memory demonstration."""
import base64
import copy
import hashlib
import http.client
import json
import os
import re
import socket
import stat
import struct
import time
import uuid
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from pathlib import PurePosixPath
from threading import RLock, local
from typing import Any, Protocol
from urllib.parse import quote

from desktop_apps import DEFAULT_APPS, listener_name

APPS = tuple(DEFAULT_APPS)
RESERVED = {"GLOBAL", "DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE"}
MAX_RESPONSE = 16 * 1024 * 1024


class AdapterError(Exception):
    """Safe for presentation to the local operator."""


class AdapterProtocol(Protocol):
    """Common contract shared by MockAdapter, RealAdapter, and DirectAdapter."""

    app_specs: dict[str, dict[str, Any]]

    def snapshot(self) -> dict[str, Any]: ...
    def traffic_snapshot(self) -> dict[str, Any]: ...
    def select(self, app: str, node: str) -> None: ...
    def close_connection(self, conn_id: str) -> Any: ...
    def test_delay(self, proxy_name: str, timeout_ms: int = 5000) -> int: ...
    def test_group_delay(self, group_name: str, timeout_ms: int = 5000) -> dict[str, int]: ...


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path, timeout=4):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.socket_path)
        self.sock = sock


def _kernel_info(config, transport):
    mode = config.get("mode") if isinstance(config.get("mode"), str) else ""
    process_mode = config.get("find-process-mode")
    tun = config.get("tun") if isinstance(config.get("tun"), dict) else {}
    tun_enable = tun.get("enable") if isinstance(tun.get("enable"), bool) else None
    tun_stack = tun.get("stack") if isinstance(tun.get("stack"), str) else ""
    mixed_port = config.get("mixed-port")
    http_port = config.get("port")
    dns = config.get("dns") if isinstance(config.get("dns"), dict) else {}
    dns_mode = dns.get("enhanced-mode") if dns.get("enhanced-mode") in ("fake-ip", "redir-host", "normal") else None
    return {
        "mode": mode,
        "processMode": process_mode if process_mode in ("off", "strict", "always") else None,
        "tunEnable": tun_enable,
        "tunStack": tun_stack,
        "mixedPort": mixed_port if type(mixed_port) is int and 1 <= mixed_port <= 65535 else None,
        "httpPort": http_port if type(http_port) is int and 1 <= http_port <= 65535 else None,
        "dnsMode": dns_mode,
        "transport": transport,
    }


def _rule_disabled(rule):
    extra = rule.get("extra")
    return isinstance(extra, dict) and bool(extra.get("disabled"))


def suggest_bindings(proxies, rules, app_specs):
    active_rules = [rule for rule in rules if isinstance(rule, dict) and not _rule_disabled(rule)]
    referenced = set()
    for name, proxy in proxies.items():
        if name != "GLOBAL" and isinstance(proxy, dict):
            for member in proxy.get("all") or []:
                referenced.add(member)
    valid_selectors = {
        name for name, proxy in proxies.items()
        if name.upper() not in RESERVED and name not in referenced
        and isinstance(proxy, dict) and proxy.get("type") == "Selector"
        and isinstance(proxy.get("all"), list)
    }
    by_group = {}
    for rule in active_rules:
        target = rule.get("proxy")
        if isinstance(target, str):
            by_group.setdefault(target, []).append(rule)
    suggestions = {}
    matches = [rule for rule in active_rules if rule_kind(rule) == "match"]
    for app, spec in app_specs.items():
        if spec.get("system"):
            if len(matches) == 1:
                target = matches[0].get("proxy")
                if target in valid_selectors and len(by_group.get(target, [])) == 1:
                    suggestions[app] = target
            continue
        matched_groups = []
        for group in valid_selectors:
            group_rules = by_group.get(group, [])
            if group_rules and all(process_identity(app, rule, spec) for rule in group_rules):
                matched_groups.append(group)
        if len(matched_groups) == 1:
            suggestions[app] = matched_groups[0]
    used = {}
    for app, group in suggestions.items():
        used.setdefault(group, []).append(app)
    return {app: group for app, group in suggestions.items() if len(used[group]) == 1}


def rule_kind(rule):
    return str(rule.get("type", "")).replace("-", "").lower()


def process_identity(app, rule, spec):
    kind = rule_kind(rule)
    value = rule.get("payload")
    if not isinstance(value, str):
        return None
    if not spec.get("system") and kind == "inname" and value == listener_name(app):
        return "inNames"
    if kind == "processpath" and value in spec.get("paths", []):
        return "paths"
    if not spec.get("legacy"):
        return None
    if kind == "processname" and value.casefold() == app.casefold():
        return "names"
    if kind == "processpath":
        path = PurePosixPath(value)
        if path.is_absolute() and ".." not in path.parts:
            bundles = [part.casefold() for part in path.parts]
            bundle = app.casefold() + ".app"
            if bundle in bundles and bundles[bundles.index(bundle) + 1:][:1] == ["contents"]:
                return "paths"
    return None


def bindings_for(groups, proxies, rules, mode, app_specs=None, *, default_rules=()):
    specs = DEFAULT_APPS if app_specs is None else app_specs
    bindings = {}
    indexed_rules = [(index, rule) for index, rule in enumerate(rules, 1)
                     if isinstance(rule, dict) and not _rule_disabled(rule)]
    active_rules = [rule for _, rule in indexed_rules]
    positions = {}
    for index, rule in indexed_rules:
        target = rule.get("proxy")
        if isinstance(target, str):
            positions.setdefault(target, []).append(index)
    first_match = next((index for index, rule in indexed_rules if rule_kind(rule) == "match"), None)
    for app, spec in specs.items():
        group = groups.get(app, "")
        recognized = sorted(set(spec.get("paths", []))) if not spec.get("legacy") else sorted(set(spec.get("extraPaths", [])))
        item = {"group": group, "valid": False, "reason": "", "paths": [], "names": [], "inNames": [],
                "label": spec["label"], "system": bool(spec.get("system")), "legacy": bool(spec.get("legacy")),
                "recognizedPaths": recognized}
        bindings[app] = item
        proxy = proxies.get(group, {})
        if mode.lower() != "rule":
            item["reason"] = "内核未处于规则模式"
        elif not group or group.upper() in RESERVED or list(groups.values()).count(group) != 1:
            item["reason"] = "请为每个 App 绑定不同的专用策略组"
        elif proxy.get("type") != "Selector" or not isinstance(proxy.get("all"), list):
            item["reason"] = "找不到绑定的手动选择组"
        elif any(group in (p.get("all") or []) for n, p in proxies.items() if n != "GLOBAL"):
            item["reason"] = "此组被其他策略组引用，无法确认专用"
        elif item["system"]:
            references = [rule for rule in active_rules if rule.get("proxy") == group]
            matches = [rule for rule in active_rules if rule_kind(rule) == "match"]
            extra = [(rule_kind(rule), rule.get("payload")) for rule in references if rule_kind(rule) != "match"]
            if (len(matches) != 1 or not references or references[-1] is not matches[0]
                    or any(rule not in default_rules for rule in extra) or len(extra) != len(set(extra))):
                item["reason"] = "需要唯一 MATCH 兜底规则指向此独立策略组"
        else:
            for rule in active_rules:
                if rule.get("proxy") != group:
                    continue
                field = process_identity(app, rule, spec)
                if not field:
                    item["reason"] = "该组有非本 App 的规则引用，无法确认专用"
                    break
                item[field].append(rule["payload"])
            if not item["reason"] and not (item["paths"] or item["names"] or item["inNames"]):
                item["reason"] = "缺少指向此组的精确进程规则"
            elif not item["reason"] and item["paths"] and any(
                    rule_kind(rule) == "processpath" and rule.get("payload") in item["paths"]
                    and rule.get("proxy") != group for rule in active_rules):
                item["reason"] = "同一进程路径还指向其他策略组"
            elif not item["reason"] and item["inNames"] and any(
                    rule_kind(rule) == "inname" and rule.get("payload") in item["inNames"]
                    and rule.get("proxy") != group for rule in active_rules):
                item["reason"] = "同一入站名称还指向其他策略组"
            elif not item["reason"] and item["names"] and any(
                    rule_kind(rule) == "processname"
                    and isinstance(rule.get("payload"), str)
                    and rule["payload"].casefold() in {n.casefold() for n in item["names"]}
                    and rule.get("proxy") != group for rule in active_rules):
                item["reason"] = "同一进程名还指向其他策略组"
        item["valid"] = not item["reason"]
        if item["valid"]:
            order = positions.get(group, [])
            # The embedded generator pairs each scoped SUB-RULE immediately
            # with its exact process binding. Never infer this from a host alone.
            for index in order:
                if index < 2 or rule_kind(rules[index - 1]) != "processpath":
                    continue
                parent = rules[index - 2]
                if (isinstance(parent, dict) and not _rule_disabled(parent)
                        and rule_kind(parent) == "subrule"
                        and parent.get("proxy") == "domains-" + listener_name(app)):
                    item.setdefault("exceptionPaths", []).append(rules[index - 1]["payload"])
            item["ruleCount"] = len(order)
            item["firstRule"] = order[0] if order else None
            item["lastRule"] = order[-1] if order else None
            item["earlierMatch"] = first_match if order and first_match and first_match < order[-1] else None
    owners = {}
    in_owners = {}
    for app, item in bindings.items():
        for path in set(item["paths"]):
            owners.setdefault(path, []).append(app)
        for in_name in set(item["inNames"]):
            in_owners.setdefault(in_name, []).append(app)
    for apps in owners.values():
        if len(apps) > 1:
            for app in apps:
                bindings[app].update(valid=False, reason="进程路径被多个条目共享")
    for apps in in_owners.values():
        if len(apps) > 1:
            for app in apps:
                bindings[app].update(valid=False, reason="入站名称被多个条目共享")
    return bindings


def selection_group(state, app, node):
    binding = state["bindings"].get(app, {})
    if not binding.get("valid"):
        raise AdapterError(binding.get("reason") or "App 未绑定")
    group = binding["group"]
    if node not in state["proxies"][group]["all"]:
        raise AdapterError("所选策略已不在该组中，请重新预览")
    return group


class RealAdapter:
    def __init__(self, endpoint, secret, groups, app_specs=None):
        text = endpoint or ""
        if text.startswith("unix:///"):
            raw_path = text[7:]
            if (not raw_path or len(text) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in raw_path)
                    or ".." in PurePosixPath(raw_path).parts):
                raise AdapterError("Unix Socket 路径无效")
            if len(raw_path.encode("utf-8")) >= 104:
                raise AdapterError("Unix Socket 路径过长（macOS 上限 103 字节）")
            self.endpoint = text
            self.transport = "unix"
            self.socket_path = raw_path
            self.host = "localhost"
            self.port = 0
        else:
            match = re.fullmatch(r"http://(127\.0\.0\.1|\[::1\]):([0-9]{1,5})/?", text)
            if not match or not 1 <= int(match[2]) <= 65535:
                raise AdapterError("地址须为 http://127.0.0.1:端口、http://[::1]:端口 或 unix:///路径")
            self.endpoint = text.rstrip("/")
            self.transport = "http"
            self.socket_path = None
            self.host = match[1].strip("[]")
            self.port = int(match[2])
        if not isinstance(secret, str) or any(not 32 <= ord(c) <= 126 for c in secret):
            raise AdapterError("控制密钥含无效字符")
        self.app_specs = copy.deepcopy(DEFAULT_APPS if app_specs is None else app_specs)
        self.default_rules = ()
        self.domain_exceptions = {}
        if not isinstance(groups, dict) or any(not isinstance(groups.get(a, ""), str) for a in self.app_specs):
            raise AdapterError("专用组名称无效")
        self._secret = secret
        self.groups = {app: groups.get(app, "") for app in self.app_specs}
        self._local = local()
        self._conn_lock = RLock()
        self._provider_lock = RLock()
        self._display_lock = RLock()
        self._display_data = None
        self._display_at = 0.0
        self._provider_checked = 0.0
        self._providers = {}
        self._provider_metadata = {}
        self._provider_error = None
        self._pool = deque()
        self._active_conns = set()
        self._ws_socks = set()
        self._closed = False

    def _check_unix(self):
        if not self.socket_path:
            return
        try:
            mode = os.stat(self.socket_path).st_mode
        except OSError:
            raise AdapterError("指定的本机 Unix Socket 不存在或无法访问") from None
        if not stat.S_ISSOCK(mode):
            raise AdapterError("指定路径不是有效的本机 Unix Socket")

    def _open_conn(self, timeout=4):
        with self._conn_lock:
            if self._closed:
                raise AdapterError("本机控制连接已关闭")
        if self.transport == "unix":
            self._check_unix()
            return _UnixHTTPConnection(self.socket_path, timeout=timeout)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def _borrow_conn(self, timeout=4, reuse=True):
        now = time.monotonic()
        stale = []
        chosen = None
        with self._conn_lock:
            if self._closed:
                raise AdapterError("本机控制连接已关闭")
            if reuse:
                while self._pool:
                    conn, used_at = self._pool.pop()
                    if now - used_at > 30.0 or conn.sock is None:
                        stale.append(conn)
                        continue
                    chosen = conn
                    self._active_conns.add(chosen)
                    break
        for conn in stale:
            try:
                conn.close()
            except OSError:
                pass
        if chosen is not None:
            if chosen.timeout != timeout:
                chosen.timeout = timeout
                sock = chosen.sock
                if sock is not None:
                    try:
                        sock.settimeout(timeout)
                    except OSError:
                        self._release_conn(chosen, False)
                        chosen = None
            if chosen is not None:
                return chosen, True
        conn = self._open_conn(timeout=timeout)
        with self._conn_lock:
            if self._closed:
                try:
                    conn.close()
                except OSError:
                    pass
                raise AdapterError("本机控制连接已关闭")
            self._active_conns.add(conn)
        return conn, False

    def _release_conn(self, conn, reusable):
        evict = None
        with self._conn_lock:
            self._active_conns.discard(conn)
            if reusable and not self._closed and conn.sock is not None:
                if len(self._pool) >= 16:
                    evict, _ = self._pool.popleft()
                self._pool.append((conn, time.monotonic()))
                conn = None
        if evict is not None:
            try:
                evict.close()
            except OSError:
                pass
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        with self._conn_lock:
            self._closed = True
            idle = [conn for conn, _ in self._pool]
            self._pool.clear()
            active = list(self._active_conns)
            ws_socks = list(self._ws_socks)
        for conn in idle:
            try:
                conn.close()
            except OSError:
                pass
        for conn in active:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        for ws in ws_socks:
            try:
                ws.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _request(self, path, body=None, method=None, timeout=4):
        # Direct socket connection; does not follow redirects or system proxies.
        verb = method or ("GET" if body is None else "PUT")
        headers = {"Accept": "application/json"}
        if self.transport == "http" and self._secret:
            headers["Authorization"] = "Bearer " + self._secret
        if body is not None:
            headers["Content-Type"] = "application/json"
        payload = None if body is None else json.dumps(body).encode()
        keepalive = verb == "GET" and body is None
        attempts = 2 if keepalive else 1
        for attempt in range(attempts):
            conn, reused = self._borrow_conn(timeout=timeout, reuse=keepalive)
            reusable = False
            try:
                conn.request(verb, path, payload, headers)
                response = conn.getresponse()
                if not 200 <= response.status < 300:
                    raise AdapterError(f"本机控制接口返回 HTTP {response.status}")
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise AdapterError("本机控制接口响应过大")
                reusable = keepalive and not response.will_close
                if (response.status == 204 or verb in ("PUT", "PATCH", "DELETE", "POST")) and not raw:
                    return {}
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError()
                return data
            except AdapterError:
                raise
            except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                    BrokenPipeError, ConnectionResetError):
                if keepalive and reused and attempt + 1 < attempts:
                    continue
                raise AdapterError("本机控制接口不可用或响应无效") from None
            except (OSError, ValueError, AttributeError, http.client.HTTPException):
                raise AdapterError("本机控制接口不可用或响应无效") from None
            finally:
                self._release_conn(conn, reusable)

    def _routing_state(self):
        config = self._request("/configs")
        mode = config.get("mode")
        proxies = self.get_proxies()
        rules = self._request("/rules").get("rules")
        if (not isinstance(mode, str) or not isinstance(proxies, dict) or
                not all(isinstance(p, dict) for p in proxies.values()) or
                not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules)):
            raise AdapterError("控制接口缺少规则或策略组信息")
        kernel = _kernel_info(config, self.transport)
        return {"proxies": proxies, "rules": rules,
                "processMode": kernel["processMode"],
                "kernel": kernel,
                "bindings": bindings_for(self.groups, proxies, rules, mode, self.app_specs,
                                         default_rules=self.default_rules)}

    def probe(self):
        config = self._request("/configs")
        mode = config.get("mode")
        proxies = self.get_proxies()
        rules = self._request("/rules").get("rules")
        if (not isinstance(mode, str) or not isinstance(proxies, dict) or
                not all(isinstance(p, dict) for p in proxies.values()) or
                not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules)):
            raise AdapterError("控制接口缺少规则或策略组信息")
        kernel = _kernel_info(config, self.transport)
        suggestions = suggest_bindings(proxies, rules, self.app_specs)
        selectors = sorted(
            name for name, proxy in proxies.items()
            if name.upper() not in RESERVED and proxy.get("type") == "Selector"
        )
        nodes = sorted(
            name for name, proxy in proxies.items()
            if name.upper() not in RESERVED and not isinstance(proxy.get("all"), list)
        )
        return {"kernel": kernel, "suggestions": suggestions, "selectors": selectors, "nodes": nodes}

    def routing_snapshot(self):
        return self._routing_state()

    def get_proxies(self):
        proxies = self._request("/proxies").get("proxies")
        if not isinstance(proxies, dict) or not all(isinstance(p, dict) for p in proxies.values()):
            raise AdapterError("控制接口缺少策略组信息")
        # Provider-backed nodes do not have to be present in Mihomo's /proxies map.
        try:
            with self._provider_lock:
                providers = self._provider_catalog()
                stale = bool(self._provider_error)
        except AdapterError:
            return proxies
        memberships = {}
        for name, (_, _, nodes) in providers.items():
            for node, info in nodes.items():
                if not isinstance(proxies.get(node, {}).get("all"), list):
                    memberships.setdefault(node, {})[name] = info
        for node, sources in memberships.items():
            if len(sources) == 1 and not stale:
                name, info = next(iter(sources.items()))
                proxies[node] = {**info, **proxies.get(node, {}), "provider-name": name}
            else:
                # provider-sources are candidates only. Even one cached name
                # cannot prove membership after a failed catalog refresh.
                proxies[node] = {"provider-sources": sorted(sources)}
        return proxies

    def get_proxy(self, group):
        return self._request("/proxies/" + quote(group, safe=""))

    @contextmanager
    def batch_routing(self, initial_state=None):
        previous = getattr(self._local, "batch_routing", None)
        self._local.batch_routing = initial_state if initial_state is not None else self._routing_state()
        try:
            yield self._local.batch_routing
        finally:
            self._local.batch_routing = previous

    def snapshot(self, *, display=False):
        state = self._routing_state()
        data = self.display_connections() if display else self._connection_data()
        if not display:
            self.remember_frame(data)
        state["sampleTime"] = data["sampleTime"]
        state["connections"] = data["connections"]
        state["trafficTotals"] = dict(download=data.get("downloadTotal"), upload=data.get("uploadTotal"))
        return state

    def _connection_data(self):
        data = self._request("/connections")
        connections = data.get("connections")
        if "connections" not in data or (connections is not None and not isinstance(connections, list)):
            raise AdapterError("控制接口缺少连接快照")
        data["connections"] = connections or []
        data["sampleTime"] = round(time.time() * 1000)
        return data

    def display_connections(self):
        # Display-only single flight per adapter. Mutations and their checks
        # always use snapshot() without display=True and therefore read afresh.
        with self._display_lock:
            if self._display_data is None or time.monotonic() - self._display_at >= 1.25:
                self._display_data = self._connection_data()
                self._display_at = time.monotonic()
            return self._display_data

    def clear_display(self):
        with self._display_lock:
            self._display_data = None

    def remember_frame(self, data):
        with self._display_lock:
            if self._display_data is data or (self._display_data and self._display_data["sampleTime"] > data["sampleTime"]):
                return
            self._display_data = data
            self._display_at = time.monotonic()

    def traffic_snapshot(self):
        data = self.display_connections()
        return dict(active=len(data["connections"]), download=data.get("downloadTotal"),
                    upload=data.get("uploadTotal"))

    def set_proxy_mode(self, mode, expected):
        if str(self._request("/configs").get("mode", "")).lower() != expected:
            raise AdapterError("代理模式已变化，请重新读取并确认。")
        self._request("/configs", {"mode": mode}, method="PATCH")
        self.clear_display()

    def set_tun_enabled(self, enabled, expected):
        if _kernel_info(self._request("/configs"), self.transport)["tunEnable"] is not expected:
            raise AdapterError("内核 TUN 状态已变化，请刷新后重试。")
        self._request("/configs", {"tun": {"enable": enabled}}, method="PATCH", timeout=10)

    def system_proxy_target(self):
        kernel = _kernel_info(self._request("/configs"), self.transport)
        ports = [port for port in dict.fromkeys((kernel["mixedPort"], kernel["httpPort"])) if port]
        for port in ports:
            for host in ("127.0.0.1", "::1"):
                try:
                    with socket.create_connection((host, port), timeout=0.5):
                        return {"host": host, "port": port}
                except OSError:
                    continue
        raise AdapterError("当前 Mihomo 没有可连接的本机 HTTP 或混合端口。请检查连接设置。")

    def set_global_proxy(self, node, expected):
        if str(self._request("/configs").get("mode", "")).lower() != "global":
            raise AdapterError("内核已离开全局模式，请刷新。")
        group = self.get_proxy("GLOBAL")
        if group.get("type") != "Selector" or group.get("now") != expected or node not in (group.get("all") or []):
            raise AdapterError("全局出口或候选节点已变化，请重新选择。")
        if self.get_proxies().get(node, {}).get("provider-sources"):
            raise AdapterError("该节点同名或订阅来源待确认，无法唯一指定出口。")
        self._request("/proxies/GLOBAL", {"name": node})
        self.clear_display()

    def select(self, app, node):
        routing = getattr(self._local, "batch_routing", None)
        if routing is None:
            routing = self._routing_state()
        group = selection_group(routing, app, node)
        path = "/proxies/" + quote(group, safe="")
        self._request(path, {"name": node})
        self.clear_display()
        if self._request(path).get("now") != node:
            raise AdapterError("切换后复读未确认，请刷新状态")

    def close_connection(self, conn_id):
        if (not isinstance(conn_id, str) or not 1 <= len(conn_id) <= 128
                or not conn_id.isprintable() or "/" in conn_id or any(c.isspace() for c in conn_id)):
            raise AdapterError("连接标识无效")
        self._request("/connections/" + quote(conn_id, safe=""), method="DELETE")
        self.clear_display()

    def refresh_proxy_provider(self, name):
        providers = self._provider_catalog(force=True)
        if name not in providers or not providers[name][0]:
            raise AdapterError("该订阅来源不在当前内核配置中。")
        try:
            self._request("/providers/proxies/" + quote(name, safe=""), method="PUT", timeout=12)
        finally:
            with self._provider_lock:
                self._provider_checked = 0.0

    def _read_proxy_providers(self):
        providers = self._request("/providers/proxies", timeout=2).get("providers")
        if not isinstance(providers, dict):
            raise AdapterError("内核未返回订阅来源。")
        result = {}
        metadata = {}
        for name, item in providers.items():
            if not isinstance(item, dict):
                continue
            vehicle = str(item.get("vehicleType", "")).lower()
            if vehicle == "compatible":
                continue
            proxies = item.get("proxies")
            nodes = {}
            for node in proxies if isinstance(proxies, list) else []:
                if not isinstance(node, dict) or not isinstance(node.get("name"), str):
                    continue
                label = node["name"]
                if label and label.upper() not in RESERVED:
                    nodes[label] = {key: node[key] for key in ("type", "udp", "alive", "history") if key in node}
            updated = item.get("updatedAt")
            sub_info = item.get("subscriptionInfo")
            clean_sub = None
            if isinstance(sub_info, dict):
                clean_sub = {
                    k.lower(): int(sub_info[k])
                    for k in ("Upload", "Download", "Total", "Expire", "upload", "download", "total", "expire")
                    if k in sub_info and type(sub_info[k]) in (int, float) and 0 <= sub_info[k] < float("inf")
                }
                clean_sub = ({key: clean_sub.get(key) for key in ("upload", "download", "total", "expire")}
                             if clean_sub else None)
            metadata[name] = {"subscriptionInfo": clean_sub,
                              "nodeCount": len(nodes) if isinstance(proxies, list) else None}
            result[name] = (vehicle == "http", updated if isinstance(updated, str) else None, nodes)
        self._provider_metadata = metadata
        return result

    def _provider_catalog(self, force=False):
        with self._provider_lock:
            now = time.monotonic()
            ttl = 3.0 if self._provider_error else 15.0
            if force or not self._provider_checked or now - self._provider_checked >= ttl:
                try:
                    self._providers = self._read_proxy_providers()
                    self._provider_error = None
                except AdapterError as exc:
                    self._provider_error = str(exc)
                self._provider_checked = time.monotonic()
            if self._provider_error:
                if not force and self._providers:
                    return self._providers
                raise AdapterError(self._provider_error)
            return self._providers

    def proxy_providers(self):
        with self._provider_lock:
            return [{
                "name": name, "remote": remote, "count": len(nodes), "nodes": list(nodes),
                "updatedAt": updated, **self._provider_metadata[name],
            } for name, (remote, updated, nodes) in self._provider_catalog(force=True).items()]

    def test_delay(self, proxy_name, timeout_ms=5000):
        if (not isinstance(proxy_name, str) or not 1 <= len(proxy_name) <= 250
                or proxy_name.upper() in RESERVED or not proxy_name.isprintable()):
            raise AdapterError("代理资源名称无效")
        with self._provider_lock:
            if self._provider_error and any(proxy_name in nodes for _, _, nodes in self._providers.values()):
                raise AdapterError("订阅来源待确认，请先刷新再测速。")
            if sum(proxy_name in nodes for _, _, nodes in self._providers.values()) > 1:
                raise AdapterError("多个订阅含同名节点，无法按名称测速。")
        if type(timeout_ms) is not int or not 500 <= timeout_ms <= 15000:
            timeout_ms = 5000
        query = f"?url=https%3A%2F%2Fwww.gstatic.com%2Fgenerate_204&timeout={timeout_ms}"
        node = quote(proxy_name, safe="")
        timeout = max(5, timeout_ms // 1000 + 2)
        try:
            try:
                data = self._request(f"/proxies/{node}/delay" + query, timeout=timeout)
            except AdapterError as exc:
                if not str(exc).endswith("HTTP 404"):
                    raise
                providers = [name for name, (_, _, nodes) in self._provider_catalog().items() if proxy_name in nodes]
                if len(providers) != 1:
                    providers = [name for name, (_, _, nodes) in self._provider_catalog(force=True).items()
                                 if proxy_name in nodes]
                if len(providers) != 1:
                    raise AdapterError("找不到唯一的订阅节点，无法按名称测速。") from None
                provider = quote(providers[0], safe="")
                data = self._request(f"/providers/proxies/{provider}/{node}/healthcheck" + query, timeout=timeout)
        except AdapterError as exc:
            if "HTTP 504" in str(exc) or "HTTP 408" in str(exc):
                raise AdapterError("节点测速超时或不可达") from None
            raise
        delay = data.get("delay")
        if type(delay) is not int or delay < 0:
            raise AdapterError("节点测速未返回有效延迟")
        return delay

    def test_group_delay(self, group_name, timeout_ms=5000):
        if (not isinstance(group_name, str) or not 1 <= len(group_name) <= 250
                or group_name.upper() in RESERVED or not group_name.isprintable()):
            raise AdapterError("策略组名称无效")
        if type(timeout_ms) is not int or not 500 <= timeout_ms <= 15000:
            timeout_ms = 5000
        path = (f"/group/{quote(group_name, safe='')}/delay"
                f"?url=https%3A%2F%2Fwww.gstatic.com%2Fgenerate_204&timeout={timeout_ms}")
        try:
            data = self._request(path, timeout=max(8, timeout_ms // 1000 + 3))
        except AdapterError as exc:
            if "HTTP 504" in str(exc) or "HTTP 408" in str(exc):
                raise AdapterError("策略组测速超时或不可达") from None
            raise
        delays = {k: v for k, v in data.items()
                  if isinstance(k, str) and k.upper() not in RESERVED and type(v) is int and v >= 0}
        if not delays:
            raise AdapterError("策略组测速未返回有效延迟")
        return delays

    def flush_cache(self, kind):
        if kind not in ("fakeip", "dns"):
            raise AdapterError("不支持的缓存清理类型")
        self._request(f"/cache/{kind}/flush", method="POST")
        return True

    def stream_connections(self, on_connections, stop_event, max_seconds=65, on_socket=None):
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        sock = None
        try:
            with self._conn_lock:
                if self._closed or stop_event.is_set():
                    return False
            if self.transport == "unix":
                self._check_unix()
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(3.0)
                sock.connect(self.socket_path)
                host_header = "localhost"
            else:
                addr_family = socket.AF_INET6 if ":" in self.host else socket.AF_INET
                sock = socket.socket(addr_family, socket.SOCK_STREAM)
                sock.settimeout(3.0)
                sock.connect((self.host, self.port))
                host_header = f"[{self.host}]:{self.port}" if ":" in self.host else f"{self.host}:{self.port}"
            with self._conn_lock:
                if self._closed or stop_event.is_set():
                    return False
                self._ws_socks.add(sock)
            if on_socket is not None:
                on_socket(sock)
            headers = [
                "GET /connections?interval=1000 HTTP/1.1",
                f"Host: {host_header}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {key}",
                "Sec-WebSocket-Version: 13",
            ]
            if self.transport == "http" and self._secret:
                headers.append("Authorization: Bearer " + self._secret)
            sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
            raw_head = bytearray()
            while b"\r\n\r\n" not in raw_head:
                chunk = sock.recv(4096)
                if not chunk or len(raw_head) > 16384:
                    return False
                raw_head.extend(chunk)
            head_end = raw_head.index(b"\r\n\r\n")
            head_lines = raw_head[:head_end].decode("latin1").split("\r\n")
            if not head_lines or " 101 " not in head_lines[0]:
                return False
            resp_headers = {}
            for line in head_lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    resp_headers[k.strip().lower()] = v.strip()
            if resp_headers.get("sec-websocket-accept") != expected_accept:
                return False
            buf = bytearray(raw_head[head_end + 4:])
            sock.settimeout(1.5)
            deadline = time.monotonic() + max_seconds
            fragments = bytearray()

            def _recv_exact(need):
                while len(buf) < need:
                    if stop_event.is_set() or time.monotonic() >= deadline:
                        return False
                    try:
                        chunk = sock.recv(65536 if need - len(buf) > 8192 else 8192)
                    except socket.timeout:
                        continue
                    if not chunk:
                        return False
                    buf.extend(chunk)
                return True

            while not stop_event.is_set() and time.monotonic() < deadline:
                if not _recv_exact(2):
                    return True
                b1, b2 = buf[0], buf[1]
                fin = bool(b1 & 0x80)
                opcode = b1 & 0x0F
                masked = bool(b2 & 0x80)
                length = b2 & 0x7F
                offset = 2
                if length == 126:
                    if not _recv_exact(offset + 2):
                        return True
                    length = struct.unpack("!H", buf[offset:offset + 2])[0]
                    offset += 2
                elif length == 127:
                    if not _recv_exact(offset + 8):
                        return True
                    length = struct.unpack("!Q", buf[offset:offset + 8])[0]
                    offset += 8
                if length > MAX_RESPONSE:
                    return False
                mask_len = 4 if masked else 0
                if not _recv_exact(offset + mask_len + length):
                    return True
                mask_key = buf[offset:offset + 4] if masked else b""
                payload = bytes(buf[offset + mask_len:offset + mask_len + length])
                del buf[:offset + mask_len + length]
                if masked:
                    payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
                if opcode == 8:
                    return True
                if opcode == 9:
                    pong_mask = os.urandom(4)
                    masked_p = bytes(b ^ pong_mask[i % 4] for i, b in enumerate(payload[:125]))
                    sock.sendall(bytes([0x8A, 0x80 | len(masked_p)]) + pong_mask + masked_p)
                    continue
                if opcode in (0, 1):
                    fragments.extend(payload)
                    if len(fragments) > MAX_RESPONSE:
                        return False
                    if fin:
                        try:
                            msg = json.loads(fragments.decode("utf-8"))
                            if isinstance(msg, dict) and "connections" in msg and msg["connections"] is None:
                                msg["connections"] = []
                            if isinstance(msg, dict) and isinstance(msg.get("connections"), list):
                                msg["sampleTime"] = round(time.time() * 1000)
                                on_connections(msg)
                        except (ValueError, UnicodeDecodeError):
                            pass
                        fragments.clear()
            return True
        except (OSError, AdapterError):
            return False
        finally:
            if sock is not None:
                with self._conn_lock:
                    self._ws_socks.discard(sock)
                try:
                    sock.close()
                except OSError:
                    pass


class MockAdapter:
    def __init__(self, app_specs=None, groups=None):
        self._lock = RLock()
        self.mode = "rule"
        self.tun_enabled = True
        self.traffic_totals = {"upload": 0, "download": 0}
        self.app_specs = copy.deepcopy(DEFAULT_APPS if app_specs is None else app_specs)
        self.groups = dict(groups) if groups is not None else {a: a + " 专用" for a in self.app_specs}
        checked_at = datetime.now(timezone.utc).isoformat()
        self._provider_updated = checked_at
        self.proxies = {name: {"name": name, "type": "Shadowsocks", "udp": name != "A", "alive": True,
                               "history": [{"time": checked_at, "delay": delay}]}
                        for name, delay in (("A", 52), ("B", 74), ("C", 108))}
        self.proxies["DIRECT"] = {"name": "DIRECT", "type": "Direct"}
        self.proxies["GLOBAL"] = {"name": "GLOBAL", "type": "Selector", "all": ["A", "B", "C", "DIRECT"], "now": "A"}
        self.rules = []
        self.app_rules = {}
        fallback = "B"
        for app, spec in self.app_specs.items():
            group = self.groups[app]
            initial = "B" if app == "Antigravity" else "A"
            self.proxies[group] = {"name": group, "type": "Selector", "all": ["A", "B", "C", "DIRECT"], "now": initial}
            if spec.get("system"):
                fallback = group
                self.app_rules[app] = {"type": "Match", "payload": "", "proxy": group}
                continue
            paths = spec.get("paths") or [f"/Applications/{app}.app/Contents/MacOS/{app}"]
            if not spec.get("legacy") and not spec.get("paths"):
                self.app_specs[app] = {**spec, "paths": paths}
            app_rules = [{"type": "ProcessPath", "payload": path, "proxy": group} for path in paths]
            self.app_rules[app] = app_rules[0]
            self.rules.extend(app_rules)
        self.rules.append({"type": "Match", "payload": "", "proxy": fallback})
        self.connections = []
        self._fail = set()

    def snapshot(self):
        with self._lock:
            return copy.deepcopy({
                "proxies": self.proxies, "rules": self.rules, "connections": self.connections,
                "trafficTotals": self.traffic_totals,
                "processMode": "strict",
                "kernel": {"mode": self.mode, "processMode": "strict", "tunEnable": self.tun_enabled,
                           "tunStack": "mixed", "mixedPort": 7890, "dnsMode": "fake-ip", "transport": "mock"},
                "bindings": bindings_for(self.groups, self.proxies, self.rules, self.mode, self.app_specs),
            })

    def traffic_snapshot(self):
        with self._lock:
            return dict(active=len(self.connections), **self.traffic_totals)

    def get_proxies(self):
        with self._lock:
            return copy.deepcopy(self.proxies)

    def proxy_providers(self):
        with self._lock:
            return [{"name": "模拟订阅", "remote": True, "count": 3,
                     "nodes": ["A", "B", "C"], "updatedAt": self._provider_updated}]

    def refresh_proxy_provider(self, name):
        if name != "模拟订阅":
            raise AdapterError("该订阅来源不在模拟配置中。")
        with self._lock:
            self._provider_updated = datetime.now(timezone.utc).isoformat()

    def set_proxy_mode(self, mode, expected):
        with self._lock:
            if self.mode != expected:
                raise AdapterError("模拟代理模式已变化，请重新读取并确认。")
            self.mode = mode
            self.connections.clear()

    def set_global_proxy(self, node, expected):
        with self._lock:
            group = self.proxies["GLOBAL"]
            if self.mode != "global" or group["now"] != expected or node not in group["all"]:
                raise AdapterError("模拟全局出口已变化，请重新选择。")
            group["now"] = node

    def set_tun_enabled(self, enabled, expected):
        with self._lock:
            if self.tun_enabled is not expected:
                raise AdapterError("模拟 TUN 状态已变化，请刷新后重试。")
            self.tun_enabled = enabled

    def fail_next(self, app):
        with self._lock:
            self._fail.add(app)

    def select(self, app, node):
        with self._lock:
            group = selection_group(self.snapshot(), app, node)
            if app in self._fail:
                self._fail.remove(app)
                raise AdapterError("模拟控制接口写入失败")
            self.proxies[group]["now"] = node

    def close_connection(self, conn_id):
        with self._lock:
            before = len(self.connections)
            self.connections[:] = [c for c in self.connections if c.get("id") != conn_id]
            return before - len(self.connections)

    def _add_mock_connection(self, connection):
        self.connections.append(connection)
        for direction in self.traffic_totals:
            self.traffic_totals[direction] += connection[direction]

    def test_delay(self, proxy_name, timeout_ms=5000):
        with self._lock:
            proxy = self.proxies.get(proxy_name)
            if not isinstance(proxy, dict) or proxy_name.upper() in RESERVED:
                raise AdapterError("找不到可测速的代理资源")
            base = {"A": 48, "B": 69, "C": 103}.get(proxy_name, 84)
            delay = base + (len(proxy.get("history") or []) % 5) * 3
            proxy.setdefault("history", []).append({"time": datetime.now(timezone.utc).isoformat(), "delay": delay})
            return delay

    def test_group_delay(self, group_name, timeout_ms=5000):
        with self._lock:
            group = self.proxies.get(group_name)
            if not isinstance(group, dict) or not isinstance(group.get("all"), list):
                raise AdapterError("找不到可测速的策略组")
            delays = {}
            for member in group["all"]:
                if isinstance(member, str) and member.upper() not in RESERVED and member in self.proxies:
                    delays[member] = self.test_delay(member, timeout_ms)
            if not delays:
                raise AdapterError("该策略组内没有可测速节点")
            return delays

    def flush_cache(self, kind):
        if kind not in ("fakeip", "dns"):
            raise AdapterError("不支持的缓存清理类型")
        return True

    def scenario(self, name, app="Codex"):
        with self._lock:
            if name == "unattributed":
                path = "/opt/homebrew/bin/codex-helper"
                self.connections[:] = [c for c in self.connections if c["metadata"].get("processPath") != path]
                fallback = self.rules[-1]["proxy"] if self.rules else "B"
                chains = [self.proxies[fallback]["now"], fallback] if "now" in self.proxies.get(fallback, {}) else [fallback]
                self._add_mock_connection({
                    "id": str(uuid.uuid4()),
                    "metadata": {"process": "codex-helper", "processPath": path, "network": "tcp", "host": "api.example.com"},
                    "start": datetime.now(timezone.utc).isoformat(),
                    "chains": chains,
                    "upload": 1536,
                    "download": 8192,
                    "rule": "Match",
                    "rulePayload": "",
                })
                return
            if app not in self.app_specs or name not in ("match", "mismatch", "old", "missing", "udp", "udp-unknown", "fail", "preempted"):
                raise AdapterError("未知的模拟操作")
            if name == "fail":
                self.fail_next(app)
                return
            rule = self.app_rules[app]
            path = rule["payload"] or "/synthetic/SystemTraffic"
            self.connections[:] = [c for c in self.connections if c["metadata"].get("processPath") != path]
            if name == "missing":
                return
            group = self.groups[app]
            node = self.proxies[group]["now"]
            chains = [node, group]
            stamp = datetime.now(timezone.utc)
            network = "tcp"
            host = "example.com"
            if name == "preempted":
                other = next(n for n in ("A", "B", "C") if n != node)
                self.rules[:] = [r for r in self.rules if not (r.get("type") == "DomainSuffix" and r.get("payload") == "api.openai.com")]
                rule = {"type": "DomainSuffix", "payload": "api.openai.com", "proxy": other}
                self.rules.insert(0, rule)
                chains = [other]
                host = "api.openai.com"
            elif name == "old":
                stamp -= timedelta(days=1)
            elif name == "mismatch":
                chains = [next(n for n in ("A", "B", "C") if n != node)]
            elif name.startswith("udp"):
                network = "udp"
                if node == "A":
                    rule = self.rules[-1]
                    target = rule["proxy"]
                    chains = ([self.proxies[target]["now"], target] if "now" in self.proxies[target] else [target])
            self._add_mock_connection({"id": str(uuid.uuid4()), "metadata": {"process": app, "processPath": path,
                                    "network": network, "host": host}, "start": stamp.isoformat(), "chains": chains,
                                    "upload": 2048, "download": 16384,
                                    "rule": "" if name == "udp-unknown" else rule["type"],
                                    "rulePayload": rule["payload"]})
