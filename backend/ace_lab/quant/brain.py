"""Explicit BRAIN authentication, local session state and HTTP operations."""

import json
import math
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import CancelledError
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
Row = dict[str, Any]


class SessionExpired(RuntimeError):
    """The caller must ask the user to sign in again."""


class _SubmissionHub(Protocol):
    def consume_confirmation(self, alpha_id: str, account: str, generation: str) -> bool: ...


def _read(path: Path) -> Row:
    try:
        result = json.loads(path.read_text(encoding="utf-8-sig"))
        return result if isinstance(result, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _retry(response: httpx.Response) -> float:
    raw = response.headers.get("Retry-After", "0")
    try:
        return max(0, float(raw))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(raw).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return 0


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
        self._authenticating: httpx.Client | None = None
        self._session = secrets / "brain_session.json"
        self._status = secrets / "session-status.json"
        self._profile = secrets / "brain-profile.json"
        self._options = settings.home / "data/wqb_options.json"
        self._transport = transport
        self._hub = submission_hub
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

    def _new_client(self) -> httpx.Client:
        return httpx.Client(base_url=_API, transport=self._transport, trust_env=False, timeout=30)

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
        if response.status_code in (202, 401):
            return {**self.login_status(), "state": "pending"}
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
        **kwargs: Any,
    ) -> httpx.Response:
        client = client or self._client
        url = urljoin(_API, path)
        if not url.startswith(_API + "/"):
            raise ValueError("Unexpected BRAIN endpoint")
        for attempt in range(240):
            if should_cancel and should_cancel():
                raise CancelledError()
            if client is not self._client:
                raise SessionExpired("Session changed")
            response = client.request(method, url, **kwargs)
            if client is not self._client:
                raise SessionExpired("Session changed")
            if response.status_code == 401:
                with self._lock:
                    if client is self._client:
                        self._reset()
                raise SessionExpired("BRAIN session expired")
            delay = _retry(response)
            if attempt < 5 and (
                response.status_code == 429
                or (method != "POST" and response.status_code == 503 and delay)
            ):
                delay = delay or 1
            else:
                response.raise_for_status()
                if not delay or method == "POST":
                    return response
            time.sleep(delay)
        raise TimeoutError("BRAIN polling limit exceeded")

    def _alpha(
        self, alpha_id: str, suffix: str, *, should_cancel: Callable[[], bool] | None = None
    ) -> Row:
        return self._request(
            "GET", f"/alphas/{quote(alpha_id, safe='')}/{suffix}", should_cancel=should_cancel
        ).json()

    def get_alpha_pnl(self, alpha_id: str) -> Row:
        return _pnl(self._alpha(alpha_id, "recordsets/pnl"))

    def get_alpha_yearly(self, alpha_id: str) -> Row:
        return self._alpha(alpha_id, "recordsets/yearly-stats")

    def get_self_corr(self, alpha_id: str, *, should_cancel: Callable[[], bool] | None = None) -> Row:
        return self._alpha(alpha_id, "correlations/self", should_cancel=should_cancel)

    def get_prod_corr(self, alpha_id: str, *, should_cancel: Callable[[], bool] | None = None) -> Row:
        return self._alpha(alpha_id, "correlations/prod", should_cancel=should_cancel)

    def get_submission_checks(
        self, alpha_id: str, *, should_cancel: Callable[[], bool] | None = None
    ) -> Row:
        return self._alpha(alpha_id, "check", should_cancel=should_cancel)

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
        if delay := _retry(response):
            time.sleep(delay)
            response = self._request("GET", path, client=client)
        return response.json() if response.content else {"status": response.status_code}

    def simulate_expressions(
        self,
        expressions: Sequence[str],
        settings: Row,
        progress: Callable[[int, int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[Row]:
        client = self._client
        results = []
        if isinstance(expressions, str):
            expressions = [expressions]

        def request(method: str, url: str, **kwargs: Any) -> httpx.Response:
            return self._request(method, url, client=client, should_cancel=should_cancel, **kwargs)

        def poll(path: str) -> Row:
            for _ in range(240):
                result = request("GET", path).json()
                if result.get("status") in {"ERROR", "FAIL", "CANCELLED"}:
                    raise RuntimeError("BRAIN simulation failed")
                if result.get("alpha") or result.get("children"):
                    return result
                time.sleep(1)
            raise TimeoutError("Simulation did not finish")

        for start in range(0, len(expressions), 10):
            batch = [
                {"type": "REGULAR", "settings": settings, "regular": expr}
                for expr in expressions[start : start + 10]
            ]
            response = request("POST", "/simulations", json=batch[0] if len(batch) == 1 else batch)
            time.sleep(_retry(response))
            parent = poll(urljoin(str(response.url), response.headers["Location"]))
            children = parent.get("children") or []
            completed = [poll(f"/simulations/{child}") for child in children] or [parent]
            for item in completed:
                results.append(request("GET", f"/alphas/{item['alpha']}").json())
                if progress:
                    progress(len(results), len(expressions))
        return results

    def simulate_batch_detailed(
        self,
        expressions: Sequence[str],
        settings: Row,
        *,
        batch_size: int = 10,
        on_item: Callable[[Row, int, int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> list[Row]:
        exprs = [str(e).strip() for e in expressions if str(e).strip()]
        total = len(exprs)
        chunk_sz = max(1, min(int(batch_size), 10))
        results: list[Row] = []
        completed = 0
        failures = {"ERROR", "FAIL", "CANCELLED"}

        def _emit(item: Row) -> None:
            nonlocal completed
            results.append(item)
            completed += 1
            if on_item:
                on_item(item, completed, total)

        def _error(expr: str, error: str, raw: Row) -> None:
            _emit({"ok": False, "expression": expr, "alpha_id": None, "error": error, "raw": raw})

        def _poll_sim(client, path, should_cancel) -> Row:
            for _ in range(240):
                result = self._request("GET", path, client=client, should_cancel=should_cancel).json()
                if (str(result.get("status")).upper() in failures | {"COMPLETE", "COMPLETED"}
                        or result.get("alpha") or result.get("children")):
                    return result
                time.sleep(1)
            raise TimeoutError("Simulation did not finish")

        def _run_chunk(chunk: list[str]) -> None:
            if should_cancel and should_cancel():
                raise CancelledError()
            client = self._client
            batch = [{"type": "REGULAR", "settings": settings, "regular": expr} for expr in chunk]
            try:
                response = self._request(
                    "POST", "/simulations", client=client, should_cancel=should_cancel,
                    json=batch[0] if len(batch) == 1 else batch,
                )
            except (SessionExpired, CancelledError):
                raise
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                if not 400 <= code < 500:
                    raise
                if len(chunk) == 1:
                    _error(chunk[0], f"HTTP_{code}", {})
                else:
                    for expr in chunk:
                        _run_chunk([expr])
                return

            if delay := _retry(response):
                time.sleep(delay)
            location = response.headers.get("Location")
            if not location:
                for expr in chunk:
                    _error(expr, "MISSING_LOCATION", {})
                return
            parent = _poll_sim(client, urljoin(str(response.url), location), should_cancel)
            children = parent.get("children") or []
            ok = []
            failed = []
            cancelled = []
            for index, expr in enumerate(chunk):
                if index < len(children):
                    child = str(children[index])
                    path = child if child.startswith("/") else f"/simulations/{child}"
                    sim_res = _poll_sim(client, path, should_cancel)
                elif not children and (index == 0 or not parent.get("alpha")):
                    sim_res = parent
                else:
                    failed.append((expr, "MISSING_CHILD", {}))
                    continue
                status = str(sim_res.get("status") or "").upper()
                alpha_id = sim_res.get("alpha")
                if status not in failures and alpha_id:
                    ok.append((expr, str(alpha_id)))
                elif status == "CANCELLED":
                    cancelled.append((expr, sim_res))
                else:
                    failed.append((expr, str(sim_res.get("message") or status or "SIM_ERROR"), sim_res))

            for expr, alpha_id in ok:
                raw = self._request(
                    "GET", f"/alphas/{quote(alpha_id, safe='')}",
                    client=client, should_cancel=should_cancel,
                ).json()
                _emit({"ok": True, "expression": expr, "alpha_id": alpha_id,
                       "error": None, "raw": raw})
            for expr, error, sim_res in failed:
                _error(expr, error, sim_res)

            if not cancelled:
                return
            if len(chunk) == 1 or (should_cancel and should_cancel()):
                for expr, sim_res in cancelled:
                    _error(expr, str(sim_res.get("message") or "CANCELLED"), sim_res)
                return

            # BRAIN can cancel every sibling of one invalid expression.
            retry = [expr for expr, _ in cancelled]
            if failed:
                _run_chunk(retry)
            elif len(retry) > 1:
                mid = len(retry) // 2
                _run_chunk(retry[:mid])
                _run_chunk(retry[mid:])
            else:
                expr, sim_res = cancelled[0]
                _error(expr, "CANCELLED", sim_res)

        for start in range(0, total, chunk_sz):
            _run_chunk(exprs[start : start + chunk_sz])
        return results

    def list_user_alphas(
        self,
        status: str,
        region: str | None = None,
        delay: int | None = None,
        cutoff_iso: str | None = None,
        hidden: bool | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> Row:
        params = {
            "status": status,
            "settings.region": region,
            "settings.delay": delay,
            "dateCreated>": cutoff_iso,
            "hidden": hidden,
            "offset": offset,
            "limit": limit,
            "order": "-dateCreated",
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
