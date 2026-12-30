"""Validate project watches, run scripts and evaluate due times."""

import json
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath
from threading import Lock

from ..api.events import EventHub
from ..config import ensure_safe_subpath, load_toml
from ..db.repository import Row
from ..redaction import redact_obj, redact_text
from ..workspace.manager import WorkspaceManager

_INTERVALS = {"hourly": 3600, "daily": 86400}
_VN = timezone(timedelta(hours=7), "Asia/Ho_Chi_Minh")


def _script(root: Path, script: str) -> Path:
    if not isinstance(script, str) or PureWindowsPath(script).parts[:1] != ("scripts",):
        raise ValueError("Expected a relative path below scripts/")
    scripts = ensure_safe_subpath(root, "scripts")
    path = ensure_safe_subpath(root, script)
    if scripts != root / "scripts" or path == scripts or not path.is_relative_to(scripts):
        raise ValueError("Watch script escapes scripts/")
    return path


def _validate(root: Path, watch: Row) -> Row:
    config = {"timeout_seconds": 30, "schedule": "manual", "paused": False, **watch}
    wid = config.get("id")
    if not isinstance(wid, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", wid):
        raise ValueError("Invalid watch id")
    _script(root, config.get("script"))
    timeout = config["timeout_seconds"]
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise ValueError("Invalid timeout_seconds")
    if config["schedule"] not in ("manual", "hourly", "daily", "after-close"):
        raise ValueError("Invalid schedule")
    if type(config["paused"]) is not bool:
        raise ValueError("Invalid paused flag")
    return config


def _invalid_constant(value: str):
    raise ValueError("Non-finite JSON number")


def _payload(stdout: bytes) -> Row:
    data = json.loads(stdout.decode("utf-8"), parse_constant=_invalid_constant)
    if not isinstance(data, dict) or data.get("status") not in ("ok", "error"):
        raise ValueError("Invalid watch status")
    if not isinstance(data.get("cards"), dict):
        raise TypeError("Expected a cards object")
    source = data.get("source")
    if not isinstance(source, str) or not 1 <= len(source) <= 200 or "\0" in source:
        raise ValueError("Invalid watch source")
    cutoff = data.get("as_of")
    iso_date = r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:[0-5]\d)?)?"
    if not isinstance(cutoff, str) or not re.fullmatch(iso_date, cutoff):
        raise ValueError("Invalid as_of date")
    offset = datetime.fromisoformat(cutoff).utcoffset()
    if offset and abs(offset) > timedelta(hours=14):
        raise ValueError("Invalid as_of time zone")
    # Reject overflowed floats and escaped lone surrogates before writing to SQLite.
    json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
    return data


def _due(schedule: str, last: Row | None, now: datetime) -> bool:
    if schedule == "manual":
        return False
    previous = datetime.fromisoformat(last["ran_at"]) if last else None
    if schedule == "after-close":
        local = now.astimezone(_VN)
        cutoff = local.replace(hour=15, minute=5, second=0, microsecond=0)
        return local.weekday() < 5 and local >= cutoff and (previous is None or previous < cutoff)
    return previous is None or (now - previous).total_seconds() >= _INTERVALS[schedule]


class WatchService:
    def __init__(self, workspace: WorkspaceManager, events: EventHub | None = None):
        self.workspace = workspace
        self.repo = workspace.repo
        self.events = events
        self._tick_lock = Lock()

    def load_watches(self, project_id: str) -> list[Row]:
        root = self.workspace.root(project_id)
        path = ensure_safe_subpath(root, ".ace-lab/config/watches.toml")
        if not path.exists():
            path = ensure_safe_subpath(root, "config/watches.toml")
        if not path.exists():
            return []
        entries = load_toml(path).get("watch", [])
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            raise ValueError("Expected [[watch]] entries")
        configs = [_validate(root, entry) for entry in entries]
        if len({c["id"] for c in configs}) != len(configs):
            raise ValueError("Duplicate watch id")
        return configs

    def list_watches(self, project_id: str) -> list[Row]:
        return [
            {**c, "latest_state": self.repo.latest_watch_run(project_id, c["id"])}
            for c in self.load_watches(project_id)
        ]

    def latest_ok_state(self, project_id: str, watch_id: str) -> Row | None:
        return self.repo.latest_watch_run(project_id, watch_id, ok_only=True)

    def run_watch(self, project_id: str, watch_id: str) -> Row:
        for config in self.load_watches(project_id):
            if config["id"] == watch_id:
                return self._run(project_id, config)
        raise KeyError(watch_id)

    def _run(self, project_id: str, config: Row, now: datetime | None = None) -> Row:
        root = self.workspace.root(project_id)
        script = _script(root, config["script"])
        payload = {}
        error = None
        try:
            result = subprocess.run(
                [sys.executable, str(script)],
                cwd=root,
                capture_output=True,
                check=False,
                timeout=config["timeout_seconds"],
                stdin=subprocess.DEVNULL,
            )
            if result.returncode:
                detail = result.stderr.decode("utf-8", errors="replace").strip()
                raise ValueError(detail or f"Watch exited with code {result.returncode}")
            payload = _payload(result.stdout)
            status = payload["status"]
            if status == "error":
                error = str(
                    payload.get("error_message") or payload.get("summary") or "Watch failed"
                )
                payload = redact_obj(payload)
        except subprocess.TimeoutExpired:
            status, error = "timeout", f"Watch timed out after {config['timeout_seconds']}s"
        except (OSError, TypeError, ValueError, RecursionError) as exc:
            status, error, payload = "error", str(exc), {}
        state = self.repo.record_watch_run(
            project_id,
            config["id"],
            status,
            payload,
            as_of=payload.get("as_of"),
            source=payload["source"][:200] if payload else None,
            error_message=redact_text(error) if error else None,
            ran_at=now.isoformat(timespec="milliseconds").replace("+00:00", "Z") if now else None,
        )
        if self.events:
            self.events.publish_sync("watch.updated", state, project_id=project_id)
        return state

    def tick(self, project_id: str | None = None, now: datetime | None = None) -> Row:
        if now is not None:
            now = now.astimezone(UTC) if now.tzinfo else now.replace(tzinfo=UTC)
        result = {"checked": 0, "executed": [], "skipped": []}
        with self._tick_lock:
            ids = (
                [project_id]
                if project_id is not None
                else [p["id"] for p in self.workspace.list_projects()]
            )
            for pid in ids:
                try:
                    configs = self.list_watches(pid)
                except (ValueError, OSError):
                    if project_id is not None:
                        raise
                    result["skipped"].append(pid)
                    continue
                for config in configs:
                    wid = config["id"]
                    result["checked"] += 1
                    if config["paused"] or not _due(
                        config["schedule"], config["latest_state"], now or datetime.now(UTC)
                    ):
                        result["skipped"].append(wid)
                        continue
                    self._run(pid, config, now)
                    result["executed"].append(wid)
        return result
