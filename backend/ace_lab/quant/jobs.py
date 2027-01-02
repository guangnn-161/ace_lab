"""Small background job runner with durable snapshots and cooperative cancellation."""

import inspect
import json
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

from .brain import SessionExpired
from .db import QuantDB


def _object(raw: str | None) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _summary(result: dict[str, Any]) -> dict[str, Any]:
    summary = {}
    for key in ("count", "passed", "failed", "submittable", "inserted", "updated", "skipped"):
        if key in result:
            value = result[key]
            if isinstance(value, list):
                summary[key] = [v for v in value[:10] if isinstance(v, str)]
            elif not isinstance(value, dict):
                summary[key] = value
    ids = []
    results = result.get("results")
    if isinstance(results, list):
        for item in results:
            aid = item.get("alpha_id") if isinstance(item, dict) else item
            if isinstance(aid, str) and aid:
                ids.append(aid)
                if len(ids) == 10:
                    break
    if ids:
        summary["alpha_ids"] = ids
    return summary


_DONE_STATUSES = {"COMPLETED", "DONE"}
_TERMINAL_STATUSES = {"COMPLETED", "DONE", "FAILED", "ERROR", "CANCELLED", "CANCELED"}


def enrich_job(row: dict[str, Any]) -> dict[str, Any]:
    checkpoint = _object(row.get("checkpoint_json"))
    status = str(row["status"]).upper()
    started = checkpoint.get("started_at")
    finished = checkpoint.get("finished_at")
    started = float(started) if isinstance(started, (int, float)) else None
    finished = float(finished) if isinstance(finished, (int, float)) else None
    if finished is None and status in _TERMINAL_STATUSES:
        updated = row.get("updated_at")
        if isinstance(updated, (int, float)):
            finished = float(updated)
    start = started if started is not None else row["created_at"]
    elapsed = max(0.0, (finished if finished is not None else time.time()) - start)
    done, total = max(0, row.get("done") or 0), row.get("total") or 0
    percent = round(min(100.0, done * 100.0 / total), 1) if total > 0 else 0.0
    eta = None
    if status == "RUNNING" and 0 < done < total and elapsed > 0:
        eta = elapsed * (total - done) / done
    logs = checkpoint.get("logs")
    if not isinstance(logs, list):
        logs = []
    return {
        **row,
        "started_at": started,
        "finished_at": finished,
        "elapsed_ms": int(elapsed * 1000),
        "percent": 100.0 if status in _DONE_STATUSES else percent,
        "eta_seconds": eta,
        "logs": [entry for entry in logs[-50:] if isinstance(entry, dict)],
        "result_summary": _summary(_object(row.get("result_json"))),
    }


def _log(checkpoint: dict, at: float, message: str, done: int, total: int, level: str = "info") -> None:
    logs = checkpoint.setdefault("logs", [])
    fields = {"message": message, "done": done, "total": total}
    if not logs or any(logs[-1].get(k) != v for k, v in fields.items()):
        logs.append({"at": at, "level": level, **fields})
        checkpoint["logs"] = logs[-50:]


class JobRunner:
    """Jobs accept zero, one or both of (progress, should_cancel)."""

    def __init__(self, db: QuantDB, *, on_update: Callable[[dict[str, Any]], None] | None = None):
        self.db = db
        self.on_update = on_update
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="quant")
        self._lock = threading.Lock()
        self._active: dict[str, threading.Event] = {}

    def _notify(self, job_id: str) -> None:
        if self.on_update is not None:
            try:
                if job := self.get(job_id):
                    self.on_update(job)
            except Exception:  # noqa: BLE001 - observers cannot fail the job
                logging.getLogger(__name__).warning("Job update failed for %s", job_id)

    def submit(self, kind: str, fn: Callable[..., Any]) -> str:
        job_id = uuid4().hex
        now = time.time()
        checkpoint = {}
        _log(checkpoint, now, "Queued", 0, 0)
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO job_runs(id,kind,status,checkpoint_json,created_at,updated_at) "
                "VALUES (?,?,'QUEUED',?,?,?)",
                (job_id, kind, json.dumps(checkpoint), now, now),
            )
        stop = threading.Event()
        with self._lock:
            self._active[job_id] = stop
        self._notify(job_id)
        self._pool.submit(self._run, job_id, fn, stop)
        return job_id

    def _update(self, job_id: str, *, checkpoint: dict | None = None, **changes: Any) -> bool:
        with self.db.connect() as conn:
            # Serialize progress and cancellation without reopening a terminal job.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT done,total,checkpoint_json FROM job_runs "
                "WHERE id=? AND status IN ('QUEUED','RUNNING')", (job_id,)
            ).fetchone()
            if row is None:
                return False
            now = time.time()
            data = _object(row["checkpoint_json"])
            status = changes.get("status")
            if status == "RUNNING":
                data["started_at"] = now
            elif status in {"COMPLETED", "FAILED", "CANCELLED"}:
                data["finished_at"] = now
            if checkpoint is not None:
                data["meta"] = checkpoint
            message = status.capitalize() if status else changes["message"]
            level = {"FAILED": "error", "CANCELLED": "warn"}.get(status, "info")
            _log(
                data, now, message,
                changes.get("done", row["done"]), changes.get("total", row["total"]), level,
            )
            changes.update(updated_at=now, checkpoint_json=json.dumps(data))
            assignments = ",".join(f"{name}=?" for name in changes)
            conn.execute(f"UPDATE job_runs SET {assignments} WHERE id=?", [*changes.values(), job_id])
        if status == "CANCELLED":
            with self._lock:
                if stop := self._active.get(job_id):
                    stop.set()
        self._notify(job_id)
        return True

    def _run(self, job_id: str, fn: Callable[..., Any], stop: threading.Event) -> None:
        def progress(done: int, total: int, message: str = "", checkpoint: Any = None) -> None:
            self._update(
                job_id,
                done=done,
                total=total,
                message=message,
                checkpoint=checkpoint,
            )

        try:
            if not self._update(job_id, status="RUNNING") or stop.is_set():
                return
            signature = inspect.signature(fn)
            for args in ((), (progress,), (progress, stop.is_set)):
                try:
                    signature.bind(*args)
                except TypeError:
                    continue
                result = fn(*args)
                break
            else:
                raise TypeError("Expected a job with up to two required arguments")
            self._update(job_id, status="COMPLETED", result_json=json.dumps(result))
        except Exception as exc:  # noqa: BLE001 - isolate arbitrary job failures without logging secrets
            metadata = {}
            if isinstance(exc, SessionExpired) or (
                isinstance(exc, PermissionError) and exc.args == ("WAITING_AUTH",)
            ):
                metadata["result_json"] = json.dumps({"error_code": "WAITING_AUTH"})
            self._update(job_id, status="FAILED", error=type(exc).__name__, **metadata)
        finally:
            with self._lock:
                self._active.pop(job_id, None)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM job_runs WHERE id=?", (job_id,)).fetchone()
            return enrich_job(dict(row)) if row else None

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            return [
                enrich_job(dict(row))
                for row in conn.execute(
                    "SELECT * FROM job_runs ORDER BY created_at DESC LIMIT ?", (limit,)
                )
            ]

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            if job_id not in self._active:
                return False
        return self._update(job_id, status="CANCELLED")

    def close(self) -> None:
        self._pool.shutdown()
