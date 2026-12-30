"""Stateless, loopback-only Katyusha MCP client."""

import re
from time import monotonic
from urllib.parse import urlsplit

import httpx

from ..config import Settings
from ..redaction import redact_obj

# Required structuredContent fields from ops_center/mcp_server.py.
OUTPUTS = {
    "katyusha_catalog_search": {"items", "status", "source"},
    "katyusha_alpha_dossier": {"dossier", "links", "status"},
    "katyusha_staging_summary": {"items", "coverage"},
    "katyusha_preflight_check": {"source_refs"},
    "katyusha_radar_status": {"snapshot", "status"},
    "katyusha_job_status": {"id", "status", "receipt", "blockers"},
    "katyusha_cost_roi_summary": {"branches", "coverage"},
    "katyusha_playbook_query": {"items", "version"},
}


class BridgeError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


ALLOWED_PROPOSED_ACTIONS = frozenset({"katyusha_queue_enqueue", "katyusha_osmosis_preview"})
PROPOSAL_ACTIONS = ("katyusha_queue_enqueue", "katyusha_osmosis_preview", "stage_draft")
_FLAGS = (
    "memetic_enabled",
    "evolution_live_enabled",
    "adaptive_search_enabled",
    "campaign_live_enabled",
    "campaign_admission_enabled",
    "telegram_enabled",
    "campaign_service_configured",
)
_MUTATION = re.compile(r"submit|apply|mutate|enqueue|katyushaosmosispreview")
_SELECTORS = {
    "action",
    "tool",
    "toolname",
    "selector",
    "op",
    "operation",
    "method",
    "command",
    "requestid",
    "region",
    "projectid",
    "threadid",
    "access",
}


def _normalized(value: str) -> str:
    return re.sub("[^a-z]", "", value.casefold())


def forbidden(value, *, selectors=False) -> bool:
    if isinstance(value, dict):
        return any(
            not isinstance(k, str)
            or (selectors and _normalized(k) in _SELECTORS)
            or forbidden(k)
            or forbidden(v, selectors=selectors)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(forbidden(v, selectors=selectors) for v in value)
    return isinstance(value, str) and bool(_MUTATION.search(_normalized(value)))


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _reference(value) -> bool:
    return _text(value) or (
        isinstance(value, dict)
        and value.keys() == {"kind", "id"}
        and all(_text(v) for v in value.values())
    )


def valid_region(region) -> bool:
    return isinstance(region, str) and re.fullmatch(r"[A-Za-z0-9_]+", region) is not None


def validate_action(tool, region, params) -> dict:
    if (
        not isinstance(tool, str)
        or tool not in ALLOWED_PROPOSED_ACTIONS
        or not valid_region(region)
        or forbidden(region)
        or not isinstance(params, dict)
        or forbidden(params, selectors=True)
    ):
        raise ValueError("Invalid bridge action")
    enqueue = tool == "katyusha_queue_enqueue"
    revision = params.get("expected_revision", 0 if enqueue else 1)
    if type(revision) is not int or revision < 0:
        raise ValueError("Invalid revision")
    if enqueue:
        priority = params.get("priority", 1)
        if (
            params.keys()
            - {"alpha_id", "check_kind", "source_ref", "priority", "expected_revision"}
            or not _text(params.get("alpha_id"))
            or params.get("check_kind") not in ("PRODUCTION", "SELF", "PP")
            or not _reference(params.get("source_ref"))
            or type(priority) is not int
            or not 0 <= priority <= 2
        ):
            raise ValueError("Invalid queue parameters")
    elif (
        params.keys() - {"scope_key", "plan_ref", "expected_revision"}
        or not _reference(params.get("plan_ref"))
        or not _text(params.get("scope_key"))
        or not re.fullmatch(region.upper() + r"/D(?:0|[1-9][0-9]*)", params["scope_key"])
    ):
        raise ValueError("Invalid preview parameters")
    return {**params, "expected_revision": revision}


def _session(raw: dict) -> dict:
    ok = raw.get("ok")
    if type(ok) is not bool:
        raise BridgeError("bridge_contract", "Invalid session")
    seconds = raw.get("remaining")
    if type(seconds) is not int or seconds < 0 or not ok:
        seconds = 0
    renew = raw.get("renew_required")
    return {
        "ok": ok,
        "state": raw["state"] if _text(raw.get("state")) else "unknown",
        "remaining": seconds,
        "remaining_human": raw["remaining_human"]
        if ok and _text(raw.get("remaining_human"))
        else "",
        "renew_required": ok and (renew if type(renew) is bool else 0 < seconds <= 600),
        **{k: raw[k] if ok and _text(raw.get(k)) else None for k in ("user_id", "display_name")},
    }


def _capabilities(raw: dict) -> dict:
    count = raw.get("active_jobs")
    if (
        any(type(raw.get(k)) is not bool for k in _FLAGS)
        or type(count) is not int
        or count < 0
        or not _text(raw.get("version"))
    ):
        raise BridgeError("bridge_contract", "Invalid capabilities")
    return {k: raw[k] for k in (*_FLAGS, "active_jobs", "version")}


def _check_denial(error):
    if isinstance(error, dict):
        for key in (
            "code",
            "error",
            "detail",
            "data",
            "message",
            "reason",
            "result",
            "structuredContent",
            "content",
            "text",
        ):
            _check_denial(error.get(key))
    elif isinstance(error, list):
        for item in error:
            _check_denial(item)
    elif isinstance(error, str) and re.search(
        r"policy[ _-]denied|(?:action|tool|feature|enqueue|preview).*disabled|^disabled",
        error,
        re.IGNORECASE,
    ):
        raise BridgeError("bridge_policy_denied", "Studio policy denied the action")


class _SessionExpired(BridgeError):
    """A protected observation lost its session after the passive read."""


class KatyushaBridge:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.BaseTransport | None = None,
        endpoint: str = "/api/ops-center/mcp/rpc",
    ):
        self.url = settings.katyusha_url.rstrip("/")
        self.token = settings.katyusha_token
        self.transport = transport
        if not endpoint.startswith("/") or urlsplit(endpoint).path != endpoint:
            raise ValueError("Expected a local MCP endpoint path")
        self.endpoint = endpoint

    def _request(self, method: str, path: str, *, dispatch=False, **kwargs) -> dict:
        headers = {"Accept": "application/json, text/event-stream"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            with httpx.Client(timeout=10, trust_env=False, transport=self.transport) as client:
                response = client.request(method, self.url + path, headers=headers, **kwargs)
            if dispatch and not response.is_success:
                try:
                    _check_denial(response.json())
                except ValueError:
                    pass
            if response.status_code in (401, 403):
                if response.status_code == 401 and path == "/api/meta/capabilities":
                    raise _SessionExpired("bridge_auth", "Session expired")
                raise BridgeError("bridge_auth", "Katyusha rejected the local credential")
            if response.is_success:
                body = response.json()
                if isinstance(body, dict):
                    return body
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise BridgeError("bridge_offline", "Katyusha is offline") from None
        except httpx.TimeoutException:
            raise BridgeError("bridge_timeout", "Katyusha timed out") from None
        except (httpx.NetworkError, httpx.RemoteProtocolError):
            if dispatch:
                raise BridgeError("bridge_offline", "Delivery could not be confirmed") from None
        except (httpx.HTTPError, ValueError, RecursionError):
            pass
        raise BridgeError("bridge_contract", "Invalid Katyusha response")

    def status(self) -> dict:
        start = monotonic()
        try:
            if self._request("GET", "/api/healthz").get("ok") is not True:
                raise BridgeError("bridge_contract", "Invalid health response")
        except BridgeError as exc:
            offline = exc.code in ("bridge_offline", "bridge_timeout")
            return {
                "status": "offline" if offline else "contract_error",
                "url": self.url,
                "detail": exc.code,
            }
        return {
            "status": "online",
            "url": self.url,
            "latency_ms": int((monotonic() - start) * 1000),
        }

    def overview(self) -> dict:
        start = monotonic()
        result = {
            "status": "online",
            "url": urlsplit(self.url)._replace(path="").geturl(),
            "version": None,
            "session": None,
            "capabilities": None,
            "detail": None,
            "brain_calls": 0,
        }
        try:
            health = self._request("GET", "/api/healthz")
            if health.get("ok") is not True:
                raise BridgeError("bridge_contract", "Invalid health response")
            if _text(health.get("version")):
                result["version"] = health["version"]
            session = _session(self._request("GET", "/api/session/status?passive=true"))
            if session["ok"]:
                try:
                    result["capabilities"] = _capabilities(
                        self._request("GET", "/api/meta/capabilities")
                    )
                except _SessionExpired:
                    session = _session({"ok": False, "state": "expired"})
            result["session"] = session
        except BridgeError as exc:
            offline = exc.code in ("bridge_offline", "bridge_timeout")
            result.update(status="offline" if offline else "contract_error", detail=exc.code)
        result["latency_ms"] = int((monotonic() - start) * 1000)
        return redact_obj(result, self.token)

    def execute_approved_action(
        self, tool: str, region: str, params: dict, request_id: str
    ) -> dict:
        try:
            fields = validate_action(tool, region, params)
            if not _text(request_id):
                raise ValueError
        except ValueError:
            raise BridgeError("bridge_forbidden", "Invalid action or scope") from None
        rpc = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {
                "name": tool,
                "arguments": {
                    **fields,
                    "region": region,
                    "request_id": request_id,
                },
            },
        }
        try:
            body = self._request("POST", self.endpoint, dispatch=True, json=rpc)
        except BridgeError as exc:
            if exc.code == "bridge_timeout":
                raise BridgeError("bridge_offline", "Delivery could not be confirmed") from None
            raise
        invalid = BridgeError("bridge_contract", "Unverified action response")
        if body.get("jsonrpc") != "2.0" or body.get("id") != request_id:
            raise invalid
        if "error" in body:
            _check_denial(body["error"])
            raise invalid
        result = body.get("result")
        if not isinstance(result, dict):
            raise invalid
        data = result.get("structuredContent")
        if isinstance(data, dict):
            _check_denial(data.get("code"))
        if result.get("isError") is True:
            _check_denial(result)
        if (
            result.get("isError") is not False
            or not isinstance(data, dict)
            or type(data.get("brain_calls")) is not int
            or data["brain_calls"] != 0
        ):
            raise invalid
        if tool == "katyusha_queue_enqueue":
            keys = ("deduplicated",)
            if type(data.get("deduplicated")) is not bool:
                raise invalid
        else:
            keys = ("id", "status", "order_changes", "links")
            if not all(k in data and data[k] is not None for k in keys):
                raise invalid
        return redact_obj({k: data[k] for k in (*keys, "brain_calls")}, self.token)

    def query(self, tool: str, region: str, params: dict | None = None) -> dict:
        if (
            not isinstance(tool, str)
            or tool not in OUTPUTS
            or not valid_region(region)
            or forbidden(region)
            or (params is not None and not isinstance(params, dict))
            or forbidden(params, selectors=True)
        ):
            raise BridgeError("bridge_forbidden", "Only scoped, read-only tools are available")
        rpc = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": {**(params or {}), "region": region}},
        }
        body = self._request("POST", self.endpoint, json=rpc)
        result = body.get("result")
        if (
            body.get("jsonrpc") != "2.0"
            or type(body.get("id")) is not int
            or body["id"] != 1
            or "error" in body
            or not isinstance(result, dict)
            or result.get("isError", False) is not False
        ):
            raise BridgeError("bridge_contract", "Invalid MCP response")
        data = result.get("structuredContent")
        if (
            not isinstance(data, dict)
            or not OUTPUTS[tool] <= data.keys()
            or type(data.get("brain_calls")) is not int
            or data["brain_calls"] != 0
        ):
            raise BridgeError("bridge_contract", "Invalid read tool result")
        return {"status": "ok", "data": redact_obj(data, self.token), "brain_calls": 0}
