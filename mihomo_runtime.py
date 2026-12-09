"""Managed embedded Mihomo kernel lifecycle (user-mode process & privileged service IPC)."""
from collections import deque
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import subprocess
import tempfile
import threading
import time

from adapter import AdapterError, RealAdapter
from mihomo_config import build_runtime_config, render_yaml

DEFAULT_SERVICE_SOCKET = "/var/run/proxypanel-service.sock"
DEFAULT_SERVICE_PLIST = "/Library/LaunchDaemons/local.proxypanel.service.plist"
SERVICE_PROTOCOL_VERSION = "2"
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
            self.stop()
            self.work_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.work_dir, 0o700)
            except OSError:
                pass
            (self.work_dir / "providers").mkdir(parents=True, exist_ok=True)
            self.ctrl_socket = _choose_user_socket_path(self.work_dir)
            try:
                os.unlink(self.ctrl_socket)
            except FileNotFoundError:
                pass
            except OSError:
                pass
            cfg = dict(config_dict)
            cfg["external-controller"] = ""
            cfg["external-controller-unix"] = self.ctrl_socket
            if isinstance(cfg.get("tun"), dict):
                cfg["tun"] = {**cfg["tun"], "enable": False}
            _write_text_atomic(self.config_path, render_yaml(cfg))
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
            cfg = dict(config_dict)
            cfg["external-controller"] = ""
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
            self._proc = None
            sock_path = self.ctrl_socket
            self.ctrl_socket = ""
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
                "mihomoRunning": bool(resp.get("mihomoRunning")),
                "tunEnabled": bool(resp.get("tunEnabled")),
                "version": ver,
                "ctrlSocket": str(resp.get("ctrlSocket") or ""),
            })
        except AdapterError:
            pass
        return base

    def start(self, config_dict, tun_enabled=False):
        resp = self._ipc({"action": "start", "config": config_dict, "tunEnabled": bool(tun_enabled)}, timeout=15.0)
        sock_path = str(resp.get("ctrlSocket") or "")
        if not sock_path or not sock_path.startswith("/"):
            raise AdapterError("系统服务未返回有效的内核控制通道。")
        self.ctrl_socket = sock_path
        if not _wait_ctrl_ready(sock_path, timeout=8.0):
            raise AdapterError("服务模式已启动内核，但控制通道尚未就绪。")
        return "unix://" + sock_path

    def reload(self, config_dict, tun_enabled=False):
        resp = self._ipc({"action": "reload", "config": config_dict, "tunEnabled": bool(tun_enabled)}, timeout=15.0)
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
        try:
            self._ipc({"action": "stop"}, timeout=5.0)
        except AdapterError:
            pass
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

    @property
    def available(self):
        return bool(self.binary_path)

    def service_status(self):
        return self.service_runner.status()

    def status(self):
        svc = self.service_status()
        with self._lock:
            user_alive = bool(self.user_runner and self.user_runner.running)
            if self.active_mode == "user" and not user_alive:
                self.active_mode = None
                self.ctrl_endpoint = ""
            if self.active_mode == "service" and not svc["mihomoRunning"]:
                self.active_mode = None
                self.ctrl_endpoint = ""
            return {
                "available": self.available,
                "active": self.active_mode is not None,
                "runner": self.active_mode or "none",
                "ctrlEndpoint": self.ctrl_endpoint,
                "service": svc,
            }

    def start(self, profiles, subscriptions, direct_servers, credentials=None,
              options=None, prefer_service=True):
        opts = dict(options or {})
        want_tun = bool(opts.get("tunEnabled", False))
        svc = self.service_status()
        service_ready = bool(svc["running"] and not svc.get("outdated"))
        use_service = bool(service_ready and (prefer_service or want_tun))
        if want_tun and not service_ready:
            if svc["running"] and svc.get("outdated"):
                raise AdapterError("SERVICE_UPGRADE_REQUIRED: 系统服务版本过旧，请先更新服务模式以启用 TUN。")
            raise AdapterError("开启 TUN 需要先安装并启动服务模式。")
        if not use_service and not self.user_runner:
            raise AdapterError("应用未内置 Mihomo 内核二进制，无法启动内置模式。")
        config_dict = build_runtime_config(profiles, subscriptions, direct_servers,
                                           credentials=credentials, options={**opts, "tunEnabled": want_tun})
        with self._lock:
            if use_service:
                if self.user_runner and self.user_runner.running:
                    self.user_runner.stop()
                endpoint = self.service_runner.start(config_dict, tun_enabled=want_tun)
                self.active_mode = "service"
                self.ctrl_endpoint = endpoint
                return endpoint, "service"
            if svc["mihomoRunning"]:
                self.service_runner.stop()
            endpoint = self.user_runner.start(config_dict)
            self.active_mode = "user"
            self.ctrl_endpoint = endpoint
            return endpoint, "user"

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
            if mode == "service":
                endpoint = self.service_runner.reload(config_dict, tun_enabled=want_tun)
                self.ctrl_endpoint = endpoint
                return endpoint, "service"
            endpoint = self.user_runner.reload(config_dict)
            self.ctrl_endpoint = endpoint
            return endpoint, "user"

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
            mode = self.active_mode
            self.active_mode = None
            self.ctrl_endpoint = ""
        if self.user_runner:
            self.user_runner.stop()
        if mode == "service":
            self.service_runner.stop()
