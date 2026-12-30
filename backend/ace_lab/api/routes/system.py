"""Offline status probes and explicit provider management and discovery."""

import platform
import shutil
import sqlite3

from fastapi import APIRouter, HTTPException, Request

from ... import __version__
from ...db.schema import TABLES

router = APIRouter(prefix="/api/v1")


@router.get("/providers")
def providers(request: Request):
    return {"providers": request.app.state.routing.list_providers()}


@router.post("/providers", status_code=201)
def add_provider(request: Request, body: dict):
    provider_id = body.pop("id", None)
    if not isinstance(provider_id, str):
        raise HTTPException(400, "Invalid provider ID")
    try:
        return request.app.state.routing.add_provider(provider_id, body)
    except ValueError as exc:
        if str(exc) == "provider_exists":
            raise HTTPException(
                409, {"code": "provider_exists", "message": "Provider exists"}
            ) from exc
        raise HTTPException(400, "Invalid provider profile") from exc


@router.delete("/providers/{agent_id}")
def remove_provider(request: Request, agent_id: str):
    state = request.app.state
    try:
        state.routing.remove_provider(agent_id)
    except KeyError as exc:
        raise HTTPException(404, "Provider not found") from exc
    except ValueError as exc:
        raise HTTPException(409, {"code": "provider_in_use", "message": "Provider in use"}) from exc
    state.repo.kv_delete("models.catalog." + agent_id)
    return {"deleted": agent_id}


@router.post("/providers/{agent_id}/test")
def test_provider(request: Request, agent_id: str):
    state = request.app.state
    probe = state.routing.probe_adapters().get(agent_id)
    if not probe:
        raise HTTPException(404, "Provider not found")
    catalog = state.models.discover_provider(agent_id, refresh=True)
    reason = probe["reason"] or catalog["error"]
    return {
        "available": not reason,
        "source": catalog["source"],
        "model_count": len(catalog["models"]),
        "reason": reason,
    }


@router.get("/providers/models")
def models(request: Request, refresh: bool = False, agent_id: str | None = None):
    service = request.app.state.models
    try:
        catalogs = (
            {agent_id: service.discover_provider(agent_id, refresh)}
            if agent_id
            else service.list_all(refresh)
        )
    except KeyError as exc:
        raise HTTPException(404, "Provider not found") from exc
    return {"providers": catalogs}


@router.get("/healthz")
def healthz(request: Request) -> dict:
    state = request.app.state
    try:
        with state.repo.connection() as db:
            names = db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ready = TABLES.keys() <= {row[0] for row in names}
    except sqlite3.Error:
        ready = False
    try:
        last_project_id = state.repo.kv_get("ui.last_project_id") if ready else None
    except sqlite3.Error:
        last_project_id = None
    return {
        "ok": ready,
        "version": __version__,
        "ace_lab_home": str(state.settings.home),
        "db_ready": ready,
        "katyusha_status": getattr(state, "katyusha_status", "unknown"),
        "last_project_id": last_project_id,
    }


@router.get("/status")
def status(request: Request) -> dict:
    return environment_status(request.app.state.routing)


def environment_status(routing) -> dict:
    config = routing.load() if routing.path.exists() else {}
    return {
        "python_version": platform.python_version(),
        "git_available": shutil.which("git") is not None,
        "adapters": routing.probe_adapters() if config else {},
        "routing": {
            "tasks": config.get("tasks", {}),
            "roles": config.get("orchestration", {}).get("roles", {}),
        },
    }
