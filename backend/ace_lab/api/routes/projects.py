"""Project, checkpoint, watch and handoff endpoints."""

from subprocess import CalledProcessError
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field


def _project_errors():
    try:
        yield
    except (KeyError, FileNotFoundError) as exc:
        raise HTTPException(404, "Project resource not found") from exc
    except (ValueError, FileExistsError, NotADirectoryError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except CalledProcessError as exc:
        raise HTTPException(500, "Git checkpoint operation failed") from exc


router = APIRouter(prefix="/api/v1/projects", dependencies=[Depends(_project_errors)])


class CreateProject(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    research_type: Literal["alpha", "market", "workflow", "general"] = "general"
    workspace_path: str | None = Field(default=None, min_length=1, max_length=500)


@router.get("")
def list_projects(request: Request):
    return request.app.state.workspace.list_projects()


@router.post("", status_code=201)
def create_project(request: Request, body: CreateProject, response: Response):
    state = request.app.state
    project = state.workspace.create_project(**body.model_dump())
    try:
        state.skills.sync_project_skills(project["id"])
    except (ValueError, OSError):
        # Registration has committed. Report a recoverable sync failure without inviting a retry of POST /projects.
        response.headers["X-ACE-Lab-Skills"] = "sync-failed"
    return project


@router.get("/{project_id}")
def get_project(request: Request, project_id: str):
    return request.app.state.workspace.get_project_summary(project_id)


@router.get("/{project_id}/notes")
def list_notes(request: Request, project_id: str, limit: int = Query(200, ge=0)):
    return request.app.state.workspace.list_notes(project_id, limit)


@router.get("/{project_id}/notes/{slug}")
def read_note(request: Request, project_id: str, slug: str):
    return {"slug": slug, "content": request.app.state.workspace.read_note(project_id, slug)}


@router.get("/{project_id}/snapshots")
def list_snapshots(request: Request, project_id: str):
    state = request.app.state
    state.workspace.get_project(project_id)
    return state.repo.list_snapshots(project_id)


@router.post("/{project_id}/snapshots")
def create_snapshot(request: Request, project_id: str):
    state = request.app.state
    return state.checkpoints.create_snapshot(project_id, state.workspace.root(project_id))


@router.post("/{project_id}/snapshots/{snapshot_id}/rollback")
def rollback(request: Request, project_id: str, snapshot_id: str):
    state = request.app.state
    return state.checkpoints.rollback(project_id, state.workspace.root(project_id), snapshot_id)


@router.get("/{project_id}/watches")
def list_watches(request: Request, project_id: str):
    return request.app.state.watches.list_watches(project_id)


@router.post("/{project_id}/watches/tick")
def tick(request: Request, project_id: str):
    return request.app.state.watches.tick(project_id)


@router.post("/{project_id}/watches/{watch_id}/run")
def run_watch(request: Request, project_id: str, watch_id: str):
    return request.app.state.watches.run_watch(project_id, watch_id)


@router.get("/{project_id}/dashboards")
def list_dashboards(request: Request, project_id: str):
    return request.app.state.dashboards.list_dashboards(project_id)


@router.post("/{project_id}/export")
def export_project(request: Request, project_id: str):
    return request.app.state.exporter.export_project(project_id)
