"""Atomic local workspace storage. Credentials are opt-in and DPAPI protected."""

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import secrets


def workspace_root():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    return base / "PawapoDiff" / "workspace"


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def protect(value, decrypt=False):
    if os.name != "nt":
        raise ValueError(
            "APIキーの保存はWindowsのDPAPIが利用できる環境のみ対応します。保存をOFFにしてください。"
        )

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_byte))]

    raw = base64.b64decode(value) if decrypt else value.encode("utf-8")
    buffer = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    target = Blob()
    crypt = ctypes.windll.crypt32
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not function(
        ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)
    ):
        raise ValueError(
            "WindowsによるAPIキーの保護・復元に失敗しました。キーを再入力してください。"
        )
    try:
        result = ctypes.string_at(target.data, target.size)
        return (
            result.decode("utf-8")
            if decrypt
            else base64.b64encode(result).decode("ascii")
        )
    finally:
        ctypes.windll.kernel32.LocalFree(target.data)


class InstanceLock:
    """OS-owned lock; crash recovery never relies on a stale PID file."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.stream = (self.root / "instance.lock").open("a+b")
        self.acquired = False
        self.stream.seek(0)
        # Windows byte-range locks prohibit reading the locked byte in another handle.
        # File metadata remains readable, so initialize without touching that region.
        if os.fstat(self.stream.fileno()).st_size == 0:
            self.stream.write(b"0")
            self.stream.flush()
        self.stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.acquired = True
        except OSError:
            self.stream.close()

    def close(self):
        if self.acquired:
            if os.name == "nt":
                import msvcrt

                self.stream.seek(0)
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
            self.stream.close()
            self.acquired = False
