"""Authenticated desktop RPC and token-free backend relay."""

from typing import Annotated

import httpx
from pydantic import StringConstraints, validate_call

from ..config import Settings, validate_http_url
from ..redaction import redact_obj, redact_text
from .katyusha import BridgeError

ERROR_STATUS = {
    "agent_control_disabled": 403,
    "webview_origin_blocked": 403,
    "zero_auto_submit": 403,
    "element_not_found": 404,
    "no_tab": 404,
    "invalid_url": 400,
    "access_denied": 403,
    "invalid_arguments": 400,
    "webview_unavailable": 503,
}
ACTIONS = ("click", "fill", "select", "press_key", "scroll", "wait_for")


def unavailable() -> BridgeError:
    return BridgeError("webview_unavailable", "Embedded desktop WebView is unavailable.")


def _request(url, path, data, *, token=None, transport=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        validate_http_url(url, loopback=True)
        endpoint = url.rstrip("/") + path
        with httpx.Client(transport=transport, timeout=20, trust_env=False) as client:
            if data is None:
                response = client.get(endpoint, headers=headers)
            else:
                response = client.post(endpoint, json=data, headers=headers)
        body = response.json()
        if isinstance(body, dict):
            if response.is_success:
                return redact_obj(body, token)
            error = body.get("error")
            if isinstance(error, dict):
                code = error.get("code")
                if isinstance(code, str) and code in ERROR_STATUS:
                    message = error.get("message") or code.replace("_", " ")
                    raise BridgeError(code, redact_text(str(message), token))
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
        pass
    raise unavailable()


def relay(url: str, project_id: str, thread_id: str, op: str, params: dict) -> dict:
    data = {"project_id": project_id, "thread_id": thread_id, "op": op, "params": params}
    return _request(url, "/api/v1/webview/agent", data)


class WebViewBridge:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.url = settings.webview_rpc_url
        self.token = settings.webview_rpc_token
        self.transport = transport

    @property
    def available(self) -> bool:
        return bool(self.url and self.token)

    def _rpc(self, path, **fields):
        if not self.available:
            raise unavailable()
        data = {k: v for k, v in fields.items() if v is not None} if path != "/tabs" else None
        return _request(self.url, path, data, token=self.token, transport=self.transport)

    def list_tabs(self) -> dict:
        return self._rpc("/tabs")

    @validate_call(config={"strict": True})
    def open_tab(self, url: str, activate: bool = True) -> dict:
        return self._rpc("/open", url=url, activate=activate)

    @validate_call(config={"strict": True})
    def inspect(self, tab_id: str | None = None, max_text_chars: int | None = None) -> dict:
        return self._rpc("/inspect", id=tab_id, max_text_chars=max_text_chars)

    @validate_call(config={"strict": True})
    def screenshot(self, tab_id: str | None = None) -> dict:
        return self._rpc("/screenshot", id=tab_id)

    @validate_call(config={"strict": True})
    def act(
        self,
        action: str,
        tab_id: str | None = None,
        ref: Annotated[str, StringConstraints(pattern=r"^e[1-9][0-9]*$")] | None = None,
        selector: Annotated[str, StringConstraints(min_length=1, max_length=256)] | None = None,
        value: str | None = None,
        key: str | None = None,
        delta_y: int | None = None,
        timeout_ms: int | None = None,
    ) -> dict:
        if action not in ACTIONS:
            raise ValueError("Invalid WebView action")
        return self._rpc(
            "/act",
            action=action,
            id=tab_id,
            ref=ref,
            selector=selector,
            value=value,
            key=key,
            delta_y=max(-5000, min(5000, delta_y)) if delta_y is not None else None,
            timeout_ms=max(100, min(15000, timeout_ms)) if timeout_ms is not None else None,
        )


def invoke(bridge: WebViewBridge, op: str, params: dict) -> dict:
    method = {
        "list": "list_tabs",
        "open": "open_tab",
        "act": "act",
        "inspect": "inspect",
        "screenshot": "screenshot",
    }[op]
    return getattr(bridge, method)(**params)
