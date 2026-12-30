"""Self-contained Master Regular orchestrator backed by QuantDB mr_* tables."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any
from uuid import uuid4

from .brain import BrainClient
from .catalog import CatalogService
from .db import QuantDB
from .fastexpr import cluster_signature

STRATEGIES: list[dict[str, Any]] = [
    {"id": "staged_batch", "name": "Staged Batch", "family": "queue", "params_schema": {}},
    {"id": "evolution", "name": "Evolutionary GP", "family": "search", "params_schema": {"population": "int", "generations": "int"}},
    {"id": "memetic", "name": "Memetic NSGA-II", "family": "search", "params_schema": {"pool_size": "int"}},
    {"id": "forge", "name": "Alpha Forge", "family": "search", "params_schema": {"budget": "int"}},
    {"id": "closed_loop", "name": "Closed Loop", "family": "adaptive", "params_schema": {"rounds": "int"}},
    {"id": "rescue_tuner", "name": "Rescue Tuner", "family": "refinement", "params_schema": {"variants": "int"}},
    {"id": "transfer", "name": "Cross-Region Transfer", "family": "transfer", "params_schema": {"source_region": "str"}},
]
_STATES_BY_CONTROL = {
    "start": "RUNNING",
    "pause": "PAUSED",
    "resume": "RUNNING",
    "stop": "STOPPED",
    "reconcile": "DRAFT",
    "verify": "VERIFYING",
    "catalog_refresh": "RUNNING",
}


def _hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _now() -> int:
    return int(time.time())


class MasterRegularService:
    def __init__(self, db: QuantDB, brain: BrainClient, catalog: CatalogService):
        self.db = db
        self.brain = brain
        self.catalog = catalog

    def _owner(self) -> str:
        ident = self.brain.verified_identity()
        return str(ident.get("account") or "") if ident else ""

    def strategies(self) -> dict[str, Any]:
        return {"strategies": STRATEGIES, "items": STRATEGIES}

    def list_runs(
        self, *, state: str | None = None, limit: int = 50, cursor: str | None = None
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        conds, args = [], []
        if state:
            conds.append("state = ?")
            args.append(state.upper())
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        with self.db.connect() as conn:
            rows = [
                self._fmt_run(dict(r))
                for r in conn.execute(
                    f"SELECT * FROM mr_runs {where} ORDER BY updated_at DESC, id LIMIT ?",
                    (*args, limit),
                )
            ]
        return {"runs": rows, "items": rows, "next_cursor": None}

    @staticmethod
    def _fmt_run(row: dict[str, Any]) -> dict[str, Any]:
        row["run_id"] = row["id"]
        try:
            row["policy"] = json.loads(row.get("policy_json") or "{}")
        except ValueError:
            row["policy"] = {}
        return row

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM mr_runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                raise KeyError(run_id)
            scopes = [
                dict(s)
                for s in conn.execute("SELECT * FROM mr_run_scopes WHERE run_id = ?", (run_id,))
            ]
            c_count = int(
                conn.execute("SELECT count(*) FROM mr_run_candidates WHERE run_id = ?", (run_id,)).fetchone()[0]
            )
            t_count = int(
                conn.execute("SELECT count(*) FROM mr_terms").fetchone()[0]
            )
        out = self._fmt_run(dict(row))
        out.update(scopes=scopes, scope_ids=[s["id"] for s in scopes], candidate_count=c_count, term_count=t_count)
        return out

    def create_run(self, request_id: str, draft: dict[str, Any]) -> dict[str, Any]:
        owner = self._owner() or str(draft.get("owner") or "local")
        strategy_id = str(draft.get("strategy_id") or "staged_batch")
        if strategy_id not in {s["id"] for s in STRATEGIES}:
            raise ValueError(f"Unknown strategy: {strategy_id}")
        rid = f"mr_{uuid4().hex[:12]}"
        now = _now()
        track = str(draft.get("track") or "REGULAR").upper()
        send_cap = int(draft.get("send_cap") or 20)
        catalog_cap = int(draft.get("catalog_cap") or 10)
        policy = draft.get("policy") or draft.get("params") or {}
        project_ref = str(draft.get("project_ref") or "ace-lab")
        scopes = draft.get("scopes") or [
            {
                "instrument": str(draft.get("instrument") or "EQUITY").upper(),
                "region": str(draft.get("region") or "USA").upper(),
                "delay": int(draft.get("delay") if draft.get("delay") is not None else 1),
                "universe": str(draft.get("universe") or "TOP3000").upper(),
                "settings": draft.get("settings") or {},
            }
        ]
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO mr_runs(owner, id, project_ref, state, revision, strategy_id,
                config_version, track, send_cap, send_used, catalog_cap, catalog_used, policy_json,
                created_at, updated_at) VALUES (?,?,?,'DRAFT',1,?,1,?,?,0,?,0,?,?,?)""",
                (owner, rid, project_ref, strategy_id, track, send_cap, catalog_cap, json.dumps(policy), now, now),
            )
            for sc in scopes:
                sid = f"sc_{uuid4().hex[:10]}"
                s_json = json.dumps(sc.get("settings") or {})
                conn.execute(
                    """INSERT INTO mr_run_scopes(owner, id, run_id, instrument, region, delay,
                    universe, settings_json, scope_hash) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (
                        owner, sid, rid, str(sc.get("instrument") or "EQUITY").upper(),
                        str(sc.get("region") or "USA").upper(),
                        int(sc.get("delay") if sc.get("delay") is not None else 1),
                        str(sc.get("universe") or "TOP3000").upper(), s_json, _hash(sc),
                    ),
                )
            conn.execute(
                """INSERT INTO mr_strategy_configs(owner, id, run_id, version, strategy_id, seed,
                params_json, calibration_json, created_at) VALUES (?,?,?,1,?,?,?,'{}',?)""",
                (owner, f"cfg_{uuid4().hex[:10]}", rid, strategy_id, int(draft.get("seed") or 1), json.dumps(policy), now),
            )
            self._log_tx(conn, owner, rid, request_id, "create_run", 1, draft, {"run_id": rid}, now)
        return self.get_run(rid)

    @staticmethod
    def _log_tx(conn, owner: str, run_id: str, request_id: str, event: str, rev: int, detail: Any, resp: Any, now: float) -> None:
        conn.execute(
            """INSERT OR IGNORE INTO mr_transitions(owner, id, run_id, request_id, request_hash,
            actor, event, revision, detail_json, response_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                owner, f"tx_{uuid4().hex[:12]}", run_id, request_id, _hash(detail),
                "ace_lab", event, rev, json.dumps(detail), json.dumps(resp), now,
            ),
        )

    def _bump(self, conn, run_id: str, expected_rev: int | None = None, *, state: str | None = None) -> tuple[str, int]:
        row = conn.execute("SELECT owner, revision, state FROM mr_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            raise KeyError(run_id)
        owner, rev, cur_state = row[0], int(row[1]), row[2]
        if expected_rev is not None and rev != expected_rev:
            raise ValueError(f"REVISION_CONFLICT:{rev}")
        new_rev = rev + 1
        conn.execute(
            "UPDATE mr_runs SET revision = ?, state = ?, updated_at = ? WHERE id = ?",
            (new_rev, state or cur_state, _now(), run_id),
        )
        return owner, new_rev

    def list_candidates(self, run_id: str, *, state: str | None = None, scope_id: str | None = None, limit: int = 100) -> dict[str, Any]:
        conds, args = ["rc.run_id = ?"], [run_id]
        if state:
            conds.append("rc.state = ?")
            args.append(state.upper())
        if scope_id:
            conds.append("rc.scope_id = ?")
            args.append(scope_id)
        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    f"""SELECT rc.id, rc.run_id, rc.scope_id, rc.candidate_id, rc.state,
                    rc.reasons_json, rc.added_at, c.expression, c.canonical, c.core_hash
                    FROM mr_run_candidates rc LEFT JOIN mr_candidates c ON c.id = rc.candidate_id
                    WHERE {' AND '.join(conds)} ORDER BY rc.added_at DESC LIMIT ?""",
                    (*args, max(1, min(int(limit), 500))),
                )
            ]
        return {"items": rows, "candidates": rows, "next_cursor": None}

    def stage_candidates(self, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        expressions = [str(e).strip() for e in (payload.get("expressions") or []) if str(e).strip()]
        scope_ids = list(payload.get("scope_ids") or [])
        now = _now()
        added = []
        with self.db.connect() as conn:
            owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
            if not scope_ids:
                scope_ids = [r[0] for r in conn.execute("SELECT id FROM mr_run_scopes WHERE run_id = ?", (run_id,))]
            for expr in expressions:
                kh = _hash(expr)
                ch = cluster_signature(expr, "ALL", 1, "REGULAR")
                existing = conn.execute("SELECT id FROM mr_candidates WHERE key_hash = ?", (kh,)).fetchone()
                cid = existing[0] if existing else f"cand_{uuid4().hex[:12]}"
                if not existing:
                    conn.execute(
                        "INSERT INTO mr_candidates(owner, id, expression, canonical, key_version, key_hash, core_hash, created_at) "
                        "VALUES (?,?,?,?,'v1',?,?,?)",
                        (owner, cid, expr, expr, kh, ch, now),
                    )
                for sid in scope_ids:
                    rc_id = f"rc_{uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT OR IGNORE INTO mr_run_candidates(owner, id, run_id, scope_id, candidate_id, state, reasons_json, added_at) "
                        "VALUES (?,?,?,?,?,'STAGED','[]',?)",
                        (owner, rc_id, run_id, sid, cid, now),
                    )
                    added.append(rc_id)
            resp = {"run_id": run_id, "revision": rev, "staged": len(added), "candidate_ids": added}
            self._log_tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex), "stage_candidates", rev, payload, resp, now)
        return resp

    def import_history(self, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        dry_run = bool(payload.get("dry_run", False))
        sources = payload.get("sources") or []
        limit = 100
        if sources and isinstance(sources[0], dict) and sources[0].get("limit"):
            limit = max(1, min(int(sources[0]["limit"]), 500))
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT id, expression, region, delay, alpha_id FROM sim_results "
                "ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        exprs = [r[1] for r in rows if r[1]]
        if dry_run:
            return {"run_id": run_id, "dry_run": True, "would_import": len(exprs)}
        return self.stage_candidates(
            run_id,
            {
                "request_id": payload.get("request_id") or uuid4().hex,
                "expected_revision": payload.get("expected_revision"),
                "expressions": exprs,
                "scope_ids": [],
            },
        )

    def list_evaluations(self, run_id: str, *, limit: int = 100) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM mr_evaluations ORDER BY observed_at DESC LIMIT ?",
                    (max(1, min(int(limit), 500)),),
                )
            ]
        return {"items": rows, "evaluations": rows, "next_cursor": None}

    def list_terms(self, run_id: str, *, limit: int = 100) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute("SELECT * FROM mr_terms ORDER BY ordinal ASC LIMIT ?", (max(1, min(int(limit), 500)),))
            ]
        return {"items": rows, "terms": rows, "next_cursor": None}

    def list_lineage(self, run_id: str, candidate_id: str | None = None) -> dict[str, Any]:
        return {"items": [], "lineage": [], "candidate_id": candidate_id, "next_cursor": None}

    def list_rounds(self, run_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM mr_transitions WHERE run_id = ? ORDER BY created_at DESC LIMIT 100",
                    (run_id,),
                )
            ]
        return {"items": rows, "rounds": rows, "next_cursor": None}

    def list_evidence(self, run_id: str, *, limit: int = 100) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM mr_evidence WHERE run_id = ? ORDER BY recorded_at DESC LIMIT ?",
                    (run_id, max(1, min(int(limit), 500))),
                )
            ]
        return {"items": rows, "evidence": rows, "next_cursor": None}

    def feed(self, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        field_ids = list(payload.get("field_ids") or [])
        exprs = [f"rank(ts_zscore({f}, 22))" for f in field_ids[:20]]
        if payload.get("preview"):
            return {"run_id": run_id, "preview": True, "expressions": exprs}
        return self.stage_candidates(
            run_id,
            {
                "request_id": payload.get("request_id") or uuid4().hex,
                "expected_revision": payload.get("expected_revision"),
                "expressions": exprs,
                "scope_ids": payload.get("scope_ids") or [],
            },
        )

    def preflight(self, run_id: str, selection: dict[str, Any]) -> dict[str, Any]:
        run = self.get_run(run_id)
        return {
            "run_id": run_id,
            "ok": True,
            "state": run["state"],
            "revision": run["revision"],
            "selection": selection,
            "blockers": [],
            "estimated_cost": 0,
        }

    def quote(self, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        selection = payload.get("selection") or {}
        quote_id = f"qt_{uuid4().hex[:12]}"
        seal = _hash([run_id, payload.get("expected_revision"), selection, quote_id])
        now = _now()
        with self.db.connect() as conn:
            owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
            resp = {
                "run_id": run_id,
                "revision": rev,
                "quote_id": quote_id,
                "seal": seal,
                "cache_hits": 0,
                "excluded": 0,
                "fresh": len(selection.get("candidate_ids") or []),
                "brain_calls": 0,
            }
            self._log_tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex), "quote", rev, payload, resp, now)
        return resp

    def control(self, action: str, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = _now()
        with self.db.connect() as conn:
            if action == "switch_strategy":
                owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
                strat = str(payload.get("strategy_id") or "staged_batch")
                conn.execute(
                    "UPDATE mr_runs SET strategy_id = ?, config_version = config_version + 1 WHERE id = ?",
                    (strat, run_id),
                )
                cur_state = conn.execute("SELECT state FROM mr_runs WHERE id = ?", (run_id,)).fetchone()[0]
                resp = {"run_id": run_id, "revision": rev, "strategy_id": strat, "state": cur_state}
            else:
                new_state = _STATES_BY_CONTROL.get(action)
                if not new_state:
                    raise ValueError(f"Unsupported control action: {action}")
                owner, rev = self._bump(conn, run_id, payload.get("expected_revision"), state=new_state)
                resp = {"run_id": run_id, "revision": rev, "state": new_state, "action": action}
            self._log_tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex), action, rev, payload, resp, now)
        return resp
