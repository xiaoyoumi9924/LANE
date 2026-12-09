"""Cross-platform credential storage abstraction for direct upstream proxies."""
import base64
import os
import re
import shutil
import subprocess
import sys
from threading import RLock

KEY_REG = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")
_B64_PREFIX = "b64:"


def _validate_key(key):
    if not isinstance(key, str) or not KEY_REG.fullmatch(key):
        raise ValueError("凭据标识无效。")
    return key


def _encode_secret(secret):
    if not isinstance(secret, str):
        raise ValueError("密码必须为字符串。")
    return _B64_PREFIX + base64.b64encode(secret.encode("utf-8")).decode("ascii")


def _decode_secret(raw):
    if not isinstance(raw, str):
        return ""
    if raw.startswith(_B64_PREFIX):
        try:
            return base64.b64decode(raw[len(_B64_PREFIX):].encode("ascii"), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return ""
    return raw


class CredentialStore:
    """Base credential store interface shared across macOS, Windows, and Linux."""

    backend_name = "base"
    persistent = False

    def get(self, key):
        raise NotImplementedError

    def set(self, key, secret):
        raise NotImplementedError

    def delete(self, key):
        raise NotImplementedError


class MemoryCredentialStore(CredentialStore):
    """In-memory credential store for tests and headless fallback."""

    backend_name = "memory"
    persistent = False

    def __init__(self):
        self._lock = RLock()
        self._data = {}

    def get(self, key):
        _validate_key(key)
        with self._lock:
            return self._data.get(key, "")

    def set(self, key, secret):
        _validate_key(key)
        if not isinstance(secret, str):
            raise ValueError("密码必须为字符串。")
        with self._lock:
            if secret == "":
                self._data.pop(key, None)
            else:
                self._data[key] = secret

    def delete(self, key):
        _validate_key(key)
        with self._lock:
            self._data.pop(key, None)


class MacKeychainStore(CredentialStore):
    """macOS Keychain store using /usr/bin/security with stdin interactive commands."""

    backend_name = "keychain"
    persistent = True

    def __init__(self, service="local.proxypanel.direct"):
        self.service = _validate_key(service)
        self._lock = RLock()
        self._key_locks = {}
        self._cache = {}

    def _lock_for(self, key):
        with self._lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = RLock()
                self._key_locks[key] = lock
            return lock

    def get(self, key):
        _validate_key(key)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        with self._lock_for(key):
            with self._lock:
                if key in self._cache:
                    return self._cache[key]
            try:
                res = subprocess.run(
                    ["/usr/bin/security", "find-generic-password", "-s", self.service, "-a", key, "-w"],
                    capture_output=True, text=True, check=False, timeout=25,
                )
            except (OSError, subprocess.SubprocessError):
                return ""
            if res.returncode == 0:
                secret = _decode_secret(res.stdout.rstrip("\r\n"))
                with self._lock:
                    self._cache[key] = secret
                return secret
            # errSecItemNotFound (44): cache negative lookup so passwordless servers do not spawn security per connection.
            if res.returncode == 44:
                with self._lock:
                    self._cache[key] = ""
            return ""

    def set(self, key, secret):
        _validate_key(key)
        if secret == "":
            self.delete(key)
            return
        encoded = _encode_secret(secret)
        # Pass the password over stdin to `security -i` so it never appears in process argv.
        script = f'add-generic-password -U -s "{self.service}" -a "{key}" -w "{encoded}"\n'
        with self._lock_for(key):
            try:
                res = subprocess.run(
                    ["/usr/bin/security", "-i"],
                    input=script, capture_output=True, text=True, check=False, timeout=25,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError("无法将代理密码写入 macOS 钥匙串。") from exc
            stderr_low = (res.stderr or "").lower()
            if res.returncode != 0 or any(tok in stderr_low for tok in ("security:", "errsec", "execution error")):
                raise ValueError("无法将代理密码写入 macOS 钥匙串。")
            with self._lock:
                self._cache[key] = secret

    def delete(self, key):
        _validate_key(key)
        with self._lock_for(key):
            with self._lock:
                self._cache.pop(key, None)
            try:
                for _ in range(5):
                    res = subprocess.run(
                        ["/usr/bin/security", "delete-generic-password", "-s", self.service, "-a", key],
                        capture_output=True, text=True, check=False, timeout=25,
                    )
                    if res.returncode == 44:
                        with self._lock:
                            self._cache[key] = ""
                        break
                    if res.returncode != 0:
                        break
                else:
                    with self._lock:
                        self._cache[key] = ""
            except (OSError, subprocess.SubprocessError):
                pass


class LinuxSecretServiceStore(CredentialStore):
    """Linux Secret Service store backed by `secret-tool` (GNOME Keyring / KWallet)."""

    backend_name = "secret-service"
    persistent = True

    def __init__(self, service="local.proxypanel.direct"):
        self.service = _validate_key(service)
        self._lock = RLock()
        self._key_locks = {}
        self._cache = {}

    def _lock_for(self, key):
        with self._lock:
            lock = self._key_locks.get(key)
            if lock is None:
                lock = RLock()
                self._key_locks[key] = lock
            return lock

    def get(self, key):
        _validate_key(key)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        with self._lock_for(key):
            with self._lock:
                if key in self._cache:
                    return self._cache[key]
            try:
                res = subprocess.run(
                    ["secret-tool", "lookup", "service", self.service, "account", key],
                    capture_output=True, text=True, check=False, timeout=25,
                )
            except (OSError, subprocess.SubprocessError):
                return ""
            if res.returncode == 0:
                secret = _decode_secret(res.stdout.rstrip("\r\n"))
                with self._lock:
                    self._cache[key] = secret
                return secret
            if res.returncode == 1 and not (res.stderr or "").strip():
                with self._lock:
                    self._cache[key] = ""
            return ""

    def set(self, key, secret):
        _validate_key(key)
        if secret == "":
            self.delete(key)
            return
        encoded = _encode_secret(secret)
        with self._lock_for(key):
            try:
                subprocess.run(
                    ["secret-tool", "store", f"--label=ProxyPanel ({key})",
                     "service", self.service, "account", key],
                    input=encoded, capture_output=True, text=True, check=True, timeout=25,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise ValueError("无法将代理密码写入系统密钥环。") from exc
            with self._lock:
                self._cache[key] = secret

    def delete(self, key):
        _validate_key(key)
        with self._lock_for(key):
            with self._lock:
                self._cache.pop(key, None)
            try:
                res = subprocess.run(
                    ["secret-tool", "clear", "service", self.service, "account", key],
                    capture_output=True, text=True, check=False, timeout=25,
                )
                if res.returncode == 0:
                    with self._lock:
                        self._cache[key] = ""
            except (OSError, subprocess.SubprocessError):
                pass


def default_credential_store():
    """Pick the best available OS-native credential store, falling back to memory."""
    if sys.platform == "darwin" and os.access("/usr/bin/security", os.X_OK):
        return MacKeychainStore()
    if sys.platform.startswith("linux") and shutil.which("secret-tool"):
        return LinuxSecretServiceStore()
    # Future extension point: `win32` can plug in a ctypes DPAPI / Windows Credential Manager store.
    return MemoryCredentialStore()
