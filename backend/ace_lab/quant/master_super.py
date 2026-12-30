"""Self-contained Master SuperAlphas orchestrator backed by QuantDB ms_* tables."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any
from uuid import uuid4

from .brain import BrainClient
from .catalog import CatalogService
from .db import QuantDB

VOCAB: dict[str, Any] = {
    "selection_attributes": [
        "own", "region", "delay", "universe", "turnover", "sharpe", "fitness",
        "returns", "margin", "drawdown", "datacategories", "datasets", "datafields",
        "datafield_count", "operator_count", "self_correlation", "prod_correlation",
    ],
    "combo_ops": [
        "stats", "generate_stats", "reduce_sum", "reduce_avg", "reduce_min", "reduce_max",
        "reduce_stddev", "reduce_ir", "combo_a", "scale", "rank", "zscore",
    ],
    "stat_members": ["returns", "pnl", "sharpe", "turnover", "drawdown", "margin", "volatility"],
    "limits": {"max_selection_limit": 100, "min_usable_alphas": 10, "max_components": 64},
}
STRATEGIES: list[dict[str, Any]] = [
    {"id": "staged_grid", "name": "Staged Grid", "params_schema": {}},
    {"id": "adaptive_tpe_map", "name": "Adaptive TPE + MAP-Elites", "params_schema": {"budget": "int"}},
    {"id": "selection_sweep", "name": "Selection Sweep", "params_schema": {"limit": "int"}},
    {"id": "combo_evolution", "name": "Combo Evolution", "params_schema": {"generations": "int"}},
    {"id": "source_sensitivity", "name": "Source Sensitivity", "params_schema": {"bootstrap": "int"}},
]
_STATES = {
    "start": "RUNNING",
    "pause": "PAUSED",
    "resume": "RUNNING",
    "stop": "STOPPED",
    "reconcile": "DRAFT",
    "preview_selections": "PREVIEWING",
}


def _hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _now() -> int:
    return int(time.time())


class MasterSuperService:
    def __init__(self, db: QuantDB, brain: BrainClient, catalog: CatalogService):
        self.db = db
        self.brain = brain
        self.catalog = catalog

    def _owner(self) -> str:
        ident = self.brain.verified_identity()
        return str(ident.get("account") or "") if ident else ""

    def vocab(self) -> dict[str, Any]:
        return VOCAB

    def strategies(self) -> dict[str, Any]:
        return {"strategies": STRATEGIES, "items": STRATEGIES}

    @staticmethod
    def _fmt_run(row: dict[str, Any]) -> dict[str, Any]:
        row["run_id"] = row["id"]
        try:
            row["policy"] = json.loads(row.get("policy_json") or "{}")
        except ValueError:
            row["policy"] = {}
        return row

    def list_runs(self, *, state: str | None = None, limit: int = 50) -> dict[str, Any]:
        cond = "WHERE state = ?" if state else ""
        args: tuple[Any, ...] = (state.upper(), max(1, min(int(limit), 200))) if state else (max(1, min(int(limit), 200)),)
        with self.db.connect() as conn:
            rows = [
                self._fmt_run(dict(r))
                for r in conn.execute(
                    f"SELECT * FROM ms_runs {cond} ORDER BY updated_at DESC, id LIMIT ?", args
                )
            ]
        return {"runs": rows, "items": rows, "next_cursor": None}

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM ms_runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                raise KeyError(run_id)
            scopes = [dict(s) for s in conn.execute("SELECT * FROM ms_run_scopes WHERE run_id = ?", (run_id,))]
            n_comp = int(conn.execute("SELECT count(*) FROM ms_components WHERE run_id = ?", (run_id,)).fetchone()[0])
            n_pairs = int(conn.execute("SELECT count(*) FROM ms_pairs WHERE run_id = ?", (run_id,)).fetchone()[0])
        out = self._fmt_run(dict(row))
        out.update(scopes=scopes, scope_ids=[s["id"] for s in scopes], component_count=n_comp, pair_count=n_pairs)
        return out

    def create_run(self, request_id: str, draft: dict[str, Any]) -> dict[str, Any]:
        owner = self._owner() or str(draft.get("owner") or "local")
        strat = str(draft.get("strategy_id") or "staged_grid")
        if strat not in {s["id"] for s in STRATEGIES}:
            raise ValueError(f"Unknown SuperAlpha strategy: {strat}")
        rid = f"ms_{uuid4().hex[:12]}"
        now = _now()
        policy = draft.get("policy") or draft.get("params") or {}
        scopes = draft.get("scopes") or [
            {
                "instrument": str(draft.get("instrument") or "EQUITY").upper(),
                "region": str(draft.get("region") or "USA").upper(),
                "delay": int(draft.get("delay") if draft.get("delay") is not None else 1),
                "universe": str(draft.get("universe") or "TOP3000").upper(),
                "neutralization": str(draft.get("neutralization") or "SUBINDUSTRY").upper(),
                "decay": int(draft.get("decay") if draft.get("decay") is not None else 4),
                "truncation": float(draft.get("truncation") if draft.get("truncation") is not None else 0.08),
            }
        ]
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO ms_runs(owner, id, project_ref, state, revision, strategy_id,
                config_version, send_cap, send_used, preview_cap, preview_used, max_rounds,
                policy_json, created_at, updated_at) VALUES (?,?,?,'DRAFT',1,?,1,?,0,?,0,?,?,?,?)""",
                (
                    owner, rid, str(draft.get("project_ref") or "ace-lab"), strat,
                    int(draft.get("send_cap") or 12), int(draft.get("preview_cap") or 20),
                    int(draft.get("max_rounds") or 5), json.dumps(policy), now, now,
                ),
            )
            for sc in scopes:
                sid = f"msc_{uuid4().hex[:10]}"
                conn.execute(
                    """INSERT INTO ms_run_scopes(owner, id, run_id, instrument, region, delay,
                    universe, neutralization, decay, truncation, test_period, selection_limit,
                    selection_handling, settings_json, scope_hash)
                    VALUES (?,?,?,?,?,?,?,?,?,?,'P0Y0M0D',100,'POSITIVE',?,?)""",
                    (
                        owner, sid, rid, str(sc.get("instrument") or "EQUITY").upper(),
                        str(sc.get("region") or "USA").upper(), int(sc.get("delay") if sc.get("delay") is not None else 1),
                        str(sc.get("universe") or "TOP3000").upper(), str(sc.get("neutralization") or "SUBINDUSTRY").upper(),
                        int(sc.get("decay") if sc.get("decay") is not None else 4),
                        float(sc.get("truncation") if sc.get("truncation") is not None else 0.08),
                        json.dumps(sc), _hash(sc),
                    ),
                )
            self._tx(conn, owner, rid, request_id, "create_run", 1, draft, {"run_id": rid}, now)
        return self.get_run(rid)

    @staticmethod
    def _tx(conn, owner: str, run_id: str, request_id: str, event: str, rev: int, detail: Any, resp: Any, now: float) -> None:
        conn.execute(
            """INSERT OR IGNORE INTO ms_transitions(owner, id, run_id, request_id, request_hash,
            actor, event, revision, detail_json, response_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (owner, f"mst_{uuid4().hex[:12]}", run_id, request_id, _hash(detail), "ace_lab", event, rev, json.dumps(detail), json.dumps(resp), now),
        )

    def _bump(self, conn, run_id: str, expected_rev: int | None = None, *, state: str | None = None) -> tuple[str, int]:
        row = conn.execute("SELECT owner, revision, state FROM ms_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            raise KeyError(run_id)
        owner, rev, cur = row[0], int(row[1]), row[2]
        if expected_rev is not None and rev != expected_rev:
            raise ValueError(f"REVISION_CONFLICT:{rev}")
        new_rev = rev + 1
        conn.execute("UPDATE ms_runs SET revision=?, state=?, updated_at=? WHERE id=?", (new_rev, state or cur, _now(), run_id))
        return owner, new_rev

    def validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        sels = [str(x).strip() for x in (payload.get("selections") or []) if str(x).strip()]
        combos = [str(x).strip() for x in (payload.get("combos") or []) if str(x).strip()]
        return {
            "selections": [{"expression": s, "ok": bool(s), "issues": [] if s else ["EMPTY"]} for s in sels],
            "combos": [{"expression": c, "ok": bool(c), "issues": [] if c else ["EMPTY"]} for c in combos],
            "ok": all(sels) and all(combos),
        }

    def expand_templates(self, payload: dict[str, Any]) -> dict[str, Any]:
        templates = payload.get("templates") or []
        variables = payload.get("variables") or {}
        max_expr = max(1, min(int(payload.get("max_expressions") or 100), 200))
        out: list[str] = []
        for tpl in templates:
            items = [str(tpl)]
            for key, values in variables.items():
                if not isinstance(values, list) or not values:
                    continue
                next_items = []
                for it in items:
                    if f"{{{key}}}" not in it:
                        next_items.append(it)
                    else:
                        for v in values:
                            next_items.append(it.replace(f"{{{key}}}", str(v)))
                items = next_items
            for it in items:
                if it not in out:
                    out.append(it)
                if len(out) >= max_expr:
                    return {"expressions": out, "count": len(out)}
        return {"expressions": out, "count": len(out)}

    def stage(self, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        sels = [str(s).strip() for s in (payload.get("selections") or []) if str(s).strip()]
        combos = [str(c).strip() for c in (payload.get("combos") or []) if str(c).strip()]
        scope_ids = list(payload.get("scope_ids") or [])
        auto_pair = bool(payload.get("auto_pair", True))
        own_only = bool(payload.get("own_only", False))
        now = _now()
        sel_ids, cmb_ids, pair_ids = [], [], []
        with self.db.connect() as conn:
            owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
            if not scope_ids:
                scope_ids = [r[0] for r in conn.execute("SELECT id FROM ms_run_scopes WHERE run_id = ?", (run_id,))]
            for kind, exprs, bucket in (("SELECTION", sels, sel_ids), ("COMBO", combos, cmb_ids)):
                for expr in exprs:
                    cid = f"cmp_{uuid4().hex[:12]}"
                    conn.execute(
                        """INSERT INTO ms_components(owner, id, run_id, kind, expression, canonical_expr,
                        canonical_hash, own_only, component_count, usable, stat_members_json, status,
                        source_kind, origin_ref, created_at) VALUES (?,?,?,?,?,?,?,?,0,0,'[]','STAGED','user','',?)""",
                        (owner, cid, run_id, kind, expr, expr, _hash(expr), int(own_only), now),
                    )
                    bucket.append(cid)
            if auto_pair:
                all_sels = sel_ids or [r[0] for r in conn.execute("SELECT id FROM ms_components WHERE run_id=? AND kind='SELECTION'", (run_id,))]
                all_cmbs = cmb_ids or [r[0] for r in conn.execute("SELECT id FROM ms_components WHERE run_id=? AND kind='COMBO'", (run_id,))]
                for sc in scope_ids:
                    for s_id in all_sels:
                        for c_id in all_cmbs:
                            pid = f"pair_{uuid4().hex[:12]}"
                            conn.execute(
                                "INSERT OR IGNORE INTO ms_pairs(owner, id, run_id, scope_id, selection_id, combo_id, pair_hash, state, reasons_json, added_at) "
                                "VALUES (?,?,?,?,?,?,?,'STAGED','[]',?)",
                                (owner, pid, run_id, sc, s_id, c_id, _hash([sc, s_id, c_id]), now),
                            )
                            pair_ids.append(pid)
            resp = {"run_id": run_id, "revision": rev, "selection_ids": sel_ids, "combo_ids": cmb_ids, "pair_ids": pair_ids}
            self._tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex), "stage", rev, payload, resp, now)
        return resp

    def import_history(self, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(payload.get("limit") or 100), 500))
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT expression FROM sim_results WHERE lower(alpha_source)='super' ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        sels = [r[0] for r in rows if r[0]]
        if payload.get("dry_run"):
            return {"run_id": run_id, "dry_run": True, "would_import": len(sels)}
        return self.stage(run_id, {**payload, "selections": sels, "combos": [], "auto_pair": False})

    def list_components(self, run_id: str, *, kind: str | None = None, limit: int = 100) -> dict[str, Any]:
        cond = "WHERE run_id = ?" + (" AND kind = ?" if kind else "")
        args: tuple[Any, ...] = (run_id, kind.upper(), limit) if kind else (run_id, limit)
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute(f"SELECT * FROM ms_components {cond} ORDER BY created_at DESC LIMIT ?", args)]
        return {"items": rows, "components": rows, "next_cursor": None}

    def list_pairs(self, run_id: str, *, limit: int = 100) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM ms_pairs WHERE run_id = ? ORDER BY added_at DESC LIMIT ?", (run_id, limit))]
        return {"items": rows, "pairs": rows, "next_cursor": None}

    def list_evaluations(self, run_id: str, *, limit: int = 100) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM ms_evaluations WHERE run_id = ? ORDER BY observed_at DESC LIMIT ?", (run_id, limit))]
        return {"items": rows, "evaluations": rows, "next_cursor": None}

    def get_map(self, run_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            cells = [dict(r) for r in conn.execute("SELECT * FROM ms_map_cells WHERE run_id = ? ORDER BY score DESC", (run_id,))]
        return {"run_id": run_id, "cells": cells}

    def list_rounds(self, run_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM ms_rounds WHERE run_id = ? ORDER BY round_no DESC", (run_id,))]
        return {"items": rows, "rounds": rows, "next_cursor": None}

    def list_manifests(self, run_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM ms_manifests WHERE run_id = ? ORDER BY created_at DESC", (run_id,))]
        return {"items": rows, "manifests": rows, "next_cursor": None}

    def source_manifest(self, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        members = payload.get("members") or []
        now = _now()
        mid = f"man_{uuid4().hex[:12]}"
        with self.db.connect() as conn:
            owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
            conn.execute(
                """INSERT INTO ms_manifests(owner, id, run_id, study_key, digest, as_of, member_count,
                effective_groups, largest_group, largest_share, baseline_flag, manifest_json, diff_json, created_at)
                VALUES (?,?,?,?,?,?,?,0,'',0,0,?,'{}',?)""",
                (owner, mid, run_id, str(payload.get("study_key") or "study"), _hash(members), str(payload.get("as_of") or ""), len(members), json.dumps(payload), now),
            )
            resp = {"run_id": run_id, "revision": rev, "manifest_id": mid, "member_count": len(members)}
            self._tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex), "source_manifest", rev, payload, resp, now)
        return resp

    def list_evidence(self, run_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM ms_evidence WHERE run_id = ? ORDER BY recorded_at DESC", (run_id,))]
        return {"items": rows, "evidence": rows, "next_cursor": None}

    def quote(self, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        selection = payload.get("selection") or {}
        qid = f"msq_{uuid4().hex[:12]}"
        seal = _hash([run_id, payload.get("expected_revision"), selection, qid])
        now = _now()
        with self.db.connect() as conn:
            owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
            resp = {"run_id": run_id, "revision": rev, "quote_id": qid, "seal": seal, "estimated_calls": 0, "brain_calls": 0}
            self._tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex), "quote", rev, payload, resp, now)
        return resp

    def control(self, action: str, run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = _now()
        with self.db.connect() as conn:
            if action == "switch_strategy":
                owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
                strat = str(payload.get("strategy_id") or "staged_grid")
                conn.execute("UPDATE ms_runs SET strategy_id=?, config_version=config_version+1 WHERE id=?", (strat, run_id))
                resp = {"run_id": run_id, "revision": rev, "strategy_id": strat}
            else:
                state = _STATES.get(action)
                if not state:
                    raise ValueError(f"Unsupported SuperAlpha action: {action}")
                owner, rev = self._bump(conn, run_id, payload.get("expected_revision"), state=state)
                resp = {"run_id": run_id, "revision": rev, "state": state, "action": action}
            self._tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex), action, rev, payload, resp, now)
        return resp
