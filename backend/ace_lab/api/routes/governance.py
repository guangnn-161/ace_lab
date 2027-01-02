"""Approval queue, governance audit, machine gates and local bridge."""

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...bridge.katyusha import BridgeError
from ...bridge.submission_hub import Identifier
from ...db.repository import new_id
from ...governance.auto_approve import submission_scope
from ...governance.gates import FORBIDDEN, contains_key

_BRIDGE_STATUS = {
    "studio_offline": 503,
    "studio_timeout": 504,
    "invalid_arguments": 422,
    "WAITING_AUTH": 401,
    "POOL_CHANGED": 409,
    "bridge_offline": 503,
    "bridge_timeout": 504,
    "bridge_auth": 401,
    "bridge_forbidden": 403,
    "bridge_policy_denied": 403,
    "bridge_contract": 502,
}


def _errors():
    try:
        yield
    except BridgeError as exc:
        raise HTTPException(
            getattr(exc, "status_code", _BRIDGE_STATUS.get(exc.code, 502)),
            {"code": exc.code, "message": str(exc)},
        ) from exc
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(404, "Governance resource not found") from exc
    except (ValueError, sqlite3.IntegrityError) as exc:
        code = str(exc)
        if code not in {
            "gate_override_forbidden",
            "unknown_gate",
            "invalid_pending_status",
            "kill_switch_active",
            "write_conflict",
            "secret_forbidden",
        }:
            code = "invalid_request"
        raise HTTPException(
            409 if code in {"invalid_pending_status", "write_conflict", "kill_switch_active"} else 400,
            {"code": code, "message": code.replace("_", " ")},
        ) from exc


router = APIRouter(prefix="/api/v1", dependencies=[Depends(_errors)])


class AutoApproveRules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    local_writes: bool | None = None
    zero_spend_quant: bool | None = None
    paid_simulations: bool | None = None


class AutoApproveUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool | None = None
    kill_switch: bool | None = None
    allow_bot_submit: bool = False
    daily_submit_cap: int | None = Field(default=4, ge=0, lt=2**63)
    preset: Literal["full_research", "zero_spend", "custom"] | None = None
    rules: AutoApproveRules | None = None
    max_sims_per_approval: int | None = Field(default=None, ge=0)
    max_daily_auto_sims: int | None = Field(default=None, ge=0)


class KillSwitchBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    active: bool


class ResearchItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    title: str
    body: str
    author: str = "user"
    subject: str | None = None
    horizon: str | None = None
    benchmark: str | None = None
    confidence: float | None = None
    evidence: dict | list | None = None
    falsification_rule: str | None = None
    thread_id: str | None = None
    status: str = "open"


class BridgeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    region: str
    params: dict | None = None


class HumanDispatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    batch_hash: Identifier
    pool_hash: Identifier
    human_confirmed: Literal[True]

    @field_validator("human_confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("Explicit human confirmation required")
        return value


@router.post("/projects/{project_id}/submission-hub/review/{batch_id}/dispatch")
def dispatch_review(request: Request, project_id: str, batch_id: Identifier, body: HumanDispatch):
    state = request.app.state
    state.workspace.get_project(project_id)
    with submission_scope(state.auto_approve, project_id):
        return state.submission_hub.dispatch_review_batch(
            batch_id, body.batch_hash, body.pool_hash, confirmation_id=f"human_ui_{new_id()}"
        )


@router.post("/projects/{project_id}/submission-hub/review/{batch_id}/reconcile")
def reconcile_review(request: Request, project_id: str, batch_id: Identifier):
    state = request.app.state
    state.workspace.get_project(project_id)
    return state.submission_hub.reconcile_review_batch(batch_id)


@router.get("/projects/{project_id}/auto-approve")
def auto_approve_state(request: Request, project_id: str):
    return request.app.state.auto_approve.get_state(project_id)


@router.patch("/projects/{project_id}/auto-approve")
def update_auto_approve(request: Request, project_id: str, body: AutoApproveUpdate):
    changes = body.model_dump(exclude_unset=True)
    if body.rules is not None:
        changes["rules"] = body.rules.model_dump(exclude_none=True)
    return request.app.state.auto_approve.update_policy(
        project_id, missions=request.app.state.missions, **changes
    )


@router.post("/projects/{project_id}/auto-approve/kill-switch")
def kill_switch(request: Request, project_id: str, body: KillSwitchBody):
    state = request.app.state
    return state.auto_approve.set_kill_switch(project_id, body.active, missions=state.missions)


@router.post("/projects/{project_id}/auto-approve/sweep")
def sweep_pending(request: Request, project_id: str):
    state = request.app.state
    return state.auto_approve.sweep_pending(state.pending, project_id)


@router.get("/projects/{project_id}/pending-writes")
def pending_writes(request: Request, project_id: str, status: str | None = None):
    state = request.app.state
    state.workspace.get_project(project_id)
    rows = state.repo.list_pending_writes(project_id, status or None)
    for row in rows:
        if receipt := state.pending.receipt(row):
            row["receipt"] = receipt
    return rows


@router.post("/pending-writes/{pending_id}/approve")
def approve(request: Request, pending_id: str):
    state = request.app.state
    row = state.pending.approve(pending_id)
    result = {"pending_write": row, "undo": state.repo.get_write_undo(pending_id)}
    if receipt := state.pending.receipt(row):
        result["receipt"] = receipt
    return result


@router.post("/pending-writes/{pending_id}/reject")
def reject(request: Request, pending_id: str):
    return request.app.state.pending.reject(pending_id)


@router.post("/pending-writes/{pending_id}/undo")
def undo(request: Request, pending_id: str):
    return request.app.state.pending.undo(pending_id)


@router.get("/projects/{project_id}/permission-log")
def permission_log(request: Request, project_id: str):
    state = request.app.state
    state.workspace.get_project(project_id)
    with state.repo.connection() as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT p.* FROM permission_log p JOIN agent_threads t ON p.thread_id=t.id "
                "WHERE t.project_id=? ORDER BY p.id DESC LIMIT 200",
                (project_id,),
            )
        ]


@router.get("/projects/{project_id}/research-items")
def research_items(request: Request, project_id: str):
    state = request.app.state
    state.workspace.get_project(project_id)
    return state.gates.list_items(project_id)


@router.post("/projects/{project_id}/research-items", status_code=201)
def create_item(request: Request, project_id: str, body: ResearchItem):
    state = request.app.state
    state.workspace.get_project(project_id)
    return state.gates.create_item(project_id, **body.model_dump())


@router.post("/research-items/{item_id}/gates/{gate_name}")
def run_gate(request: Request, item_id: str, gate_name: str, body: dict | None = None):
    body = body or {}
    if contains_key(body, FORBIDDEN):
        raise ValueError("gate_override_forbidden")
    if body.keys() - {"payload"}:
        raise ValueError("Unexpected gate fields")
    return request.app.state.gates.run_gate(item_id, gate_name, body.get("payload"))


@router.get("/bridge/katyusha/overview")
def bridge_overview(request: Request):
    return request.app.state.bridge.overview()


@router.get("/bridge/katyusha/status")
def bridge_status(request: Request):
    return request.app.state.bridge.status()


@router.post("/bridge/katyusha/query")
def bridge_query(request: Request, body: BridgeQuery):
    return request.app.state.bridge.query(**body.model_dump())
