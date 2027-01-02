"""Token-free Studio gateway and project context endpoints."""

import logging
import re
from contextlib import AsyncExitStack
from typing import Annotated
from urllib.parse import quote, unquote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ...bridge.studio_context import StudioContext, StudioContextService, studio_tokens
from ...db.repository import new_id
from ...governance.auto_approve import submission_scope

router = APIRouter()
_CONTEXT = "/api/v1/projects/{project_id}/studio-context"
_PRIVATE = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "authorization",
    "cookie",
    "ace-lab-katyusha-token",
    "ace-lab-webview-rpc-token",
}
_RPC = re.compile(r"(^|/)ops-center/mcp/rpc($|/)", re.IGNORECASE)
_SUBMIT = re.compile(r"(^|/)(submission-hub/.*|alphas/.*/)?submit($|/)", re.IGNORECASE)
_CONFIRM = re.compile(r"(^|/)submission-hub/review/[^/]+/confirm(?:/|$)", re.IGNORECASE)
_OVERRIDES = {"x-http-method-override", "x-http-method", "x-method-override"}


def _studio(request: Request, project_id: str):
    state = request.app.state
    if not state.repo.get("projects", project_id):
        raise HTTPException(404, "Project not found")
    return state.studio


Studio = Annotated[StudioContextService, Depends(_studio)]


@router.get(_CONTEXT)
def get_context(project_id: str, studio: Studio):
    return studio.get_context(project_id)


@router.put(_CONTEXT)
def put_context(project_id: str, body: StudioContext, studio: Studio):
    return studio.set_context(project_id, body)


def _error(status, code, message):
    body = {"error": {"code": code, "message": message}}
    if status == 503:
        body["trace_id"] = new_id()
    return JSONResponse(body, status_code=status)


def _normalize(path):
    # ASGI already decoded one layer. Reject ambiguous, deeply nested escapes.
    for _ in range(4):
        if path.startswith("/") or any(part in path for part in ("..", "\\", "\0")):
            return None
        decoded = unquote(path)
        if decoded == path:
            normalized = "/".join(part for part in path.split("/") if part != ".")
            return None if normalized.startswith("/") else normalized
        path = decoded
    return None


@router.api_route("/api/studio/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(request: Request, path: str):
    path = _normalize(path)
    if path is None:
        return _error(400, "invalid_path", "Invalid Studio path")
    canonical = re.sub("/+", "/", path)
    if _RPC.search(canonical):
        return _error(403, "proxy_forbidden", "Internal RPC endpoint is not exposed")
    override = any(name.lower().replace("_", "-") in _OVERRIDES for name in request.headers)
    if override or _CONFIRM.search(canonical) or (request.method != "GET" and _SUBMIT.search(canonical)):
        logging.getLogger(__name__).warning("zero_auto_submit actor=studio trace=%s", new_id())
        return _error(403, "zero_auto_submit", "Alpha submission is unavailable through Studio.")

    state = request.app.state
    project_id = None
    if (
        canonical in ("master-regular", "master-super")
        or canonical.startswith(("master-regular/", "master-super/", "analytics/", "submission-hub/"))
    ):
        project_id = request.headers.get("x-ace-lab-project-id")
        if project_id and not state.repo.get("projects", project_id):
            return _error(404, "not_found", "Project not found")
    tokens = studio_tokens(state.settings)
    blocked = _PRIVATE | {
        name.strip().lower().replace("_", "-")
        for value in request.headers.getlist("connection")
        for name in value.split(",")
    }

    def _strip_header(raw_name: str) -> bool:
        norm = raw_name.lower().replace("_", "-")
        return (
            norm in blocked
            or norm.startswith(("x-ace-", "x-master-", "x-bridge-"))
            or "attestation" in norm
        )

    headers = [
        (name, value)
        for name, value in request.headers.items()
        if not _strip_header(name)
        and not any(token in value or token in name for token in tokens)
    ]
    url = httpx.URL(state.settings.katyusha_url.rstrip("/") + "/api/" + quote(path, safe="/"))
    url = url.copy_with(query=request.scope["query_string"] or None)
    try:
        async with AsyncExitStack() as stack:
            if project_id:
                stack.enter_context(submission_scope(state.auto_approve, project_id))
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    timeout=30,
                    trust_env=False,
                    follow_redirects=False,
                    transport=getattr(state, "studio_proxy_transport", None),
                )
            )
            client.headers.clear()
            upstream = await stack.enter_async_context(
                client.stream(request.method, url, headers=headers, content=await request.body())
            )
            status = upstream.status_code
            mime = upstream.headers.get("content-type", "")
            outgoing = {"content-type": mime} if mime and not any(t in mime for t in tokens) else {}
            if "text/event-stream" in mime.lower():
                # Keep both the stream and its client alive until downstream consumption ends.
                owner = stack.pop_all()

                async def events():
                    async with owner:
                        async for chunk in upstream.aiter_bytes():
                            yield chunk

                return StreamingResponse(events(), status_code=status, headers=outgoing)
            body = await upstream.aread()
            if status >= 400:
                for token in tokens:
                    body = body.replace(token.encode(), b"[REDACTED]")
            return Response(body, status_code=status, headers=outgoing)
    except (httpx.ConnectError, httpx.TimeoutException):
        return _error(503, "studio_offline", "Quant engine is offline.")
