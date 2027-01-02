"""Simulation, cached ISO PnL, evidence refresh, and write-through account alpha sync."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import (
    FIRST_COMPLETED,
    CancelledError,
    ThreadPoolExecutor,
    as_completed,
    wait,
)
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from . import fastexpr
from .alpha_store import PASSED_GATE_SQL, STATUSES, AlphaStore, timestamp
from .alpha_store import extract_checks as _extract_checks
from .brain import BrainClient, SessionExpired, _retry, _sleep
from .catalog import CatalogService
from .db import QuantDB
from .jobs import JobRunner
from .rankings import RankingsService, _finite, _pnl_dates
from .trial_ledger import TrialLedger

_TERMINAL = {"PASS", "FAIL", "WARNING"}
_NON_QUALITY_FAIL_CHECKS = frozenset({
    "REGULAR_SUBMISSION", "SELF_CORRELATION", "PROD_CORRELATION", "POWER_POOL_CORRELATION",
})


def _parse_ts(raw: Any) -> float:
    if not raw:
        return time.time()
    try:
        return datetime.fromisoformat(str(raw)).timestamp()
    except ValueError:
        return time.time()


def _extract_expr(row: dict[str, Any]) -> str:
    def code(block: Any) -> str:
        if isinstance(block, dict):
            block = block.get("code") or block.get("expression") or block.get("formula")
        return block.strip() if isinstance(block, str) else ""

    selection, combo = code(row.get("selection")), code(row.get("combo"))
    if (selection and combo) or str(row.get("type") or "").upper() == "SUPER":
        return f"{selection} -> {combo}" if selection or combo else ""
    for key in ("regular", "combo", "super", "selection"):
        block = row.get(key)
        if isinstance(block, dict):
            val = block.get("code") or block.get("expression") or block.get("formula")
            if val:
                return str(val)
        elif isinstance(block, str) and block.strip():
            return block
    return str(row.get("expression") or row.get("code") or "")


def extract_check_summary(checks: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize BRAIN submission checks without changing the raw evidence."""

    def number(value: Any) -> float | None:
        return _finite(value) if isinstance(value, (int, float)) else None

    def entries(value: Any) -> list[dict[str, Any]]:
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    counts = dict.fromkeys(("FAIL", "ERROR", "PENDING", "WARNING", "PASS"), 0)
    themes = {}
    pyramids = []
    multipliers = []
    correlations: dict[str, float | None] = {"SELF_CORRELATION": None, "PROD_CORRELATION": None}
    for check in checks:
        if not isinstance(check, dict):
            continue
        result = str(check.get("result") or "").upper()
        name = str(check.get("name") or "")
        if result in counts:
            counts[result] += 1
        if name in correlations and result in _TERMINAL:
            value = number(check.get("value"))
            if value is not None and -1 <= value <= 1:
                correlations[name] = value
        if result != "PASS":
            continue
        if name == "MATCHES_THEMES":
            multiplier = number(check.get("multiplier"))
            for theme in entries(check.get("themes")):
                value = number(theme.get("multiplier"))
                if multiplier is None and value is not None and value > 0:
                    multipliers.append(value)
                key = theme.get("id") or theme.get("name")
                if key:
                    themes.setdefault(
                        str(key),
                        {"id": theme.get("id"), "name": theme.get("name"), "multiplier": value},
                    )
            if multiplier is not None and multiplier > 0:
                multipliers.append(multiplier)
        elif name == "MATCHES_PYRAMID":
            pyramids.extend(
                {"name": p.get("name"), "multiplier": number(p.get("multiplier"))}
                for p in entries(check.get("pyramids"))
            )
    return {
        **{f"n_{result.lower()}": count for result, count in counts.items()},
        "theme_multiplier": max(multipliers, default=None),
        "themes": list(themes.values()),
        "pyramids": pyramids,
        "check_self_corr": correlations["SELF_CORRELATION"],
        "check_prod_corr": correlations["PROD_CORRELATION"],
    }


def _check_telemetry(
    checks: list[dict[str, Any]],
    cs: dict[str, Any],
    self_val: float | None,
    prod_val: float | None,
    threshold: float,
) -> dict[str, Any]:
    all_checks_pass = (
        bool(checks)
        and all(str(c.get("result", "")).upper() in ("PASS", "WARNING") for c in checks)
        and cs["n_fail"] == cs["n_error"] == cs["n_pending"] == 0
        and self_val is not None
        and abs(self_val) < threshold
        and prod_val is not None
        and abs(prod_val) < threshold
    )
    return {
        "theme_multiplier": cs["theme_multiplier"],
        "themes": cs["themes"],
        "pyramids": cs["pyramids"],
        "n_fail": cs["n_fail"],
        "n_error": cs["n_error"],
        "n_pending": cs["n_pending"],
        "all_checks_pass": all_checks_pass,
    }


def _extract_metric(row: dict[str, Any], name: str) -> float | None:
    is_block = row.get("is") or row.get("inSample") or {}
    return _finite(is_block.get(name)) if isinstance(is_block, dict) else None


def _corr_focus(payload: dict[str, Any], min_key: str, max_key: str, negative: bool = False) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"min": None, "max": None, "focus": None}
    records = payload.get("records")
    schema = payload.get("schema") if isinstance(payload.get("schema"), dict) else {}
    props = schema.get("properties") if isinstance(schema.get("properties"), list) else []
    lo = _finite(payload.get(min_key) or payload.get("min"))
    hi = _finite(payload.get(max_key))
    if hi is None:
        hi = _finite(payload.get("max"))
    if records and props:
        names = [p.get("name", "") for p in props if isinstance(p, dict)]
        corr_idx = next((i for i, n in enumerate(names) if "corr" in n.lower()), None)
        if corr_idx is not None:
            vals = [
                v for r in records if isinstance(r, list) and corr_idx < len(r)
                if (v := _finite(r[corr_idx])) is not None
            ]
            if vals:
                lo, hi = min(vals), max(vals)
    focus = lo if negative else hi
    return {"min": lo, "max": hi, "focus": focus}


def _gate_verdict(sharpe: float | None, fitness: float | None, checks: list[dict[str, Any]]) -> tuple[int, int, list[str]]:
    failed = [
        str(c.get("name") or c.get("test") or "CHECK").upper()
        for c in checks
        if str(c.get("result") or c.get("status") or "").strip().upper() == "FAIL"
    ]
    by_name = {
        str(c.get("name") or c.get("test") or "").upper(): str(c.get("result") or c.get("status") or "").upper()
        for c in checks
    }
    explicit_pass = by_name.get("LOW_SHARPE") == "PASS" and by_name.get("LOW_FITNESS") == "PASS"
    metric_pass = _finite(sharpe) is not None and _finite(fitness) is not None and sharpe >= 1.58 and fitness >= 1.0
    reasons = list(failed)
    for check in checks:
        result = str(check.get("result") or check.get("status") or "").strip().upper()
        if result in {"PENDING", "ERROR"}:
            reasons.append(f"{check.get('name') or 'CHECK'}:{result}")
    passed = not reasons and (explicit_pass or metric_pass)
    if not passed and not reasons:
        if sharpe is None or sharpe < 1.58:
            reasons.append("LOW_SHARPE")
        if fitness is None or fitness < 1.0:
            reasons.append("LOW_FITNESS")
    return len(failed), int(passed), reasons


def _pp_corr_from_checks(checks: list[dict[str, Any]]) -> float | None:
    for c in checks:
        name = str(c.get("name") or c.get("test") or "").upper()
        status = str(c.get("result") or c.get("status") or "").upper()
        if "POWER" in name and "CORR" in name and status in _TERMINAL:
            val = _finite(c.get("value"))
            if val is not None and -1.0 <= val <= 1.0:
                return val
    return None


def _normalize_sim_settings(raw: dict[str, Any]) -> dict[str, Any]:
    universes = raw.get("universes")
    neuts = raw.get("neutralizations")
    universe = raw.get("universe") or (universes[0] if isinstance(universes, list) and universes else "TOP3000")
    neutral = raw.get("neutralization") or (neuts[0] if isinstance(neuts, list) and neuts else "SUBINDUSTRY")
    return {
        "instrumentType": str(raw.get("instrumentType") or raw.get("instrument") or "EQUITY").upper(),
        "region": str(raw.get("region") or "USA").upper(),
        "delay": int(raw.get("delay") if raw.get("delay") is not None else 1),
        "universe": str(universe).upper(),
        "neutralization": str(neutral).upper(),
        "decay": int(raw.get("decay") if raw.get("decay") is not None else 4),
        "truncation": float(raw.get("truncation") if raw.get("truncation") is not None else 0.08),
        "pasteurization": str(raw.get("pasteurization") or "ON").upper(),
        "unitHandling": str(raw.get("unitHandling") or raw.get("unit_handling") or "VERIFY").upper(),
        "nanHandling": str(raw.get("nanHandling") or raw.get("nan_handling") or "OFF").upper(),
        "maxTrade": str(raw.get("maxTrade") or raw.get("max_trade") or "OFF").upper(),
        "testPeriod": str(raw.get("testPeriod") or raw.get("test_period") or "P0Y0M0D"),
        "language": str(raw.get("language") or "FASTEXPR").upper(),
        "visualization": bool(raw.get("visualization", False)),
    }


def _row_to_result(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "record_id": row["id"],
        "alpha_id": row["alpha_id"],
        "expr": row["expression"],
        "expression": row["expression"],
        "region": row["region"],
        "delay": row["delay"],
        "universe": row["universe"],
        "neutralization": row["neutralization"],
        "sharpe": row["sharpe"],
        "fitness": row["fitness"],
        "turnover": row["turnover"],
        "margin": row["margin"],
        "returns": row["returns"],
        "drawdown": row["drawdown"],
        "self_corr": row["self_corr"],
        "prod_corr": row["prod_corr"],
        "powerpool_corr": row["powerpool_corr"],
        "tests_failed": row["tests_failed"],
        "passed": bool(row["passed_gate"]),
        "passed_gate": bool(row["passed_gate"]),
        "alpha_source": row["alpha_source"],
        "n_ops": row["n_ops"],
        "created_at": row["created_at"],
    }


class SimulationService:
    def __init__(
        self,
        db: QuantDB,
        brain: BrainClient,
        jobs: JobRunner,
        catalog: CatalogService,
        rankings: RankingsService,
    ):
        self.db = db
        self.brain = brain
        self.jobs = jobs
        self.catalog = catalog
        self.rankings = rankings
        self.ledger = TrialLedger(db)
        self._sync_lock = threading.Lock()

    def _owner(self) -> str:
        ident = self.brain.verified_identity()
        return str(ident.get("account") or "") if ident else ""

    def summary(self) -> dict[str, Any]:
        with self.db.connect() as conn:
            total = int(conn.execute("SELECT count(*) FROM sim_results").fetchone()[0] or 0)
            passed = int(
                conn.execute(f"SELECT count(*) FROM sim_results WHERE {PASSED_GATE_SQL}").fetchone()[0]
                or 0
            )
            by_region = [
                {"region": r[0], "count": int(r[1]), "passed": int(r[2] or 0)}
                for r in conn.execute(
                    f"SELECT region, count(*), sum(CASE WHEN {PASSED_GATE_SQL} THEN 1 ELSE 0 END) "
                    "FROM sim_results GROUP BY region ORDER BY region"
                )
            ]
            by_delay = [
                {"delay": r[0], "count": int(r[1])}
                for r in conn.execute(
                    "SELECT delay, count(*) FROM sim_results GROUP BY delay ORDER BY delay"
                )
            ]
            best = [
                dict(r)
                for r in conn.execute(
                    "SELECT alpha_id, expression AS expr, sharpe, fitness, region, delay "
                    f"FROM sim_results WHERE {PASSED_GATE_SQL} ORDER BY fitness DESC LIMIT 8"
                )
            ]
        return {
            "total": total,
            "passed": passed,
            "success_rate": round(passed / total, 3) if total else 0.0,
            "by_region": by_region,
            "by_delay": by_delay,
            "best": best,
            "funnel": {
                "simulated": total,
                "useful": passed,
                **self.catalog.health(),
            },
        }

    def list_results(self, limit: int = 300, owner: str | None = None) -> dict[str, Any]:
        limit = max(1, min(int(limit), 10000))
        cond = "WHERE alpha_owner = ?" if owner else ""
        args: tuple[Any, ...] = (owner,) if owner else ()
        with self.db.connect() as conn:
            total = int(conn.execute(f"SELECT count(*) FROM sim_results {cond}", args).fetchone()[0] or 0)
            rows = conn.execute(
                f"SELECT id, created_at, alpha_id, expression, region, delay, universe, neutralization, "
                f"sharpe, fitness, turnover, returns, margin, drawdown, self_corr, prod_corr, "
                f"powerpool_corr, tests_failed, passed_gate, alpha_source, n_ops "
                f"FROM sim_results {cond} ORDER BY created_at DESC, id DESC LIMIT ?",
                (*args, limit),
            )
            results = [_row_to_result(dict(r)) for r in rows]
        return {"results": results, "total": total}

    def passed_alpha_ids(self, limit: int = 40, owner: str | None = None) -> list[str]:
        cond = "AND alpha_owner = ?" if owner else ""
        args: tuple[Any, ...] = (owner, max(1, min(limit, 500))) if owner else (max(1, min(limit, 500)),)
        with self.db.connect() as conn:
            return [
                str(r[0])
                for r in conn.execute(
                    f"SELECT alpha_id FROM sim_results WHERE {PASSED_GATE_SQL} {cond} "
                    "ORDER BY fitness DESC, created_at DESC LIMIT ?",
                    args,
                )
                if r[0]
            ]

    def _upsert_alpha(
        self, raw: dict[str, Any], owner: str, *, preserve_evidence: bool = True, source="simulation"
    ) -> tuple[bool, bool, dict[str, Any]]:
        """Persist a finished alpha payload into sim_results. Returns (inserted, passed, summary)."""
        alpha_id = str(raw.get("id") or raw.get("alpha_id") or "").strip()
        expr = _extract_expr(raw)
        if not alpha_id or not expr:
            return False, False, {}
        s_raw = raw.get("settings") if isinstance(raw.get("settings"), dict) else {}
        region = str(s_raw.get("region") or "").upper()
        delay = int(s_raw.get("delay") if s_raw.get("delay") is not None else 1)
        universe = str(s_raw.get("universe") or "").upper()
        neutral = str(s_raw.get("neutralization") or "SUBINDUSTRY").upper()
        sharpe = _extract_metric(raw, "sharpe")
        fitness = _extract_metric(raw, "fitness")
        turnover = _extract_metric(raw, "turnover")
        returns = _extract_metric(raw, "returns")
        margin = _extract_metric(raw, "margin")
        drawdown = _extract_metric(raw, "drawdown")
        checks = _extract_checks(raw)
        tests_failed, passed_gate, reasons = _gate_verdict(sharpe, fitness, checks)
        pp_corr = _pp_corr_from_checks(checks)
        budget = self.catalog.expression_budget(expr, region=region or None, delay=delay)
        n_ops = int(budget.get("n_ops") or 0)
        is_super = fastexpr.is_super_expression(expr, raw.get("type") or "")
        alpha_source = "super" if is_super else "simulation"
        test_period = str(s_raw.get("testPeriod") or "P0Y0M0D") if is_super else "P0Y0M0D"
        created_ts = _parse_ts(raw.get("dateCreated") or raw.get("createdAt"))
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT id, powerpool_corr FROM sim_results WHERE alpha_id = ? AND alpha_owner = ? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (alpha_id, owner),
            ).fetchone()
            if existing:
                new_pp = existing[1] if (preserve_evidence and existing[1] is not None) else pp_corr
                conn.execute(
                    """UPDATE sim_results SET expression=?, region=?, delay=?, universe=?,
                    neutralization=?, sharpe=?, fitness=?, turnover=?, returns=?, margin=?,
                    drawdown=?, powerpool_corr=?, tests_failed=?, passed_gate=?, gate_reasons=?,
                    n_ops=?, alpha_source=? WHERE id=?""",
                    (
                        expr, region, delay, universe, neutral, sharpe, fitness, turnover,
                        returns, margin, drawdown, new_pp, tests_failed, passed_gate,
                        json.dumps(reasons), n_ops, alpha_source, existing[0],
                    ),
                )
                inserted = False
            else:
                evidence = json.dumps({"submission_tests": checks}) if checks else "{}"
                conn.execute(
                    """INSERT INTO sim_results(created_at, alpha_id, expression, region, delay,
                    universe, neutralization, sharpe, fitness, turnover, returns, margin, drawdown,
                    powerpool_corr, tests_failed, passed_gate, gate_reasons, n_ops, tagged,
                    test_period, inversion_candidate, evidence_json, metrics_json, transfer_study_id,
                    alpha_owner, alpha_source, configuration_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'',?,0,?,'{}',0,?,?,?)""",
                    (
                        created_ts, alpha_id, expr, region, delay, universe, neutral, sharpe,
                        fitness, turnover, returns, margin, drawdown, pp_corr, tests_failed,
                        passed_gate, json.dumps(reasons), n_ops, test_period, evidence, owner, alpha_source,
                        json.dumps(s_raw),
                    ),
                )
                inserted = True
            AlphaStore(conn).upsert(owner, {"status": "UNSUBMITTED", **raw}, source=source)

        bps = round(margin * 10000.0, 2) if margin is not None else None
        summary = {
            "alpha_id": alpha_id,
            "expression": expr,
            "region": region,
            "delay": delay,
            "sharpe": sharpe,
            "fitness": fitness,
            "turnover": turnover,
            "margin_bps": bps,
            "passed": bool(passed_gate),
            "tests_failed": tests_failed,
            "operators_pp": budget.get("operators_pp"),
            "pp_budget_ok": budget.get("pp_budget_ok"),
        }
        return inserted, bool(passed_gate), summary

    def quick_simulate(
        self, expressions: list[str], settings: dict[str, Any], owner: str | None = None,
        *, batch_size: int | None = None, concurrency: int | None = None, allow_duplicates: bool = False,
    ) -> dict[str, Any]:
        cleaned = [str(e).strip() for e in expressions if str(e).strip()]
        if not cleaned or len(cleaned) > 200:
            raise ValueError("Provide 1 to 200 expressions.")
        verdicts = self.catalog.validate_expressions(cleaned)["results"]
        bad = [v for v in verdicts if not v.get("ok")]
        if bad:
            raise ValueError(f"Invalid FastExpr: {bad[0].get('expr')}")
        norm = _normalize_sim_settings(settings)
        acct = owner if owner is not None else self._owner()

        def task(progress, should_cancel):
            result = self._dispatch([(norm, cleaned)], acct, progress, should_cancel,
                                    batch_size, concurrency, allow_duplicates)
            return {**result, "settings": norm}

        return {"job_id": self.jobs.submit("quick-simulate", task)}

    def batch_simulate(self, payload: dict[str, Any], owner: str | None = None,
                       *, allow_duplicates: bool = False) -> dict[str, Any]:
        batches = payload.get("batches") or []
        if not isinstance(batches, list) or not batches:
            raise ValueError("No simulation batches provided.")
        acct = owner if owner is not None else self._owner()

        def task(progress, should_cancel):
            groups = [
                (_normalize_sim_settings(b.get("settings") or {}), b["expressions"])
                for b in batches
                if isinstance(b, dict) and isinstance(b.get("expressions"), list)
                and b["expressions"] and isinstance(b.get("settings") or {}, dict)
            ]
            return self._dispatch(groups, acct, progress, should_cancel, payload.get("batch_size"),
                                  payload.get("concurrency"), allow_duplicates or payload.get("allow_duplicates") is True)

        return {"job_id": self.jobs.submit("batch-queue", task)}

    def _dispatch(self, groups, owner, progress, should_cancel, batch_size, concurrency, allow_duplicates):
        dispatch, cached, results = [], [], []
        claims = {}
        self.ledger.seed_from_history(owner or "local")
        with self.db.transaction():
            for settings, expressions in groups:
                fresh = []
                for expr in (str(e).strip() for e in expressions):
                    if not expr:
                        continue
                    claimed, row = self.ledger.claim(owner, "REGULAR", expr, settings)
                    if claimed:
                        claims[len(dispatch), expr] = row["id"]
                    elif not allow_duplicates:
                        cached.append(row)
                        continue
                    fresh.append(expr)
                if fresh:
                    dispatch.append((settings, fresh))

        def settle(result, done, total):
            claim_id = claims.get((result["group_index"], result["expression"]))
            with self.db.transaction():
                status = "ERROR"
                if result["ok"]:
                    _, passed, item = self._upsert_alpha(result["raw"], owner)
                    if item:
                        results.append(item)
                        status = "PASS" if passed else "FAIL"
                if claim_id:
                    self.ledger.record_result(claim_id, status, result.get("alpha_id"))
            progress(done=done, total=total, message=f"Simulated {done}/{total}")

        if dispatch:
            with self.ledger.dispatch(claims) as posting:
                items = self.brain.simulate_groups_detailed(
                    dispatch, batch_size=batch_size, concurrency=concurrency,
                    on_item=settle, on_post=posting, should_cancel=should_cancel,
                )
            if any(not result["ok"] for result in items):
                raise RuntimeError("BRAIN simulation failed")
        return {"results": results, "count": len(results), "cached": cached,
                "skipped_duplicates": len(cached)}

    def alpha_pnl(
        self,
        alpha_id: str,
        refresh: bool = False,
        owner: str | None = None,
        *,
        should_cancel: Callable[[], bool] | None = None,
        _write_lock: threading.Lock | None = None,
    ) -> dict[str, Any]:
        acct = owner if owner is not None else self._owner()
        cond = "alpha_id = ? AND alpha_owner = ?" if acct else "alpha_id = ?"
        args: tuple[Any, ...] = (alpha_id, acct) if acct else (alpha_id,)
        with self.db.connect() as conn:
            row = conn.execute(
                f"SELECT id, evidence_json FROM sim_results WHERE {cond} "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                args,
            ).fetchone()
            evidence = json.loads(row[1] or "{}") if row and row[1] else {}
            cached = evidence.get("pnl_cache") if isinstance(evidence, dict) else None
            if cached and not refresh:
                pts = (cached.get("pnl") or {}).get("points") or []
                return {**cached, "source": "local", "dates_valid": bool(_pnl_dates(pts))}

        pnl = self.brain.get_alpha_pnl(alpha_id, should_cancel=should_cancel)
        yearly_raw = self.brain.get_alpha_yearly(alpha_id, should_cancel=should_cancel)
        yearly: list[dict[str, Any]] = []
        records = yearly_raw.get("records") if isinstance(yearly_raw, dict) else None
        props = (yearly_raw.get("schema") or {}).get("properties") if isinstance(yearly_raw, dict) else None
        if isinstance(records, list) and isinstance(props, list):
            cols = [p.get("name") for p in props if isinstance(p, dict)]
            for r in records:
                if isinstance(r, list):
                    yearly.append({cols[i]: r[i] for i in range(min(len(cols), len(r)))})
        payload = {"pnl": pnl, "yearly": yearly}
        fresh_pts = pnl.get("points") or []
        if row:
            with (_write_lock or nullcontext()), self.db.connect() as conn:
                if should_cancel and should_cancel():
                    raise CancelledError()
                cur = conn.execute("SELECT evidence_json FROM sim_results WHERE id = ?", (row[0],)).fetchone()
                if cur:
                    ev = json.loads(cur[0] or "{}")
                    prev = ev.get("pnl_cache") if isinstance(ev.get("pnl_cache"), dict) else {}
                    if not fresh_pts and (prev.get("pnl") or {}).get("points"):
                        payload["pnl"] = prev["pnl"]
                    if not yearly and prev.get("yearly"):
                        payload["yearly"] = prev["yearly"]
                    ev["pnl_cache"] = payload
                    conn.execute("UPDATE sim_results SET evidence_json = ? WHERE id = ?", (json.dumps(ev), row[0]))
        return {
            **payload,
            "source": "brain",
            "dates_valid": bool(_pnl_dates((payload.get("pnl") or {}).get("points") or [])),
        }

    def evidence_check(
        self,
        alpha_ids: list[str],
        threshold: float = 0.7,
        include_pnl: bool = False,
        progress=None,
        should_cancel=None,
        *,
        concurrency: int = 2,
        corr_concurrency: int = 1,
        corr_timeout: float = 360.0,
        fail_fast: bool = False,
        skip_checks: bool = False,
    ) -> dict[str, Any]:
        ids = list(dict.fromkeys(str(a).strip() for a in alpha_ids if str(a).strip()))
        owner = self._owner()
        write_lock = threading.Lock()
        progress_lock = threading.Lock()
        corr_sem = threading.Semaphore(max(1, corr_concurrency))
        stop = threading.Event()
        fetches = {
            "self_corr": self.brain.get_self_corr,
            "prod_corr": self.brain.get_prod_corr,
            "submission_checks": self.brain.get_submission_checks,
        }
        if skip_checks:
            initial_fetches = {} if fail_fast else {
                "self_corr": fetches["self_corr"],
                "prod_corr": fetches["prod_corr"],
            }
        else:
            initial_fetches = (
                {"submission_checks": fetches["submission_checks"]} if fail_fast else fetches
            )

        def cancelled() -> bool:
            return stop.is_set() or (should_cancel is not None and should_cancel())

        def run_corr(fetch, aid: str):
            # A skipped sibling must not mask the original in-flight cancellation
            # or auth exception. Cancellation is checked again before any write.
            while not corr_sem.acquire(timeout=0.25):
                if cancelled():
                    return {}
            try:
                if cancelled():
                    return {}
                return fetch(aid, should_cancel=cancelled, max_wait=corr_timeout)
            finally:
                corr_sem.release()

        def check_alpha(aid: str) -> dict[str, Any] | None:
            if cancelled():
                return None
            errors = {}
            fetched = {}
            pool = ThreadPoolExecutor(max_workers=max(1, len(initial_fetches) + bool(include_pnl)))
            try:
                futures = {
                    pool.submit(
                        (lambda f=fetch: run_corr(f, aid))
                        if step in ("self_corr", "prod_corr")
                        else (lambda f=fetch: f(aid, should_cancel=cancelled, max_wait=corr_timeout))
                    ): step
                    for step, fetch in initial_fetches.items()
                }
                if include_pnl:
                    futures[pool.submit(
                        self.alpha_pnl, aid, refresh=True, owner=owner,
                        should_cancel=cancelled, _write_lock=write_lock,
                    )] = "pnl"
                for future in as_completed(futures):
                    step = futures[future]
                    try:
                        value = future.result()
                        if step != "pnl":
                            fetched[step] = value
                    except (SessionExpired, CancelledError):
                        raise
                    except Exception as exc:  # noqa: BLE001 - isolate endpoint failures
                        if step == "pnl":
                            logging.getLogger(__name__).debug("PnL refresh failed for %s: %s", aid, exc)
                        else:
                            errors[step] = f"{step}: {type(exc).__name__}: {exc}"
            finally:
                # In-flight polls observe the stop event after a fatal error reaches the caller.
                pool.shutdown(wait=False, cancel_futures=True)

            checks_raw = fetched.get("submission_checks", {})
            checks = _extract_checks(checks_raw) if isinstance(checks_raw, dict) else []
            cs = extract_check_summary(checks)

            def fetch_corr(step: str) -> None:
                try:
                    fetched[step] = run_corr(fetches[step], aid)
                except (SessionExpired, CancelledError):
                    raise
                except Exception as exc:  # noqa: BLE001 - isolate endpoint failures
                    errors[step] = f"{step}: {type(exc).__name__}: {exc}"

            skipped = ["submission_checks"] if skip_checks else []
            if fail_fast:
                if "submission_checks" in fetched and any(
                    c.get("result") in ("FAIL", "ERROR") and c.get("name") not in _NON_QUALITY_FAIL_CHECKS
                    for c in checks
                ):
                    skipped.extend(("self_corr", "prod_corr"))
                elif not skip_checks and cs["check_self_corr"] is not None:
                    skipped.append("self_corr")
                else:
                    fetch_corr("self_corr")

            self_d = _corr_focus(fetched.get("self_corr", {}), "alpha_min_self_corr", "alpha_max_self_corr")
            self_val = self_d["focus"]
            if self_val is None and not skip_checks:
                self_val = cs["check_self_corr"]
            if fail_fast and "prod_corr" not in skipped:
                if (self_val is not None and abs(self_val) >= threshold) or (
                    not skip_checks and cs["check_prod_corr"] is not None
                ):
                    skipped.append("prod_corr")
                else:
                    fetch_corr("prod_corr")

            prod_d = _corr_focus(fetched.get("prod_corr", {}), "alpha_min_prod_corr", "alpha_max_prod_corr")
            prod_val = prod_d["focus"]
            if prod_val is None and not skip_checks:
                prod_val = cs["check_prod_corr"]
            with write_lock, self.db.connect() as conn:
                if cancelled():
                    raise CancelledError()
                row = conn.execute(
                    "SELECT id, evidence_json, self_corr, prod_corr, powerpool_corr, expression, region, delay, "
                    "universe, neutralization, sharpe, fitness, created_at FROM sim_results "
                    "WHERE alpha_id=? AND alpha_owner=? ORDER BY created_at DESC, id DESC LIMIT 1",
                    (aid, owner),
                ).fetchone()
                ev = json.loads(row[1] or "{}") if row and (fetched or skip_checks) else {}
                if skip_checks:
                    saved_checks = ev.get("submission_tests")
                    if isinstance(saved_checks, list):
                        checks = [c for c in saved_checks if isinstance(c, dict)]
                        cs = extract_check_summary(checks)
                pp_val = _pp_corr_from_checks(checks)
                telemetry = _check_telemetry(checks, cs, self_val, prod_val, threshold)
                if row and fetched:
                    ev.update(alpha_id=aid, threshold=threshold)
                    stored_self = self_val
                    stored_prod = prod_val
                    if "self_corr" in fetched:
                        ev["self"] = self_d
                    elif row[2] is not None:
                        stored_self = row[2]
                    if "prod_corr" in fetched:
                        ev["production"] = prod_d
                    elif row[3] is not None:
                        stored_prod = row[3]
                    checks_fetched = "submission_checks" in fetched and bool(checks)
                    if checks_fetched:
                        ev.update(submission_tests=checks, check_summary=cs, evidence_at=time.time(), **telemetry)
                    conn.execute(
                        "UPDATE sim_results SET self_corr=?, prod_corr=?, powerpool_corr=?, "
                        "evidence_json=? WHERE id=?",
                        (
                            stored_self if stored_self is not None else row[2],
                            stored_prod if stored_prod is not None else row[3],
                            pp_val if checks_fetched and pp_val is not None else row[4],
                            json.dumps(ev),
                            row[0],
                        ),
                    )
                if fetched:
                    data = {"id": aid, "self_corr": self_val, "prod_corr": prod_val, "powerpool_corr": pp_val}
                    if "submission_checks" in fetched:
                        data["checks"] = checks
                    if row:
                        data.update({k: row[k] for k in ("expression", "region", "delay", "universe",
                                                        "neutralization", "sharpe", "fitness", "created_at")})
                    store = AlphaStore(conn)
                    store.upsert(owner, data, official=True, source="evidence")
                    if telemetry["all_checks_pass"]:
                        telemetry["all_checks_pass"] = store.dossier(owner, aid)["all_checks_pass"]
            result = {
                "alpha_id": aid,
                "self": self_d,
                "production": prod_d,
                "submission_tests": checks,
                "self_corr": self_val,
                "prod_corr": prod_val,
                **telemetry,
            }
            if skipped:
                result["skipped"] = skipped
            if errors:
                result["error"] = "; ".join(errors[step] for step in fetches if step in errors)
            return result

        workers = max(1, min(concurrency, len(ids)))
        pool = ThreadPoolExecutor(max_workers=workers)
        remaining = iter(ids)
        pending = {}
        completed = {}
        done = 0
        try:
            if progress and ids and not cancelled():
                progress(done=done, total=len(ids), message=f"evidence 1/{len(ids)} · {ids[0]}")
            while True:
                while len(pending) < workers and not cancelled():
                    aid = next(remaining, None)
                    if aid is None:
                        break
                    pending[pool.submit(check_alpha, aid)] = aid
                if not pending:
                    break
                finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in finished:
                    aid = pending.pop(future)
                    try:
                        result = future.result()
                    except (SessionExpired, CancelledError):
                        raise
                    except Exception as exc:  # noqa: BLE001 - isolate alpha failures
                        result = {"alpha_id": aid, "error": f"evidence: {type(exc).__name__}: {exc}"}
                    if result is not None:
                        completed[aid] = result
                        with progress_lock:
                            done += 1
                            if progress:
                                progress(done=done, total=len(ids), message=f"evidence {done}/{len(ids)} · {aid}")
        finally:
            stop.set()
            pool.shutdown(wait=False, cancel_futures=True)

        out = [completed[aid] for aid in ids if aid in completed]
        return {"results": out, "count": len(out), "threshold": threshold}

    def prod_corr_check(
        self,
        alpha_ids: list[str],
        threshold: float = 0.7,
        progress=None,
        should_cancel=None,
        corr_timeout: float = 360.0,
    ) -> dict[str, Any]:
        ids = list(dict.fromkeys(str(a).strip() for a in alpha_ids if str(a).strip()))
        owner = self._owner()
        results = []
        for idx, aid in enumerate(ids):
            if should_cancel and should_cancel():
                break
            if progress:
                progress(done=idx, total=len(ids), message=f"prod-corr {idx + 1}/{len(ids)} · {aid}")
            payload = self.brain.get_prod_corr(aid, should_cancel=should_cancel, max_wait=corr_timeout)
            dist = _corr_focus(payload, "alpha_min_prod_corr", "alpha_max_prod_corr")
            val = dist["focus"]
            ok = val is not None and abs(val) < threshold
            if val is not None:
                with self.db.connect() as conn:
                    row = conn.execute(
                        "SELECT id FROM sim_results WHERE alpha_id=? AND alpha_owner=? "
                        "ORDER BY created_at DESC LIMIT 1", (aid, owner)
                    ).fetchone()
                    if row:
                        conn.execute("UPDATE sim_results SET prod_corr = ? WHERE id = ?", (val, row[0]))
                    store = AlphaStore(conn)
                    store.upsert(owner, {"id": aid, "prod_corr": val}, source="prod_corr", official=True)
                    detail = store.dossier(owner, aid)
                    ok = ok and detail["all_checks_pass"] and abs(detail["self_corr"]) < threshold
            results.append({"alpha_id": aid, "value": val, "submittable": ok, "threshold": threshold})
        sub = [r["alpha_id"] for r in results if r["submittable"]]
        return {"threshold": threshold, "results": results, "submittable": sub, "n_submittable": len(sub)}

    def sync_unsubmitted_alphas(
        self,
        *,
        region: str | None = None,
        delay: int | None = None,
        days: int = 90,
        limit: int = 500,
        passed_only: bool = True,
        progress=None,
        should_cancel=None,
    ) -> dict[str, Any]:
        days = max(1, min(int(days), 3650))
        limit = max(1, min(int(limit), 1000))
        region = region.strip().upper() if region else None
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        owner = self._owner()
        fetched = inserted = updated = skipped = passed_synced = offset = 0
        while fetched < limit and not (should_cancel and should_cancel()):
            page = self.brain.list_user_alphas(
                status="UNSUBMITTED",
                region=region,
                delay=delay,
                cutoff_iso=cutoff,
                offset=offset,
                limit=min(50, limit - fetched),
            )
            items = page.get("results") if isinstance(page, dict) else []
            if not isinstance(items, list) or not items:
                break
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                fetched += 1
                sharpe = _extract_metric(raw, "sharpe")
                fitness = _extract_metric(raw, "fitness")
                checks = _extract_checks(raw)
                _, is_pass, _ = _gate_verdict(sharpe, fitness, checks)
                if (passed_only and not is_pass) or not _extract_expr(raw):
                    if raw.get("id"):
                        AlphaStore(self.db).upsert(owner, {"status": "UNSUBMITTED", **raw}, source="sync_unsubmitted")
                    skipped += 1
                    continue
                was_inserted, did_pass, info = self._upsert_alpha(raw, owner, source="sync_unsubmitted")
                if not info:
                    skipped += 1
                    continue
                inserted += int(was_inserted)
                updated += int(not was_inserted)
                passed_synced += int(did_pass)
            if progress:
                progress(done=fetched, total=limit, message=f"Synced {fetched} unsubmitted alpha(s)")
            offset += len(items)
            if len(items) < 50 or offset >= int(page.get("count") or 0):
                break
        return {
            "fetched": fetched,
            "inserted": inserted,
            "updated": updated,
            "skipped": skipped,
            "passed_synced": passed_synced,
            "region": region,
            "delay": delay,
            "days": days,
            "cancelled": bool(should_cancel and should_cancel()),
        }

    def sync_submitted_alphas(self, progress=None, should_cancel=None) -> dict[str, Any]:
        fetched = offset = 0
        owner = self._owner()
        now = time.time()
        while not (should_cancel and should_cancel()):
            page = self.brain.list_user_alphas(status="ACTIVE", offset=offset, limit=50)
            items = page.get("results") if isinstance(page, dict) else []
            if not isinstance(items, list) or not items:
                break
            with self.db.connect() as conn:
                for raw in items:
                    aid = str(raw.get("id") or "")
                    if not aid:
                        continue
                    AlphaStore(conn).upsert(owner, {"status": "ACTIVE", **raw}, source="sync_submitted")
                    expr = _extract_expr(raw)
                    s_raw = raw.get("settings") or {}
                    metrics = {
                        k: _extract_metric(raw, k)
                        for k in ("sharpe", "fitness", "turnover", "returns", "margin", "drawdown")
                    }
                    conn.execute(
                        """INSERT OR REPLACE INTO account_alpha_snapshots(
                        alpha_id, created_at, fetched_at, status, region, delay, universe,
                        expression, operators_json, fields_json, datasets_json, metrics_json, payload_json)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            aid, _parse_ts(raw.get("dateCreated")), now,
                            str(raw.get("status") or "ACTIVE"), str(s_raw.get("region") or ""),
                            int(s_raw["delay"] if s_raw.get("delay") is not None else 1), str(s_raw.get("universe") or ""),
                            expr, "[]", "[]", "[]", json.dumps(metrics), json.dumps(raw),
                        ),
                    )
                    fetched += 1
            if progress:
                progress(done=fetched, total=int(page.get("count") or fetched), message=f"Synced {fetched} submitted")
            offset += len(items)
            if len(items) < 50 or offset >= int(page.get("count") or 0):
                break
        return {"fetched": fetched, "cancelled": bool(should_cancel and should_cancel())}

    def sync_incremental(self, *, statuses=STATUSES, page_size=50, overlap=3600,
                         progress=None, should_cancel=None, expected_owner=None):
        """Keep the date window fixed until its last page commits, even across auth renewal."""
        owner = self._owner()
        if not owner or (expected_owner and owner != expected_owner):
            raise SessionExpired("BRAIN session required")
        if not self._sync_lock.acquire(blocking=False):
            raise ValueError("Incremental sync already running")
        try:
            return self._sync_pages(owner, statuses, max(1, min(50, page_size)), max(0, overlap),
                                    progress, should_cancel)
        finally:
            self._sync_lock.release()

    def _sync_pages(self, owner, statuses, size, overlap, progress, should_cancel):
        seen, unsupported = set(), []
        def result(cancelled=False):
            return {"count": len(seen), "unsupported": unsupported, "cancelled": cancelled}

        def error(status, message):
            with self.db.connect() as conn:
                conn.execute("INSERT INTO alpha_sync_state(owner,status_filter,last_error) VALUES (?,?,?) "
                             "ON CONFLICT(owner,status_filter) DO UPDATE SET last_error=excluded.last_error",
                             (owner, status, message))

        for status in dict.fromkeys(statuses):
            if status not in STATUSES:
                raise ValueError("Unsupported alpha status")
            with self.db.connect() as conn:
                state = dict(conn.execute("SELECT * FROM alpha_sync_state WHERE owner=? AND status_filter=?",
                                          (owner, status)).fetchone() or {})
            cursor = json.loads(state.get("cursor") or "{}")
            offset = cursor.get("offset", 0)
            watermark = state.get("watermark_ts") or 0
            peak = cursor.get("peak", watermark)
            cutoff = datetime.fromtimestamp(watermark - overlap, UTC).isoformat() if watermark else None
            synced = state["synced_count"] if offset else 0
            # The initial listing already covers all ages. On later syncs rotate
            # through one additional page per submitted status, newest submissions first.
            transition = False
            by_submission = False
            transition_offset = cursor.get("transition_offset", 0)
            retries = 0
            while True:
                if should_cancel and should_cancel():
                    return result(True)
                try:
                    if self._owner() != owner:
                        raise SessionExpired("BRAIN account changed")
                    page = self.brain.list_user_alphas(
                        status=status, cutoff_iso=None if transition else cutoff,
                        offset=offset, limit=size, by_submission=by_submission,
                    )
                    if self._owner() != owner:
                        raise SessionExpired("BRAIN account changed")
                except SessionExpired:
                    error(status, "WAITING_AUTH")
                    raise
                except httpx.HTTPStatusError as exc:
                    code = exc.response.status_code
                    if code in (400, 422):
                        if by_submission:
                            # Some statuses only support creation order.
                            by_submission = False
                            continue
                        unsupported.append(status)
                        error(status, f"Unsupported filter ({code})")
                        break
                    if code == 429 and retries < 3:
                        retries += 1
                        try:
                            _sleep(_retry(exc.response) or 2 ** (retries - 1), should_cancel)
                        except CancelledError:
                            return result(True)
                        continue
                    error(status, f"HTTP {code}")
                    raise
                retries = 0
                items = page.get("results")
                if not isinstance(items, list):
                    raise TypeError("Invalid alpha page")
                if should_cancel and should_cancel():
                    return result(True)
                total = page.get("count")
                offset += len(items)
                done = not items or (offset >= int(total) if total is not None else len(items) < size)
                with self.db.transaction() as conn:
                    store = AlphaStore(conn)
                    for raw in items:
                        aid = store.upsert(owner, {"status": status, **raw}, source="incremental")
                        if not transition:
                            peak = max(peak, timestamp(raw.get("dateCreated") or raw.get("createdAt")) or 0)
                        if (status, aid) not in seen:
                            seen.add((status, aid))
                            synced += 1
                    if transition:
                        transition_offset = 0 if done else offset
                    cursor = {"transition_offset": transition_offset} if transition_offset else {}
                    if not transition and not done:
                        cursor.update(offset=offset, peak=peak)
                    conn.execute(
                        "INSERT OR REPLACE INTO alpha_sync_state(owner,status_filter,cursor,watermark_ts,"
                        "last_sync_at,last_error,synced_count) VALUES (?,?,?,?,?,NULL,?)",
                        (owner, status, json.dumps(cursor) if cursor else None,
                         peak if done or transition else watermark, time.time(), synced))
                if transition:
                    break
                if progress:
                    progress(done=offset, total=int(total or offset), message=f"{status} · {offset} scanned")
                if done:
                    if not cutoff or status == "UNSUBMITTED":
                        break
                    transition = by_submission = True
                    offset = transition_offset
        return result()

    def my_alphas_report(self) -> dict[str, Any]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT alpha_id, created_at, fetched_at, status, region, delay, universe, "
                "expression, metrics_json FROM account_alpha_snapshots ORDER BY created_at DESC"
            ).fetchall()
        alphas = [
            {
                "id": r[0],
                "created_at": r[1],
                "fetched_at": r[2],
                "status": r[3],
                "region": r[4],
                "delay": r[5],
                "universe": r[6],
                "expression": r[7],
                "metrics": json.loads(r[8] or "{}"),
            }
            for r in rows
        ]
        return {"alphas": alphas, "count": len(alphas)}

    def clear_results(self) -> dict[str, int]:
        with self.db.connect() as conn:
            n = conn.execute("DELETE FROM sim_results").rowcount
        return {"deleted": int(n or 0)}

    def prune_bad_results(self, min_sharpe: float = 0.5, min_fitness: float = 0.5) -> dict[str, Any]:
        if not (math.isfinite(min_sharpe) and math.isfinite(min_fitness)):
            raise ValueError("Invalid thresholds")
        with self.db.connect() as conn:
            n = conn.execute(
                "DELETE FROM sim_results WHERE coalesce(sharpe,0) < ? AND coalesce(sharpe,0) > -? "
                "AND coalesce(fitness,0) < ? AND coalesce(fitness,0) > -?",
                (min_sharpe, min_sharpe, min_fitness, min_fitness),
            ).rowcount
        return {"deleted": int(n or 0), "min_sharpe": min_sharpe, "min_fitness": min_fitness}
