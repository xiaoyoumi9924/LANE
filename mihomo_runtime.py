"""Managed embedded Mihomo kernel lifecycle (user-mode process & privileged service IPC)."""
from collections import deque
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import NamedTuple

from adapter import AdapterError, RealAdapter
from direct_proxy import _relay
from mihomo_config import build_runtime_config, render_yaml

DEFAULT_SERVICE_SOCKET = "/var/run/proxypanel-service.sock"
DEFAULT_SERVICE_PLIST = "/Library/LaunchDaemons/local.proxypanel.service.plist"
SERVICE_PROTOCOL_VERSION = "4"
_MAX_IPC_RESPONSE = 256 * 1024


def find_bundled_mihomo(base_dir=None):
    """Locate an executable bundled Mihomo binary, or return None."""
    env_bin = os.environ.get("PROXY_PANEL_MIHOMO_BIN", "").strip()
    root = Path(__file__).resolve().parent if base_dir is None else Path(base_dir)
    candidates = []
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.extend([
        root / "mihomo",
        root / "bin" / "mihomo",
    ])
    for cand in candidates:
        try:
            resolved = cand.resolve()
            if resolved.is_file() and os.access(resolved, os.X_OK):
                return str(resolved)
        except OSError:
            continue
    return None


def _write_text_atomic(target, text, mode=0o600):
    target.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                         prefix=".mihomo-cfg-", delete=False)
    tmp = Path(handle.name)
    try:
        os.chmod(tmp, mode)
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        os.chmod(target, mode)
    finally:
        tmp.unlink(missing_ok=True)


def _choose_user_socket_path(work_dir):
    candidate = work_dir / "ctrl.sock"
    if len(str(candidate).encode("utf-8")) <= 98:
        return str(candidate)
    uid = os.getuid() if hasattr(os, "getuid") else 0
    return f"/tmp/pp-mihomo-{uid}-{secrets.token_hex(4)}.sock"


def _wait_ctrl_ready(sock_path, proc=None, timeout=8.0):
    deadline = time.monotonic() + timeout
    endpoint = "unix://" + sock_path
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        if os.path.exists(sock_path):
            try:
                if stat.S_ISSOCK(os.stat(sock_path).st_mode):
                    probe = RealAdapter(endpoint, "", {}, {})
                    try:
                        probe._request("/configs", timeout=1.5)
                        return True
                    finally:
                        probe.close()
            except (OSError, AdapterError):
                pass
        time.sleep(0.1)
    return False


def _preflight(binary, config):
    """Check a private candidate without touching either runner's working config."""
    if not binary:
        raise AdapterError("找不到用于预检的内置 Mihomo。")
    try:
        with tempfile.TemporaryDirectory(prefix="pp-check-") as work:
            path = Path(work) / "config.yaml"
            (path.parent / "providers").mkdir()
            _write_text_atomic(path, render_yaml(config))
            result = subprocess.run(
                [binary, "-t", "-d", work, "-f", str(path)], timeout=10,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if result.returncode:
                raise AdapterError("候选内核配置未通过校验，已取消切换。")
    except (OSError, subprocess.SubprocessError):
        raise AdapterError("内核配置预检失败或超时，已取消切换。") from None


def _listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.45):
            return True
    except OSError:
        return False


class LanNetwork(NamedTuple):
    interface: str
    address: ipaddress.IPv4Interface
    identity: tuple  # In memory only. Never include gateway identifiers in responses.

    def trusted(self, requested):
        local = self.address.network
        if local.prefixlen > 30 or not any(local.subnet_of(ipaddress.ip_network(block))
                                           for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            raise ValueError("共享需要当前主接口具有可识别的 IPv4 私网网段。")
        if requested == "":
            return ipaddress.ip_network((self.address.ip, max(24, local.prefixlen)), strict=False)
        try:
            if not isinstance(requested, str):
                raise ValueError
            trusted = ipaddress.IPv4Network(requested)
            if trusted.prefixlen < 24 or not trusted.subnet_of(local):
                raise ValueError
            return trusted
        except ValueError:
            raise ValueError(f"请填写 {local} 内的单个 IPv4 地址或 /24 至 /32 网段。") from None


def current_lan():
    """Read only the primary physical IPv4 service and cached router identity."""
    def read(command, data=""):
        return subprocess.run(command, input=data, text=True, capture_output=True,
                              timeout=0.8, check=True).stdout

    def show(key):
        return read(["/usr/sbin/scutil"], f"open\nshow State:/Network/{key}/IPv4\nquit\n")

    def field(raw, key):
        match = re.search(rf"(?m)^\s*{key}\s*:\s*(\S+)\s*$", raw)
        if not match:
            raise ValueError
        return match[1]

    def single(raw, key):
        match = re.search(rf"{key}\s*:\s*<array>\s*\{{\s*0\s*:\s*([\d.]+)\s*\}}", raw)
        if not match:
            raise ValueError
        return match[1]

    try:
        if sys.platform != "darwin":
            raise ValueError
        primary = show("Global")
        name, service = field(primary, "PrimaryInterface"), field(primary, "PrimaryService")
        if not re.fullmatch(r"en[0-9]+", name) or not re.fullmatch(r"[a-zA-Z0-9-]+", service):
            raise ValueError
        raw = show("Service/" + service)
        addr = ipaddress.IPv4Interface(single(raw, "Addresses") + "/" + single(raw, "SubnetMasks"))
        router = str(ipaddress.IPv4Address(field(primary, "Router")))
        if field(raw, "InterfaceName") != name or field(raw, "Router") != router:
            raise ValueError
        # Lookup only. No ARP request or probe. A missing entry is not a trusted network.
        arp = read(["/usr/sbin/arp", "-n", router])
        mac = re.search(r"\bat ((?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}) on " + name + r"\b", arp)
        if not mac:
            raise ValueError
        return LanNetwork(name, addr, (service, router, mac[1]))
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError("无法核对主网络、IPv4 地址或网关身份，局域网共享已停用。") from None


class LanShare:
    """A bounded TCP-only relay. No listener, client or permission survives this process."""

    def __init__(self, network, cidr, port, check_runner):
        self.network = network
        self.trusted = network.trusted(cidr)
        self.port = port
        self.check_runner = check_runner
        self.stopped = threading.Event()
        self.slots = threading.BoundedSemaphore(64)
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            # Darwin IP_BOUND_IF. Refuse to share if binding to this interface fails.
            self.listener.setsockopt(socket.IPPROTO_IP, 25, socket.if_nametoindex(network.interface))
            self.listener.bind((str(network.address.ip), port))
            self.listener.listen(32)
            self.listener.setblocking(False)
            threading.Thread(target=self._serve, daemon=True).start()
        except Exception:
            self.close()
            raise

    def close(self):
        self.stopped.set()
        self.listener.close()

    def _serve(self):
        last_check = time.time()
        try:
            while not self.stopped.is_set():
                ready = select.select([self.listener], [], [], 1)[0]
                # Recheck before forwarding even the first byte, and while idle.
                # A different router on the same subnet also revokes consent.
                if (self.stopped.is_set() or not self.check_runner() or current_lan() != self.network
                        or not 0 <= time.time() - last_check <= 6):
                    return
                last_check = time.time()  # Long gaps (e.g. sleep) require new consent.
                if not ready:
                    continue
                for _ in range(32):
                    try:
                        client, (peer, _) = self.listener.accept()
                    except BlockingIOError:
                        break
                    if ipaddress.IPv4Address(peer) not in self.trusted or not self.slots.acquire(False):
                        client.close()
                        continue
                    try:
                        threading.Thread(target=self._forward, args=(client,), daemon=True).start()
                    except RuntimeError:
                        client.close()
                        return
                # Bound subprocess checks under connection bursts or rejected clients.
                self.stopped.wait(0.1)
        except (OSError, ValueError, AdapterError):
            pass
        finally:
            self.close()

    def _forward(self, client):
        try:
            with client:
                if self.stopped.is_set():
                    return
                with socket.create_connection(("127.0.0.1", self.port), timeout=1) as upstream:
                    _relay(client, upstream, {"upload": 0, "download": 0}, self.stopped, threading.Lock())
        except OSError:
            pass
        finally:
            self.slots.release()


def _local_config(config):
    cfg = {**config, "external-controller": "", "allow-lan": False, "bind-address": "127.0.0.1"}
    for key in ("external-controller-tls", "external-controller-pipe", "listeners", "tunnels",
                "port", "socks-port", "redir-port", "tproxy-port", "ss-config", "vmess-config"):
        cfg.pop(key, None)
    if isinstance(cfg.get("dns"), dict):
        cfg["dns"] = {**cfg["dns"], "listen": "127.0.0.1:0"}
    return cfg


class UserMihomoRunner:
    """Runs the bundled Mihomo binary as an unprivileged child process."""

    def __init__(self, binary_path, data_dir):
        self.binary_path = binary_path
        self.work_dir = Path(data_dir) / "mihomo"
        self.config_path = self.work_dir / "config.yaml"
        self.ctrl_socket = ""
        self._lock = threading.RLock()
        self._proc = None
        self._logs = deque(maxlen=250)

    @property
    def running(self):
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def last_log(self):
        with self._lock:
            for line in reversed(self._logs):
                text = line.strip()
                if text:
                    return text[:180]
            return ""

    def logs(self, limit=200):
        with self._lock:
            return list(self._logs)[-max(1, int(limit)):]

    def _drain(self, pipe):
        try:
            for line in iter(pipe.readline, ""):
                if not line:
                    break
                with self._lock:
                    self._logs.append(line.rstrip("\r\n"))
        except OSError:
            pass
        finally:
            try:
                pipe.close()
            except OSError:
                pass

    def start(self, config_dict):
        with self._lock:
            if not self.binary_path or not os.access(self.binary_path, os.X_OK):
                raise AdapterError("未找到可执行的内置 Mihomo 内核。")
            self.work_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.work_dir, 0o700)
            except OSError:
                pass
            (self.work_dir / "providers").mkdir(parents=True, exist_ok=True)
            candidate_socket = _choose_user_socket_path(self.work_dir)
            cfg = _local_config(config_dict)
            cfg["external-controller-unix"] = candidate_socket
            if isinstance(cfg.get("tun"), dict):
                cfg["tun"] = {**cfg["tun"], "enable": False}
            _write_text_atomic(self.config_path, render_yaml(cfg))
            # Failed writes must leave the previous control channel usable.
            self.stop()
            self.ctrl_socket = candidate_socket
            try:
                os.unlink(self.ctrl_socket)
            except FileNotFoundError:
                pass
            self._logs.clear()
            try:
                proc = subprocess.Popen(
                    [self.binary_path, "-d", str(self.work_dir), "-f", str(self.config_path)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    errors="replace",
                )
            except OSError as exc:
                raise AdapterError(f"无法启动内置 Mihomo 内核：{exc}") from None
            self._proc = proc
            threading.Thread(target=self._drain, args=(proc.stdout,), daemon=True).start()

        if not _wait_ctrl_ready(self.ctrl_socket, proc=proc, timeout=8.0):
            hint = self.last_log()
            self.stop()
            detail = f"（{hint}）" if hint else ""
            raise AdapterError(f"内置 Mihomo 启动超时或异常退出{detail}。")
        try:
            os.chmod(self.ctrl_socket, 0o600)
        except OSError:
            pass
        return "unix://" + self.ctrl_socket

    def reload(self, config_dict):
        with self._lock:
            if not self.running:
                return self.start(config_dict)
            cfg = _local_config(config_dict)
            cfg["external-controller-unix"] = self.ctrl_socket
            if isinstance(cfg.get("tun"), dict):
                cfg["tun"] = {**cfg["tun"], "enable": False}
            _write_text_atomic(self.config_path, render_yaml(cfg))
            endpoint = "unix://" + self.ctrl_socket
            cfg_path = str(self.config_path)
        reloader = RealAdapter(endpoint, "", {}, {})
        try:
            reloader._request("/configs?force=true", {"path": cfg_path}, method="PUT", timeout=8)
        finally:
            reloader.close()
        return endpoint

    def stop(self):
        with self._lock:
            proc = self._proc
            sock_path = self.ctrl_socket
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except (OSError, subprocess.SubprocessError):
                    pass
            except OSError:
                pass
        with self._lock:
            if proc is not None and proc.poll() is None:
                raise AdapterError("旧内核仍在运行，已取消重复启动。")
            self._proc = None
            self.ctrl_socket = ""
        if sock_path:
            try:
                os.unlink(sock_path)
            except OSError:
                pass


class ServiceMihomoRunner:
    """IPC client talking to the root LaunchDaemon `ProxyPanelService`."""

    def __init__(self, data_dir, service_socket=DEFAULT_SERVICE_SOCKET, plist_path=DEFAULT_SERVICE_PLIST):
        self.data_dir = Path(data_dir)
        self.token_file = self.data_dir / ".service-token"
        self.service_socket = service_socket
        self.plist_path = Path(plist_path)
        self.ctrl_socket = ""

    def _read_token(self):
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
            return token if len(token) >= 16 else ""
        except OSError:
            return ""

    def _ipc(self, payload, timeout=12.0):
        token = self._read_token()
        if not token:
            raise AdapterError("未找到服务访问令牌，请重新安装服务模式。")
        if not os.path.exists(self.service_socket):
            raise AdapterError("系统服务未运行，请先安装或启动服务模式。")
        req = json.dumps({**payload, "token": token}, ensure_ascii=False).encode("utf-8") + b"\n"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(self.service_socket)
            sock.sendall(req)
            buf = bytearray()
            while b"\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > _MAX_IPC_RESPONSE:
                    raise AdapterError("系统服务返回响应过大。")
            if not buf:
                raise AdapterError("系统服务未返回响应。")
            line = bytes(buf.split(b"\n", 1)[0])
            resp = json.loads(line.decode("utf-8"))
            if not isinstance(resp, dict):
                raise AdapterError("系统服务返回格式无效。")
            if not resp.get("ok"):
                raise AdapterError(str(resp.get("error") or "系统服务执行失败。"))
            return resp
        except AdapterError:
            raise
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise AdapterError(f"无法连接系统服务：{exc}") from None
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def status(self):
        installed = self.plist_path.exists()
        token_present = bool(self._read_token())
        socket_present = os.path.exists(self.service_socket)
        base = {
            "installed": installed,
            "running": False,
            "outdated": False,
            "tokenPresent": token_present,
            "mihomoRunning": False,
            "tunEnabled": False,
            "version": "",
            "ctrlSocket": "",
        }
        if not socket_present or not token_present:
            return base
        try:
            resp = self._ipc({"action": "status"}, timeout=2.5)
            ver = str(resp.get("version") or "")
            base.update({
                "installed": True,
                "running": True,
                "outdated": ver != SERVICE_PROTOCOL_VERSION,
                "mihomoRunning": resp.get("mihomoRunning") if type(resp.get("mihomoRunning")) is bool else None,
                "tunEnabled": bool(resp.get("tunEnabled")),
                "version": ver,
                "ctrlSocket": str(resp.get("ctrlSocket") or ""),
            })
        except AdapterError:
            pass
        return base

    def start(self, config_dict, tun_enabled=False):
        resp = self._ipc({"action": "start", "config": _local_config(config_dict), "tunEnabled": bool(tun_enabled)}, timeout=15.0)
        sock_path = str(resp.get("ctrlSocket") or "")
        if not sock_path or not sock_path.startswith("/"):
            raise AdapterError("系统服务未返回有效的内核控制通道。")
        self.ctrl_socket = sock_path
        if not _wait_ctrl_ready(sock_path, timeout=8.0):
            raise AdapterError("服务模式已启动内核，但控制通道尚未就绪。")
        return "unix://" + sock_path

    def reload(self, config_dict, tun_enabled=False):
        resp = self._ipc({"action": "reload", "config": _local_config(config_dict), "tunEnabled": bool(tun_enabled)}, timeout=15.0)
        sock_path = str(resp.get("ctrlSocket") or self.ctrl_socket)
        if not sock_path:
            raise AdapterError("系统服务未返回有效的内核控制通道。")
        self.ctrl_socket = sock_path
        return "unix://" + sock_path

    def logs(self, limit=200):
        try:
            resp = self._ipc({"action": "logs", "limit": int(limit)}, timeout=3.0)
            lines = resp.get("lines")
            return list(lines[-limit:]) if isinstance(lines, list) else []
        except AdapterError:
            return []

    def stop(self):
        reply = self._ipc({"action": "stop"}, timeout=5.0)
        if reply.get("mihomoRunning") is not False:
            raise AdapterError("服务内核退出未确认，请检查内核状态。")
        self.ctrl_socket = ""


class EmbeddedMihomoManager:
    """Coordinates embedded Mihomo across unprivileged user mode and root service mode."""

    def __init__(self, data_dir, base_dir=None, service_socket=DEFAULT_SERVICE_SOCKET,
                 plist_path=DEFAULT_SERVICE_PLIST):
        self.data_dir = Path(data_dir)
        self.binary_path = find_bundled_mihomo(base_dir=base_dir)
        self.user_runner = UserMihomoRunner(self.binary_path, self.data_dir) if self.binary_path else None
        self.service_runner = ServiceMihomoRunner(self.data_dir, service_socket=service_socket, plist_path=plist_path)
        self._lock = threading.RLock()
        self.active_mode = None  # None | "user" | "service"
        self.ctrl_endpoint = ""
        self.transition_id = 0
        self._mixed_port = None

    @property
    def available(self):
        return bool(self.binary_path)

    def service_status(self):
        return self.service_runner.status()

    def lan_identity(self, runner, port):
        """Tie consent to this instance of the managed Unix control socket."""
        with self._lock:
            endpoint = self.ctrl_endpoint
            if (runner != self.active_mode or port != self._mixed_port or not endpoint.startswith("unix:///")
                    or (runner == "user" and not self.user_runner.running)):
                raise ValueError("当前内核已变化，请重新核对共享范围。")
            try:
                info = os.stat(endpoint[7:])
                probe = RealAdapter(endpoint, "", {}, {})
                try:
                    cfg = probe._request("/configs", timeout=1)
                finally:
                    probe.close()
                if (stat.S_ISSOCK(info.st_mode) and isinstance(cfg, dict)
                        and cfg.get("mixed-port") == port and cfg.get("allow-lan") is False
                        and cfg.get("bind-address") == "127.0.0.1"):
                    return self.transition_id, info.st_dev, info.st_ino, info.st_ctime_ns
            except (OSError, AdapterError):
                pass
            raise ValueError("无法核对内核的本机监听范围，已暂停共享。")

    def status(self):
        with self._lock:
            svc = self.service_status()
            # Keep ownership even after a confirmed exit, until stop or recovery.
            alive = False
            if self.active_mode == "user":
                alive = bool(self.user_runner and self.user_runner.running)
            elif self.active_mode == "service":
                alive = svc.get("mihomoRunning") if svc.get("running") else None
            return {
                "available": self.available,
                "active": alive is True,
                "process": "unknown" if alive is None else "running" if alive else "exited",
                "runner": self.active_mode or "none",
                "mixedPort": self._mixed_port,
                "ctrlEndpoint": self.ctrl_endpoint,
                "service": svc,
            }

    def health(self, port, tun):
        with self._lock:
            st = self.status()
            endpoint = st["ctrlEndpoint"]
            if st["runner"] == "service" and st["service"].get("running"):
                path = st["service"].get("ctrlSocket")
                endpoint = "unix://" + path if path else ""
            actual_port = actual_tun = None
            control = False
            if endpoint and st["process"] != "exited":
                try:
                    probe = RealAdapter(endpoint, "", {}, {})
                    try:
                        cfg = probe._request("/configs", timeout=1.5)
                    finally:
                        probe.close()
                    if isinstance(cfg, dict):
                        control = True
                        value = cfg.get("mixed-port")
                        if type(value) is int and 1 <= value <= 65535:
                            actual_port = value
                        value = cfg.get("tun")
                        if isinstance(value, dict) and type(value.get("enable")) is bool:
                            actual_tun = value["enable"]
                except (AdapterError, OSError, ValueError):
                    pass
            listening = st["runner"] != "none" and _listening(port)
            return {
                "runner": st["runner"], "process": st["process"], "control": control,
                "listening": listening, "actualPort": actual_port, "actualTun": actual_tun,
                "healthy": (st["active"] and control and endpoint == self.ctrl_endpoint
                            and listening and actual_port == port and actual_tun is tun),
            }

    def start(self, profiles, subscriptions, direct_servers, credentials=None,
              options=None, prefer_service=True):
        opts = dict(options or {})
        want_tun = bool(opts.get("tunEnabled", False))
        config_dict = build_runtime_config(profiles, subscriptions, direct_servers,
                                           credentials=credentials, options={**opts, "tunEnabled": want_tun})
        port = config_dict["mixed-port"]
        if "mixedPort" in opts and opts["mixedPort"] != port:
            raise AdapterError("内核混合端口无效。")
        _preflight(self.binary_path, config_dict)
        with self._lock:
            st = self.status()
            svc = st["service"]
            ready = svc["running"] and not svc.get("outdated")
            use_service = ready and (prefer_service or want_tun)
            mode = "service" if use_service else "user"
            if (want_tun or opts.get("requiredRunner") == "service") and not ready:
                if svc.get("outdated"):
                    raise AdapterError("SERVICE_UPGRADE_REQUIRED: 系统服务版本过旧，请先更新服务模式。")
                raise AdapterError("服务模式不可用，无法按原设置启动。")
            if opts.get("requiredRunner", mode) != mode:
                raise AdapterError("内核运行方式已变化，请重新确认。")
            if not use_service and not self.user_runner:
                raise AdapterError("应用未内置 Mihomo 内核二进制，无法启动内置模式。")
            if (st["process"] == "unknown" or (svc.get("installed") and not svc["running"])
                    or (svc["running"] and svc.get("mihomoRunning") is None)):
                raise AdapterError("无法确认服务进程状态，已暂停启动，请先检查系统服务。")
            service_alive = svc.get("mihomoRunning") is True
            if service_alive and self.active_mode != "service" and not use_service:
                raise AdapterError("服务内核仍在运行，无法启动用户内核。")
            reusing = st["active"] and port == self._mixed_port
            if not reusing and not (self.active_mode is None and service_alive) and _listening(port):
                raise AdapterError("候选混合端口已被占用，请修改端口后重试。")

            # From here on a failure may have interrupted the previous runner.
            self.transition_id += 1
            if use_service and self.user_runner and self.user_runner.running:
                self.user_runner.stop()
            if not use_service and service_alive:
                self.service_runner.stop()
                stopped = self.service_status()
                if not stopped["running"] or stopped.get("mihomoRunning") is not False:
                    raise AdapterError("无法确认服务内核已退出，已暂停启动用户内核。")
            if reusing and mode != self.active_mode and _listening(port):
                raise AdapterError("原内核停止后混合端口仍被占用，已暂停启动。")
            self.active_mode = mode
            self.ctrl_endpoint = ""
            self._mixed_port = port
            endpoint = (self.service_runner.start(config_dict, tun_enabled=want_tun)
                        if use_service else self.user_runner.start(config_dict))
            self.ctrl_endpoint = endpoint
            if not self.health(port, want_tun)["healthy"]:
                raise AdapterError("内核启动后的进程、控制通道、混合端口或 TUN 未通过核对。")
            return endpoint, mode

    def reload(self, profiles, subscriptions, direct_servers, credentials=None, options=None):
        opts = dict(options or {})
        with self._lock:
            mode = self.active_mode
        if not mode:
            return self.start(profiles, subscriptions, direct_servers, credentials=credentials, options=opts)
        want_tun = bool(opts.get("tunEnabled", False)) and mode == "service"
        config_dict = build_runtime_config(profiles, subscriptions, direct_servers,
                                           credentials=credentials, options={**opts, "tunEnabled": want_tun})
        with self._lock:
            port = config_dict["mixed-port"]
            if port != self._mixed_port and _listening(port):
                raise AdapterError("候选混合端口已被占用，请修改端口后重试。")
            if mode == "service":
                svc = self.service_status()
                if not svc["running"] or svc.get("outdated") or svc.get("mihomoRunning") is not True:
                    raise AdapterError("无法确认服务内核运行中，请先在设置中检查内核。")
                endpoint = self.service_runner.reload(config_dict, tun_enabled=want_tun)
            else:
                if not self.user_runner.running:
                    raise AdapterError("用户内核已退出，请先在设置中恢复内核。")
                endpoint = self.user_runner.reload(config_dict)
            self.ctrl_endpoint = endpoint
            if not self.health(port, want_tun)["healthy"]:
                raise AdapterError("重载后控制通道、监听端口或 TUN 未通过核对。")
            self._mixed_port = port
            return endpoint, mode

    def get_logs(self, limit=200):
        limit = max(10, min(int(limit), 500))
        with self._lock:
            mode = self.active_mode
        if mode == "service":
            return {"source": "service", "lines": self.service_runner.logs(limit=limit)}
        if self.user_runner:
            return {"source": "user", "lines": self.user_runner.logs(limit=limit)}
        return {"source": "none", "lines": []}

    def stop(self):
        with self._lock:
            if self.user_runner:
                self.user_runner.stop()
            if self.active_mode == "service":
                self.service_runner.stop()
            self.active_mode = None
            self.ctrl_endpoint = ""
            self._mixed_port = None
