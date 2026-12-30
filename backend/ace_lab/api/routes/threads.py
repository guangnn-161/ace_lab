"""Local agent configuration, turns and split runs."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...orchestrator.routing import Agent, Effort, ModelId
from ...orchestrator.skills import SkillSyncFailed


def _errors():
    try:
        yield
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(404, "Resource not found") from exc
    except PermissionError as exc:
        code = str(exc) if str(exc) in {"access_denied", "agent_not_allowed"} else "access_denied"
        raise HTTPException(403, {"code": code, "message": code.replace("_", " ")}) from exc
    except SkillSyncFailed as exc:
        raise HTTPException(
            500,
            {
                "code": "skills_sync_failed",
                "message": "Selection saved, but skill synchronization failed.",
                "hint": "Reload project skills and retry sync.",
            },
        ) from exc
    except OSError as exc:
        raise HTTPException(500, "Resource unavailable") from exc
    except UnicodeError as exc:
        raise HTTPException(400, "Invalid text encoding") from exc
    except ValidationError as exc:
        raise HTTPException(400, "Invalid configuration or request fields") from exc
    except ValueError as exc:
        code = str(exc)
        if code in {"split_limit_exceeded", "invalid_split_mode", "thread_busy"}:
            raise HTTPException(400, {"code": code, "message": code.replace("_", " ")}) from exc
        raise HTTPException(400, code) from exc


router = APIRouter(prefix="/api/v1", dependencies=[Depends(_errors)])


class ThreadModel(BaseModel):
    agent_id: Agent | None = None
    model_id: ModelId | None = None
    effort: Effort | None = None


class CreateThread(ThreadModel):
    title: str = Field(min_length=1, max_length=160)
    task_type: str | None = None
    persona_id: str | None = None
    requested_access: Literal["read", "read_write"] = "read_write"
    split_grant: dict | None = None


class Message(BaseModel):
    content: str = Field(min_length=1)


class Split(BaseModel):
    mode: str
    parts: list[dict]
    verifier_agent_id: str | None = None


@router.get("/routing")
def routing(request: Request):
    return request.app.state.routing.load()


@router.put("/routing")
def update_routing(request: Request, body: dict):
    return request.app.state.routing.update_routing(body)


@router.get("/personas")
def personas(request: Request):
    return request.app.state.personas.list_personas()


@router.get("/skills")
def skills(request: Request):
    return request.app.state.skills.list_skills()


@router.get("/skills/{skill_id}")
def skill_detail(request: Request, skill_id: str):
    return request.app.state.skills.get_skill_detail(skill_id)


@router.get("/skills/{skill_id}/component")
def skill_component(request: Request, skill_id: str, path: str):
    return {"path": path, "content": request.app.state.skills.load_component(skill_id, path)}


class SkillSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled_extensions: list[str]


@router.get("/projects/{project_id}/skills")
def project_skills(request: Request, project_id: str):
    return request.app.state.skills.get_project_skills(project_id)


@router.put("/projects/{project_id}/skills")
def update_project_skills(request: Request, project_id: str, body: SkillSelection):
    synced = request.app.state.skills.set_project_skills(project_id, body.enabled_extensions)
    return {"enabled_extensions": body.enabled_extensions, "synced": synced}


@router.post("/projects/{project_id}/skills/sync")
def sync_skills(request: Request, project_id: str):
    return {"synced": request.app.state.skills.sync_project_skills(project_id)}


@router.get("/projects/{project_id}/threads")
def list_threads(request: Request, project_id: str):
    state = request.app.state
    state.workspace.get_project(project_id)
    return state.repo.list_rows("agent_threads", project_id=project_id)


@router.post("/projects/{project_id}/threads", status_code=201)
def create_thread(request: Request, project_id: str, body: CreateThread):
    return request.app.state.supervisor.create_thread(project_id, **body.model_dump())


@router.get("/threads/{thread_id}/messages")
def messages(request: Request, thread_id: str):
    state = request.app.state
    state.supervisor.get_thread(thread_id)
    return state.repo.list_messages(thread_id)


@router.patch("/threads/{thread_id}/model")
def switch_model(request: Request, thread_id: str, body: ThreadModel):
    return request.app.state.supervisor.switch_thread_model(
        thread_id, **body.model_dump(exclude_unset=True)
    )


@router.post("/threads/{thread_id}/messages")
def send_message(request: Request, thread_id: str, body: Message):
    return request.app.state.supervisor.send_message(thread_id, body.content)


@router.post("/threads/{thread_id}/cancel")
def cancel(request: Request, thread_id: str):
    return request.app.state.supervisor.cancel_thread(thread_id)


@router.post("/threads/{thread_id}/split")
def split(request: Request, thread_id: str, body: Split):
    return request.app.state.splits.execute_split(thread_id, **body.model_dump())


@router.get("/threads/{thread_id}/telemetry")
def telemetry(request: Request, thread_id: str):
    return request.app.state.supervisor.get_telemetry(thread_id)
