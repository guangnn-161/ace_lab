"""Project-scoped screen state shared with the stdio UI tools."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from ...redaction import redact_obj


def _project(request: Request, project_id: str):
    if not request.app.state.repo.get("projects", project_id):
        raise HTTPException(404, "Project not found")


router = APIRouter(prefix="/api/v1/ui-context/{project_id}", dependencies=[Depends(_project)])


class Ack(BaseModel):
    model_config = ConfigDict(extra="allow")
    command_id: str
    status: Literal["applied", "rejected"]


@router.get("")
def context(request: Request, project_id: str):
    repo = request.app.state.repo
    return {part: repo.kv_get(f"ui.{part}.{project_id}") for part in ("view", "cmd", "ack")}


@router.put("/view")
def update_view(request: Request, project_id: str, body: dict):
    state = request.app.state
    view = redact_obj(body, state.settings.katyusha_token)
    state.repo.kv_set(f"ui.view.{project_id}", view)
    state.repo.kv_set("ui.last_project_id", project_id)
    return view


@router.post("/ack")
def acknowledge(request: Request, project_id: str, body: Ack):
    state = request.app.state
    command = state.repo.kv_get(f"ui.cmd.{project_id}", {})
    if command.get("command_id") != body.command_id:
        raise HTTPException(409, "Command does not match this project's latest command")
    ack = redact_obj(body.model_dump(), state.settings.katyusha_token)
    state.repo.kv_set(f"ui.ack.{project_id}", ack)
    state.events.publish_sync("ui.ack", ack, project_id=project_id)
    return ack
