"""Local configuration. Environment values override lab.toml at startup."""

import math
import os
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
        )
