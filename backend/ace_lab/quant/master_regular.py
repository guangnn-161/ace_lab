"""Self-contained Master Regular orchestrator backed by QuantDB mr_* tables."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import Counter, defaultdict, deque
from concurrent.futures import CancelledError
from dataclasses import replace
from typing import Any
from uuid import uuid4

from .alpha_store import AlphaStore
from .brain import BrainClient, Row, SessionExpired
from .catalog import CatalogService
from .db import QuantDB
from .formula_search import FormulaSearch, FormulaSpec
from .jobs import JobRunner
from .simulate import SimulationService, _extract_checks, _extract_metric
from .trial_ledger import TrialLedger, canonical_settings_hash, scope_settings
from .typed_ast import canonical_ast_hash, core_hash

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
    def __init__(
        self, db: QuantDB, brain: BrainClient, catalog: CatalogService,
        jobs: JobRunner | None = None, sim: SimulationService | None = None,
    ):
        self.db = db
        self.brain = brain
        self.catalog = catalog
        self.jobs = jobs
        self.sim = sim
        self.ledger = TrialLedger(db)
        self._lock = threading.Lock()
        self._active_jobs: dict[str, str] = {}
        self._stop_intent: dict[str, str] = {}
        self._started: set[str] = set()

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
        if row["policy"].get("unlimited_round_size"):
            row["send_cap"] = None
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
        # Only an explicit null opts into replenishment. Omitted budgets stay finite.
        policy = dict(policy)
        policy.pop("unlimited_round_size", None)
        send_cap = draft.get("send_cap", 100 * len(scopes))
        if send_cap is None:
            send_cap = policy["unlimited_round_size"] = 100 * len(scopes)
        if type(send_cap) is not int or send_cap < 0:
            raise ValueError("Invalid send_cap")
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

    @staticmethod
    def _scopes(run, payload):
        ids = set(payload.get("scope_ids") or run["scope_ids"])
        if ids - set(run["scope_ids"]):
            raise ValueError("Unknown run scope")
        return [s for s in run["scopes"] if s["id"] in ids]

    def stage_candidates(self, run_id: str, payload: Row, *, allow_duplicates: bool = False) -> Row:
        run = self.get_run(run_id)
        scopes = self._scopes(run, payload)
        items = [{"expression": str(e).strip(), "scope_id": s["id"], "settings": scope_settings(s)}
                 for e in payload.get("expressions") or [] if str(e).strip() for s in scopes]
        self.ledger.seed_from_history(run["owner"])
        return self._stage(run, payload, items, allow_duplicates or payload.get("allow_duplicates") is True)

    def _stage(self, run, payload, items, allow_duplicates):
        now, run_id = _now(), run["id"]
        added, accepted = [], []
        with self.db.transaction() as conn:
            owner, rev = self._bump(conn, run_id, payload.get("expected_revision"))
            seen = self.ledger.known_trials(owner)
            scope_keys = {s["id"]: canonical_settings_hash(scope_settings(s)) for s in conn.execute(
                "SELECT * FROM mr_run_scopes WHERE owner=? AND run_id=?", (owner, run_id))}
            scopes = {key: sid for sid, key in scope_keys.items()}
            for item in items:
                expr, settings = item["expression"], item["settings"]
                kh, sh = canonical_ast_hash(expr), canonical_settings_hash(settings)
                if (kh, sh) in seen and not allow_duplicates:
                    continue
                seen.add((kh, sh))
                if sh not in scopes:
                    # A tuned trial needs a real scope so dispatch and historical replay agree.
                    scopes[sh] = f"sc_{uuid4().hex[:10]}"
                    conn.execute("""
                        INSERT INTO mr_run_scopes(owner,id,run_id,instrument,region,delay,universe,
                            settings_json,scope_hash) VALUES (?,?,?,?,?,?,?,?,?)
                    """, (owner, scopes[sh], run_id, settings["instrumentType"], settings["region"],
                          settings["delay"], settings["universe"], json.dumps(settings), sh))
                sid = item["scope_id"] if scope_keys[item["scope_id"]] == sh else scopes[sh]
                existing = conn.execute(
                    "SELECT id FROM mr_candidates WHERE owner=? AND key_version='v2' AND key_hash=?",
                    (owner, kh),
                ).fetchone()
                if existing and not allow_duplicates:
                    cid = existing[0]
                else:
                    cid = f"cand_{uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO mr_candidates(owner,id,expression,canonical,key_version,key_hash,core_hash,created_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (owner, cid, expr, expr, cid if allow_duplicates else "v2", kh, core_hash(expr), now),
                    )
                tags = [item.get("strategy", "manual")]
                if allow_duplicates:
                    tags.append("allow_duplicates")
                rc_id = f"rc_{uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO mr_run_candidates(owner,id,run_id,scope_id,candidate_id,state,reasons_json,added_at) "
                    "VALUES (?,?,?,?,?,'STAGED',?,?)",
                    (owner, rc_id, run_id, sid, cid, json.dumps(tags), now),
                )
                added.append(rc_id)
                accepted.append({**item, "scope_id": sid})
            resp = {"run_id": run_id, "revision": rev, "staged": len(added), "staged_count": len(added),
                    "candidate_ids": added, "skipped_duplicates": len(items) - len(added)}
            self._log_tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex),
                         "stage_candidates", rev, payload, resp, now)
        return {**resp, "items": accepted}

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
                    """SELECT e.*, c.expression, s.region, s.delay, s.universe, s.instrument
                    FROM mr_evaluations e
                    JOIN mr_candidates c ON c.owner=e.owner AND c.id=e.candidate_id
                    JOIN mr_run_scopes s ON s.owner=e.owner AND s.id=e.scope_id
                    WHERE s.run_id=? ORDER BY e.observed_at DESC LIMIT ?""",
                    (run_id, max(1, min(int(limit), 500))),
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
                    "SELECT * FROM mr_rounds WHERE run_id = ? ORDER BY round_no DESC LIMIT 100",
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

    def feed(self, run_id: str, payload: Row) -> Row:
        run = self.get_run(run_id)
        scopes = self._scopes(run, payload)
        spec = FormulaSpec.from_dict(payload.get("spec", {}))
        for key in ("dataset_ids", "field_ids"):
            if payload.get(key):
                pinned = payload[key]
                if getattr(spec, key):
                    pinned = [x for x in pinned if x in getattr(spec, key)]
                    if not pinned:
                        raise ValueError(f"Conflicting {key}")
                spec = replace(spec, **{key: pinned})
        allow = payload.get("allow_duplicates") is True
        search = FormulaSearch(self.catalog, self.ledger, run, spec, allow_duplicates=allow)
        items = search.generate(scopes)
        if payload.get("preview"):
            resp = {"run_id": run_id, "revision": run["revision"], "preview": True,
                    "expressions": [r["expression"] for r in items], "staged_count": 0,
                    "items": items, "skipped_duplicates": 0}
        else:
            resp = self._stage(run, payload, items, allow)
        resp["skipped_duplicates"] += len(search.skipped)
        for name in ("strategy", "family", "dataset"):
            key = "dataset_id" if name == "dataset" else name
            resp["by_" + name] = dict(Counter(r[key] for r in resp["items"]))
        return resp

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
        if action in {"start", "resume", "pause", "stop"}:
            with self._lock:
                return self._control_round(action, run_id, payload)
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

    def _control_round(self, action: str, run_id: str, payload: Row) -> Row:
        state = _STATES_BY_CONTROL[action]
        active = self._active_jobs.get(run_id)
        launch = state == "RUNNING" and self.jobs is not None and self.sim is not None
        if state == "RUNNING" and not active:
            run = self.get_run(run_id)
            auto = run["policy"].get("auto_feed_spec")
            remaining = None if run["send_cap"] is None else run["send_cap"] - run["send_used"]
            if (auto is not None and remaining != 0
                    and not self.list_candidates(run_id, state="STAGED", limit=1)["items"]):
                spec = FormulaSpec.from_dict(auto)
                count = spec.count if remaining is None else min(spec.count, remaining)
                refill = self.feed(run_id, {"spec": {**auto, "count": count},
                                            "expected_revision": payload.get("expected_revision", run["revision"])})
                payload = {**payload, "expected_revision": refill["revision"]}
        with self.db.transaction() as conn:
            if state == "RUNNING" and active:
                rev = conn.execute("SELECT revision FROM mr_runs WHERE id=?", (run_id,)).fetchone()[0]
                return {"run_id": run_id, "revision": rev, "state": state, "action": action,
                        "job_id": active, "already_running": True}
            owner, rev = self._bump(conn, run_id, payload.get("expected_revision"), state=state)
            resp = {"run_id": run_id, "revision": rev, "state": state, "action": action}
            if launch:
                # Freeze the approved snapshot before the asynchronous worker starts.
                last_staged, staged = conn.execute(
                    "SELECT coalesce(max(rowid),0), count(*) FROM mr_run_candidates "
                    "WHERE owner=? AND run_id=? AND state='STAGED'", (owner, run_id),
                ).fetchone()
                if run["send_cap"] is None:
                    # The existing schema requires an integer ceiling >= usage.
                    conn.execute(
                        "UPDATE mr_runs SET send_cap=send_used+? WHERE owner=? AND id=?",
                        (staged, owner, run_id),
                    )
                round_no = conn.execute(
                    "SELECT coalesce(max(round_no),0)+1 FROM mr_rounds WHERE owner=? AND run_id=?",
                    (owner, run_id),
                ).fetchone()[0]
                round_id = f"rd_{uuid4().hex[:12]}"
                conn.execute(
                    """INSERT INTO mr_rounds(owner,id,run_id,round_no,strategy_id,state,started_at)
                    SELECT owner,?,id,?,strategy_id,'RUNNING',? FROM mr_runs WHERE owner=? AND id=?""",
                    (round_id, round_no, _now(), owner, run_id),
                )
                resp["round_no"] = round_no
            elif state != "RUNNING":
                resp["cancelled_job_id"] = active
                # Persist cancellation before JobRunner publishes its terminal snapshot.
                # A queued job may never enter the callable at all.
                if active:
                    conn.execute(
                        "UPDATE mr_rounds SET state=?,finished_at=? WHERE owner=? AND job_id=?",
                        (state, _now(), owner, active),
                    )
            self._log_tx(conn, owner, run_id, str(payload.get("request_id") or uuid4().hex),
                         action, rev, payload, resp, _now())

        if state != "RUNNING":
            if active and self.jobs is not None:
                self._stop_intent[run_id] = state
                self.jobs.cancel(active)
                if active not in self._started:
                    self._active_jobs.pop(run_id, None)
                    self._stop_intent.pop(run_id, None)
            return resp
        self._stop_intent.pop(run_id, None)
        if not launch:
            return resp

        def task(progress, should_cancel):
            # control holds the lock until both the job ID and its round are durable.
            with self._lock:
                if self._active_jobs.get(run_id) != job_id:
                    return {}
                self._started.add(job_id)
            return self._run_round(owner, run_id, round_id, round_no, job_id, progress, should_cancel, last_staged)

        try:
            job_id = self.jobs.submit("master-regular-run", task)
            with self.db.connect() as conn:
                conn.execute("UPDATE mr_rounds SET job_id=? WHERE owner=? AND id=?", (job_id, owner, round_id))
            self._active_jobs[run_id] = job_id
        except Exception:
            with self.db.connect() as conn:
                conn.execute("UPDATE mr_rounds SET state='FAILED',finished_at=? WHERE owner=? AND id=?",
                             (_now(), owner, round_id))
                self._bump(conn, run_id, state="PAUSED")
            raise
        return {**resp, "job_id": job_id}

    def _run_round(
        self, owner: str, run_id: str, round_id: str, round_no: int, job_id: str, progress, should_cancel,
        last_staged: int,
    ) -> Row:
        summary = {"run_id": run_id, "round_no": round_no, "count": 0, "passed": 0,
                   "failed": 0, "errors": 0, "results": []}
        round_state = "FAILED"
        try:
            with self.db.connect() as conn:
                run = conn.execute("SELECT * FROM mr_runs WHERE owner=? AND id=?", (owner, run_id)).fetchone()
                summary.update(project_ref=run["project_ref"], send_used=run["send_used"], send_cap=run["send_cap"])
                scopes = {s["id"]: s for s in conn.execute(
                    "SELECT * FROM mr_run_scopes WHERE owner=? AND run_id=?", (owner, run_id),
                )}
                staged = conn.execute(
                    """SELECT rc.id,rc.scope_id,rc.candidate_id,rc.reasons_json,c.expression
                    FROM mr_run_candidates rc JOIN mr_candidates c ON c.owner=rc.owner AND c.id=rc.candidate_id
                    WHERE rc.owner=? AND rc.run_id=? AND rc.state='STAGED' AND rc.rowid<=?
                    ORDER BY rc.added_at,rc.rowid""", (owner, run_id, last_staged),
                ).fetchall()
                conn.execute("UPDATE mr_rounds SET staged_count=?,job_id=? WHERE owner=? AND id=?",
                             (len(staged), job_id, owner, round_id))

            policy = json.loads(run["policy_json"] or "{}")
            if policy.get("unlimited_round_size"):
                summary["send_cap"] = None
            remaining = run["send_cap"] - run["send_used"]
            self.ledger.seed_from_history(owner)
            groups = defaultdict(list)
            summary.update(skipped_duplicates=0, cached=[])
            total = 0
            with self.db.transaction() as conn:
                for candidate in staged:
                    if total >= remaining:
                        break
                    sid = candidate["scope_id"]
                    tags = json.loads(candidate["reasons_json"])
                    claimed, row = self.ledger.claim(owner, "REGULAR", candidate["expression"],
                                                     scope_settings(scopes[sid]), run_id=run_id,
                                                     source="master_regular")
                    if not claimed and "allow_duplicates" not in tags and policy.get("allow_duplicates") is not True:
                        summary["skipped_duplicates"] += 1
                        summary["cached"].append(row)
                        if row["status"] != "CLAIMED" or row["run_id"] != run_id:
                            conn.execute("UPDATE mr_run_candidates SET state='EXCLUDED' WHERE owner=? AND id=?",
                                         (owner, candidate["id"]))
                        continue
                    groups[sid].append({**candidate, "claim_id": row["id"] if claimed else None})
                    total += 1

            def report(region, message):
                progress(
                    done=summary["count"], total=total, message=f"Round {round_no} ({region}): {message}",
                    checkpoint={key: summary[key] for key in (
                        "run_id", "round_no", "project_ref", "passed", "failed", "errors",
                    )} | {"region": region},
                )

            by_expression = defaultdict(deque)
            dispatch = []

            def on_item(item, _done, _total):
                cand = by_expression[item["group_index"], item["expression"]].popleft()
                self._record_item(owner, round_id, job_id, cand, item, summary)
                report(
                    scopes[cand["scope_id"]]["region"],
                    f"{summary['count']}/{total} · {summary['passed']} PASS · {summary['errors']} ERR",
                )

            claims = {}
            for index, (scope_id, group) in enumerate(groups.items()):
                for cand in group:
                    key = index, cand["expression"].strip()
                    by_expression[key].append(cand)
                    if cand["claim_id"]:
                        claims[key] = cand["claim_id"]
                dispatch.append((scope_settings(scopes[scope_id]), [c["expression"] for c in group]))
            if dispatch:
                with self.ledger.dispatch(claims) as posting:
                    for sid, group in groups.items():
                        if should_cancel():
                            raise CancelledError()
                        report(scopes[sid]["region"], f"dispatching {len(group)} candidate(s)")
                    self.brain.simulate_groups_detailed(
                        dispatch, batch_size=policy.get("batch_size"), concurrency=policy.get("concurrency"),
                        on_item=on_item, on_post=posting, should_cancel=should_cancel,
                    )
            round_state = "COMPLETED"
        except SessionExpired:
            round_state = "WAITING_AUTH"
            summary["error_code"] = round_state
        except CancelledError:
            round_state = "PAUSED"
        finally:
            with self._lock:
                try:
                    if round_state == "PAUSED" or should_cancel():
                        round_state = self._stop_intent.get(run_id, "PAUSED")
                    self._finish_round(owner, round_id, round_state, summary)
                finally:
                    self._started.discard(job_id)
                    if self._active_jobs.get(run_id) == job_id:
                        self._active_jobs.pop(run_id)
                        self._stop_intent.pop(run_id, None)
        return summary

    def _record_item(self, owner: str, round_id: str, job_id: str, cand, item: Row, summary: Row) -> None:
        now = _now()
        round_no = summary["round_no"]
        with self.db.transaction() as conn:
            metrics = {}
            if item["ok"] and item["raw"]:
                _, passed, metrics = self.sim._upsert_alpha(item["raw"], owner)
            if metrics:
                AlphaStore(conn).lineage(owner, metrics["alpha_id"], source="MR", job_id=job_id,
                                         run_id=summary["run_id"], round_no=round_no,
                                         candidate_id=cand["candidate_id"], trial_id=cand["claim_id"] or f"r{round_no}")
                checks = _extract_checks(item["raw"])
                for key in ("returns", "drawdown"):
                    metrics[key] = _extract_metric(item["raw"], key)
                status = "PASS" if passed else "FAIL"
                digest = _hash(item["raw"])
                conn.execute("UPDATE mr_run_candidates SET state='EVALUATED' WHERE owner=? AND id=?",
                             (owner, cand["id"]))
            else:
                status = "ERROR"
                error = str(item.get("error") or "SIM_ERROR")
                checks = [{"name": "SIM_ERROR", "result": "FAIL", "message": error}]
                digest = _hash([item.get("error"), cand["candidate_id"], round_no])
                conn.execute(
                    "UPDATE mr_run_candidates SET state='QUARANTINED',reasons_json=? WHERE owner=? AND id=?",
                    (json.dumps([error]), owner, cand["id"]),
                )
            conn.execute(
                """INSERT INTO mr_evaluations(owner,id,candidate_id,scope_id,trial_key,attempt_key,
                alpha_id,status,partition,metrics_json,checks_json,payload_hash,observed_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (owner, f"ev_{uuid4().hex[:12]}", cand["candidate_id"], cand["scope_id"],
                 f"r{round_no}", f"j{job_id[:8]}", metrics.get("alpha_id"), status,
                 "FINAL" if metrics else "UNKNOWN", json.dumps(metrics), json.dumps(checks), digest, now),
            )
            if cand["claim_id"]:
                self.ledger.record_result(cand["claim_id"], status, metrics.get("alpha_id"))
            used = summary["send_used"] + 1
            conn.execute("UPDATE mr_runs SET send_used=?,updated_at=? WHERE owner=? AND id=?",
                         (used, now, owner, summary["run_id"]))
            conn.execute(
                """UPDATE mr_rounds SET dispatched_count=dispatched_count+1,evaluated_count=evaluated_count+1,
                passed_count=passed_count+?,failed_count=failed_count+?,error_count=error_count+?
                WHERE owner=? AND id=?""",
                (status == "PASS", status == "FAIL", status == "ERROR", owner, round_id),
            )
        summary["send_used"] = used
        summary["count"] += 1
        summary[{"PASS": "passed", "FAIL": "failed", "ERROR": "errors"}[status]] += 1
        if metrics:
            summary["results"].append(metrics)

    def _finish_round(self, owner: str, round_id: str, state: str, summary: Row) -> None:
        run_id = summary["run_id"]
        now = _now()
        final = state
        if state == "FAILED" or (state == "COMPLETED" and (
            summary["send_cap"] is None or summary["send_used"] < summary["send_cap"]
        )):
            final = "PAUSED"
        summary["final_state"] = final
        payload = json.dumps(summary)
        with self.db.transaction() as conn:
            conn.execute("UPDATE mr_rounds SET state=?,summary_json=?,finished_at=? WHERE owner=? AND id=?",
                         (state, payload, now, owner, round_id))
            _, rev = self._bump(conn, run_id, state=final)
            conn.execute(
                """INSERT INTO mr_evidence(owner,id,run_id,kind,digest,payload_json,recorded_at)
                VALUES (?,?,?,'round_summary',?,?,?)""",
                (owner, f"evid_{uuid4().hex[:12]}", run_id, _hash(summary), payload, now),
            )
            self._log_tx(conn, owner, run_id, uuid4().hex, f"round_{state.lower()}", rev,
                         {"round_id": round_id}, summary, now)
