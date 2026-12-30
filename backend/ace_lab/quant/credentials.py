"""Local BRAIN credentials. Only masked metadata is exposed to callers of status()."""

import base64
import json
import os
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any


def mask_email(email: str) -> str:
    parts = email.split("@")
    if len(parts) != 2 or not all(parts) or any(c.isspace() for c in email):
        return "***"
    local, domain = parts
    return f"{local[:1] if len(local) <= 2 else local[:2]}***@{domain}"


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(mode=0o755 if os.name == "nt" else 0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete_on_close=False) as f:
        os.chmod(f.name, 0o600)
        json.dump(data, f, ensure_ascii=False, allow_nan=False)
        f.close()
        os.replace(f.name, path)


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    _ENTROPY = b"ace-lab-brain-credentials-v1"

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _blob_ptr = ctypes.POINTER(DATA_BLOB)
    _args = [_blob_ptr, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, _blob_ptr]
    crypt32.CryptProtectData.argtypes = [_blob_ptr, wintypes.LPCWSTR, *_args]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [_blob_ptr, ctypes.POINTER(wintypes.LPWSTR), *_args]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL

    def _dpapi(data: bytes, *, decrypt: bool = False) -> bytes:
        operation = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
        source = DATA_BLOB(len(data), ctypes.create_string_buffer(data))
        entropy = DATA_BLOB(len(_ENTROPY), ctypes.create_string_buffer(_ENTROPY))
        out_blob = DATA_BLOB()
        try:
            if not operation(
                ctypes.byref(source),
                None,
                ctypes.byref(entropy),
                None,
                None,
                CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(out_blob),
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            if out_blob.pbData:
                kernel32.LocalFree(out_blob.pbData)


_SCHEME, _FIELD = ("dpapi", "ciphertext") if os.name == "nt" else ("file_0600", "payload")


class CredentialStore:
    def __init__(self, path: Path):
        self.path = path

    def save(self, email: str, password: str) -> dict:
        if not all(isinstance(v, str) and v for v in (email, password)):
            raise ValueError("Email and password are required")
        raw = json.dumps({"email": email, "password": password}, ensure_ascii=False).encode()
        if os.name == "nt":
            raw = _dpapi(raw)
        _write_json(
            self.path,
            {
                "scheme": _SCHEME,
                "email_hint": mask_email(email),
                _FIELD: base64.b64encode(raw).decode("ascii"),
                "updated_at": time.time(),
            },
        )
        return self.status()

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return {}
        if not isinstance(data, dict) or data.get("scheme") != _SCHEME:
            return {}
        if not all(isinstance(data.get(k), str) and data[k] for k in ("email_hint", _FIELD)):
            return {}
        return data

    def load(self) -> tuple[str, str] | None:
        data = self._read()
        if not data:
            return None
        try:
            raw = base64.b64decode(data[_FIELD], validate=True)
            if os.name == "nt":
                raw = _dpapi(raw, decrypt=True)
            obj = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(obj, dict):
            return None
        email, password = obj.get("email"), obj.get("password")
        if not all(isinstance(v, str) and v for v in (email, password)):
            return None
        return email, password

    def status(self) -> dict:
        data = self._read()
        return {
            "credentials_saved": bool(data),
            "saved_email_hint": data.get("email_hint"),
            "storage_scheme": data.get("scheme"),
        }

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)
