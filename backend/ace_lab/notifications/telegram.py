"""Passive BRAIN alerts. Hooks enqueue locally and only the worker contacts Telegram."""

import hashlib
import json
import logging
import math
import os
import re
import threading
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from random import uniform
from time import time
from urllib.parse import urlsplit
from uuid import uuid4

from ..config import Settings
from ..db.repository import LabRepository, utc_now
from ..quant.brain import BrainClient, SessionExpired
from ..redaction import redact_text

_KEY = "telegram.notifications"
_HOST = "api.telegram.org"
_AUTH = {"AUTH_REQUIRED", "SESSION_REQUIRED", "WAITING_AUTH"}
_SIGN_IN = "Open ACE Lab -> Sign in to BRAIN -> complete verification"
_UNSAFE = re.compile(
    r"(?i)://|/authentication/|withpersona\.com|inquiry=|inq_|token|cookie|password|ticket"
)
_IDENTIFIER = re.compile(r"(?:[a-f0-9]{32}|(?:mr|ms|run|job|j)[_-]?[a-f0-9]{1,32})")


def _post(url: str, *, payload: dict, timeout: int, follow_redirects: bool):
    # httpx logs request URLs at INFO. Use a single HTTPS request without URL/header logging.
    target = urlsplit(url)
    if follow_redirects or target.scheme != "https" or target.netloc != _HOST:
        raise ValueError("Unexpected Telegram destination")
    conn = HTTPSConnection(_HOST, timeout=timeout)
    try:
        conn.request("POST", target.path, json.dumps(payload), {"Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, response.getheader("Retry-After")
    finally:
        conn.close()


def _retry_delay(header: str | None, attempt: int) -> float:
    backoff = min(300, 5 * 2**attempt)
    delay = backoff + uniform(0, backoff * 0.2)
    if header:
        try:
            after = float(header)
        except ValueError:
            try:
                after = parsedate_to_datetime(header).timestamp() - time()
            except (TypeError, ValueError, OverflowError, OSError):
                return delay
        if math.isfinite(after):
            delay = max(delay, after)
    return delay


def _object(value) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _job_auth_notice(job: dict) -> tuple[str, str, str] | None:
    status = str(job.get("status")).upper()
    if status not in {"COMPLETED", "FAILED", "PAUSED", "WAITING_AUTH", "ERROR"}:
        return None
    result = _object(job.get("result") or job.get("result_json"))
    checkpoint = _object(job.get("checkpoint") or job.get("checkpoint_json"))
    fields = (result, _object(checkpoint.get("meta")), checkpoint, job)
    codes = _AUTH | {"SESSIONEXPIRED", "BIOMETRIC_REQUIRED"}
    if status != "WAITING_AUTH" and not any(
        str(value).upper() in codes
        for row in fields
        for value in (
            row.get("final_state"),
            row.get("error_code"),
            row.get("error_type"),
            row.get("error"),
            _object(row.get("error")).get("code"),
        )
    ):
        return None
    run = next((row["run_id"] for row in fields if row.get("run_id")), None)
    scope = str(run or job.get("id") or "")
    label = scope
    if not _IDENTIFIER.fullmatch(label) or _UNSAFE.search(label):
        label = hashlib.sha256(scope.encode()).hexdigest()[:12]
    progress = ""
    for row in fields:
        for used, cap in (("send_used", "send_cap"), ("done", "total")):
            a, b = row.get(used), row.get(cap)
            if type(a) is int and type(b) is int and 0 <= a <= b <= 10**9 and b:
                progress = f" ({a}/{b})"
                break
        if progress:
            break
    if status in {"FAILED", "ERROR"}:
        subject = f"Job for run {label}" if run else f"Job {label}"
        return "JOB_FAILED", scope, f"{subject} {status} - WAITING_AUTH{progress}. Job stopped."
    return "JOB_PAUSED", scope, f"{'Run' if run else 'Job'} {label} paused - WAITING_AUTH{progress}"


class TelegramNotifier:
    def __init__(self, settings: Settings, repo: LabRepository, brain: BrainClient | None = None):
        self.settings = settings
        self.repo = repo
        self.brain = brain
        token = settings.telegram_bot_token
        self.configured = isinstance(token, str) and bool(
            re.fullmatch(r"[0-9]{6,}:[A-Za-z0-9_-]{25,}", token)
        )
        self.effective_enabled = (
            settings.telegram_enabled and self.configured and bool(settings.telegram_chat_id)
        )
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None

    def status_summary(self) -> dict:
        state = self.repo.kv_get(_KEY, {})
        return {
            "enabled": self.settings.telegram_enabled,
            "configured": self.configured,
            "chat_configured": bool(self.settings.telegram_chat_id),
            "effective_enabled": self.effective_enabled,
            "last_event_at": state.get("last_event_at"),
            "last_event_kind": state.get("last_event_kind"),
            "pending_retries": sum(
                item["attempt"] > 0 for item in state.get("pending", {}).values()
            ),
            "sent_count": state.get("sent_count", 0),
            "dropped_count": state.get("dropped_count", 0),
        }

    @contextmanager
    def _transaction(self):
        # BEGIN IMMEDIATE serializes dedupe, retry claims and recovery across processes.
        with self.repo.connection(write=True) as db:
            row = db.execute("SELECT value_json FROM kv WHERE key=?", (_KEY,)).fetchone()
            state = (
                json.loads(row[0])
                if row
                else {
                    "generation": uuid4().hex,
                    "seen": [],
                    "pending": {},
                    "sent_count": 0,
                    "dropped_count": 0,
                }
            )
            yield state
            value = json.dumps(state)
            if not row or value != row[0]:
                db.execute(
                    "INSERT INTO kv(key,value_json,updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, "
                    "updated_at=excluded.updated_at",
                    (_KEY, value, utc_now()),
                )

    def _recover(self) -> None:
        with self._transaction() as state:
            if state["seen"]:
                state.update(generation=uuid4().hex, seen=[], pending={})

    def _enqueue(self, kind: str, scope: str = "", detail: str = "") -> None:
        action = "retry the job" if kind == "JOB_FAILED" else "resume"
        text = redact_text(f"ACE Lab - {kind}\n{detail}\n{_SIGN_IN} -> {action}.".replace("\n\n", "\n"))
        if _UNSAFE.search(text):
            raise ValueError("Unsafe notification")
        with self._transaction() as state:
            key = hashlib.sha256(f"{state['generation']}:{kind}:{scope}".encode()).hexdigest()
            if key in state["seen"]:
                return
            if kind in {"AUTH_REQUIRED", "BIOMETRIC_REQUIRED"}:
                # An expired session should no longer warn that it is about to expire.
                state["pending"] = {
                    k: v for k, v in state["pending"].items() if v["kind"] != "SESSION_EXPIRING"
                }
            state["seen"].append(key)
            state["pending"][key] = {"kind": kind, "text": text, "attempt": 0, "due": time()}
            state.update(last_event_at=utc_now(), last_event_kind=kind)
        self._wake.set()

    def on_auth_event(self, event: dict) -> None:
        if not self.effective_enabled:
            return
        kind = str(event.get("type") or event.get("error_code") or event.get("code")).upper()
        if kind in {"AUTHENTICATED", "SIGNED_OUT"}:
            self._recover()
        elif kind == "BIOMETRIC_REQUIRED":
            self._enqueue(kind)
        elif kind in _AUTH or (kind == "SESSIONEXPIRED" and event.get("rejected") is True):
            self._enqueue("AUTH_REQUIRED")

    def on_job_updated(self, job: dict) -> None:
        if (
            not self.effective_enabled
            or getattr(self.brain, "_signed_out_explicitly", False) is True
        ):
            return
        if notice := _job_auth_notice(job):
            self._enqueue(*notice)

    def check_session_once(self) -> None:
        if not self.effective_enabled:
            return
        try:
            status = self.brain.session_status(passive=True) if self.brain else {}
        except SessionExpired as exc:
            if not exc.rejected:
                return
            status = {"error_code": "SESSION_REQUIRED"}
        state = str(status.get("state") or status.get("status", "")).upper()
        remaining = status.get("remaining", 0)
        if state == "SIGNED_OUT" or getattr(self.brain, "_signed_out_explicitly", False) is True:
            self._recover()
            return
        if state == "VALID" and remaining > self.settings.telegram_expiry_warning_seconds:
            self._recover()
            return
        if state == "VALID" and remaining > 0:
            self._enqueue("SESSION_EXPIRING", detail=f"BRAIN session expires in {remaining:.0f}s.")
        elif state == "INACTIVE" and 0 < (status.get("expires_at") or 0) <= time():
            self._enqueue("AUTH_REQUIRED")
        else:
            code = status.get("error_code") or status.get("code") or status.get("status") or state
            self.on_auth_event({"type": code, "rejected": status.get("rejected")})
        self._deliver_due()

    def _deliver_due(self) -> None:
        while not self._stop.is_set():
            with self._transaction() as state:
                pending = state["pending"]
                key = next((k for k, v in pending.items() if v["due"] <= time()), None)
                if key is None:
                    return
                # Commit the claim before network I/O. Never replay an ambiguous in-flight send.
                item = pending.pop(key)
            try:
                code, after = _post(
                    f"https://{_HOST}/bot{self.settings.telegram_bot_token}/sendMessage",
                    payload={
                        "chat_id": self.settings.telegram_chat_id,
                        "text": item["text"],
                        "protect_content": True,
                        "disable_web_page_preview": True,
                    },
                    timeout=10,
                    follow_redirects=False,
                )
            except (OSError, HTTPException):
                code, after = 503, None
            with self._transaction() as state:
                if 200 <= code < 300:
                    state["sent_count"] += 1
                elif (code == 429 or 500 <= code < 600) and (
                    item["attempt"] < self.settings.telegram_max_retries and key in state["seen"]
                ):
                    item["due"] = time() + _retry_delay(after, item["attempt"])
                    item["attempt"] += 1
                    state["pending"][key] = item
                else:
                    state["dropped_count"] += 1

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            delay = self.settings.telegram_poll_seconds
            try:
                self.check_session_once()
                pending = self.repo.kv_get(_KEY, {}).get("pending", {})
                if pending:
                    delay = min(delay, max(1, min(v["due"] for v in pending.values()) - time()))
            except Exception:  # noqa: BLE001 - keep polling without exposing request data
                logging.getLogger(__name__).warning("Telegram notification check failed")
            self._wake.wait(delay)

    def start(self) -> None:
        if not self.effective_enabled or "PYTEST_CURRENT_TEST" in os.environ or self._thread:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="telegram", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join()
            self._thread = None
