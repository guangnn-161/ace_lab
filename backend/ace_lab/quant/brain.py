"""Explicit BRAIN authentication, local session state and HTTP operations."""

import json
import logging
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from http.cookiejar import Cookie
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4

import httpx

from ace_lab.config import Settings

from .credentials import CredentialStore, _write_json

_API = "https://api.worldquantbrain.com"
_log = logging.getLogger(__name__)
Row = dict[str, Any]
SUPER_MAX_CONCURRENCY = 3


class SessionExpired(RuntimeError):
    """The caller must ask the user to sign in again."""

    rejected = False


class _SubmissionHub(Protocol):
    def consume_confirmation(self, alpha_id: str, account: str, generation: str) -> bool: ...


def _read(path: Path) -> Row:
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
        return result if isinstance(result, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


_SUBMIT_FLAGS = ("ok", "success", "submitted")
_VERDICT_FIELDS = ("result", "verdict", "outcome", "state", "status")
_POSITIVE_VERDICTS = {"PASS", "PASSED", "OK", "SUCCESS", "SUCCESSFUL", "SUBMITTED", "ACTIVE", "ACCEPTED"}
_SUBMIT_FAILURE = re.compile(
    r"\b(?:fail(?:ed|ures?)?|errors?|rejected|denied|unsubmitted|pending|cancelled|canceled|"
    r"invalid|conflict|unsuccessful|blocked|not\s+(?:(?:be|successfully)\s+)?"
    r"(?:submitted|accepted|successful|succeed))\b"
)


def submit_failed(value: Any, field: str = "", *, check_text: bool = False) -> bool:
    """Veto contradictions anywhere in the response, including individual checks."""
    if field in _SUBMIT_FLAGS:
        return value is not True
    if field in ("error", "errors"):
        return bool(value)
    check_text = check_text or field in _VERDICT_FIELDS or field in ("message", "detail", "check", "checks")
    if isinstance(value, dict):
        return any(submit_failed(item, key.lower(), check_text=check_text) for key, item in value.items())
    if isinstance(value, list):
        return any(submit_failed(item, field, check_text=check_text) for item in value)
    if field in _VERDICT_FIELDS:
        if field == "status" and value in (200, 201):
            return False  # A JSON code alone is neither a failure nor a confirmation.
        return value is not True and str(value).strip().upper() not in _POSITIVE_VERDICTS
    if check_text and isinstance(value, str):
        text = re.sub(r"\bno\s+errors?\b", "", value.lower().replace("_", " ")).strip(" .!")
        if _SUBMIT_FAILURE.search(text):
            return True
        # Opaque detail strings commonly contain private upstream diagnostics.
        if field == "detail" and text:
            return not re.search(r"\b(?:success\w*|submitted|accepted)\b", text)
    return False


def _submit_payload(response: httpx.Response) -> Row | None:
    if not response.content:
        return {"status": 201} if response.status_code == 201 else {}
    payload = response.json()
    # Reserve the exact empty-201 marker for the HTTP client, never the JSON body.
    if not isinstance(payload, dict) or payload == {"status": 201} or submit_failed(payload):
        return None
    return payload


def _retry(response: httpx.Response) -> float:
    raw = response.headers.get("Retry-After", "0")
    try:
        return max(0, float(raw))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(raw).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return 0


def _sleep(delay: float, should_cancel: Callable[[], bool] | None) -> None:
    while delay > 0:
        if should_cancel and should_cancel():
            raise CancelledError()
        interval = min(delay, 0.25) if should_cancel else delay
        time.sleep(interval)
        delay -= interval


_Entry = tuple[int, str]


@dataclass
class _Chunk:
    settings: Row
    entries: list[_Entry]
    attempt: int = 0


class _SimQueue:
    """Claim work and adjust the dispatch window under one condition lock."""

    def __init__(self, chunks: list[_Chunk], max_slots: int):
        self.pending = deque(chunks)
        self.max_slots = self.limit = max_slots
        self.in_flight = self.clean_streak = 0
        self.cooldown_until = 0.0
        self.condition = threading.Condition()
        self.abort_event = threading.Event()
        self.error: BaseException | None = None

    def take(self, cancelled: Callable[[], bool]) -> _Chunk | None:
        with self.condition:
            while self.pending or self.in_flight:
                if cancelled():
                    raise CancelledError()
                delay = self.cooldown_until - time.monotonic()
                if self.pending and self.in_flight < self.limit and delay <= 0:
                    self.in_flight += 1
                    return self.pending.popleft()
                self.condition.wait(min(0.25, delay) if delay > 0 else 0.25)
            return None

    def on_rate_limit(self, chunk: _Chunk, wait: float) -> None:
        with self.condition:
            self.limit = max(1, min(self.limit, self.in_flight) - 1)
            self.cooldown_until = max(self.cooldown_until, time.monotonic() + wait)
            self.clean_streak = 0
            self.in_flight -= 1
            chunk.attempt += 1
            self.pending.appendleft(chunk)
            self.condition.notify_all()

    def finish(self, retries: list[_Chunk], *, clean: bool) -> None:
        # Publish all sibling work before another worker can see an empty queue.
        with self.condition:
            self.in_flight -= 1
            self.pending.extend(retries)
            if clean:
                self.on_success()
            else:
                self.clean_streak = 0
            self.condition.notify_all()

    def on_success(self) -> None:
        self.clean_streak += 1
        if self.clean_streak >= max(2, self.limit):
            self.limit = min(self.max_slots, self.limit + 1)
            self.clean_streak = 0

    def abort(self, exc: BaseException) -> None:
        with self.condition:
            if self.error is None:
                self.error = exc
            self.abort_event.set()
            self.condition.notify_all()


def _options(payload: Row) -> Row:
    if "records" in payload:
        return {"records": payload["records"]}
    settings = payload["actions"]["POST"]["settings"]["children"]

    def choices(key: str, *parents: Any) -> list[Any]:
        node = settings[key]["choices"]
        for label, parent in zip(("instrumentType", "region", "delay"), parents):
            if not isinstance(node, dict):
                break
            node = node.get(label, node)
            if isinstance(node, dict):
                node = node.get(str(parent), node)
        if isinstance(node, dict):
            node = node.get("choices", [])
        return [v["value"] if isinstance(v, dict) else v for v in node]

    records = []
    for instrument in choices("instrumentType"):
        for region in choices("region", instrument):
            for delay in choices("delay", instrument, region):
                parents = instrument, region, delay
                records.append(
                    {
                        "instrument": instrument,
                        "region": region,
                        "delay": int(delay),
                        "universes": choices("universe", *parents),
                        "neutralizations": choices("neutralization", *parents),
                    }
                )
    if not records:
        raise ValueError("No BRAIN simulation contexts returned")
    return {"records": records}


def _pnl(payload: Row) -> Row:
    rows = payload.get("records", [])
    props = payload.get("schema", {}).get("properties", [])
    columns = [str(p["name"] if isinstance(p, dict) else p).lower() for p in props]
    points = []
    for row in rows:
        values = row if isinstance(row, dict) else dict(zip(columns or ["date", "pnl"], row))
        try:
            day = date.fromisoformat(str(values["date"])[:10]).isoformat()
            value = float(values["pnl"])
            if math.isfinite(value):
                points.append({"date": day, "pnl": value})
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
    points.sort(key=lambda p: p["date"])
    peak = drawdown = 0.0
    for point in points:
        peak = max(peak, point["pnl"])
        drawdown = max(drawdown, peak - point["pnl"])
    return {
        "points": points,
        "max_drawdown": drawdown,
        "diagnostics": {"records": len(rows), "skipped": len(rows) - len(points)},
    }


def _expiry(payload: Row, client: httpx.Client) -> float:
    token = payload.get("token") or {}
    raw = payload.get("expires_at", token.get("expiry", payload.get("expiry")))
    if raw is not None:
        try:
            seconds = float(raw)
            return seconds if seconds > 1e9 else time.time() + seconds
        except ValueError:
            return datetime.fromisoformat(raw).timestamp()
    return min((c.expires for c in client.cookies.jar if c.expires), default=time.time() + 300)


class BrainClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        submission_hub: _SubmissionHub | None = None,
    ):
        secrets = settings.home / "secrets"
        self._creds = CredentialStore(secrets / "brain_credentials.json")
        self._pending_save: tuple[str, str] | None = None
        self._signed_out_explicitly = False
        self.auth_event_hook: Callable[[dict], None] | None = None
        self._authenticating: httpx.Client | None = None
        self._session = secrets / "brain_session.json"
        self._status = secrets / "session-status.json"
        self._profile = secrets / "brain-profile.json"
        self._options = settings.home / "data/wqb_options.json"
        self._transport = transport
        self._hub = submission_hub
        self._sim_batch_size = settings.sim_batch_size
        self._sim_concurrency = settings.sim_concurrency
        self._lock = threading.RLock()
        self._client = self._new_client()
        self._ticket: Row = {}
        self._generation = uuid4().hex
        self._account = ""
        self._regions: list[str] = []
        self._probe_thread: threading.Thread | None = None
        cache = _read(self._status)
        self._expires = float(
            cache.get("expires_at") or cache.get("_cached_at", 0) + (cache.get("remaining") or 0)
        )
        for c in _read(self._session).get("cookies", []):
            domain = c.get("domain") or "api.worldquantbrain.com"
            self._client.cookies.jar.set_cookie(
                Cookie(
                    0,
                    c["name"],
                    c["value"],
                    None,
                    False,
                    domain,
                    True,
                    domain.startswith("."),
                    c.get("path") or "/",
                    True,
                    bool(c.get("secure")),
                    c.get("expires"),
                    False,
                    None,
                    None,
                    {},
                )
            )

    def _auth_event(self, kind: str) -> None:
        try:
            if self.auth_event_hook is not None:
                self.auth_event_hook({"type": kind})
        except Exception:  # noqa: BLE001 - isolate observers and never log their input
            _log.warning("Authentication notification failed")

    def _new_client(self) -> httpx.Client:
        return httpx.Client(
            base_url=_API, transport=self._transport, trust_env=False, timeout=30,
            limits=httpx.Limits(
                max_connections=max(24, self._sim_concurrency * 3),
                max_keepalive_connections=max(12, self._sim_concurrency * 2),
            ),
        )

    def close(self) -> None:
        with self._lock:
            self._authenticating = None
            self._pending_save = None
            self._client.close()

    def _reset(self, replacement: httpx.Client | None = None) -> None:
        self._client.close()
        self._client = replacement or self._new_client()
        self._authenticating = None
        self._pending_save = None
        self._generation = uuid4().hex
        self._ticket = {}
        self._account = ""
        self._regions = []
        self._expires = 0.0
        self._probe_thread = None
        for path in (self._session, self._status, self._profile):
            path.unlink(missing_ok=True)

    def sign_out(self, *, forget_credentials: bool = False) -> Row:
        with self._lock:
            self._signed_out_explicitly = True
            self._reset()
            if forget_credentials:
                self._creds.clear()
            return self.login_status()

    def forget_credentials(self) -> Row:
        with self._lock:
            self._pending_save = None
            if self._authenticating is not self._client:
                self._authenticating = None  # Discard an outstanding silent renewal.
            self._creds.clear()
            return self.login_status()

    def _save_cookies(self) -> None:
        keys = ("name", "value", "domain", "path", "expires", "secure")
        cookies = [{k: getattr(c, k) for k in keys} for c in self._client.cookies.jar]
        _write_json(self._session, {"cookies": cookies})

    def login_status(self) -> Row:
        with self._lock:
            active = bool(self._account and self._expires > time.time())
            return {
                "status": "authenticated" if active else "signed_out",
                "state": "done" if active else "idle",
                "ok": active,
                **self._creds.status(),
                **self._ticket,
            }

    def begin_login(
        self, email: str | None = None, password: str | None = None, *, remember: bool = True
    ) -> Row:
        if isinstance(email, str):
            email = email.strip()
        if any(v is not None and not isinstance(v, str) for v in (email, password)):
            raise ValueError("Email and password are required")
        with self._lock:
            if not email and not password:
                saved = self._creds.load()
                if saved is None:
                    raise ValueError("Email and password are required")
                email, password = saved
                pending_save = None
            elif not email or not password:
                raise ValueError("Email and password are required")
            else:
                pending_save = (email, password) if remember else None
            self._reset()
            self._pending_save = pending_save
            self._signed_out_explicitly = False
            client = self._client
            self._authenticating = client
        try:
            response = client.post("/authentication", auth=(email, password))
            if response.status_code != 401:
                response.raise_for_status()
                return self._adopt(client, response)
            location = response.headers.get("Location") or response.headers.get("persona")
            if not location:
                raise SessionExpired("Sign-in failed")
            url = urljoin(str(response.url), location)
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            trusted = any(
                host == root or host.endswith("." + root)
                for root in ("worldquantbrain.com", "withpersona.com")
            )
            if (
                not trusted
                or parsed.scheme != "https"
                or parsed.username is not None
                or parsed.password is not None
                or parsed.port not in (None, 443)
                or "\\" in url
                or ".." in parsed.path
                or (
                    host == "api.worldquantbrain.com"
                    and not parsed.path.startswith("/authentication/")
                )
            ):
                raise ValueError("Unexpected verification URL")
            with self._lock:
                if client is not self._client:
                    raise SessionExpired("Sign-in superseded")
                ticket = uuid4().hex
                self._ticket = {
                    "status": "biometric_required",
                    "state": "biometrics",
                    "ticket_id": ticket,
                    "auth_id": ticket,
                    "revision": 1,
                    "url": url,
                    "biometric_url": url,
                }
                self._auth_event("biometric_required")
                return self.login_status()
        finally:
            with self._lock:
                if self._authenticating is client:
                    self._authenticating = None
                    if not self._ticket:
                        self._pending_save = None

    def complete_login(self, ticket_id: str | None = None) -> Row:
        with self._lock:
            if not self._ticket or (ticket_id and ticket_id != self._ticket["ticket_id"]):
                raise SessionExpired("Invalid verification ticket")
            client, url = self._client, self._ticket["url"]
        response = client.post(url)
        if response.status_code in (202, 401, 403):
            return {**self.login_status(), "state": "pending"}
        if response.status_code in (404, 410):
            with self._lock:
                if client is self._client:
                    self._ticket = {}
                    self._pending_save = None
            raise SessionExpired("Verification link expired")
        response.raise_for_status()
        return self._adopt(client, response)

    def _adopt(self, client: httpx.Client, response: httpx.Response) -> Row:
        with self._lock:
            if client is not self._client:
                raise SessionExpired("Sign-in superseded")
            self._ticket = {}
            self._authenticating = client
        try:
            payload = (
                response.json()
                if response.content and response.url.host == "api.worldquantbrain.com"
                else {}
            )
            if not isinstance(payload, dict):
                raise SessionExpired("Unexpected authentication response")
            if not any(payload.get(key) for key in ("user", "user_id", "id")):
                payload = self._request("GET", "/authentication", client=client).json()
            self._verify(client, payload)
            with self._lock:
                if client is not self._client:
                    raise SessionExpired("Sign-in superseded")
                if self._pending_save is not None:
                    creds, self._pending_save = self._pending_save, None
                    try:
                        self._creds.save(*creds)
                    except OSError:
                        pass  # Keep the verified session even if local storage fails.
                self._auth_event("authenticated")
                return self.login_status()
        finally:
            with self._lock:
                if self._authenticating is client:
                    self._authenticating = None
                    self._pending_save = None

    def _verify(self, client: httpx.Client, payload: Row) -> None:
        user = payload.get("user") or {}
        if isinstance(user, str):
            user = {"id": user}
        account = user.get("id") or payload.get("user_id") or payload.get("id")
        if not account:
            user = self._request("GET", "/users/self", client=client).json()
            account = user.get("id")
        if not account:
            raise SessionExpired("No verified BRAIN identity")
        with self._lock:
            if client is not self._client:
                return
            if self._account != str(account):
                self._regions = []
            self._account = str(account)
            self._expires = _expiry(payload, client)
            self._save_cookies()
            _write_json(
                self._profile,
                {
                    "user_id": self._account,
                    "display_name": user.get("displayName") or user.get("name") or self._account,
                    "session_mtime": self._session.stat().st_mtime,
                },
            )
            _write_json(
                self._status,
                {
                    "ok": True,
                    "expires_at": self._expires,
                    "generation": self._generation,
                    "_cached_at": time.time(),
                },
            )
            warm = not self._regions
        if warm:
            self._fetch_options(client)

    def _probe(self, client: httpx.Client) -> None:
        try:
            self._verify(client, self._request("GET", "/authentication", client=client).json())
        except (httpx.HTTPError, SessionExpired, ValueError, KeyError, OSError):
            pass
        finally:
            with self._lock:
                if client is self._client:
                    self._probe_thread = None

    def _can_renew(self) -> bool:
        return not (
            self._ticket
            or self._signed_out_explicitly
            or self._authenticating
            or ((self._account or self._client.cookies) and self._expires > time.time())
        )

    def _try_silent_reauth(self) -> bool:
        with self._lock:
            if not self._can_renew():
                return False
            saved = self._creds.load()
            if saved is None:
                return False
            try:
                client = self._new_client()
            except (httpx.HTTPError, ValueError, OSError):
                return False
            self._authenticating = client
        try:
            response = client.post("/authentication", auth=saved)
            if not 200 <= response.status_code < 300:
                return False
            with self._lock:
                if self._authenticating is not client or self._signed_out_explicitly or self._ticket:
                    return False
                self._reset(client)
                self._authenticating = client
            self._adopt(client, response)
            return True
        except (httpx.HTTPError, SessionExpired, ValueError, KeyError, OSError):
            with self._lock:
                if self._client is client:
                    self._reset()
            return False
        finally:
            with self._lock:
                if self._authenticating is client:
                    self._authenticating = None
                if self._client is not client:
                    client.close()

    def session_status(self, passive: bool = True) -> Row:
        with self._lock:
            client = self._client
            if (
                not passive
                and client.cookies
                and not self._ticket
                and not self._authenticating
                and not self._probe_thread
            ):
                self._probe_thread = threading.Thread(
                    target=self._probe, args=(client,), daemon=True
                )
                self._probe_thread.start()
            worker = self._probe_thread
        if worker and not passive:
            worker.join()
        if not passive:
            with self._lock:
                renew = self._can_renew()
            if renew:
                self._try_silent_reauth()
        with self._lock:
            remaining = max(0, int(self._expires - time.time()))
            active = bool(self._client.cookies and remaining and not self._ticket)
            prof = _read(self._profile) if active else {}
            user_id = (self._account or prof.get("user_id")) if active else None
            display_name = (prof.get("display_name") or user_id) if active else None
            return {
                "ok": active,
                "state": "valid" if active else "inactive",
                "remaining": remaining,
                "remaining_human": f"{remaining // 60}m {remaining % 60}s",
                "expires_at": self._expires,
                "probing": self._probe_thread is not None,
                "user_id": user_id,
                "display_name": display_name,
            }

    def verified_identity(self) -> Row | None:
        with self._lock:
            if not self._account or not self._regions or self._expires <= time.time():
                return None
            return {
                "account": self._account,
                "generation": self._generation,
                "regions": self._regions.copy(),
                "expires_at": self._expires,
            }

    def get_options(self, refresh: bool = False) -> Row:
        if not refresh and (cached := _read(self._options)).get("records"):
            return cached
        return self._fetch_options(self._client)

    def _fetch_options(self, client: httpx.Client) -> Row:
        data = _options(self._request("OPTIONS", "/simulations", client=client).json())
        with self._lock:
            if client is not self._client:
                raise SessionExpired("Session changed")
            _write_json(self._options, data)
            if self._account:
                self._regions = sorted({r["region"] for r in data["records"]})
        return data

    def _request(
        self,
        method: str,
        path: str,
        *,
        client: httpx.Client | None = None,
        should_cancel: Callable[[], bool] | None = None,
        max_wait: float | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        deadline = time.monotonic() + max_wait if max_wait is not None else None
        client = client or self._client
        url = urljoin(_API, path)
        if not url.startswith(_API + "/"):
            raise ValueError("Unexpected BRAIN endpoint")
        attempts = max(240, int(max_wait) + 60) if max_wait is not None else 240
        last_status: int | None = None
        last_retry_after: str | None = None
        last_body_len: int = 0
        polls = 0
        for attempt in range(attempts):
            if should_cancel and should_cancel():
                raise CancelledError()
            if client is not self._client:
                raise SessionExpired("Session changed")
            if deadline is not None and time.monotonic() >= deadline:
                break
            response = client.request(method, url, **kwargs)
            if client is not self._client:
                raise SessionExpired("Session changed")
            polls += 1
            last_status = response.status_code
            last_retry_after = response.headers.get("Retry-After")
            last_body_len = len(response.content)
            if response.status_code == 401:
                with self._lock:
                    if client is self._client:
                        self._reset()
                        if not self._signed_out_explicitly:
                            self._auth_event("AUTH_REQUIRED")
                error = SessionExpired("BRAIN session expired")
                error.rejected = True
                raise error
            delay = _retry(response)
            # The multi-sim queue must release its slot before waiting for capacity.
            if attempt < 5 and (
                (response.status_code == 429 and (method, path) != ("POST", "/simulations"))
                or (method != "POST" and response.status_code == 503 and delay)
            ):
                delay = delay or 1
            else:
                response.raise_for_status()
                if not delay or method == "POST":
                    return response
            # Never poll past a failed submit and replace it with a later success.
            if path.endswith("/submit") and _submit_payload(response) is None:
                response.raise_for_status()
                return response
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                delay = min(delay, remaining)
            if polls == 1 and delay > 0:
                _log.info(
                    "BRAIN %s %s pending (status=%s retry_after=%s body_len=%d max_wait=%s)",
                    method, path, last_status, last_retry_after, last_body_len, max_wait,
                )
            _sleep(delay, should_cancel)
        timed_out = deadline is not None and time.monotonic() >= deadline
        _log.warning(
            "BRAIN %s %s timed out (polls=%d last_status=%s last_retry_after=%s "
            "body_len=%d max_wait=%s)",
            method, path, polls, last_status, last_retry_after, last_body_len, max_wait,
        )
        if timed_out:
            raise TimeoutError(f"BRAIN request timed out after {max_wait:.1f}s")
        raise TimeoutError("BRAIN polling limit exceeded")

    def _alpha(
        self,
        alpha_id: str,
        suffix: str,
        *,
        should_cancel: Callable[[], bool] | None = None,
        max_wait: float | None = None,
    ) -> Row:
        return self._request(
            "GET", f"/alphas/{quote(alpha_id, safe='')}/{suffix}",
            should_cancel=should_cancel, max_wait=max_wait,
        ).json()

    def update_alpha_properties(
        self,
        alpha_id: str,
        *,
        name: str | None = None,
        category: str | None = None,
        tags: list[str] | None = None,
        regular_description: str | None = None,
        selection_description: str | None = None,
        combo_description: str | None = None,
    ) -> Row:
        aid = str(alpha_id).strip()
        if not aid:
            raise ValueError("alpha_id is required")
        payload: dict[str, Any] = {}
        if name is not None:
            payload["name"] = str(name)
        if category is not None:
            payload["category"] = str(category)
        if tags is not None:
            payload["tags"] = [str(t) for t in tags]
        if regular_description is not None:
            payload["regular"] = {"description": str(regular_description)}
        if selection_description is not None:
            payload["selection"] = {"description": str(selection_description)}
        if combo_description is not None:
            payload["combo"] = {"description": str(combo_description)}
        if not payload:
            raise ValueError("at least one property is required")
        resp = self._request("PATCH", f"/alphas/{aid}", json=payload)
        try:
            data = resp.json() if resp.content else None
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {"alpha_id": aid, "status": resp.status_code}

    def get_alpha_pnl(self, alpha_id: str, *, should_cancel: Callable[[], bool] | None = None) -> Row:
        return _pnl(self._alpha(alpha_id, "recordsets/pnl", should_cancel=should_cancel))

    def get_alpha_yearly(
        self, alpha_id: str, *, should_cancel: Callable[[], bool] | None = None
    ) -> Row:
        return self._alpha(alpha_id, "recordsets/yearly-stats", should_cancel=should_cancel)

    def get_self_corr(
        self, alpha_id: str, *, should_cancel: Callable[[], bool] | None = None,
        max_wait: float | None = None,
    ) -> Row:
        return self._alpha(
            alpha_id, "correlations/self", should_cancel=should_cancel, max_wait=max_wait
        )

    def get_prod_corr(
        self, alpha_id: str, *, should_cancel: Callable[[], bool] | None = None,
        max_wait: float | None = None,
    ) -> Row:
        return self._alpha(
            alpha_id, "correlations/prod", should_cancel=should_cancel, max_wait=max_wait
        )

    def get_submission_checks(
        self, alpha_id: str, *, should_cancel: Callable[[], bool] | None = None,
        max_wait: float | None = None,
    ) -> Row:
        return self._alpha(alpha_id, "check", should_cancel=should_cancel, max_wait=max_wait)

    def submit_alpha(self, alpha_id: str) -> Row:
        with self._lock:
            identity = self.verified_identity()
            if not (
                self._hub
                and identity
                and self._hub.consume_confirmation(
                    alpha_id, identity["account"], identity["generation"]
                )
            ):
                raise PermissionError("Submission Hub confirmation required")
            client = self._client
        path = f"/alphas/{quote(alpha_id, safe='')}/submit"
        response = self._request("POST", path, client=client)
        payload = _submit_payload(response)
        if payload is None:
            return {}
        if delay := _retry(response):
            time.sleep(delay)
            response = self._request("GET", path, client=client)
            payload = _submit_payload(response)
        return payload or {}

    def simulate_expressions(
        self,
        expressions: Sequence[str],
        settings: Row,
        progress: Callable[[int, int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        *,
        batch_size: int | None = None,
        concurrency: int | None = None,
    ) -> list[Row]:
        def on_item(item: Row, done: int, total: int) -> None:
            if item["ok"] and progress:
                progress(done, total)

        items = self.simulate_batch_detailed(
            expressions,
            settings,
            batch_size=batch_size,
            concurrency=concurrency,
            on_item=on_item,
            should_cancel=should_cancel,
        )
        if any(not item["ok"] for item in items):
            raise RuntimeError("BRAIN simulation failed")
        return [item["raw"] for item in items]

    def simulate_batch_detailed(
        self,
        expressions: Sequence[str],
        settings: Row,
        *,
        batch_size: int | None = None,
        concurrency: int | None = None,
        on_item: Callable[[Row, int, int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[Row]:
        return self.simulate_groups_detailed(
            [(settings, expressions)],
            batch_size=batch_size,
            concurrency=concurrency,
            on_item=on_item,
            should_cancel=should_cancel,
        )

    def simulate_groups_detailed(
        self,
        groups: Sequence[tuple[Row, Sequence[str]]],
        *,
        batch_size: int | None = None,
        concurrency: int | None = None,
        on_item: Callable[[Row, int, int], None] | None = None,
        on_post: Callable[[Sequence[_Entry], bool], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[Row]:
        """Pack compatible scopes and emit results in completion order."""
        size = int(batch_size if batch_size is not None else self._sim_batch_size)
        chunk_sz = max(1, min(size, 10))
        packed: dict[str, _Chunk] = {}
        for index, (settings, expressions) in enumerate(groups):
            if isinstance(expressions, str):
                expressions = [expressions]
            bucket = packed.setdefault(json.dumps(settings, sort_keys=True), _Chunk(settings, []))
            bucket.entries.extend((index, expr) for e in expressions if (expr := str(e).strip()))
        chunks = [
            _Chunk(bucket.settings, bucket.entries[start : start + chunk_sz])
            for bucket in packed.values()
            for start in range(0, len(bucket.entries), chunk_sz)
        ]
        chunks.sort(key=lambda chunk: len(chunk.entries), reverse=True)
        slots = int(concurrency if concurrency is not None else self._sim_concurrency)
        max_slots = max(1, min(slots, 16, len(chunks)))
        return self._simulate_chunks(chunks, max_slots, on_item, on_post, should_cancel)

    def simulate_super_detailed(
        self,
        items: Sequence[tuple[Row, str, str]],
        *,
        concurrency: int = 2,
        on_item: Callable[[Row, int, int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[Row]:
        """Validate the entire dispatch before sending one SUPER pair per request."""
        chunks = []
        combos = []
        for index, (settings, selection, combo) in enumerate(items):
            config = dict(settings)
            limit = config.get("selectionLimit")
            if type(limit) is not int or limit < 10:
                raise ValueError("selectionLimit must be an integer >= 10")
            handling = config.setdefault("selectionHandling", "POSITIVE")
            for key, value in (("selectionHandling", handling), ("selection", selection), ("combo", combo)):
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{key} must be a non-empty string")
            chunks.append(_Chunk(config, [(index, selection)]))
            combos.append(combo)
        max_slots = max(1, min(int(concurrency or 2), SUPER_MAX_CONCURRENCY, len(items)))
        return self._simulate_chunks(chunks, max_slots, on_item, None, should_cancel, combos)

    def _simulate_chunks(
        self,
        chunks: list[_Chunk],
        max_slots: int,
        on_item: Callable[[Row, int, int], None] | None,
        on_post: Callable[[Sequence[_Entry], bool], None] | None,
        should_cancel: Callable[[], bool] | None,
        super_combos: Sequence[str] | None = None,
    ) -> list[Row]:
        queue = _SimQueue(chunks, max_slots)
        client = self._client
        total = sum(len(chunk.entries) for chunk in chunks)
        results: list[Row] = []
        emit_lock = threading.Lock()

        def cancelled() -> bool:
            return queue.abort_event.is_set() or (should_cancel is not None and should_cancel())

        def emit(entry: _Entry, alpha_id: str | None, error: str | None, raw: Row) -> None:
            index, expr = entry
            item = {"ok": error is None, "alpha_id": alpha_id, "error": error, "raw": raw}
            if super_combos is None:
                item.update(expression=expr, group_index=index)
            else:
                item.update(index=index, selection=expr, combo=super_combos[index])
            with emit_lock:
                if queue.abort_event.is_set():
                    raise CancelledError()
                results.append(item)
                if on_item:
                    on_item(item, len(results), total)

        def worker() -> None:
            try:
                while (chunk := queue.take(cancelled)) is not None:
                    if super_combos is not None:
                        (index, selection), = chunk.entries
                        payload = {"type": "SUPER", "settings": chunk.settings,
                                   "selection": selection, "combo": super_combos[index]}
                    else:
                        batch = [
                            {"type": "REGULAR", "settings": chunk.settings, "regular": expr}
                            for _, expr in chunk.entries
                        ]
                        payload = batch[0] if len(batch) == 1 else batch
                    if on_post:
                        on_post(chunk.entries, True)
                    try:
                        response = self._request(
                            "POST",
                            "/simulations",
                            client=client,
                            should_cancel=cancelled,
                            json=payload,
                        )
                    except SessionExpired as exc:
                        if on_post and exc.rejected:
                            on_post(chunk.entries, False)
                        raise
                    except httpx.HTTPStatusError as exc:
                        if on_post:
                            on_post(chunk.entries, False)
                        code = exc.response.status_code
                        if code == 429 or (code == 503 and "Retry-After" in exc.response.headers):
                            if chunk.attempt + 1 >= 20:
                                raise
                            wait = max(_retry(exc.response), min(30.0, 2.0 * 1.5**chunk.attempt))
                            queue.on_rate_limit(chunk, wait)
                            continue
                        if not 400 <= code < 500:
                            raise
                        if len(chunk.entries) == 1:
                            emit(chunk.entries[0], None, f"HTTP_{code}", {})
                            retries = []
                        else:
                            retries = [_Chunk(chunk.settings, [entry]) for entry in chunk.entries]
                        queue.finish(retries, clean=False)
                    else:
                        try:
                            retries = self._finish_simulation(
                                client, response, chunk, emit, cancelled, single_super=super_combos is not None
                            )
                        except httpx.HTTPStatusError as exc:
                            # A rejected poll or alpha lookup must never replay an accepted POST.
                            code = exc.response.status_code
                            if super_combos is None or not 400 <= code < 500:
                                raise
                            emit(chunk.entries[0], None, f"HTTP_{code}", {})
                            queue.finish([], clean=False)
                            continue
                        queue.finish(retries, clean=not retries)
            except BaseException as exc:  # noqa: BLE001 - re-raised after all workers exit
                # Preserve the originating failure even if a sibling sees cancellation first.
                queue.abort(exc)

        if max_slots == 1:
            worker()
        else:
            with ThreadPoolExecutor(
                max_workers=max_slots, thread_name_prefix="brain-multisim"
            ) as pool:
                for _ in range(max_slots):
                    pool.submit(worker)
        if queue.error is not None:
            raise queue.error
        return results

    def _finish_simulation(
        self,
        client: httpx.Client,
        response: httpx.Response,
        chunk: _Chunk,
        emit: Callable[[_Entry, str | None, str | None, Row], None],
        cancelled: Callable[[], bool],
        *,
        single_super: bool = False,
    ) -> list[_Chunk]:
        failures = {"ERROR", "FAIL", "CANCELLED"}

        def poll(path: str) -> Row:
            for _ in range(240):
                result = self._request("GET", path, client=client, should_cancel=cancelled).json()
                if (
                    str(result.get("status")).upper() in failures | {"COMPLETE", "COMPLETED"}
                    or result.get("alpha")
                    or (not single_super and result.get("children"))
                ):
                    return result
                _sleep(1, cancelled)
            raise TimeoutError("Simulation did not finish")

        _sleep(_retry(response), cancelled)
        location = response.headers.get("Location")
        if not location:
            for entry in chunk.entries:
                emit(entry, None, "MISSING_LOCATION", {})
            return []
        parent = poll(urljoin(str(response.url), location))
        children = [] if single_super else parent.get("children") or []
        ok = []
        failed = []
        siblings = []
        for index, entry in enumerate(chunk.entries):
            if index < len(children):
                child = str(children[index])
                sim_res = poll(child if child.startswith("/") else f"/simulations/{child}")
            elif not children and (index == 0 or not parent.get("alpha")):
                sim_res = parent
            else:
                failed.append((entry, "MISSING_CHILD", {}))
                continue
            status = str(sim_res.get("status") or "").upper()
            alpha_id = sim_res.get("alpha")
            if status not in failures and alpha_id:
                ok.append((entry, str(alpha_id)))
            elif status == "CANCELLED":
                siblings.append((entry, sim_res))
            else:
                failed.append(
                    (entry, str(sim_res.get("message") or status or "SIM_ERROR"), sim_res)
                )

        for entry, alpha_id in ok:
            raw = self._request(
                "GET",
                f"/alphas/{quote(alpha_id, safe='')}",
                client=client,
                should_cancel=cancelled,
            ).json()
            emit(entry, alpha_id, None, raw)
        for entry, error, sim_res in failed:
            emit(entry, None, error, sim_res)

        if not siblings:
            return []
        if len(chunk.entries) == 1 or cancelled():
            for entry, sim_res in siblings:
                emit(entry, None, str(sim_res.get("message") or "CANCELLED"), sim_res)
            return []

        # BRAIN can cancel every sibling of one invalid expression.
        retry = [entry for entry, _ in siblings]
        if failed:
            return [_Chunk(chunk.settings, retry)]
        if len(retry) > 1:
            mid = len(retry) // 2
            return [_Chunk(chunk.settings, retry[:mid]), _Chunk(chunk.settings, retry[mid:])]
        entry, sim_res = siblings[0]
        emit(entry, None, "CANCELLED", sim_res)
        return []

    def list_user_alphas(
        self,
        status: str,
        region: str | None = None,
        delay: int | None = None,
        cutoff_iso: str | None = None,
        hidden: bool | None = None,
        offset: int = 0,
        limit: int = 50,
        *,
        by_submission: bool = False,
    ) -> Row:
        params = {
            "status": status,
            "settings.region": region,
            "settings.delay": delay,
            "dateCreated>": cutoff_iso,
            "hidden": hidden,
            "offset": offset,
            "limit": limit,
            "order": "-dateSubmitted" if by_submission else "-dateCreated",
        }
        return self._request(
            "GET", "/users/self/alphas", params={k: v for k, v in params.items() if v is not None}
        ).json()

    def list_catalog_datasets(
        self,
        region: str,
        delay: int,
        universe: str,
        instrument: str = "EQUITY",
        limit: int = 50,
        offset: int = 0,
    ) -> Row:
        return self._request(
            "GET",
            "/data-sets",
            params={
                "instrumentType": instrument,
                "region": region,
                "delay": delay,
                "universe": universe,
                "limit": limit,
                "offset": offset,
            },
        ).json()

    def list_catalog_fields(
        self,
        region: str,
        delay: int,
        universe: str,
        instrument: str = "EQUITY",
        dataset_id: str | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Row:
        params = {
            "instrumentType": instrument,
            "region": region,
            "delay": delay,
            "universe": universe,
            "dataset.id": dataset_id,
            "search": search,
            "limit": limit,
            "offset": offset,
        }
        return self._request(
            "GET", "/data-fields", params={k: v for k, v in params.items() if v is not None}
        ).json()
