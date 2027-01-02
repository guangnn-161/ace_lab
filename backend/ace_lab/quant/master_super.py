"""Self-contained Master SuperAlphas orchestrator backed by QuantDB ms_* tables."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from concurrent.futures import CancelledError
from typing import Any
from uuid import uuid4

from .alpha_store import AlphaStore
from .brain import SUPER_MAX_CONCURRENCY, BrainClient, Row, SessionExpired
from .catalog import CatalogService
from .db import QuantDB
from .jobs import JobRunner
from .simulate import SimulationService, _extract_checks, _extract_metric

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
}


def _hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _now() -> int:
    return int(time.time())


_DESCRIPTION_KEYS = ("selection_description", "combo_description")


def _descriptions(*sources: Row) -> dict[str, str]:
    descriptions = {}
    for source in sources:
        for key in _DESCRIPTION_KEYS:
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                descriptions[key] = value.strip()
    return descriptions


class MasterSuperService:
    def __init__(
        self, db: QuantDB, brain: BrainClient, catalog: CatalogService, *,
        jobs: JobRunner | None = None, sim: SimulationService | None = None,
    ):
        self.db = db
        self.brain = brain
        self.catalog = catalog
        self.jobs = jobs
        self.sim = sim
        self._lock = threading.Lock()
        self._active_jobs: dict[str, str] = {}
        self._started: set[str] = set()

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
        if row["policy"].get("unlimited_round_size"):
            row["send_cap"] = None
        if row["policy"].get("unlimited_previews"):
            row["preview_cap"] = None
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
        base = draft.get("policy") or draft.get("params") or {}
        policy = {k: v for k, v in base.items() if k not in _DESCRIPTION_KEYS}
        policy.update(_descriptions(base, draft))
        policy.pop("unlimited_round_size", None)
        send_cap = draft.get("send_cap", 12)
        if send_cap is None:
            send_cap = policy["unlimited_round_size"] = 20
        if type(send_cap) is not int or send_cap < 0:
            raise ValueError("Invalid send_cap")
        policy.pop("unlimited_previews", None)
        preview_cap = draft.get("preview_cap", 20)
        if preview_cap is None:
            policy["unlimited_previews"] = True
            preview_cap = 0
        if type(preview_cap) is not int or preview_cap < 0:
            raise ValueError("Invalid preview_cap")
        scope_keys = ("instrument", "region", "delay", "universe", "neutralization", "decay",
                      "truncation", "selection_limit", "selection_handling", "test_period")
        scopes = draft.get("scopes") or [{k: draft[k] for k in scope_keys if k in draft}]
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO ms_runs(owner, id, project_ref, state, revision, strategy_id,
                config_version, send_cap, send_used, preview_cap, preview_used, max_rounds,
                policy_json, created_at, updated_at) VALUES (?,?,?,'DRAFT',1,?,1,?,0,?,0,?,?,?,?)""",
                (
                    owner, rid, str(draft.get("project_ref") or "ace-lab"), strat,
                    send_cap,
                    preview_cap,
                    int(draft.get("max_rounds") or 5), json.dumps(policy), now, now,
                ),
            )
            for sc in scopes:
                sid = f"msc_{uuid4().hex[:10]}"
                selection_limit = int(sc.get("selection_limit") if sc.get("selection_limit") is not None else 100)
                if selection_limit < 10:
                    raise ValueError("selection_limit must be >= 10")
                selection_handling = str(sc.get("selection_handling") or "POSITIVE").upper()
                test_period = str(sc.get("test_period") or "P0Y0M0D")
                conn.execute(
                    """INSERT INTO ms_run_scopes(owner, id, run_id, instrument, region, delay,
                    universe, neutralization, decay, truncation, test_period, selection_limit,
                    selection_handling, settings_json, scope_hash)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        owner, sid, rid, str(sc.get("instrument") or "EQUITY").upper(),
                        str(sc.get("region") or "USA").upper(), int(sc.get("delay") if sc.get("delay") is not None else 1),
                        str(sc.get("universe") or "TOP3000").upper(), str(sc.get("neutralization") or "SUBINDUSTRY").upper(),
                        int(sc.get("decay") if sc.get("decay") is not None else 4),
                        float(sc.get("truncation") if sc.get("truncation") is not None else 0.08),
                        test_period, selection_limit, selection_handling, json.dumps(sc), _hash(sc),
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
            if descriptions := _descriptions(payload.get("policy") or {}, payload):
                conn.execute(
                    "UPDATE ms_runs SET policy_json=json_patch(policy_json, ?) WHERE owner=? AND id=?",
                    (json.dumps(descriptions), owner, run_id),
                )
            if not scope_ids:
                scope_ids = [r[0] for r in conn.execute("SELECT id FROM ms_run_scopes WHERE run_id = ?", (run_id,))]
            for kind, exprs, bucket in (("SELECTION", sels, sel_ids), ("COMBO", combos, cmb_ids)):
                for expr in dict.fromkeys(exprs):
                    cid = f"cmp_{uuid4().hex[:12]}"
                    canonical_hash = _hash(expr)
                    conn.execute(
                        """INSERT OR IGNORE INTO ms_components(owner, id, run_id, kind, expression, canonical_expr,
                        canonical_hash, own_only, component_count, usable, stat_members_json, status,
                        source_kind, origin_ref, created_at) VALUES (?,?,?,?,?,?,?,?,0,0,'[]','STAGED','MANUAL','',?)""",
                        (owner, cid, run_id, kind, expr, expr, canonical_hash, int(own_only), now),
                    )
                    bucket.append(conn.execute(
                        "SELECT id FROM ms_components WHERE owner=? AND run_id=? AND kind=? AND canonical_hash=?",
                        (owner, run_id, kind, canonical_hash),
                    ).fetchone()[0])
            if auto_pair:
                all_sels = sel_ids or [r[0] for r in conn.execute("SELECT id FROM ms_components WHERE run_id=? AND kind='SELECTION'", (run_id,))]
                all_cmbs = cmb_ids or [r[0] for r in conn.execute("SELECT id FROM ms_components WHERE run_id=? AND kind='COMBO'", (run_id,))]
                for sc in dict.fromkeys(scope_ids):
                    for s_id in all_sels:
                        for c_id in all_cmbs:
                            pid = f"pair_{uuid4().hex[:12]}"
                            pair_hash = _hash([sc, s_id, c_id])
                            conn.execute(
                                "INSERT OR IGNORE INTO ms_pairs(owner, id, run_id, scope_id, selection_id, combo_id, pair_hash, state, reasons_json, added_at) "
                                "VALUES (?,?,?,?,?,?,?,'STAGED','[]',?)",
                                (owner, pid, run_id, sc, s_id, c_id, pair_hash, now),
                            )
                            pair_ids.append(conn.execute(
                                "SELECT id FROM ms_pairs WHERE owner=? AND run_id=? AND scope_id=? AND pair_hash=?",
                                (owner, run_id, sc, pair_hash),
                            ).fetchone()[0])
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
        with self._lock:
            return self._control(action, run_id, payload)

    def _control(self, action: str, run_id: str, payload: Row) -> Row:
        now = _now()
        active = self._active_jobs.get(run_id)
        launch = action in {"start", "resume"} and self.jobs is not None and self.sim is not None
        pairs = []
        with self.db.transaction() as conn:
            if launch and active:
                run = self.get_run(run_id)
                round_no = self.list_rounds(run_id)["items"][0]["round_no"]
                return {"run_id": run_id, "revision": run["revision"], "state": run["state"],
                        "action": action, "job_id": active, "round_no": round_no, "already_running": True}
            if action == "preview_selections":
                # Preview the staged selections locally without changing the worker state.
                run = self.get_run(run_id)
                cap = run["preview_cap"]
                remaining = -1 if cap is None else cap - run["preview_used"]
                ids = [r[0] for r in conn.execute(
                    "SELECT id FROM ms_components WHERE owner=? AND run_id=? AND kind='SELECTION' "
                    "ORDER BY rowid LIMIT ?", (run["owner"], run_id, remaining),
                )]
                owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
                used = run["preview_used"] + len(ids)
                conn.execute(
                    "UPDATE ms_runs SET preview_used=?, preview_cap=? WHERE owner=? AND id=?",
                    (used, used if cap is None else cap, owner, run_id),
                )
                resp = {"run_id": run_id, "revision": rev, "action": action, "state": run["state"],
                        "selection_ids": ids, "preview_used": used, "preview_cap": cap}
            elif action == "switch_strategy":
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
            if launch:
                run = self.get_run(run_id)
                remaining = -1 if run["send_cap"] is None else run["send_cap"] - run["send_used"]
                # The active job owns this snapshot. Unfinished pairs stay staged for resume.
                pairs = conn.execute(
                    """SELECT p.id AS pair_id, p.scope_id, s.*, sel.expression AS selection, cmb.expression AS combo
                    FROM ms_pairs p JOIN ms_run_scopes s
                      ON (s.owner,s.run_id,s.id)=(p.owner,p.run_id,p.scope_id)
                    JOIN ms_components sel ON (sel.owner,sel.run_id,sel.id)=(p.owner,p.run_id,p.selection_id)
                    JOIN ms_components cmb ON (cmb.owner,cmb.run_id,cmb.id)=(p.owner,p.run_id,p.combo_id)
                    WHERE p.owner=? AND p.run_id=? AND p.state='STAGED'
                    ORDER BY p.added_at,p.rowid LIMIT ?""", (owner, run_id, remaining),
                ).fetchall()
                if pairs:
                    if run["send_cap"] is None:
                        # Keep the non-null SQLite ceiling in sync with the full snapshot.
                        conn.execute("UPDATE ms_runs SET send_cap=send_used+? WHERE owner=? AND id=?",
                                     (len(pairs), owner, run_id))
                    descriptions = _descriptions(run["policy"], payload.get("policy") or {}, payload)
                    concurrency = min(SUPER_MAX_CONCURRENCY, int(
                        payload.get("concurrency") or run["policy"].get("concurrency") or 2
                    ))
                    round_no = conn.execute(
                        "SELECT coalesce(max(round_no),0)+1 FROM ms_rounds WHERE owner=? AND run_id=?",
                        (owner, run_id),
                    ).fetchone()[0]
                    round_id = f"msr_{uuid4().hex[:12]}"
                    conn.execute(
                        """INSERT INTO ms_rounds(owner,id,run_id,round_no,config_version,quote_id,
                        state,summary_json,created_at) VALUES (?,?,?,?,?,?,'OPEN','{}',?)""",
                        (owner, round_id, run_id, round_no, run["config_version"],
                         payload.get("quote_id") or f"msq_{uuid4().hex[:12]}", now),
                    )
                    resp["round_no"] = round_no
                else:
                    conn.execute("UPDATE ms_runs SET state='COMPLETED' WHERE id=?", (run_id,))
                    resp["state"] = "COMPLETED"
            elif active and action in {"pause", "stop"}:
                resp["cancelled_job_id"] = active
                # JobRunner can cancel a queued job without ever invoking its callable.
                if active not in self._started:
                    conn.execute(
                        """UPDATE ms_rounds SET state='CLOSED',closed_at=?,summary_json=?
                        WHERE owner=? AND run_id=? AND state='OPEN'""",
                        (now, json.dumps({"count": 0, "final_state": state}), owner, run_id),
                    )
            self._tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex), action, rev, payload, resp, now)
        if active and action in {"pause", "stop"}:
            self.jobs.cancel(active)
            if active not in self._started:
                self._active_jobs.pop(run_id, None)
        if not pairs:
            return resp

        summary = {"run_id": run_id, "round_no": round_no, "count": 0, "passed": 0,
                   "failed": 0, "errors": 0, "send_used": run["send_used"],
                   "send_cap": run["send_cap"], "project_ref": run["project_ref"]}

        def task(progress, should_cancel):
            # Wait for submit() to return and the job ID to be published.
            with self._lock:
                if self._active_jobs.get(run_id) != job_id:
                    return {}
                self._started.add(job_id)
            return self._run_round(
                owner, round_id, job_id, pairs, concurrency, descriptions, summary, progress, should_cancel,
            )

        try:
            job_id = self.jobs.submit("master-super-run", task)
        except Exception:
            self._finish_round(owner, round_id, "FAILED", summary)
            raise
        self._active_jobs[run_id] = job_id
        return {**resp, "job_id": job_id}

    def _run_round(
        self, owner: str, round_id: str, job_id: str, pairs, concurrency: int,
        descriptions: dict[str, str], summary: Row, progress, should_cancel,
    ) -> Row:
        round_no = summary["round_no"]
        checkpoint = {k: summary[k] for k in ("run_id", "round_no", "project_ref")}

        def on_item(item, done, total):
            pair = pairs[item["index"]]
            status = self._record_item(pair, item, round_no, job_id)
            alpha_id = str(item.get("alpha_id") or "").strip()
            if descriptions and item["ok"] and item.get("error") is None and alpha_id:
                try:
                    update = getattr(getattr(self.sim, "brain", None), "update_alpha_properties", None)
                    if callable(update):
                        update(
                            alpha_id,
                            selection_description=descriptions.get("selection_description"),
                            combo_description=descriptions.get("combo_description"),
                        )
                except SessionExpired:
                    raise
                except Exception:
                    logging.getLogger(__name__).warning(
                        "Could not update SuperAlpha %s descriptions", alpha_id, exc_info=True,
                    )
            summary["count"] += 1
            summary["send_used"] += 1
            summary[{"PASS": "passed", "FAIL": "failed", "ERROR": "errors"}[status]] += 1
            progress(done=done, total=total, message=f"Round {round_no} ({pair['region']}) {status}",
                     checkpoint=checkpoint)

        outcome = "FAILED"
        try:
            # A failed job can have no result or completed items. Keep its mission binding.
            progress(done=0, total=len(pairs), message=f"Round {round_no}", checkpoint=checkpoint)
            dispatch_items = [(self._settings(p), p["selection"], p["combo"]) for p in pairs]
            self.brain.simulate_super_detailed(
                dispatch_items, concurrency=concurrency, on_item=on_item, should_cancel=should_cancel,
            )
            outcome = "COMPLETED"
        except CancelledError:
            outcome = "PAUSED"
        except SessionExpired:
            outcome = "WAITING_AUTH"
            summary["error_code"] = outcome
            raise
        finally:
            with self._lock:
                try:
                    self._finish_round(owner, round_id, "PAUSED" if should_cancel() else outcome, summary)
                finally:
                    self._started.discard(job_id)
                    self._active_jobs.pop(summary["run_id"], None)
        return summary

    @staticmethod
    def _settings(scope) -> Row:
        return {
            "instrumentType": scope["instrument"], "region": scope["region"],
            "delay": scope["delay"], "universe": scope["universe"],
            "neutralization": scope["neutralization"], "decay": scope["decay"],
            "truncation": scope["truncation"], "pasteurization": "ON", "unitHandling": "VERIFY",
            "nanHandling": "OFF", "maxTrade": "OFF", "testPeriod": scope["test_period"],
            "selectionLimit": scope["selection_limit"], "selectionHandling": scope["selection_handling"],
            "language": "FASTEXPR", "visualization": False,
        }

    def _record_item(self, pair, item: Row, round_no: int, job_id: str) -> str:
        owner, run_id, pair_id = pair["owner"], pair["run_id"], pair["pair_id"]
        now = _now()
        with self.db.transaction() as conn:
            metrics, checks, reasons = {}, [], []
            if item["ok"] and item["raw"]:
                _, passed, metrics = self.sim._upsert_alpha(item["raw"], owner)
            if metrics:
                AlphaStore(conn).lineage(owner, metrics["alpha_id"], source="MS", job_id=job_id,
                                         run_id=run_id, round_no=round_no, candidate_id=pair_id,
                                         trial_id=f"r{round_no}")
                status = "PASS" if passed else "FAIL"
                checks = _extract_checks(item["raw"])
                for key in ("returns", "drawdown"):
                    metrics[key] = _extract_metric(item["raw"], key)
            else:
                status = "ERROR"
                reasons = [str(item.get("error") or "MISSING_ALPHA")]
            conn.execute(
                "UPDATE ms_pairs SET state=?,reasons_json=? WHERE owner=? AND id=?",
                ("EVALUATED" if metrics else "QUARANTINED", json.dumps(reasons), owner, pair_id),
            )
            conn.execute(
                """INSERT INTO ms_evaluations(owner,id,run_id,pair_id,scope_id,trial_key,attempt_key,
                alpha_id,status,metrics_json,checks_json,reasons_json,observed_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (owner, f"mse_{uuid4().hex[:12]}", run_id, pair_id, pair["scope_id"], f"r{round_no}",
                 f"j{job_id[:8]}", metrics.get("alpha_id"), status, json.dumps(metrics),
                 json.dumps(checks), json.dumps(reasons), now),
            )
            conn.execute(
                "UPDATE ms_runs SET send_used=send_used+1,updated_at=? WHERE owner=? AND id=?",
                (now, owner, run_id),
            )
        return status

    def _finish_round(self, owner: str, round_id: str, outcome: str, summary: Row) -> None:
        run_id, now = summary["run_id"], _now()
        with self.db.transaction() as conn:
            run = conn.execute(
                "SELECT state,send_used,send_cap FROM ms_runs WHERE owner=? AND id=?", (owner, run_id),
            ).fetchone()
            # The schema stores fatal failures on the round and leaves the run resumable.
            final = "PAUSED" if outcome == "FAILED" else outcome
            if run["state"] in {"PAUSED", "STOPPED"}:
                final = run["state"]
            elif outcome == "COMPLETED" and run["send_used"] < run["send_cap"] and conn.execute(
                "SELECT 1 FROM ms_pairs WHERE owner=? AND run_id=? AND state='STAGED' LIMIT 1",
                (owner, run_id),
            ).fetchone():
                final = "PAUSED"
            summary["final_state"] = final
            state = "FAILED" if outcome in {"FAILED", "WAITING_AUTH"} else "CLOSED"
            conn.execute(
                "UPDATE ms_rounds SET state=?,summary_json=?,closed_at=? WHERE owner=? AND id=?",
                (state, json.dumps(summary), now, owner, round_id),
            )
            _, rev = self._bump(conn, run_id, state=final)
            self._tx(conn, owner, run_id, uuid4().hex, f"round_{outcome.lower()}", rev,
                     {"round_id": round_id}, summary, now)
