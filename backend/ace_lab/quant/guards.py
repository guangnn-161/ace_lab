"""Quality guards, lightweight Ops views, and read-only in-process MCP RPC dispatcher."""

from __future__ import annotations

import json
import re
from typing import Any

from .catalog import CatalogService
from .db import QuantDB
from .fastexpr import cluster_signature
from .jobs import JobRunner
from .rankings import RankingsService
from .submission_hub import SubmissionHubService

_ALLOWED_RPC = frozenset(
    {
        "katyusha_catalog_search",
        "katyusha_alpha_dossier",
        "katyusha_staging_summary",
        "katyusha_preflight_check",
        "katyusha_radar_status",
        "katyusha_job_status",
        "katyusha_cost_roi_summary",
        "katyusha_playbook_query",
    }
)


class GuardsOpsService:
    def __init__(
        self,
        db: QuantDB,
        catalog: CatalogService,
        rankings: RankingsService,
        hub: SubmissionHubService,
        jobs: JobRunner,
    ):
        self.db = db
        self.catalog = catalog
        self.rankings = rankings
        self.hub = hub
        self.jobs = jobs

    def policy(self, region: str | None = None) -> dict[str, Any]:
        cond = "WHERE region = ?" if region else ""
        args = (region.upper(),) if region else ()
        with self.db.connect() as conn:
            row = conn.execute(
                f"SELECT * FROM quality_guard_policies {cond} ORDER BY updated_at DESC LIMIT 1", args
            ).fetchone()
        return dict(row) if row else {
            "region": region or "ALL",
            "strict_self_ratio": 0.7,
            "dedup_similarity_threshold": 0.9,
            "dead_core_ttl_hours": 168,
            "dead_core_exhaustion_threshold": 5,
            "radar_sharpe_threshold": 1.25,
        }

    def dead_cores(self, region: str | None = None) -> dict[str, Any]:
        cond = "WHERE region = ?" if region else ""
        args = (region.upper(),) if region else ()
        with self.db.connect() as conn:
            return {"items": [dict(r) for r in conn.execute(
                f"SELECT * FROM quality_dead_cores {cond} ORDER BY updated_at DESC LIMIT 200", args
            )]}

    def field_blacklist(self, region: str | None = None) -> dict[str, Any]:
        cond = "WHERE region = ?" if region else ""
        args = (region.upper(),) if region else ()
        with self.db.connect() as conn:
            return {"items": [dict(r) for r in conn.execute(
                f"SELECT * FROM quality_field_blacklist {cond} ORDER BY updated_at DESC LIMIT 200", args
            )]}

    def radar_snapshots(self, region: str | None = None) -> dict[str, Any]:
        cond = "WHERE region = ?" if region else ""
        args = (region.upper(),) if region else ()
        with self.db.connect() as conn:
            return {"items": [dict(r) for r in conn.execute(
                f"SELECT * FROM quality_radar_snapshots {cond} ORDER BY as_of DESC LIMIT 100", args
            )]}

    def preflight(self, payload: dict[str, Any]) -> dict[str, Any]:
        region = str(payload.get("region") or "USA").upper()
        candidates = payload.get("candidates") or []
        with self.db.connect() as conn:
            dead = {
                r[0]
                for r in conn.execute(
                    "SELECT core_hash FROM quality_dead_cores WHERE status='ACTIVE' AND (region=? OR region='ALL')",
                    (region,),
                )
            }
            blocked = {
                r[0].lower()
                for r in conn.execute(
                    "SELECT field_name FROM quality_field_blacklist WHERE status='ACTIVE' AND (region=? OR region='ALL')",
                    (region,),
                )
            }
        results = []
        for c in candidates if isinstance(candidates, list) else []:
            expr = str(c.get("expression") or "")
            settings = c.get("settings") or {}
            delay = int(settings.get("delay") if settings.get("delay") is not None else 1)
            sig = cluster_signature(expr, region, delay, "REGULAR")
            verdict = self.catalog.validate_expressions([expr])["results"][0]
            reasons = [{"message": i.get("message") or str(i)} for i in verdict.get("issues") or []]
            warnings = []
            if sig in dead:
                warnings.append({"message": "Core matches active dead-core entry."})
            used = {f.lower() for f in verdict.get("fields") or []}
            if used & blocked:
                reasons.append({"message": "Blacklisted field(s): " + ", ".join(sorted(used & blocked))})
            status = "BLOCK" if reasons else "WARN" if warnings else "PASS"
            results.append({"expression": expr, "status": status, "reasons": reasons, "warnings": warnings})
        return {"region": region, "results": results}

    def ops_policy(self) -> dict[str, Any]:
        return {"engine": "embedded", "zero_auto_submit": True, "max_concurrent_jobs": 4}

    def correlation_queue(self, region: str | None = None) -> dict[str, Any]:
        cond = "WHERE region = ?" if region else ""
        args = (region.upper(),) if region else ()
        with self.db.connect() as conn:
            return {"items": [dict(r) for r in conn.execute(
                f"SELECT * FROM ops_correlation_queue {cond} ORDER BY enqueue_seq DESC LIMIT 200", args
            )]}

    def overfit_reports(self, region: str | None = None) -> dict[str, Any]:
        cond = "WHERE region = ?" if region else ""
        args = (region.upper(),) if region else ()
        with self.db.connect() as conn:
            rows = []
            for r in conn.execute(
                f"SELECT * FROM ops_overfit_reports {cond} ORDER BY created_at DESC LIMIT 100", args
            ):
                d = dict(r)
                try:
                    d["results"] = json.loads(d.get("results_json") or "{}")
                except ValueError:
                    d["results"] = {}
                rows.append(d)
            return {"items": rows}

    def cost_roi(self, region: str | None = None) -> dict[str, Any]:
        cond = "WHERE region = ?" if region else ""
        args = (region.upper(),) if region else ()
        with self.db.connect() as conn:
            total, passed = conn.execute(
                f"SELECT count(*), sum(CASE WHEN passed_gate=1 THEN 1 ELSE 0 END) FROM sim_results {cond}",
                args,
            ).fetchone()
        total, passed = int(total or 0), int(passed or 0)
        return {
            "branches": {
                "regular": {
                    "simulation_count": total,
                    "tokens": 0,
                    "survivor_count": passed,
                    "accepted_alpha_count": 0,
                    "metrics": {
                        "sims_per_survivor": {"value": round(total / passed, 2) if passed else None},
                        "cost_per_survivor": {"value": 0, "unit": "brain_calls"},
                    },
                }
            },
            "coverage": "embedded_sqlite",
        }

    def campaigns(self, region: str | None = None) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT id, state, strategy_id, track, send_used, send_cap, updated_at FROM mr_runs ORDER BY updated_at DESC LIMIT 50")
            return {"items": [dict(r) for r in rows], "region": region}

    def mcp_rpc(self, body: dict[str, Any]) -> dict[str, Any]:
        rpc_id = body.get("id")
        method = body.get("method")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        def error(code: int, message: str) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"tools": [{"name": n} for n in sorted(_ALLOWED_RPC)]},
            }
        if method != "tools/call":
            return error(-32601, "Method not found")
        name = params.get("name")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if not isinstance(name, str) or name not in _ALLOWED_RPC:
            return error(-32602, "zero_auto_submit")
        if re.search(r"submit|apply|mutate|enqueue", name, re.IGNORECASE):
            return error(-32602, "zero_auto_submit")
        region = args.get("region")
        try:
            if name == "katyusha_catalog_search":
                res = self.catalog.list_fields(
                    region=region, search=args.get("query") or args.get("search"), limit=int(args.get("limit") or 20)
                )
                data = {"items": res["fields"], "status": "ok", "source": "local", "brain_calls": 0}
            elif name == "katyusha_alpha_dossier":
                aid = str(args.get("alpha_id") or "")
                try:
                    dos = self.rankings.alpha_dossier(aid)
                    data = {"dossier": dos, "links": {"alpha_id": aid}, "status": "ok", "brain_calls": 0}
                except KeyError:
                    data = {"dossier": None, "links": {}, "status": "not_found", "brain_calls": 0}
            elif name == "katyusha_staging_summary":
                stg = self.hub.list_staging(region=region)
                data = {"items": stg["items"], "coverage": "local", "brain_calls": 0}
            elif name == "katyusha_preflight_check":
                pf = self.preflight({"region": region or "USA", "candidates": args.get("candidates") or []})
                data = {**pf, "source_refs": ["local_quant_db"], "brain_calls": 0}
            elif name == "katyusha_radar_status":
                snaps = self.radar_snapshots(region=region)["items"]
                data = {"snapshot": snaps[0] if snaps else None, "status": "ok" if snaps else "empty", "brain_calls": 0}
            elif name == "katyusha_job_status":
                jid = str(args.get("job_id") or args.get("id") or "")
                job = self.jobs.get(jid) if jid else None
                data = {
                    "id": jid,
                    "status": job["status"] if job else "not_found",
                    "receipt": job,
                    "blockers": [],
                    "brain_calls": 0,
                }
            elif name == "katyusha_cost_roi_summary":
                data = {**self.cost_roi(region=region), "brain_calls": 0}
            else:  # katyusha_playbook_query
                data = {"items": [], "version": "embedded-1", "brain_calls": 0}
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {"isError": True, "structuredContent": {"error": str(exc)[:200], "brain_calls": 0}},
            }
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {"isError": False, "structuredContent": data},
        }
