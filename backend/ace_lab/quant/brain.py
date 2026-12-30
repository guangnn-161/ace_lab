"""Explicit BRAIN authentication, local session state and HTTP operations."""

import json
import math
import os
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import CancelledError
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from http.cookiejar import Cookie
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Protocol
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4

import httpx

from ace_lab.config import Settings

_API = "https://api.worldquantbrain.com"
Row = dict[str, Any]


class SessionExpired(RuntimeError):
    """The caller must ask the user to sign in again."""


class _SubmissionHub(Protocol):
    def consume_confirmation(self, alpha_id: str, account: str, generation: str) -> bool: ...


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(mode=0o755 if os.name == "nt" else 0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete_on_close=False) as f:
        os.chmod(f.name, 0o600)
        json.dump(data, f, ensure_ascii=False, allow_nan=False)
        f.close()
        os.replace(f.name, path)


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
        self._next_probe = 0.0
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
        self._client.close()

    def _reset(self) -> None:
        self._client.close()
        self._client = self._new_client()
        self._generation = uuid4().hex
        self._ticket = {}
        self._account = ""
        self._regions = []
        self._expires = self._next_probe = 0.0
        self._probe_thread = None
        for path in (self._session, self._status, self._profile):
            path.unlink(missing_ok=True)

    def sign_out(self) -> Row:
        with self._lock:
            self._reset()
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
                "credentials_saved": False,
                **self._ticket,
            }

    def begin_login(self, email: str | None = None, password: str | None = None) -> Row:
        if not email or not password:
            raise ValueError("Email and password are required")
        with self._lock:
            self._reset()
            client = self._client
        response = client.post("/authentication", auth=(email, password))
        if response.status_code == 401:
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
        response.raise_for_status()
        return self._adopt(client, response)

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
            self._save_cookies()
        payload = (
            response.json()
            if response.content and response.url.host == "api.worldquantbrain.com"
            else {}
        )
        if not any(payload.get(key) for key in ("user", "user_id", "id")):
            payload = self._request("GET", "/authentication", client=client).json()
        self._verify(client, payload)
        return self.login_status()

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
            self._next_probe = min(self._expires, time.time() + 60)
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
            with self._lock:
                if client is self._client:
                    self._next_probe = time.time() + 5
        finally:
            with self._lock:
                if client is self._client:
                    self._probe_thread = None

    def session_status(self, passive: bool = True) -> Row:
        with self._lock:
            client = self._client
            now = time.time()
            if (
                client.cookies
                and not self._ticket
                and not self._probe_thread
                and (not passive or now >= self._next_probe)
            ):
                self._probe_thread = threading.Thread(
                    target=self._probe, args=(client,), daemon=True
                )
                self._probe_thread.start()
            worker = self._probe_thread
        if worker and not passive:
            worker.join()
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

    def _alpha(self, alpha_id: str, suffix: str) -> Row:
        return self._request("GET", f"/alphas/{quote(alpha_id, safe='')}/{suffix}").json()

    def get_alpha_pnl(self, alpha_id: str) -> Row:
        return _pnl(self._alpha(alpha_id, "recordsets/pnl"))

    def get_alpha_yearly(self, alpha_id: str) -> Row:
        return self._alpha(alpha_id, "recordsets/yearly-stats")

    def get_self_corr(self, alpha_id: str) -> Row:
        return self._alpha(alpha_id, "correlations/self")

    def get_prod_corr(self, alpha_id: str) -> Row:
        return self._alpha(alpha_id, "correlations/prod")

    def get_submission_checks(self, alpha_id: str) -> Row:
        return self._alpha(alpha_id, "check")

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
