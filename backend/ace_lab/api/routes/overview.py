"""Unified read-only executive overview combining project, governance, skills, and Katyusha telemetry."""

import json
import logging
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request

from ...config import load_toml
from ...redaction import redact_obj

router = APIRouter()
LOG = logging.getLogger(__name__)


def _fetch_executive(state) -> dict[str, Any] | None:
    url = state.settings.katyusha_url.rstrip("/") + "/api/analytics/executive"
    proxy_t = getattr(state, "studio_proxy_transport", None)
    transport = (
        proxy_t
        if isinstance(proxy_t, httpx.BaseTransport)
        else getattr(state, "quant_sync_transport", None)
    )
    try:
        with httpx.Client(timeout=12.0, trust_env=False, transport=transport) as client:
            resp = client.get(url)
        if resp.is_success:
            data = resp.json()
            if isinstance(data, dict):
                return redact_obj(data, state.settings.katyusha_token)
    except (httpx.HTTPError, ValueError):
        LOG.debug("Executive telemetry unavailable from Katyusha")
    return None


def build_project_overview(state, project_id: str) -> dict[str, Any]:
    """Assemble zero-BRAIN-spend executive state for both UI Command Center and MCP agents."""
    project = state.workspace.get_project_summary(project_id)
    counts = project.get("directories", {})
    context = state.studio.get_context(project_id)
    watches = state.watches.list_watches(project_id)
    dashboards = state.dashboards.list_dashboards(project_id)
    skills_health = state.skills.skill_sync_status(project_id)

    perm_path = state.settings.config_dir / "permissions.toml"
    try:
        perm_mode = load_toml(perm_path).get("mode", "ask") if perm_path.is_file() else "ask"
    except (ValueError, OSError):
        perm_mode = "ask"
    if perm_mode not in ("auto", "edits", "ask"):
        perm_mode = "ask"

    all_writes = state.repo.list_pending_writes(project_id)
    pending_items = [w for w in all_writes if w["status"] == "pending"]
    by_kind: dict[str, int] = {}
    for item in pending_items:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1

    threads = state.repo.list_rows("agent_threads", project_id=project_id)
    thread_rows = []
    running_threads = error_threads = 0
    for t in threads:
        if t["status"] == "running":
            running_threads += 1
        elif t["status"] == "error":
            error_threads += 1
    for t in sorted(threads, key=lambda r: r["updated_at"], reverse=True)[:6]:
        tokens = state.repo.list_rows("turn_tokens", thread_id=t["id"])
        in_tok = sum(int(x.get("input_tokens") or 0) for x in tokens)
        out_tok = sum(int(x.get("output_tokens") or 0) for x in tokens)
        thread_rows.append(
            {
                "id": t["id"],
                "title": t["title"],
                "agent_id": t["agent_id"],
                "model_id": t.get("model_id"),
                "persona_id": t.get("persona_id"),
                "status": t["status"],
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "updated_at": t["updated_at"],
            }
        )

    bridge = state.bridge.overview()
    executive = _fetch_executive(state) if bridge.get("status") == "online" else None

    alerts: list[dict[str, str]] = []
    if pending_items:
        alerts.append(
            {
                "code": "pending_approvals",
                "severity": "warning",
                "message": f"{len(pending_items)} proposal(s) waiting for human approval.",
                "target": "approvals",
            }
        )
    if bridge.get("status") != "online":
        alerts.append(
            {
                "code": "katyusha_offline",
                "severity": "warning",
                "message": "Embedded Quant Engine is offline.",
                "target": "overview",
            }
        )
    elif not (bridge.get("session") or {}).get("ok"):
        alerts.append(
            {
                "code": "session_expired",
                "severity": "warning",
                "message": "WorldQuant BRAIN session needs sign-in or renewal.",
                "target": "session",
            }
        )
    if skills_health.get("sync_drift"):
        alerts.append(
            {
                "code": "skills_sync_drift",
                "severity": "info",
                "message": (
                    f"Skills disk sync drift: {skills_health['synced_disk_count']}/"
                    f"{skills_health['enabled_count']} enabled stubs synced."
                ),
                "target": "skills",
            }
        )
    if executive:
        for group_key, label, route in (
            ("master_regular", "Master Regular", "master"),
            ("master_super", "Master SuperAlphas", "super"),
        ):
            grp = executive.get(group_key) or {}
            attn = int(grp.get("attention_runs") or 0)
            if attn > 0:
                alerts.append(
                    {
                        "code": f"{group_key}_attention",
                        "severity": "warning",
                        "message": f"{attn} {label} run(s) need attention (WAITING_AUTH or RECONCILE_REQUIRED).",
                        "target": route,
                    }
                )

    top_pending = []
    for w in pending_items[:8]:
        try:
            payload = json.loads(w["payload_json"])
        except (TypeError, ValueError):
            payload = {}
        top_pending.append(
            {
                "id": w["id"],
                "title": w["title"],
                "kind": w["kind"],
                "author": w["author"],
                "action": payload.get("action") if isinstance(payload, dict) else None,
                "created_at": w["created_at"],
            }
        )

    return {
        "project": {
            "id": project["id"],
            "name": project["name"],
            "research_type": project["research_type"],
            "notes_count": counts.get("notes", 0),
            "watches_count": len(watches),
            "dashboards_count": len(dashboards),
            "staged_drafts_count": len(context.get("draft_expressions") or []),
            "region": context.get("region"),
            "delay": context.get("delay"),
            "universe": context.get("universe"),
            "research_track": context.get("research_track"),
            "active_master_run_id": context.get("active_master_run_id"),
            "active_super_run_id": context.get("active_super_run_id"),
        },
        "skills": skills_health,
        "governance": {
            "permission_mode": perm_mode,
            "pending_count": len(pending_items),
            "by_kind": by_kind,
            "items": top_pending,
        },
        "threads": {
            "total": len(threads),
            "running": running_threads,
            "error": error_threads,
            "recent": thread_rows,
        },
        "engine": {
            "katyusha_status": bridge.get("status"),
            "latency_ms": bridge.get("latency_ms"),
            "version": bridge.get("version"),
            "session": bridge.get("session"),
            "capabilities": bridge.get("capabilities"),
        },
        "executive": executive,
        "attention_alerts": alerts,
        "brain_calls": 0,
    }


@router.get("/api/v1/projects/{project_id}/overview")
def project_overview(request: Request, project_id: str):
    if not request.app.state.repo.get("projects", project_id):
        raise HTTPException(404, "Project not found")
    return build_project_overview(request.app.state, project_id)
