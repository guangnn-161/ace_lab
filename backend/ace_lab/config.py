"""Local configuration. Environment values override lab.toml at startup."""

import math
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

LAB_ROOT = Path(__file__).resolve().parents[2]
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def validate_http_url(value: str, *, loopback: bool = False) -> str:
    url = urlsplit(value)
    if (
        not url.hostname
        or url.scheme not in {"http", "https"}
        or (loopback and (url.scheme != "http" or url.hostname not in LOOPBACK))
        or url.username is not None
        or url.port == 0
        or any(c in value for c in "?#\\")
        or any(c.isspace() or ord(c) < 32 for c in value)
    ):
        raise ValueError("Invalid HTTP endpoint")
    return value


def load_toml(path: Path | str) -> dict[str, Any]:
    with Path(path).open("rb") as stream:
        return tomllib.load(stream)


def ensure_safe_subpath(root: Path | str, relative: Path | str) -> Path:
    """Reject rooted, drive-relative, traversal, alternate stream and escaping paths."""
    path = PureWindowsPath(relative)
    if (
        path.anchor
        or not path.parts
        or any(
            part == ".." or ":" in part or part.endswith((" ", ".")) or "\0" in part
            for part in path.parts
        )
    ):
        raise ValueError("Expected a relative path inside the workspace")
    base = Path(root).resolve()
    target = base.joinpath(*path.parts).resolve()
    if target == base or not target.is_relative_to(base):
        raise ValueError("Path escapes the workspace")
    return target


@dataclass(frozen=True, slots=True)
class Settings:
    home: Path = LAB_ROOT / ".ace-lab"
    config_dir: Path = LAB_ROOT / "config"
    host: str = "127.0.0.1"
    port: int = 8788
    katyusha_url: str = "http://127.0.0.1:8766"
    katyusha_token: str | None = field(default=None, repr=False)
    watch_tick_seconds: float = 0
    acp_timeout: float = 600.0
    webview_rpc_url: str | None = None
    webview_rpc_token: str | None = field(default=None, repr=False)
    master_bridge_secret: str | None = field(default=None, repr=False)
    sim_batch_size: int = 10
    sim_concurrency: int = 10
    bot_submit_enabled: bool = False
    bot_submit_env_override: bool | None = None
    telegram_enabled: bool = False
    telegram_expiry_warning_seconds: int = 900
    telegram_poll_seconds: float = 60.0
    telegram_max_retries: int = 5
    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.webview_rpc_url is not None:
            validate_http_url(self.webview_rpc_url, loopback=True)
        if self.host not in LOOPBACK or not 1 <= self.port <= 65535:
            raise ValueError("ACE Lab requires a loopback host and valid port")
        url = urlsplit(self.katyusha_url)
        if (
            url.scheme not in {"http", "https"}
            or url.hostname not in LOOPBACK
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise ValueError("Expected a loopback Katyusha URL without credentials")
        if not math.isfinite(self.watch_tick_seconds) or self.watch_tick_seconds < 0:
            raise ValueError("Invalid watch tick interval")
        if not math.isfinite(self.acp_timeout) or not 1 <= self.acp_timeout <= 3600:
            raise ValueError("Invalid ACP timeout")
        if not 1 <= self.sim_batch_size <= 10:
            raise ValueError("sim_batch_size must be between 1 and 10")
        if not 1 <= self.sim_concurrency <= 16:
            raise ValueError("sim_concurrency must be between 1 and 16")
        if type(self.bot_submit_enabled) is not bool or (
            self.bot_submit_env_override is not None and type(self.bot_submit_env_override) is not bool
        ):
            raise ValueError("bot_submit_enabled must be a boolean")
        if type(self.telegram_enabled) is not bool:
            raise ValueError("telegram_enabled must be a boolean")
        warning = self.telegram_expiry_warning_seconds
        if type(warning) is not int or not 60 <= warning <= 7200:
            raise ValueError("telegram_expiry_warning_seconds must be between 60 and 7200")
        poll = self.telegram_poll_seconds
        if type(poll) not in (int, float) or not 5 <= poll <= 3600 or not math.isfinite(poll):
            raise ValueError("telegram_poll_seconds must be between 5 and 3600")
        if type(self.telegram_max_retries) is not int or not 0 <= self.telegram_max_retries <= 10:
            raise ValueError("telegram_max_retries must be between 0 and 10")
        chat = self.telegram_chat_id
        if chat is not None and (not isinstance(chat, str) or not re.fullmatch(r"-?[0-9]+", chat)):
            raise ValueError("Expected one numeric Telegram chat ID")

    @property
    def db_path(self) -> Path:
        return self.home / "data" / "ace_lab.db"

    @classmethod
    def from_env(cls) -> "Settings":
        defaults = cls()
        directory = Path(os.getenv("ACE_LAB_CONFIG_DIR", defaults.config_dir)).resolve()
        path = directory / "lab.toml"
        config = load_toml(path) if path.exists() else {}

        def option(name: str) -> Any:
            return os.getenv("ACE_LAB_" + name.upper(), config.get(name, getattr(defaults, name)))

        bot = os.getenv("ACE_LAB_BOT_SUBMIT_ENABLED")
        if bot is not None and bot.lower() not in {"true", "false", "1", "0"}:
            raise ValueError("Invalid ACE_LAB_BOT_SUBMIT_ENABLED (expected true, false, 1 or 0)")
        override = bot.lower() in {"true", "1"} if bot is not None else None
        enabled = os.getenv("ACE_LAB_TELEGRAM_ENABLED")
        if enabled is not None and enabled.lower() not in {"true", "false", "1", "0"}:
            raise ValueError("Invalid telegram_enabled")

        def number(name: str, parse: type) -> Any:
            value = os.getenv("ACE_LAB_" + name.upper())
            return parse(value) if value is not None else option(name)

        return cls(
            home=Path(option("home")).resolve(),
            config_dir=directory,
            host=option("host"),
            port=int(option("port")),
            katyusha_url=option("katyusha_url"),
            katyusha_token=os.getenv("ACE_LAB_KATYUSHA_TOKEN") or None,
            webview_rpc_url=os.getenv("ACE_LAB_WEBVIEW_RPC_URL") or None,
            webview_rpc_token=os.getenv("ACE_LAB_WEBVIEW_RPC_TOKEN") or None,
            master_bridge_secret=(
                os.getenv("ACE_MASTER_BRIDGE_SECRET")
                or os.getenv("ACE_LAB_MASTER_SECRET")
                or None
            ),
            watch_tick_seconds=float(option("watch_tick_seconds")),
            acp_timeout=float(option("acp_timeout")),
            sim_batch_size=int(option("sim_batch_size")),
            sim_concurrency=int(option("sim_concurrency")),
            bot_submit_enabled=option("bot_submit_enabled") if override is None else override,
            bot_submit_env_override=override,
            telegram_enabled=(
                enabled.lower() in {"true", "1"} if enabled is not None else option("telegram_enabled")
            ),
            telegram_expiry_warning_seconds=number("telegram_expiry_warning_seconds", int),
            telegram_poll_seconds=number("telegram_poll_seconds", float),
            telegram_max_retries=number("telegram_max_retries", int),
            telegram_bot_token=os.getenv("ACE_LAB_TELEGRAM_BOT_TOKEN") or None,
            telegram_chat_id=os.getenv("ACE_LAB_TELEGRAM_CHAT_ID"),
        )
