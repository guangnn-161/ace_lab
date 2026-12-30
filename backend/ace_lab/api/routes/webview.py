"""Thread-scoped loopback relay for the embedded WebView."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from ...bridge.katyusha import BridgeError
from ...bridge.webview import ERROR_STATUS, invoke
from ...config import LOOPBACK
from ...redaction import redact_obj

router = APIRouter(prefix="/api/v1/webview")


class AgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str
    thread_id: str
    op: Literal["list", "inspect", "screenshot", "open", "act"]
    params: dict = {}


@router.post("/agent")
def agent(request: Request, body: AgentRequest):
    if not request.client or request.client.host not in LOOPBACK:
        raise HTTPException(403, "Loopback clients only")
    state = request.app.state
    thread = state.repo.get("agent_threads", body.thread_id)
    if not thread:
        raise HTTPException(404, "Thread not found")
    if thread["project_id"] != body.project_id:
        raise HTTPException(403, {"code": "access_denied", "message": "Project mismatch"})
    kind = "execute" if body.op in ("open", "act") else "read"
    decision, source = state.permissions.check(
        body.thread_id, "ace_lab_webview_" + body.op, kind, body.params
    )
    if decision != "allow":
        code = "zero_auto_submit" if source == "zero_auto_submit" else "access_denied"
        raise HTTPException(403, {"code": code, "message": "WebView operation denied"})
    try:
        result = invoke(state.webview, body.op, body.params)
        return redact_obj(result, state.settings.katyusha_token)
    except BridgeError as exc:
        raise HTTPException(
            ERROR_STATUS.get(exc.code, 502), {"code": exc.code, "message": str(exc)}
        ) from exc
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            400, {"code": "invalid_arguments", "message": "Invalid parameters"}
        ) from exc
