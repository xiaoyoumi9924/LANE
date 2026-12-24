"""Built-in cross-platform local proxy forwarder, DirectAdapter, and proxy app launcher."""
import base64
import copy
import fnmatch
import ipaddress
import os
import re
import secrets
import select
import shlex
import socket
import ssl
import struct
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, RLock, Semaphore, Thread
from urllib.parse import urlsplit

from adapter import AdapterError, RESERVED, bindings_for
from desktop_apps import DEFAULT_APPS, SYSTEM_ID, listener_name

DEFAULT_BYPASS = ["127.0.0.1", "::1", "localhost"]
SUPPORTED_SCHEMES = ("http", "https", "socks5")
PROBE_TARGET = ("www.gstatic.com", 443)
_MAX_HEADER_BYTES = 65536
_RELAY_IDLE_TIMEOUT = 300.0
_RELAY_WRITE_TIMEOUT = 30.0
_MAX_CONNS_PER_APP = 128
_SERVER_ID_REG = re.compile(r"^srv:[0-9a-f]{16}$")
_HTTP_TOKEN_REG = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,32}$")
_HTTP_VER_REG = re.compile(r"^HTTP/[0-9]\.[0-9]$")


def _clean_bypass(raw):
    if raw is None:
        return list(DEFAULT_BYPASS)
    if isinstance(raw, str):
        items = re.split(r"[\r\n,]+", raw)
    elif isinstance(raw, list):
        items = raw
    else:
        raise ValueError("不代理的地址列表格式无效。")
    cleaned = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("不代理的地址列表包含无效条目。")
        text = item.strip()
        if not text:
            continue
        if len(text) > 253 or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in text):
            raise ValueError(f"不代理规则无效：{text}")
        if text not in cleaned:
            cleaned.append(text)
    if len(cleaned) > 200:
        raise ValueError("不代理的地址列表最多支持 200 条。")
    return cleaned


def clean_server_address(host, port):
    if not isinstance(host, str):
        raise ValueError("请输入代理服务器地址。")
    host = host.strip()
    if host.startswith("[") and host.endswith("]") and len(host) > 2:
        host = host[1:-1].strip()
    if (not 1 <= len(host) <= 253 or not host.isprintable()
            or any(c.isspace() or c in "/,@\\" for c in host)):
        raise ValueError("代理服务器主机地址格式无效。")
    if ":" in host:
        try:
            if ipaddress.ip_address(host).version != 6:
                raise ValueError
        except ValueError:
            raise ValueError("代理服务器主机地址格式无效。") from None
    if isinstance(port, bool):
        raise ValueError("代理端口必须为 1–65535 的整数。")
    if isinstance(port, str) and port.strip().isdigit():
        port = int(port.strip())
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("代理端口必须为 1–65535 的整数。")
    return host, port


def clean_server(raw, existing_id=None):
    """Validate and normalize one direct upstream proxy server definition (without password)."""
    if not isinstance(raw, dict):
        raise ValueError("代理服务器配置格式无效。")
    name = raw.get("name")
    if not isinstance(name, str):
        raise ValueError("请输入代理服务器名称。")
    name = name.strip()
    if (not 1 <= len(name) <= 120 or not name.isprintable()
            or "," in name or name.upper() in RESERVED):
        raise ValueError("服务器名称须为 1–120 个可见字符，且不能使用内置策略保留名或逗号。")
    scheme = str(raw.get("scheme", "")).strip().lower()
    if scheme not in SUPPORTED_SCHEMES:
        raise ValueError("代理协议仅支持 HTTP、HTTPS 或 SOCKS5。")
    host, port = clean_server_address(raw.get("host"), raw.get("port"))
    username = raw.get("username", "")
    if username is None:
        username = ""
    if (not isinstance(username, str) or len(username) > 128
            or not username.isprintable() or ":" in username):
        raise ValueError("用户名不能包含冒号或不可见字符，长度不超过 128。")
    proxy_dns = raw.get("proxyDns", True)
    if not isinstance(proxy_dns, bool):
        raise ValueError("远程 DNS 选项无效。")
    bypass = _clean_bypass(raw.get("bypass"))
    sid = existing_id or raw.get("id")
    if sid is not None:
        if not isinstance(sid, str) or not _SERVER_ID_REG.fullmatch(sid):
            raise ValueError("服务器标识无效。")
    else:
        sid = "srv:" + secrets.token_hex(8)
    return {
        "id": sid,
        "name": name,
        "scheme": scheme,
        "host": host,
        "port": port,
        "username": username,
        "proxyDns": proxy_dns,
        "bypass": bypass,
    }


def _strip_host(host):
    if not isinstance(host, str):
        return ""
    text = host.strip()
    if text.startswith("[") and "]" in text:
        return text[1:text.index("]")].lower()
    if text.count(":") == 1:
        # Strip trailing :port on IPv4/domain while preserving bare IPv6 literals.
        left, right = text.rsplit(":", 1)
        if right.isdigit():
            text = left
    return text.rstrip(".").lower()


def matches_bypass(host, bypass_list):
    """Return the matching bypass rule for `host`, or empty string if traffic should be proxied."""
    clean = _strip_host(host)
    if not clean or not bypass_list:
        return ""
    ip_candidates = []
    try:
        ip_obj = ipaddress.ip_address(clean)
        ip_candidates.append(ip_obj)
        if ip_obj.version == 6 and ip_obj.ipv4_mapped is not None:
            ip_candidates.append(ip_obj.ipv4_mapped)
    except ValueError:
        ip_obj = None
    for raw_rule in bypass_list:
        rule = raw_rule.strip().rstrip(".").lower()
        if not rule:
            continue
        if rule == "<local>":
            if ip_obj is None and "." not in clean:
                return raw_rule
            continue
        if ip_candidates:
            net_rule = rule[1:-1] if rule.startswith("[") and rule.endswith("]") else rule
            try:
                net = ipaddress.ip_network(net_rule, strict=False)
                if any(cand.version == net.version and cand in net for cand in ip_candidates):
                    return raw_rule
            except ValueError:
                pass
        if rule.startswith("*."):
            base = rule[2:]
            if base and (clean == base or clean.endswith("." + base)):
                return raw_rule
        elif rule.startswith("."):
            base = rule[1:]
            if base and (clean == base or clean.endswith("." + base)):
                return raw_rule
        elif "*" in rule or "?" in rule:
            if fnmatch.fnmatchcase(clean, rule):
                return raw_rule
        elif clean == rule or (rule.startswith("[") and rule.endswith("]") and clean == rule[1:-1]):
            return raw_rule
    return ""


def _format_host_port(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _ascii_host(host):
    if ":" in host or host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("目标主机地址无效") from None


def _validate_target(host, port):
    if (not isinstance(host, str) or not 1 <= len(host) <= 253 or not host.isprintable()
            or any(c.isspace() or c in "/\\,@%\r\n\x00" for c in host)):
        raise ValueError("目标主机地址无效")
    if ":" in host:
        try:
            if ipaddress.ip_address(host).version != 6:
                raise ValueError
        except ValueError:
            raise ValueError("目标主机地址无效") from None
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("目标端口无效")
    return host, port


def _apply_deadline(sock, deadline):
    if deadline is None:
        return
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("代理握手超时")
    sock.settimeout(remaining)


def _recv_until(sock, marker, limit=_MAX_HEADER_BYTES, deadline=None):
    buf = bytearray()
    while marker not in buf:
        _apply_deadline(sock, deadline)
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > limit:
            raise ValueError("请求或响应头过大")
    if marker not in buf:
        raise ValueError("连接已关闭")
    idx = buf.index(marker) + len(marker)
    return bytes(buf[:idx]), bytes(buf[idx:])


def _recv_n(sock, n, deadline=None):
    buf = bytearray()
    while len(buf) < n:
        _apply_deadline(sock, deadline)
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("对端提前关闭连接")
        buf.extend(chunk)
    return bytes(buf)


def _dial_direct(host, port, timeout=10):
    return socket.create_connection((host, port), timeout=timeout)


def _connect_http_upstream(server, timeout=10):
    sock = socket.create_connection((server["host"], server["port"]), timeout=timeout)
    if server["scheme"] == "https":
        ctx = ssl.create_default_context()
        try:
            sock = ctx.wrap_socket(sock, server_hostname=server["host"])
        except Exception:
            sock.close()
            raise
    return sock


def _basic_auth_header(username, password):
    if not username and not password:
        return ""
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return "Basic " + token


def _dial_http_proxy(server, password, target_host, target_port, timeout=10):
    _validate_target(target_host, target_port)
    deadline = time.monotonic() + timeout
    sock = _connect_http_upstream(server, timeout=timeout)
    try:
        authority = _format_host_port(_ascii_host(target_host), target_port)
        lines = [
            f"CONNECT {authority} HTTP/1.1",
            f"Host: {authority}",
            "Proxy-Connection: keep-alive",
        ]
        auth = _basic_auth_header(server.get("username", ""), password)
        if auth:
            lines.append("Proxy-Authorization: " + auth)
        _apply_deadline(sock, deadline)
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        head, extra = _recv_until(sock, b"\r\n\r\n", deadline=deadline)
        status_line = head.split(b"\r\n", 1)[0].decode("latin1")
        parts = status_line.split(" ", 2)
        code = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        if not 200 <= code < 300:
            raise AdapterError(f"上游代理返回 HTTP {code}" if code else "上游代理返回了无效的 HTTP 响应")
        return sock, extra
    except Exception:
        sock.close()
        raise


def _dial_socks5_proxy(server, password, target_host, target_port, timeout=10):
    _validate_target(target_host, target_port)
    deadline = time.monotonic() + timeout
    sock = socket.create_connection((server["host"], server["port"]), timeout=timeout)
    try:
        username = server.get("username", "")
        has_auth = bool(username or password)
        _apply_deadline(sock, deadline)
        sock.sendall(b"\x05\x02\x00\x02" if has_auth else b"\x05\x01\x00")
        greeting = _recv_n(sock, 2, deadline=deadline)
        if greeting[0] != 5:
            raise AdapterError("上游不是有效的 SOCKS5 代理")
        method = greeting[1]
        if method == 0xFF:
            raise AdapterError("上游 SOCKS5 代理拒绝了认证方式")
        if method == 0x02:
            if not has_auth:
                raise AdapterError("上游 SOCKS5 代理需要用户名和密码")
            u_bytes = username.encode("utf-8")
            p_bytes = password.encode("utf-8")
            if len(u_bytes) > 255 or len(p_bytes) > 255:
                raise AdapterError("SOCKS5 用户名或密码过长")
            _apply_deadline(sock, deadline)
            sock.sendall(bytes([1, len(u_bytes)]) + u_bytes + bytes([len(p_bytes)]) + p_bytes)
            auth_resp = _recv_n(sock, 2, deadline=deadline)
            if auth_resp[0] != 1 or auth_resp[1] != 0:
                raise AdapterError("上游 SOCKS5 代理用户名或密码错误")
        elif method != 0x00:
            raise AdapterError(f"不支持的 SOCKS5 认证方式：{method}")

        addr_bytes = None
        atyp = None
        try:
            ip_obj = ipaddress.ip_address(target_host)
            if ip_obj.version == 4:
                atyp, addr_bytes = 0x01, ip_obj.packed
            else:
                atyp, addr_bytes = 0x04, ip_obj.packed
        except ValueError:
            if server.get("proxyDns", True):
                raw_domain = target_host.encode("idna")
                if len(raw_domain) > 255:
                    raise AdapterError("目标域名过长")
                atyp, addr_bytes = 0x03, bytes([len(raw_domain)]) + raw_domain
            else:
                infos = socket.getaddrinfo(target_host, target_port, type=socket.SOCK_STREAM)
                if not infos:
                    raise AdapterError("无法解析目标域名")
                # Prefer IPv4 when resolving locally so IPv4-only SOCKS5 upstreams stay reachable.
                infos.sort(key=lambda item: 0 if item[0] == socket.AF_INET else 1)
                family, _, _, _, sockaddr = infos[0]
                if family == socket.AF_INET:
                    atyp, addr_bytes = 0x01, socket.inet_pton(socket.AF_INET, sockaddr[0])
                else:
                    atyp, addr_bytes = 0x04, socket.inet_pton(socket.AF_INET6, sockaddr[0])

        req = bytes([5, 1, 0, atyp]) + addr_bytes + struct.pack("!H", target_port)
        _apply_deadline(sock, deadline)
        sock.sendall(req)
        reply = _recv_n(sock, 4, deadline=deadline)
        if reply[0] != 5 or reply[1] != 0:
            raise AdapterError(f"上游 SOCKS5 连接目标失败（错误码 {reply[1]}）")
        rep_atyp = reply[3]
        if rep_atyp == 0x01:
            _recv_n(sock, 4 + 2, deadline=deadline)
        elif rep_atyp == 0x03:
            dlen = _recv_n(sock, 1, deadline=deadline)[0]
            _recv_n(sock, dlen + 2, deadline=deadline)
        elif rep_atyp == 0x04:
            _recv_n(sock, 16 + 2, deadline=deadline)
        else:
            raise AdapterError("上游 SOCKS5 返回了无效地址类型")
        return sock, b""
    except Exception:
        sock.close()
        raise


def _dial_upstream(server, password, target_host, target_port, timeout=10):
    scheme = server["scheme"]
    if scheme in ("http", "https"):
        return _dial_http_proxy(server, password, target_host, target_port, timeout=timeout)
    if scheme == "socks5":
        return _dial_socks5_proxy(server, password, target_host, target_port, timeout=timeout)
    raise AdapterError("不支持的上游代理协议")


def probe_upstream(server, password, target=PROBE_TARGET, timeout=5):
    started = time.monotonic()
    try:
        sock, _ = _dial_upstream(server, password, *target, timeout=timeout)
    except TimeoutError:
        raise AdapterError("连接超时") from None
    except ssl.SSLError:
        raise AdapterError("TLS 握手或证书校验失败") from None
    except OSError:
        raise AdapterError("无法连接到上游代理服务器") from None
    except ValueError:
        raise AdapterError("代理协议握手失败") from None
    with sock:
        return max(1, round((time.monotonic() - started) * 1000))


def _relay(client_sock, upstream_sock, record, stop_event, lock):
    """Non-blocking full-duplex bidirectional relay preventing head-of-line write deadlocks."""
    client_sock.setblocking(False)
    upstream_sock.setblocking(False)
    high_water = 65536
    # State for both directions: src -> dst
    c2u = bytearray()
    u2c = bytearray()
    c_eof = False
    u_eof = False
    c_shutdown_wr = False
    u_shutdown_wr = False
    c2u_write_since = None
    u2c_write_since = None
    # Track SSL cross-direction wants (e.g. recv needs write, or send needs read).
    want_write_for_read = set()
    want_read_for_write = set()
    last_activity = time.monotonic()

    def _has_ssl_pending(s):
        if hasattr(s, "pending"):
            try:
                return s.pending() > 0
            except OSError:
                return False
        return False

    while not stop_event.is_set():
        now = time.monotonic()
        if now - last_activity > _RELAY_IDLE_TIMEOUT:
            break
        if c2u and c2u_write_since is not None and now - c2u_write_since > _RELAY_WRITE_TIMEOUT:
            break
        if u2c and u2c_write_since is not None and now - u2c_write_since > _RELAY_WRITE_TIMEOUT:
            break
        if c_eof and not c2u and not u_shutdown_wr:
            u_shutdown_wr = True
            try:
                upstream_sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        if u_eof and not u2c and not c_shutdown_wr:
            c_shutdown_wr = True
            try:
                client_sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        if c_eof and u_eof and not c2u and not u2c:
            return

        rlist, wlist = [], []
        can_read_c = not c_eof and len(c2u) < high_water
        can_read_u = not u_eof and len(u2c) < high_water
        if can_read_c:
            (wlist if client_sock in want_write_for_read else rlist).append(client_sock)
        if can_read_u:
            (wlist if upstream_sock in want_write_for_read else rlist).append(upstream_sock)
        if c2u:
            (rlist if upstream_sock in want_read_for_write else wlist).append(upstream_sock)
        if u2c:
            (rlist if client_sock in want_read_for_write else wlist).append(client_sock)
        if not rlist and not wlist:
            return

        rlist = list(dict.fromkeys(rlist))
        wlist = list(dict.fromkeys(wlist))
        xlist = list(dict.fromkeys(rlist + wlist))
        ssl_ready = [s for s in (client_sock, upstream_sock)
                     if ((s is client_sock and can_read_c) or (s is upstream_sock and can_read_u))
                     and _has_ssl_pending(s)]
        if ssl_ready:
            readable, writable, exceptional = ssl_ready, [], []
        else:
            try:
                readable, writable, exceptional = select.select(rlist, wlist, xlist, 0.25)
            except (OSError, ValueError):
                break
            if exceptional:
                break

        ready_read = set(readable)
        ready_write = set(writable)

        # Drain pending outbound buffers first to free space.
        for dst, buf, direction, is_c2u in (
            (upstream_sock, c2u, "upload", True),
            (client_sock, u2c, "download", False),
        ):
            if not buf:
                continue
            triggered = (dst in ready_read) if dst in want_read_for_write else (dst in ready_write)
            if not triggered:
                continue
            want_read_for_write.discard(dst)
            try:
                sent = dst.send(buf)
                if sent <= 0:
                    return
                del buf[:sent]
                last_activity = time.monotonic()
                if is_c2u:
                    c2u_write_since = last_activity if buf else None
                else:
                    u2c_write_since = last_activity if buf else None
                with lock:
                    record[direction] += sent
            except ssl.SSLWantReadError:
                want_read_for_write.add(dst)
            except (BlockingIOError, ssl.SSLWantWriteError):
                pass
            except OSError:
                return

        # Read from ready sources into their outbound buffers.
        for src, buf, is_client in (
            (client_sock, c2u, True),
            (upstream_sock, u2c, False),
        ):
            if (is_client and not can_read_c) or (not is_client and not can_read_u):
                continue
            triggered = (src in ready_write) if src in want_write_for_read else (src in ready_read)
            if not triggered:
                continue
            want_write_for_read.discard(src)
            try:
                data = src.recv(32768)
            except ssl.SSLWantWriteError:
                want_write_for_read.add(src)
                continue
            except (BlockingIOError, ssl.SSLWantReadError):
                continue
            except OSError:
                data = b""
            if not data:
                if is_client:
                    c_eof = True
                else:
                    u_eof = True
                continue
            last_activity = time.monotonic()
            was_empty = not buf
            buf.extend(data)
            if was_empty:
                if is_client:
                    c2u_write_since = last_activity
                else:
                    u2c_write_since = last_activity


def _parse_host_port(authority, default_port):
    text = authority.strip()
    if text.startswith("["):
        end = text.find("]")
        if end == -1:
            raise ValueError("无效主机名")
        host = text[1:end]
        rest = text[end + 1:]
        if not rest:
            return host, default_port
        if rest.startswith(":") and rest[1:].isdigit():
            return host, int(rest[1:])
        raise ValueError("无效端口")
    if text.count(":") == 1:
        host, p = text.rsplit(":", 1)
        if not p.isdigit():
            raise ValueError("无效端口")
        return host, int(p)
    return text, default_port


def _build_direct_http_request(method, target, version, headers_bytes, target_host, target_port):
    parsed = urlsplit(target)
    if parsed.scheme and parsed.netloc:
        rel = parsed.path or "/"
        if parsed.query:
            rel += "?" + parsed.query
    else:
        rel = target or "/"
    lines = [f"{method} {rel} {version}"]
    has_host = False
    is_upgrade = False
    for raw_line in headers_bytes.split(b"\r\n"):
        if not raw_line:
            continue
        text = raw_line.decode("latin1")
        key = text.split(":", 1)[0].strip().lower()
        if key == "upgrade":
            is_upgrade = True
        if key in ("proxy-authorization", "proxy-connection", "connection"):
            continue
        if key == "host":
            has_host = True
        lines.append(text)
    if not has_host:
        default_p = 80
        host_val = f"[{target_host}]" if ":" in target_host else target_host
        lines.append("Host: " + (host_val if target_port == default_p else _format_host_port(target_host, target_port)))
    lines.append("Connection: Upgrade" if is_upgrade else "Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin1")


def _build_upstream_http_request(method, target, version, headers_bytes, server, password):
    lines = [f"{method} {target} {version}"]
    is_upgrade = False
    for raw_line in headers_bytes.split(b"\r\n"):
        if not raw_line:
            continue
        text = raw_line.decode("latin1")
        key = text.split(":", 1)[0].strip().lower()
        if key == "upgrade":
            is_upgrade = True
        if key in ("proxy-authorization", "proxy-connection", "connection"):
            continue
        lines.append(text)
    auth = _basic_auth_header(server.get("username", ""), password)
    if auth:
        lines.append("Proxy-Authorization: " + auth)
    lines.append("Connection: Upgrade" if is_upgrade else "Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin1")


class _AppListener:
    """Per-app local loopback mixed proxy (HTTP/HTTPS + SOCKS5) forwarding to the chosen server."""

    def __init__(self, adapter, app, group):
        self.adapter = adapter
        self.app = app
        self.group = group
        self.inbound_name = listener_name(app)
        self._stop = Event()
        self._conn_sem = Semaphore(_MAX_CONNS_PER_APP)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(64)
        self._sock.settimeout(0.5)
        self.port = self._sock.getsockname()[1]
        self._thread = Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(1.5)

    def _serve(self):
        while not self._stop.is_set():
            try:
                client, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self._conn_sem.acquire(blocking=False):
                try:
                    client.close()
                except OSError:
                    pass
                continue
            try:
                Thread(target=self._handle_client, args=(client,), daemon=True).start()
            except Exception:
                self._conn_sem.release()
                try:
                    client.close()
                except OSError:
                    pass

    def _handle_client(self, client):
        upstream = None
        cid = str(uuid.uuid4())
        conn_stop = Event()
        registered = False
        try:
            client.settimeout(10)
            first = client.recv(1, socket.MSG_PEEK)
            if not first:
                return
            if first == b"\x05":
                upstream, record = self._handle_socks5(client, cid)
            else:
                upstream, record = self._handle_http(client, cid)
            if record is not None:
                if not self.adapter._register_connection(cid, record, conn_stop, client, upstream, self._stop):
                    return
                registered = True
            if upstream is not None and record is not None:
                _relay(client, upstream, record, conn_stop, self.adapter._lock)
        except (OSError, ValueError, AdapterError, struct.error):
            pass
        finally:
            if registered:
                self.adapter._unregister_connection(cid)
            for s in (upstream, client):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass
            self._conn_sem.release()

    def _route_for(self, target_host):
        return self.adapter._route_decision(self.app, self.group, self.inbound_name, target_host)

    def _make_record(self, cid, target_host, target_port, effective_node, rule_name, rule_payload,
                     group=None, upload=0, download=0):
        return {
            "id": cid,
            "metadata": {
                "inboundName": self.inbound_name,
                "network": "tcp",
                "host": target_host,
                "destinationPort": str(target_port),
                "process": "",
                "processPath": "",
            },
            "start": datetime.now(timezone.utc).isoformat(),
            "chains": [effective_node, group or self.group],
            "upload": upload,
            "download": download,
            "rule": rule_name,
            "rulePayload": rule_payload,
        }

    def _handle_socks5(self, client, cid):
        deadline = time.monotonic() + 10.0
        head = _recv_n(client, 2, deadline=deadline)
        if head[0] != 5:
            raise ValueError("Invalid SOCKS5 version")
        methods = _recv_n(client, head[1], deadline=deadline)
        if 0 not in methods:
            client.sendall(b"\x05\xff")
            raise ValueError("No supported SOCKS5 auth method")
        client.sendall(b"\x05\x00")
        req = _recv_n(client, 4, deadline=deadline)
        if req[0] != 5 or req[1] != 1:
            client.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            raise ValueError("Only SOCKS5 CONNECT is supported")
        atyp = req[3]
        if atyp == 0x01:
            target_host = socket.inet_ntop(socket.AF_INET, _recv_n(client, 4, deadline=deadline))
        elif atyp == 0x03:
            dlen = _recv_n(client, 1, deadline=deadline)[0]
            try:
                target_host = _recv_n(client, dlen, deadline=deadline).decode("utf-8")
            except UnicodeDecodeError:
                client.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                raise ValueError("Invalid SOCKS5 domain encoding") from None
        elif atyp == 0x04:
            target_host = socket.inet_ntop(socket.AF_INET6, _recv_n(client, 16, deadline=deadline))
        else:
            client.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
            raise ValueError("Unsupported SOCKS5 ATYP")
        target_port = struct.unpack("!H", _recv_n(client, 2, deadline=deadline))[0]
        try:
            _validate_target(target_host, target_port)
        except ValueError:
            client.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
            raise

        decision = self._route_for(target_host)
        action, server, password, effective_node, rule_name, rule_payload, group = decision
        if action == "REJECT":
            record = self._make_record(cid, target_host, target_port, effective_node, rule_name, rule_payload, group=group)
            self.adapter._emit_sample(record)
            client.sendall(b"\x05\x02\x00\x01\x00\x00\x00\x00\x00\x00")
            return None, None
        try:
            if action == "DIRECT":
                upstream = _dial_direct(target_host, target_port)
                extra = b""
            else:
                upstream, extra = _dial_upstream(server, password, target_host, target_port)
        except Exception:
            client.sendall(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
            raise
        try:
            client.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            if extra:
                client.sendall(extra)
        except Exception:
            try:
                upstream.close()
            except OSError:
                pass
            raise
        record = self._make_record(cid, target_host, target_port, effective_node, rule_name, rule_payload,
                                   group=group, download=len(extra))
        return upstream, record

    def _handle_http(self, client, cid):
        deadline = time.monotonic() + 10.0
        raw_head, extra = _recv_until(client, b"\r\n\r\n", deadline=deadline)
        head_text = raw_head[:-4]
        if b"\r\n" in head_text:
            req_line_b, headers_b = head_text.split(b"\r\n", 1)
        else:
            req_line_b, headers_b = head_text, b""
        req_line = req_line_b.decode("latin1")
        parts = req_line.split(" ", 2)
        if len(parts) != 3:
            client.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            raise ValueError("Invalid HTTP request line")
        method, target, version = parts
        if (not _HTTP_TOKEN_REG.fullmatch(method) or not _HTTP_VER_REG.fullmatch(version)
                or not target or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in target)):
            client.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            raise ValueError("Invalid HTTP request line")
        parsed_scheme = ""
        try:
            if method.upper() == "CONNECT":
                target_host, target_port = _parse_host_port(target, 443)
            else:
                parsed = urlsplit(target)
                parsed_scheme = parsed.scheme.lower()
                if parsed_scheme not in ("http", "https") or not parsed.hostname:
                    raise ValueError("Missing host in HTTP proxy request")
                target_host = parsed.hostname
                target_port = (443 if parsed_scheme == "https" else 80) if parsed.port is None else parsed.port
            _validate_target(target_host, target_port)
        except ValueError:
            client.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            raise

        decision = self._route_for(target_host)
        action, server, password, effective_node, rule_name, rule_payload, group = decision
        if action == "REJECT":
            record = self._make_record(cid, target_host, target_port, effective_node, rule_name, rule_payload, group=group)
            self.adapter._emit_sample(record)
            client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            return None, None

        if method.upper() == "CONNECT":
            try:
                if action == "DIRECT":
                    upstream = _dial_direct(target_host, target_port)
                    up_extra = b""
                else:
                    upstream, up_extra = _dial_upstream(server, password, target_host, target_port)
            except Exception:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                raise
            try:
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                if up_extra:
                    client.sendall(up_extra)
                if extra:
                    upstream.sendall(extra)
            except Exception:
                try:
                    upstream.close()
                except OSError:
                    pass
                raise
            record = self._make_record(cid, target_host, target_port, effective_node, rule_name, rule_payload,
                                       group=group, upload=len(extra), download=len(up_extra))
            return upstream, record

        # Plain HTTP proxy request
        if parsed_scheme == "https" and not (action == "PROXY" and server["scheme"] in ("http", "https")):
            client.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            raise ValueError("HTTPS requests must use CONNECT")
        upstream = None
        try:
            if action == "PROXY" and server["scheme"] in ("http", "https"):
                upstream = _connect_http_upstream(server)
                outbound_head = _build_upstream_http_request(method, target, version, headers_b, server, password)
            else:
                if action == "DIRECT":
                    upstream = _dial_direct(target_host, target_port)
                else:
                    upstream, _ = _dial_upstream(server, password, target_host, target_port)
                outbound_head = _build_direct_http_request(method, target, version, headers_b, target_host, target_port)
            upstream.sendall(outbound_head)
            if extra:
                upstream.sendall(extra)
        except Exception:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            raise
        record = self._make_record(cid, target_host, target_port, effective_node, rule_name, rule_payload,
                                   group=group, upload=len(outbound_head) + len(extra))
        return upstream, record


class DirectAdapter:
    """Mihomo-free adapter backed by per-app local loopback proxy listeners."""

    def __init__(self, servers, credential_store, app_specs=None, selections=None, probe_target=None):
        self._lock = RLock()
        self.credentials = credential_store
        self.app_specs = copy.deepcopy(DEFAULT_APPS if app_specs is None else app_specs)
        self.probe_target = probe_target or PROBE_TARGET
        self._observer = None
        self._servers = {}
        self._runtime = {}
        self._selections = {}
        self._listeners = {}
        self._active = {}
        self._closed_traffic = {"upload": 0, "download": 0}
        self._closed = False
        self._groups = {}
        self._rules = []
        self._set_servers_locked(servers, selections)
        try:
            self._start_listeners_locked()
        except Exception:
            self.close()
            raise

    def set_observer(self, callback):
        with self._lock:
            self._observer = callback

    def _set_servers_locked(self, servers, selections=None):
        old_name_by_id = {srv["id"]: name for name, srv in self._servers.items() if srv.get("id")}
        old_runtime = self._runtime
        by_name = {}
        new_runtime = {}
        renames = {}
        for item in servers or []:
            name = item["name"]
            by_name[name] = copy.deepcopy(item)
            old_name = old_name_by_id.get(item.get("id"))
            if old_name and old_name != name:
                renames[old_name] = name
            source_name = old_name if (old_name and old_name in old_runtime) else name
            new_runtime[name] = old_runtime.get(source_name, {"alive": True, "history": []})
        self._runtime = new_runtime
        self._servers = by_name
        default_choice = next(iter(by_name), "DIRECT")
        if selections is not None:
            self._selections = {app: renames.get(val, val) for app, val in selections.items()}
        elif renames:
            self._selections = {app: renames.get(val, val) for app, val in self._selections.items()}
        options = list(by_name) + ["DIRECT", "REJECT"]
        for app, spec in self.app_specs.items():
            if spec.get("system"):
                continue
            current = self._selections.get(app)
            if current is None:
                self._selections[app] = default_choice
            elif current not in options:
                self._selections[app] = "REJECT"

    def _start_listeners_locked(self):
        rules = []
        groups = {}
        for app, spec in self.app_specs.items():
            group = spec.get("group") or ("PP-System" if spec.get("system") else f"{spec.get('label', app)} 直连组")
            groups[app] = group
            if spec.get("system"):
                continue
            iname = listener_name(app)
            rules.append({"type": "InName", "payload": iname, "proxy": group})
            self._listeners[app] = _AppListener(self, app, group)
        self._groups = groups
        self._rules = rules

    def update_servers(self, servers, selections=None):
        with self._lock:
            self._set_servers_locked(servers, selections)

    def current_selections(self):
        with self._lock:
            return dict(self._selections)

    def add_profile(self, app, spec):
        old_listener = None
        with self._lock:
            old_listener = self._listeners.pop(app, None)
            if old_listener is not None:
                self._rules = [r for r in self._rules if r.get("payload") != old_listener.inbound_name]
            group = spec["group"]
            listener = _AppListener(self, app, group)
            self.app_specs[app] = spec
            self._listeners[app] = listener
            self._groups[app] = group
            self._selections[app] = next(iter(self._servers), "DIRECT")
            self._rules.append({"type": "InName", "payload": listener.inbound_name, "proxy": group})
        if old_listener is not None:
            old_listener.close()

    def update_profile_spec(self, app, spec):
        with self._lock:
            self.app_specs[app] = spec

    def add_system_profile(self, spec):
        with self._lock:
            self.app_specs[SYSTEM_ID] = spec
            self._groups[SYSTEM_ID] = spec["group"]

    def update_group(self, app, new_group):
        with self._lock:
            if app in self.app_specs:
                self.app_specs[app] = {**self.app_specs[app], "group": new_group}
            self._groups[app] = new_group
            listener = self._listeners.get(app)
            if listener is not None:
                listener.group = new_group
                for rule in self._rules:
                    if rule.get("payload") == listener.inbound_name:
                        rule["proxy"] = new_group

    def remove_profile(self, app):
        to_close = []
        with self._lock:
            self.app_specs.pop(app, None)
            self._groups.pop(app, None)
            self._selections.pop(app, None)
            listener = self._listeners.pop(app, None)
            if listener is not None:
                self._rules = [rule for rule in self._rules if rule.get("payload") != listener.inbound_name]
                for cid, entry in list(self._active.items()):
                    if entry[0].get("metadata", {}).get("inboundName") == listener.inbound_name:
                        popped = self._active.pop(cid, None)
                        if popped is not None:
                            for direction in self._closed_traffic:
                                self._closed_traffic[direction] += popped[0][direction]
                            to_close.append(popped)
        if listener is not None:
            listener.close()
        for _, stop_ev, client_s, upstream_s in to_close:
            stop_ev.set()
            for s in (client_s, upstream_s):
                if s is not None:
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

    def remove_new_profile(self, app):
        self.remove_profile(app)

    def close(self):
        with self._lock:
            self._closed = True
            listeners = list(self._listeners.values())
            self._listeners.clear()
            active = list(self._active.values())
            self._active.clear()
        for listener in listeners:
            listener.close()
        for _, stop_ev, client_s, upstream_s in active:
            stop_ev.set()
            for s in (client_s, upstream_s):
                if s is not None:
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

    def _route_decision(self, app, group, inbound_name, target_host):
        with self._lock:
            current_group = self._groups.get(app, group)
            choice = self._selections.get(app, "REJECT")
            if choice == "REJECT" or (choice != "DIRECT" and choice not in self._servers):
                return ("REJECT", None, "", "REJECT", "InName", inbound_name, current_group)
            if choice == "DIRECT":
                return ("DIRECT", None, "", "DIRECT", "InName", inbound_name, current_group)
            server = copy.deepcopy(self._servers[choice])
        # Match bypass rules and read credentials outside self._lock so Keychain I/O never stalls other apps.
        bypass_hit = matches_bypass(target_host, server.get("bypass", []))
        if bypass_hit:
            return ("DIRECT", None, "", "DIRECT", "Bypass", bypass_hit, current_group)
        password = self.credentials.get(server["id"])
        return ("PROXY", server, password, server["name"], "InName", inbound_name, current_group)

    def _emit_sample(self, record):
        with self._lock:
            obs = self._observer
        if obs:
            try:
                obs([copy.deepcopy(record)])
            except Exception:
                pass

    def _register_connection(self, cid, record, stop_event, client_sock, upstream_sock, listener_stop=None):
        with self._lock:
            if self._closed or (listener_stop is not None and listener_stop.is_set()):
                return False
            self._active[cid] = (record, stop_event, client_sock, upstream_sock)
            obs = self._observer
        if obs:
            try:
                obs([copy.deepcopy(record)])
            except Exception:
                pass
        return True

    def _unregister_connection(self, cid):
        with self._lock:
            entry = self._active.pop(cid, None)
            if entry is not None:
                for direction in self._closed_traffic:
                    self._closed_traffic[direction] += entry[0][direction]
            obs = self._observer
            snapshot_rec = copy.deepcopy(entry[0]) if entry else None
        if obs and snapshot_rec is not None:
            try:
                obs([snapshot_rec])
            except Exception:
                pass

    def _build_bindings_locked(self):
        proxies = self._build_proxies_locked()
        bindings = bindings_for(self._groups, proxies, self._rules, "rule", self.app_specs)
        if SYSTEM_ID in bindings:
            bindings[SYSTEM_ID]["valid"] = False
            bindings[SYSTEM_ID]["reason"] = "直连转发模式按应用本地端口分流，不支持接管系统全局 MATCH 流量"
        return proxies, bindings

    def _build_proxies_locked(self):
        options = list(self._servers) + ["DIRECT", "REJECT"]
        proxies = {
            "DIRECT": {"name": "DIRECT", "type": "Direct"},
            "REJECT": {"name": "REJECT", "type": "Reject"},
        }
        for name, srv in self._servers.items():
            rt = self._runtime.get(name, {"alive": True, "history": []})
            proxies[name] = {
                "name": name,
                "type": srv["scheme"].upper(),
                "udp": False,
                "alive": rt.get("alive", True),
                "history": list(rt.get("history", [])),
            }
        for app, group in self._groups.items():
            if self.app_specs.get(app, {}).get("system"):
                continue
            proxies[group] = {
                "name": group,
                "type": "Selector",
                "all": list(options),
                "now": self._selections.get(app, options[0]),
            }
        return proxies

    def traffic_snapshot(self):
        with self._lock:
            totals = dict(self._closed_traffic)
            for record, _, _, _ in self._active.values():
                for direction in totals:
                    totals[direction] += record[direction]
            return dict(active=len(self._active), **totals)

    def snapshot(self):
        with self._lock:
            proxies, bindings = self._build_bindings_locked()
            conns = [copy.deepcopy(entry[0]) for entry in self._active.values()]
            return {
                "proxies": proxies,
                "rules": copy.deepcopy(self._rules),
                "connections": conns,
                "trafficTotals": self.traffic_snapshot(),
                "processMode": None,
                "kernel": {
                    "mode": "direct",
                    "processMode": None,
                    "tunEnable": None,
                    "tunStack": "",
                    "mixedPort": None,
                    "dnsMode": None,
                    "transport": "direct",
                    "credentialStore": getattr(self.credentials, "backend_name", "memory"),
                    "credentialPersistent": bool(getattr(self.credentials, "persistent", False)),
                    "listenerCount": len(self._listeners),
                },
                "bindings": bindings,
            }

    def select(self, app, node):
        with self._lock:
            proxies, bindings = self._build_bindings_locked()
            binding = bindings.get(app, {})
            if not binding.get("valid"):
                raise AdapterError(binding.get("reason") or "App 未绑定")
            group = binding["group"]
            if node not in proxies[group]["all"]:
                raise AdapterError("所选服务器已不在可用列表中，请刷新后重试")
            self._selections[app] = node

    def close_connection(self, conn_id):
        with self._lock:
            entry = self._active.pop(conn_id, None)
            if entry is not None:
                for direction in self._closed_traffic:
                    self._closed_traffic[direction] += entry[0][direction]
        if not entry:
            return 0
        _, stop_ev, client_s, upstream_s = entry
        stop_ev.set()
        for s in (client_s, upstream_s):
            if s is not None:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        return 1

    def test_delay(self, proxy_name, timeout_ms=5000):
        with self._lock:
            srv = copy.deepcopy(self._servers.get(proxy_name))
        if not srv:
            raise AdapterError("找不到可测速的代理服务器")
        password = self.credentials.get(srv["id"])
        timeout = max(0.5, min(15.0, (timeout_ms if type(timeout_ms) is int else 5000) / 1000.0))
        try:
            delay = probe_upstream(srv, password, self.probe_target, timeout=timeout)
        except AdapterError as exc:
            with self._lock:
                if proxy_name in self._runtime:
                    self._runtime[proxy_name]["alive"] = False
            raise AdapterError(f"连接「{proxy_name}」失败：{exc}") from None
        with self._lock:
            rt = self._runtime.setdefault(proxy_name, {"alive": True, "history": []})
            rt["alive"] = True
            rt["history"].append({"time": datetime.now(timezone.utc).isoformat(), "delay": delay})
            if len(rt["history"]) > 10:
                rt["history"] = rt["history"][-10:]
        return delay

    def test_group_delay(self, group_name, timeout_ms=5000):
        with self._lock:
            if group_name not in self._groups.values():
                raise AdapterError("找不到可测速的策略组")
            names = list(self._servers)
        if not names:
            raise AdapterError("当前还没有配置任何代理服务器")
        def probe(name):
            try:
                return name, self.test_delay(name, timeout_ms=timeout_ms), None
            except AdapterError as exc:
                return name, None, exc
        if len(names) == 1:
            results = [probe(names[0])]
        else:
            with ThreadPoolExecutor(max_workers=min(len(names), 6)) as pool:
                results = list(pool.map(probe, names))
        delays = {}
        last_err = None
        for name, delay, err in results:
            if err is None:
                delays[name] = delay
            else:
                last_err = err
        if not delays:
            raise last_err or AdapterError("策略组内所有服务器测速均失败")
        return delays

    def direct_info(self):
        with self._lock:
            listeners = {}
            for app, listener in self._listeners.items():
                spec = self.app_specs.get(app, {})
                choice = self._selections.get(app, "DIRECT")
                srv = self._servers.get(choice)
                bypass = srv.get("bypass", DEFAULT_BYPASS) if srv else DEFAULT_BYPASS
                no_proxy = ",".join(bypass)
                port = listener.port
                http_url = f"http://127.0.0.1:{port}"
                use_remote_dns = srv.get("proxyDns", True) if srv else True
                socks_url = f"{'socks5h' if use_remote_dns else 'socks5'}://127.0.0.1:{port}"
                shell_cmd = (
                    f"export HTTP_PROXY={shlex.quote(http_url)} HTTPS_PROXY={shlex.quote(http_url)} "
                    f"ALL_PROXY={shlex.quote(socks_url)} NO_PROXY={shlex.quote(no_proxy)}"
                )
                ps_no_proxy = no_proxy.replace("'", "''")
                ps_cmd = (
                    f"$env:HTTP_PROXY='{http_url}'; $env:HTTPS_PROXY='{http_url}'; "
                    f"$env:ALL_PROXY='{socks_url}'; $env:NO_PROXY='{ps_no_proxy}'"
                )
                can_launch = bool(
                    (sys.platform == "darwin" and spec.get("bundle") and not spec.get("missing"))
                    or (spec.get("executable") and not spec.get("missing"))
                )
                listeners[app] = {
                    "port": port,
                    "httpProxy": http_url,
                    "socksProxy": socks_url,
                    "noProxy": no_proxy,
                    "shellCommand": shell_cmd,
                    "powershellCommand": ps_cmd,
                    "canLaunch": can_launch,
                }
            return {
                "active": True,
                "credentialStore": getattr(self.credentials, "backend_name", "memory"),
                "credentialPersistent": bool(getattr(self.credentials, "persistent", False)),
                "listeners": listeners,
            }


def _is_chromium_bundle(bundle_path):
    fw_dir = Path(bundle_path) / "Contents" / "Frameworks"
    if not fw_dir.is_dir():
        return False
    markers = (
        "Electron Framework.framework",
        "Chromium Embedded Framework.framework",
        "Google Chrome Framework.framework",
        "Microsoft Edge Framework.framework",
        "Brave Browser Framework.framework",
        "Arc Framework.framework",
        "Chromium Framework.framework",
        "Vivaldi Framework.framework",
    )
    return any((fw_dir / marker).exists() for marker in markers)


def _reap_process(proc):
    try:
        proc.wait()
    except OSError:
        pass


def launch_app_with_proxy(spec, port, bypass=None):
    """Launch a tracked application with local loopback proxy environment variables (no credentials)."""
    if not isinstance(spec, dict) or spec.get("system") or spec.get("missing"):
        raise ValueError("该条目当前无法带代理启动。")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("本地转发端口无效。")
    bypass_list = list(DEFAULT_BYPASS) if bypass is None else list(bypass)
    proxy_url = f"http://127.0.0.1:{port}"
    socks_url = f"socks5h://127.0.0.1:{port}"
    no_proxy = ",".join(bypass_list)
    env = dict(os.environ)
    for key in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        env[key] = proxy_url
    for key in ("ALL_PROXY", "all_proxy"):
        env[key] = socks_url
    env["NO_PROXY"] = no_proxy
    env["no_proxy"] = no_proxy

    if sys.platform == "darwin" and spec.get("bundle"):
        bundle = Path(spec["bundle"]).resolve()
        if bundle.suffix.casefold() != ".app" or not bundle.is_dir():
            raise ValueError("找不到该应用的 .app 安装包。")
        cmd = ["/usr/bin/open", "-n", "-a", str(bundle)]
        is_chromium = _is_chromium_bundle(bundle)
        if is_chromium:
            cmd.extend([
                "--args",
                f"--proxy-server={proxy_url}",
                f"--proxy-bypass-list={';'.join(bypass_list)}",
            ])
        proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True)
        try:
            rc = proc.wait(timeout=0.35)
        except subprocess.TimeoutExpired:
            Thread(target=_reap_process, args=(proc,), daemon=True).start()
        else:
            if rc != 0:
                raise ValueError(f"无法启动该应用（open 返回码 {rc}）。")
        return {"launched": spec.get("label", bundle.stem), "method": "mac-open",
                "proxyMethod": "chromium-flag" if is_chromium else "env-only", "port": port}

    exe = spec.get("executable") or (spec.get("paths") or [None])[0]
    if not isinstance(exe, str) or not exe:
        raise ValueError("找不到可执行程序路径。")
    exe_path = Path(exe).resolve()
    if not exe_path.is_file() or not os.access(exe_path, os.X_OK):
        raise ValueError("目标程序不可执行。")
    proc = subprocess.Popen([str(exe_path)], env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    Thread(target=_reap_process, args=(proc,), daemon=True).start()
    return {"launched": spec.get("label", exe_path.name), "method": "exec", "port": port}
