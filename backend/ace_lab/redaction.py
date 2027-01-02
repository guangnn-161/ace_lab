"""Scrub untrusted text before logging, broadcasting or exporting it."""

import os
import re
from pathlib import PurePath, PureWindowsPath
from typing import Any

_MASK = "[REDACTED]"
_CREDENTIAL = re.compile(
    r"(?i)\bbearer\s+[^\s,;\"']+|(?<![A-Za-z0-9])(?:sk-|AIza|ghp_|xox[a-z]*-)[\w.-]+"
)
_TELEGRAM = re.compile(r"(?i)(?:https?://)?api\.telegram\.org/bot[^/\s]+|\b[0-9]{6,}:[a-z0-9_-]{25,}")
_VERIFICATION = re.compile(
    r"(?i)https?://\S*(?:withpersona\.com|worldquantbrain\.com/authentication/)\S*"
    r"|\binq_[a-z0-9]+"
)
_COOKIE_HEADER = re.compile(r"(?i)\b(?:set-)?cookie[ \t]*:[^\r\n]*")
_KEY = (
    r"(?:[\w.-]+[_-])?(?:password|passwd|token|secret|api[_-]?key|authorization"
    r"|cookie|ticket(?:_id)?|auth_id|sessionid|sid|chat_id)"
)
_SECRET_KEY = re.compile(_KEY, re.IGNORECASE)
_ASSIGNMENT = re.compile(
    rf"""(?i)(\b{_KEY}["']?\s*[:=]\s*)"""
    r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?:bearer\s+)?[^\s,;&}\]]+)"""
)


def redact_text(text: str, token: str | None = None) -> str:
    text = _COOKIE_HEADER.sub(_MASK, text)
    text = _VERIFICATION.sub(_MASK, text)
    text = _TELEGRAM.sub(_MASK, text)
    text = re.sub(r"(?i)\bt=[^\s,;&]+", "t=" + _MASK, text)
    if token:
        text = text.replace(token, _MASK)
    for name in ("ACE_LAB_KATYUSHA_TOKEN", "ACE_LAB_WEBVIEW_RPC_TOKEN", "ACE_LAB_TELEGRAM_BOT_TOKEN"):
        active = os.getenv(name, "")
        if len(active) >= 6:
            text = text.replace(active, _MASK)
    cleaned = _ASSIGNMENT.sub(lambda m: m[1] + _MASK, text)
    return _CREDENTIAL.sub(_MASK, cleaned)


def redact_obj(value: Any, token: str | None = None) -> Any:
    if isinstance(value, str):
        return redact_text(value.replace(token, _MASK) if token else value)
    if isinstance(value, dict):
        return {
            redact_obj(key, token) if isinstance(key, str) else key: _MASK
            if _SECRET_KEY.fullmatch(str(key))
            else redact_obj(item, token)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return type(value)(redact_obj(item, token) for item in value)
    return value


def is_secret_filename(path: str | PurePath) -> bool:
    candidate = PureWindowsPath(str(path).casefold())
    name = candidate.name
    return (
        "secrets" in candidate.parts
        or name.startswith(".env")
        or name in {"auth.json", "account.json", "session.pkl", "brain_credentials.json"}
        or name.endswith((".key", ".pem"))
    )
