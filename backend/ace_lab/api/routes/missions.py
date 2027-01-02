"""HTTP routes for full-workflow AI Missions."""

import time
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ...orchestrator.routing import Agent, Effort, ModelId


def _errors():
    try:
        yield
    except KeyError as exc:
        raise HTTPException(404, "Mission or project not found") from exc
    except ValueError as exc:
        code = str(exc)
        if code == "thread_busy":
            raise HTTPException(409, {"code": code, "message": "Mission thread is still running"}) from exc
        raise HTTPException(400, code) from exc


router = APIRouter(prefix="/api/v1", dependencies=[Depends(_errors)])


class LaunchMission(BaseModel):
    blueprint_id: str = Field(min_length=1, max_length=64)
    title: str | None = Field(default=None, max_length=160)
    objective: str = Field(default="", max_length=2000)
    track: Literal["REGULAR", "POWER_POOL", "ATOM", "SUPER"] | None = None
    scope: dict | None = None
    datasets: list[str] = Field(default_factory=list, max_length=100)
    fields: list[str] = Field(default_factory=list, max_length=200)
    send_cap: int | None = Field(default=None, ge=0, strict=True)
    agent_id: Agent | None = None
    model_id: ModelId | None = None
    effort: Effort | None = None
    split_enabled: bool = False
    auto_start: bool = True
    auto_orchestrate: bool = True
    auto_approve_mode: Literal["inherit", "full_research", "zero_spend", "off"] = "inherit"
    max_cycles: int | None = Field(default=3, ge=1, strict=True)


class OrchestrationUpdate(BaseModel):
    auto_orchestrate: bool | None = None
    auto_approve_mode: Literal["inherit", "full_research", "zero_spend", "off"] | None = None
    paused: bool | None = None
    max_cycles: int | None = Field(default=None, ge=1, strict=True)


class ContinueMission(BaseModel):
    instruction: str = Field(default="", max_length=2000)
    auto_start: bool = True


@router.get("/missions/blueprints")
def blueprints(request: Request):
    return {"blueprints": request.app.state.missions.list_blueprints()}


@router.get("/projects/{project_id}/missions")
def list_missions(request: Request, project_id: str):
    return {"missions": request.app.state.missions.list_missions(project_id)}


@router.post("/projects/{project_id}/missions", status_code=201)
def launch_mission(request: Request, project_id: str, body: LaunchMission):
    return request.app.state.missions.launch_mission(project_id, **body.model_dump(exclude_unset=True))


@router.patch("/projects/{project_id}/missions/{mission_id}/orchestration")
def update_orchestration(
    request: Request, project_id: str, mission_id: str, body: OrchestrationUpdate
):
    mission = request.app.state.missions.update_orchestration(
        project_id, mission_id, **body.model_dump(exclude_unset=True)
    )
    return {"mission": mission}


@router.post("/projects/{project_id}/missions/{mission_id}/continue")
def continue_mission(request: Request, project_id: str, mission_id: str, body: ContinueMission):
    return request.app.state.missions.continue_mission(
        project_id, mission_id, instruction=body.instruction, auto_start=body.auto_start
    )


@router.post("/projects/{project_id}/missions/{mission_id}/stop")
def stop_mission(request: Request, project_id: str, mission_id: str):
    return {"mission": request.app.state.missions.stop_mission(project_id, mission_id)}


@router.delete("/projects/{project_id}/missions/{mission_id}")
def delete_mission(request: Request, project_id: str, mission_id: str):
    return request.app.state.missions.delete_mission(project_id, mission_id)


@router.get("/jobs/{job_id}")
def get_job(request: Request, job_id: str):
    quant = request.app.state.quant
    job = quant.jobs.get(job_id) if quant is not None else None
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


@router.post("/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str):
    quant = request.app.state.quant
    cancelled = quant is not None and quant.jobs.cancel(job_id)
    return {"cancelled": cancelled, "job": get_job(request, job_id)}


@router.get("/projects/{project_id}/activity")
def activity(request: Request, project_id: str):
    state = request.app.state
    missions = state.missions.list_missions(project_id)
    now = time.time()
    with state.repo.connection() as db:
        running = db.execute(
            "SELECT COUNT(*) FROM agent_threads WHERE project_id=? AND status='running'",
            (project_id,),
        ).fetchone()[0]
        waiting = db.execute(
            "SELECT COUNT(*) FROM pending_writes WHERE project_id=? AND status='pending'",
            (project_id,),
        ).fetchone()[0]
        rows = db.execute(
            """SELECT t.*,
                (SELECT COUNT(*) FROM tool_calls WHERE thread_id=t.id) AS tool_calls_count,
                (SELECT tool_name FROM tool_calls WHERE thread_id=t.id
                 ORDER BY id DESC LIMIT 1) AS last_tool,
                COALESCE((SELECT SUM(input_tokens + output_tokens) FROM turn_tokens
                          WHERE thread_id=t.id), 0) AS tokens_total
               FROM agent_threads t WHERE project_id=?
               ORDER BY updated_at DESC, t.rowid DESC LIMIT 30""",
            (project_id,),
        )
        threads = [dict(row) for row in rows]
    for thread in threads:
        start = datetime.fromisoformat(thread["created_at"]).timestamp()
        end = now
        if thread["status"] != "running":
            end = datetime.fromisoformat(thread["updated_at"]).timestamp()
        thread["elapsed_ms"] = max(0, int((end - start) * 1000))

    jobs, runs = [], []
    active = completed = failed = 0
    if state.quant is not None:
        jobs = state.quant.jobs.list(60)
        with state.quant.db.connect() as db:
            active, completed, failed = db.execute(
                """SELECT COUNT(*) FILTER (WHERE upper(status) IN ('QUEUED','RUNNING')),
                          COUNT(*) FILTER (WHERE upper(status) IN ('COMPLETED','DONE') AND updated_at>=?),
                          COUNT(*) FILTER (WHERE upper(status) IN ('FAILED','ERROR') AND updated_at>=?)
                   FROM job_runs""",
                (now - 86400, now - 86400),
            ).fetchone()
            rows = db.execute(
                """SELECT id, 'regular' AS kind, state, track, strategy_id, revision,
                          send_used, send_cap, updated_at FROM mr_runs
                   UNION ALL
                   SELECT id, 'super', state, 'SUPER', strategy_id, revision,
                          send_used, send_cap, updated_at FROM ms_runs
                   ORDER BY updated_at DESC LIMIT 20"""
            )
            runs = [dict(row) for row in rows]
    return {
        "summary": {
            "active_total": active + running,  # Running mission threads already count here.
            "active_quant_jobs": active,
            "running_threads": running,
            "active_missions": sum(
                m["status"] in {"queued", "running", "waiting_approval"}
                and m["phase"] not in {"paused", "completed"}
                for m in missions
            ),
            "waiting_approvals": waiting,
            "completed_24h": completed,
            "failed_24h": failed,
        },
        "quant_jobs": jobs,
        "agent_threads": threads,
        "missions": missions,
        "master_runs": runs,
    }
