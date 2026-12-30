"""Loopback Streamable HTTP transport for the scoped ACE Lab MCP catalog."""

import asyncio
import json
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from ... import __version__
from ...config import LOOPBACK
from ...mcp_server.server import dispatch_tool, list_tool_descriptors

router = APIRouter(prefix="/api/v1")
_INFO = {"name": "ace-lab", "version": __version__}
_CAPABILITIES = {"tools": {"listChanged": False}}


def _error(request_id, code: int, message: str, status: int = 400) -> JSONResponse:
    error = {"code": code, "message": message}
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "error": error}, status_code=status)


def _call_tool(state, project_id: str, thread_id: str, name: str, args: dict) -> dict:
    thread = state.repo.get("agent_threads", thread_id)
    if not thread or thread["project_id"] != project_id:
        result = {"isError": True, "error": {"code": "access_denied", "message": "access denied"}}
    else:
        result = dispatch_tool(name, args, state=state, project_id=project_id, thread_id=thread_id)
    return {
        "content": [{"type": "text", "text": json.dumps(result)}],
        "structuredContent": result,
        "isError": bool(result.get("isError", False)),
    }


@router.post("/mcp")
async def mcp_post(request: Request):
    if not request.client or request.client.host not in LOOPBACK:
        raise HTTPException(403, "Loopback clients only")
    project_id = request.headers.get("x-ace-lab-project-id")
    thread_id = request.headers.get("x-ace-lab-thread-id")
    try:
        body = await request.json()
    except ValueError:
        return _error(None, -32700, "Parse error")
    if not isinstance(body, dict):
        return _error(None, -32600, "Invalid Request")
    method = body.get("method")
    if "id" not in body or (isinstance(method, str) and method.startswith("notifications/")):
        return Response(status_code=202)

    request_id = body["id"]
    params = body.get("params", {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, "Invalid params")
    headers = {}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": _CAPABILITIES,
            "serverInfo": _INFO,
        }
        headers["Mcp-Session-Id"] = thread_id or str(uuid4())
    elif method == "server/discover":
        result = {**_INFO, "capabilities": _CAPABILITIES}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": list_tool_descriptors()}
    elif method == "tools/call":
        if not project_id or not project_id.strip() or not thread_id or not thread_id.strip():
            return _error(request_id, -32602, "Project and thread headers are required")
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(args, dict):
            return _error(request_id, -32602, "Invalid tool parameters")
        # Keep SQLite, synchronous HTTP and desktop RPC off the backend event loop.
        result = await asyncio.to_thread(
            _call_tool, request.app.state, project_id, thread_id, name, args
        )
    else:
        return _error(request_id, -32601, "Method not found", status=200)
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result}, headers=headers)


@router.api_route("/mcp", methods=["GET", "DELETE"])
def method_not_allowed():
    return Response(status_code=405, headers={"Allow": "POST"})
