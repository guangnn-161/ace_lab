"""Read-only H-Score ranking, executive telemetry, dossiers, and local PnL correlation."""

from __future__ import annotations

import json
import math
import re
import time
from collections import defaultdict
from datetime import datetime
from typing import Any

from ..governance.auto_approve import zero_auto_submit
from . import fastexpr
from .alpha_store import DEFAULT_TTL, PASSED_GATE_SQL, AlphaStore
from .catalog import CatalogService
from .db import QuantDB

DEFAULT_PRESET = "h_margin_turn"
PRESETS: dict[str, dict[str, float]] = {
    "h_margin_turn": {
        "margin": 0.30,
        "turnover": 0.30,
        "quality": 0.20,
        "parsimony": 0.10,
        "readiness": 0.10,
    },
    "power_pool": {
        "margin": 0.25,
        "turnover": 0.25,
        "quality": 0.20,
        "parsimony": 0.15,
        "readiness": 0.15,
    },
    "balanced": {
        "quality": 0.35,
        "margin": 0.20,
        "turnover": 0.20,
        "parsimony": 0.15,
        "readiness": 0.10,
    },
    "submit_ready": {
        "readiness": 0.30,
        "margin": 0.25,
        "turnover": 0.25,
        "quality": 0.15,
        "parsimony": 0.05,
    },
}
TRACKS = ("POWER_POOL", "REGULAR", "ATOM", "SUPER", "ALL")
READINESS = {"READY": 100.0, "NEEDS_CORR": 55.0, "CONFLICT": 0.0}
PP_MIN_SHARPE = 1.0
PP_MAX_PP_CORR = 0.50
REGULAR_MAX_CORR = 0.70
VARIANT_KEYS = (
    "alpha_id",
    "h_score",
    "grade",
    "readiness",
    "sharpe",
    "fitness",
    "turnover",
    "margin_bps",
    "expression",
)
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _finite(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    return num if math.isfinite(num) else None


def _scalar(val: Any) -> Any:
    if isinstance(val, (int, float)):
        return _finite(val)
    return val if isinstance(val, (str, bool)) or val is None else str(val)


def _cached_evidence(raw: str | None) -> tuple[dict, dict, dict, list[dict]]:
    try:
        evidence = json.loads(raw or "{}") if raw else {}
    except (ValueError, TypeError):
        evidence = {}
    if not isinstance(evidence, dict):
        evidence = {}
    cache = evidence.get("pnl_cache")
    cache = cache if isinstance(cache, dict) else {}
    pnl = cache.get("pnl")
    pnl = pnl if isinstance(pnl, dict) else {}
    points = pnl.get("points")
    points = [p for p in points if isinstance(p, dict)] if isinstance(points, list) else []
    return evidence, cache, pnl, points


def _pnl_dates(points: list[dict]) -> list[str]:
    if not points:
        return []
    out: list[str] = []
    for point in points:
        raw_date = point.get("date")
        if not isinstance(raw_date, str):
            return []
        text = raw_date.strip()
        if not _ISO_DATE.match(text):
            return []
        iso = text[:10]
        try:
            datetime.strptime(iso, "%Y-%m-%d")
        except ValueError:
            return []
        out.append(iso)
    return out


def _max_cliques(nodes: list[str], edges: dict[str, set[str]]) -> list[list[str]]:
    cliques: list[list[str]] = []

    def expand(r: set[str], p: set[str], x: set[str]) -> None:
        if not p and not x:
            if r:
                cliques.append(sorted(r))
            return
        pivot = max(p | x, key=lambda n: len(edges.get(n, set())))
        for v in list(p - edges.get(pivot, set())):
            nb = edges.get(v, set())
            expand(r | {v}, p & nb, x & nb)
            p.remove(v)
            x.add(v)

    expand(set(), set(nodes), set())
    return cliques


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx = math.fsum(xs) / n
    my = math.fsum(ys) / n
    sxx = sxy = syy = 0.0
    for x, y in zip(xs, ys, strict=True):
        dx, dy = x - mx, y - my
        sxx += dx * dx
        syy += dy * dy
        sxy += dx * dy
    denom = math.sqrt(sxx * syy)
    if denom <= 0.0 or not math.isfinite(denom):
        return None
    val = sxy / denom
    return max(-1.0, min(1.0, val)) if math.isfinite(val) else None


class RankingsService:
    def __init__(self, db: QuantDB, catalog: CatalogService):
        self.db = db
        self.catalog = catalog

    def _load_rows(
        self, owner: str | None, *, alpha_id: str | None = None
    ) -> list[dict[str, Any]]:
        # Never hydrate evidence_json in batch queries; it stores large PnL arrays.
        extra = ", evidence_json" if alpha_id else ""
        sql = (
            "SELECT id, alpha_id, expression, region, delay, universe, neutralization, "
            "sharpe, fitness, turnover, returns, margin, drawdown, self_corr, prod_corr, "
            "powerpool_corr, tests_failed, passed_gate, n_ops, tagged, test_period, "
            "alpha_owner, alpha_source, created_at, "
            "(SELECT all_checks_pass AND freshness='official' AND evidence_at>=? "
            "FROM alpha_records a WHERE a.owner=sim_results.alpha_owner AND a.alpha_id=sim_results.alpha_id) "
            f"AS all_checks_pass{extra} FROM sim_results WHERE "
        )
        args: list[Any] = [time.time() - DEFAULT_TTL]
        if alpha_id:
            sql += "alpha_id = ?"
            args.append(alpha_id)
        else:
            sql += PASSED_GATE_SQL
        if owner is not None:
            sql += " AND alpha_owner = ?"
            args.append(owner)
        if alpha_id:
            sql += " ORDER BY created_at DESC, id DESC LIMIT 1"

        with self.db.connect() as conn:
            rows = [dict(r) for r in conn.execute(sql, args)]
            if not rows:
                return []
            field_datasets = dict(
                conn.execute(
                    "SELECT field_id, dataset_id FROM catalog_field_concepts "
                    "WHERE dataset_id IS NOT NULL AND trim(dataset_id) <> ''"
                )
            )
            scope = " AND account_id = ?" if owner else ""
            scope_args = (owner,) if owner else ()
            classified = set(
                conn.execute(
                    "SELECT account_id, alpha_id FROM submission_classifications "
                    "WHERE single_dataset = 1" + scope,
                    scope_args,
                )
            )
            multipliers = {
                (acct, aid): mult
                for acct, aid, mult in conn.execute(
                    "SELECT account_id, alpha_id, max(pyramid_multiplier) "
                    "FROM submission_staging_items WHERE pyramid_multiplier IS NOT NULL"
                    + scope
                    + " GROUP BY account_id, alpha_id",
                    scope_args,
                )
            }

        for row in rows:
            for key, val in list(row.items()):
                if isinstance(val, float) and not math.isfinite(val):
                    row[key] = None
            key = (row["alpha_owner"], row["alpha_id"])
            row["pyramid_multiplier"] = multipliers.get(key)
            expr = row.get("expression") or ""
            try:
                budget = fastexpr.compute_expression_budget(expr, field_datasets=field_datasets)
            except Exception:  # noqa: BLE001 - isolate malformed expression
                budget = {
                    "pp_budget_ok": False,
                    "operators_pp": row["n_ops"],
                    "n_fields": None,
                    "single_dataset": False,
                    "issues": ["FASTEXPR_SYNTAX_UNKNOWN"],
                }
            if budget.get("operators_pp") is None:
                budget["operators_pp"] = row["n_ops"]
            row.update(
                {
                    "pp_budget_ok": bool(budget.get("pp_budget_ok")),
                    "operators_pp": budget.get("operators_pp"),
                    "n_fields": budget.get("n_fields"),
                    "issues": list(budget.get("issues") or []),
                }
            )
            single = (
                row["n_fields"] == 1
                or bool(budget.get("single_dataset"))
                or key in classified
            )
            row["single_dataset"] = row["atom_estimated"] = single
            is_super = fastexpr.is_super_expression(expr, row.get("alpha_source") or "")
            row["is_super"] = is_super
            if is_super:
                eligible = ["SUPER"]
            else:
                eligible = ["REGULAR"]
                sharpe = _finite(row.get("sharpe"))
                if row["pp_budget_ok"] and sharpe is not None and sharpe >= PP_MIN_SHARPE:
                    eligible.insert(0, "POWER_POOL")
                if single:
                    eligible.append("ATOM")
            row["primary_track"] = eligible[0]
            row["eligible_tracks"] = eligible
        return rows

    @staticmethod
    def _counts(rows: list[dict[str, Any]]) -> dict[str, int]:
        counts = dict.fromkeys(TRACKS, 0)
        counts["ALL"] = len(rows)
        for row in rows:
            for track in row["eligible_tracks"]:
                counts[track] += 1
        return counts

    @staticmethod
    def _correlations(row: dict[str, Any], track: str) -> tuple[str, list[str], float | None]:
        conflicts = ["TESTS_FAILED"] if int(row.get("tests_failed") or 0) > 0 else []
        missing: list[str] = []
        if not row.get("all_checks_pass"):
            missing.append("OFFICIAL_CHECKS_REQUIRED")
        scores: list[float] = []
        keys = ["self_corr", "prod_corr"]
        if track == "POWER_POOL":
            keys.append("powerpool_corr")
        for key in keys:
            val = _finite(row.get(key))
            if val is None:
                missing.append(key.upper() + "_MISSING")
                continue
            low, mid, cap = (
                (0.30, 0.42, PP_MAX_PP_CORR)
                if key == "powerpool_corr"
                else (0.50, 0.65, REGULAR_MAX_CORR)
            )
            aval = abs(val)
            if aval >= cap:
                conflicts.append(key.upper() + "_CONFLICT")
            scores.append(
                100.0 if aval < low else 75.0 if aval < mid else 45.0 if aval < cap else 0.0
            )
        readiness = "CONFLICT" if conflicts else "NEEDS_CORR" if missing else "READY"
        return readiness, conflicts + missing, min(scores, default=None)

    @staticmethod
    def _quality(row: dict[str, Any]) -> float:
        def scaled(val: Any, maximum: float) -> float:
            num = _finite(val) or 0.0
            return min(100.0, max(0.0, num / maximum * 100.0))

        fit = scaled(row.get("fitness"), 3.5)
        sharpe = scaled(row.get("sharpe"), 3.5)
        ret, dd = _finite(row.get("returns")), _finite(row.get("drawdown"))
        if ret is None or dd is None:
            return 0.55 * fit + 0.45 * sharpe
        calmar = ret / max(dd, 0.02)
        return 0.45 * fit + 0.35 * sharpe + 0.20 * scaled(calmar, 4.0)

    @staticmethod
    def _parsimony(row: dict[str, Any], corr_score: float | None) -> float:
        ops = row.get("operators_pp") if row.get("operators_pp") is not None else row.get("n_ops")
        if ops is None:
            score = 50.0
        elif ops <= 5:
            score = 100.0
        elif ops <= 8:
            score = 85.0
        elif ops <= 10:
            score = 65.0
        else:
            score = max(20.0, 100.0 - (ops - 4) * 10.0)
        if corr_score is not None:
            score = 0.5 * score + 0.5 * corr_score
        mult = _finite(row.get("pyramid_multiplier"))
        if mult is not None and mult > 1.0:
            score = min(100.0, score + 5.0)
        return score

    def _score(self, row: dict[str, Any], track: str, weights: dict[str, float]) -> dict[str, Any]:
        effective = row["primary_track"] if track == "ALL" else track
        readiness, reasons, corr_score = self._correlations(row, effective)
        margin = _finite(row.get("margin"))
        bps = round(margin * 10000.0, 2) if margin is not None else None
        t = _finite(row.get("turnover"))
        turnover_score = 50.0
        if t is not None:
            t_clamped = max(0.0, t)
            turnover_score = (
                100.0
                if t_clamped <= 0.08
                else max(0.0, 100.0 * (1.0 - ((t_clamped - 0.08) / 0.62) ** 1.25))
            )
        scores = {
            "margin": (
                50.0 if bps is None else 100.0 * (1.0 - math.exp(-max(0.0, bps) / 15.0))
            ),
            "turnover": turnover_score,
            "quality": self._quality(row),
            "parsimony": self._parsimony(row, corr_score),
            "readiness": READINESS[readiness],
        }
        h_score = round(sum(weights[k] * scores[k] for k in weights), 2)
        if readiness == "CONFLICT":
            h_score = min(h_score, 45.0)
        grade = "S" if h_score >= 80 else "A" if h_score >= 65 else "B" if h_score >= 50 else "C"
        sig = fastexpr.cluster_signature(
            row.get("expression") or "", row.get("region") or "", int(row.get("delay") or 0), effective
        )
        return {
            **row,
            "track": effective,
            "readiness": readiness,
            "readiness_reasons": reasons,
            "scores": {k: round(v, 2) for k, v in scores.items()},
            "margin_bps": bps,
            "margin_missing": bps is None,
            "h_score": h_score,
            "grade": grade,
            "cluster_signature": sig,
        }

    @staticmethod
    def _top(items: list[dict[str, Any]], dedupe_clusters: bool, limit: int) -> list[dict[str, Any]]:
        items.sort(
            key=lambda r: (
                -r["h_score"],
                -READINESS[r["readiness"]],
                -(_finite(r.get("fitness")) or 0.0),
                -(_finite(r.get("sharpe")) or 0.0),
                _finite(r.get("turnover")) if _finite(r.get("turnover")) is not None else 9.0,
                r.get("alpha_id") or "",
            )
        )
        clusters: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in items:
            clusters[item["cluster_signature"]].append(item)
        leaders = [group[0] for group in clusters.values()] if dedupe_clusters else items
        result = leaders[:limit]
        for item in result:
            group = clusters[item["cluster_signature"]]
            item["cluster_size"] = len(group)
            item["variants"] = (
                [{k: v[k] for k in VARIANT_KEYS} for v in group[1:6]] if dedupe_clusters else []
            )
        return result

    def rank_passed_alphas(
        self,
        *,
        owner: str | None = None,
        track: str = "REGULAR",
        preset: str = DEFAULT_PRESET,
        region: str | None = None,
        delay: int | None = None,
        readiness: str | None = None,
        dedupe_clusters: bool = True,
        include_conflicts: bool = True,
        limit: int = 100,
    ) -> dict[str, Any]:
        track = track.strip().upper()
        if track not in TRACKS:
            raise ValueError("Invalid track")
        if preset not in PRESETS:
            raise ValueError("Invalid preset")
        if readiness is not None:
            readiness = readiness.strip().upper()
            if readiness not in READINESS:
                raise ValueError("Invalid readiness")
        if region:
            region = region.strip().upper()
        rows = self._load_rows(owner)
        items = []
        for row in rows:
            if track != "ALL" and track not in row["eligible_tracks"]:
                continue
            if (region and row.get("region") != region) or (
                delay is not None and row.get("delay") != delay
            ):
                continue
            item = self._score(row, track, PRESETS[preset])
            if readiness and item["readiness"] != readiness:
                continue
            if include_conflicts or item["readiness"] != "CONFLICT":
                items.append(item)
        return {
            "track": track,
            "preset": preset,
            "presets": PRESETS,
            "region": region,
            "delay": delay,
            "readiness": readiness,
            "dedupe_clusters": dedupe_clusters,
            "include_conflicts": include_conflicts,
            "total_passing": len(rows),
            "track_counts": self._counts(rows),
            "available_regions": sorted({r["region"] for r in rows if r.get("region")}),
            "filtered_count": len(items),
            "items": self._top(items, dedupe_clusters, max(1, min(limit, 500))),
            "brain_calls": 0,
            "zero_auto_submit": zero_auto_submit(self.db),
        }

    def executive_ranked_top(self, owner: str | None = None) -> dict[str, Any]:
        rows = self._load_rows(owner)
        result: dict[str, Any] = {"counts": self._counts(rows), "preset": DEFAULT_PRESET}
        for track in ("POWER_POOL", "REGULAR", "SUPER"):
            items = [
                self._score(row, track, PRESETS[DEFAULT_PRESET])
                for row in rows
                if track in row["eligible_tracks"]
            ]
            non_conflicts = [it for it in items if it["readiness"] != "CONFLICT"]
            result[track] = self._top(non_conflicts or items, True, 8)
        return result

    def executive(self, owner: str | None = None) -> dict[str, Any]:
        owner_arg = owner or None
        with self.db.connect() as conn:
            def scalar(sql: str, *args: Any) -> int:
                val = conn.execute(sql, args).fetchone()[0]
                return int(val or 0)

            scope = "WHERE (? IS NULL OR alpha_owner = ?)"
            summary_row = dict(
                conn.execute(
                    f"""SELECT count(*) total, count(DISTINCT expression) expressions,
                    sum(CASE WHEN {PASSED_GATE_SQL} THEN 1 ELSE 0 END) passed,
                    sum(CASE WHEN lower(alpha_source)='super' THEN 1 ELSE 0 END) super_total,
                    sum(CASE WHEN lower(alpha_source)='super' AND {PASSED_GATE_SQL} THEN 1 ELSE 0 END) super_passed
                    FROM sim_results {scope}""",
                    (owner_arg, owner_arg),
                ).fetchone()
            )
            total = int(summary_row["total"] or 0)
            passed = int(summary_row["passed"] or 0)
            super_total = int(summary_row["super_total"] or 0)
            super_passed = int(summary_row["super_passed"] or 0)
            totals = {
                "total": total,
                "passed": passed,
                "super_total": super_total,
                "super_passed": super_passed,
                "regular_total": total - super_total,
                "regular_passed": passed - super_passed,
                "pass_rate": passed / max(1, total),
            }
            regions = [
                dict(r)
                for r in conn.execute(
                    f"""SELECT region, delay, count(*) total,
                    sum(CASE WHEN {PASSED_GATE_SQL} THEN 1 ELSE 0 END) passed,
                    avg(CASE WHEN {PASSED_GATE_SQL} THEN 1.0 ELSE 0.0 END) pass_rate,
                    max(sharpe) best_sharpe, max(fitness) best_fitness
                    FROM sim_results {scope} GROUP BY region, delay ORDER BY region, delay""",
                    (owner_arg, owner_arg),
                )
            ]
            best = [
                dict(r)
                for r in conn.execute(
                    f"""SELECT alpha_id, alpha_source, expression, region, delay, universe,
                    sharpe, fitness, turnover, created_at
                    FROM sim_results {scope} AND {PASSED_GATE_SQL}
                    ORDER BY fitness DESC, sharpe DESC, created_at DESC, id DESC LIMIT 10""",
                    (owner_arg, owner_arg),
                )
            ]

            def master_stats(prefix: str) -> dict[str, Any]:
                table = f"{prefix}_runs"
                ms_where = "WHERE (? IS NULL OR owner = ?)"
                unlimited = "json_extract(policy_json, '$.unlimited_round_size')"
                agg = dict(
                    conn.execute(
                        f"""SELECT count(*) total_runs,
                        sum(CASE WHEN state IN ('RUNNING','DRAINING') THEN 1 ELSE 0 END) active_runs,
                        sum(CASE WHEN state IN ('WAITING_AUTH','RECONCILE_REQUIRED') THEN 1 ELSE 0 END) attention_runs,
                        coalesce(sum(send_used),0) send_used,
                        CASE WHEN max({unlimited}) THEN NULL ELSE coalesce(sum(send_cap),0) END send_cap
                        FROM {table} {ms_where}""",
                        (owner_arg, owner_arg),
                    ).fetchone()
                )
                agg = {k: v if k == "send_cap" else int(v or 0) for k, v in agg.items()}
                extra = ", track" if prefix == "mr" else (
                    ", preview_used, CASE WHEN json_extract(policy_json, '$.unlimited_previews') "
                    "THEN NULL ELSE preview_cap END preview_cap"
                )
                agg["runs"] = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT id run_id, state, strategy_id, revision, send_used, "
                        f"CASE WHEN {unlimited} THEN NULL ELSE send_cap END send_cap{extra}, updated_at "
                        f"FROM {table} {ms_where} ORDER BY updated_at DESC, id LIMIT 6",
                        (owner_arg, owner_arg),
                    )
                ]
                if prefix == "ms":
                    agg["total_pairs"] = scalar(
                        f"SELECT count(*) FROM ms_pairs {ms_where}", owner_arg, owner_arg
                    )
                    agg["usable_selections"] = scalar(
                        "SELECT count(*) FROM ms_components WHERE kind='SELECTION' AND usable=1 "
                        "AND (? IS NULL OR owner = ?)",
                        owner_arg,
                        owner_arg,
                    )
                return agg

            acct_cond = "(? IS NULL OR account_id = ?)"
            tracks: dict[str, dict[str, int]] = {
                key: {
                    "staged": scalar(
                        f"SELECT count(*) FROM submission_staging_items WHERE {acct_cond} "
                        "AND status='STAGED' AND track=?",
                        owner_arg,
                        owner_arg,
                        key,
                    ),
                    "classified": 0,
                }
                for key in ("REGULAR", "POWER_POOL", "ATOM")
            }
            for row in conn.execute(
                f"""WITH latest AS (
                    SELECT track_results_json, row_number() OVER (
                        PARTITION BY account_id, alpha_id ORDER BY evaluated_at DESC, created_at DESC, id DESC
                    ) rn FROM submission_classifications WHERE {acct_cond}
                ) SELECT track_results_json FROM latest WHERE rn = 1""",
                (owner_arg, owner_arg),
            ):
                try:
                    parsed = json.loads(row[0] or "{}")
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    for key, bucket in tracks.items():
                        info = parsed.get(key)
                        if isinstance(info, dict) and info.get("eligible") is True:
                            bucket["classified"] += 1

            funnel = {
                "fields": scalar("SELECT count(*) FROM catalog_field_concepts"),
                "hypotheses": scalar("SELECT count(*) FROM saved_hypotheses"),
                "templates": scalar("SELECT count(*) FROM saved_templates"),
                "expressions": int(summary_row["expressions"] or 0),
                "simulated": total,
                "passed": passed,
                **{f"staged_{k.lower()}": v["staged"] for k, v in tracks.items()},
            }
            quality = {
                "dead_cores_active": scalar(
                    f"SELECT count(*) FROM quality_dead_cores WHERE {acct_cond} AND status='ACTIVE'",
                    owner_arg,
                    owner_arg,
                ),
                "blacklisted_fields_active": scalar(
                    f"SELECT count(*) FROM quality_field_blacklist WHERE {acct_cond} AND status='ACTIVE'",
                    owner_arg,
                    owner_arg,
                ),
            }
            mr = master_stats("mr")
            ms = master_stats("ms")

        return {
            "sim_totals": totals,
            "by_region_delay": regions,
            "best_passing": best,
            "ranked_top": self.executive_ranked_top(owner_arg),
            "funnel": funnel,
            "quality": quality,
            "tracks": tracks,
            "master_regular": mr,
            "master_super": ms,
            "brain_calls": 0,
        }

    def alpha_dossier(self, alpha_id: str, owner: str | None = None) -> dict[str, Any]:
        from .simulate import _check_telemetry, extract_check_summary

        rows = self._load_rows(owner, alpha_id=alpha_id)
        scope = owner if owner is not None else rows[0]["alpha_owner"] if rows else ""
        try:
            detail = AlphaStore(self.db).dossier(scope, alpha_id)
        except KeyError:
            if not rows:
                raise
            detail = {}
        if not rows:
            return {**detail, "pnl_cache_available": False, "pnl_points": [], "yearly": []}
        row = rows[0]
        evidence, cache, pnl, points = _cached_evidence(row.pop("evidence_json", None))
        tests_raw = evidence.get("submission_tests")
        checks = (
            [t for t in tests_raw if isinstance(t, dict)] if isinstance(tests_raw, list) else []
        )
        cs = extract_check_summary(checks)
        tests = [
            {k: _scalar(t.get(k)) for k in ("name", "result", "limit", "value")}
            for t in checks
        ]
        counts = dict.fromkeys(("PASS", "FAIL", "WARNING", "PENDING", "ERROR", "OTHER"), 0)
        for t in tests:
            status = str(t.get("result") or "").strip().upper()
            counts[status if status in counts else "OTHER"] += 1
        yearly_raw = cache.get("yearly")
        yearly = (
            [
                {
                    k: _scalar(y.get(k))
                    for k in ("year", "sharpe", "fitness", "turnover", "returns", "drawdown", "margin", "pnl")
                }
                for y in yearly_raw
                if isinstance(y, dict)
            ]
            if isinstance(yearly_raw, list)
            else []
        )
        diag = pnl.get("diagnostics") if isinstance(pnl.get("diagnostics"), dict) else {}
        if not detail:
            expr = row["expression"]
            selection, _, combo = expr.partition(" -> ")
            budget = fastexpr.compute_expression_budget(expr)
            with self.db.connect() as conn:
                datasets = {r[0] for name in budget["fields"] for r in conn.execute(
                    "SELECT dataset_id FROM catalog_field_concepts WHERE field_id=?", (name,))}
            detail = {"formula": expr, "selection": selection if combo else None, "combo": combo or None,
                          "status": "UNKNOWN", "alpha_type": "SUPER" if row["is_super"] else "REGULAR",
                          "freshness": "cached", "source": "sim_results", "fields": budget["fields"],
                          "datasets": sorted(datasets), "lineage": [], "evidence_at": evidence.get("evidence_at"),
                          "synced_at": None, "updated_at": row["created_at"], "all_checks_pass": False}
        return {
            **self._score(row, row["primary_track"], PRESETS[DEFAULT_PRESET]),
            "preset": DEFAULT_PRESET,
            "passed_gate": bool(row.get("passed_gate")),
            "submission_tests": tests,
            "test_counts": counts,
            **_check_telemetry(checks, cs, row["self_corr"], row["prod_corr"], REGULAR_MAX_CORR),
            "yearly": yearly,
            "pnl_cache_available": bool(points),
            "pnl_points_count": len(points),
            "pnl_points": [{"date": _scalar(p.get("date")), "pnl": _finite(p.get("pnl"))} for p in points],
            "pnl_dates_valid": bool(_pnl_dates(points)),
            "pnl_diagnostics": {k: _scalar(v) for k, v in diag.items() if k != "points"},
            "brain_calls": 0,
            "zero_auto_submit": zero_auto_submit(self.db),
            **detail,
        }

    def local_pnl_correlation(
        self, alpha_ids: list[str], threshold: float = 0.7, owner: str | None = None
    ) -> dict[str, Any]:
        ids = list(dict.fromkeys(str(a).strip() for a in alpha_ids if str(a).strip()))
        if not 2 <= len(ids) <= 60:
            raise ValueError("Provide 2 to 60 distinct alpha IDs.")
        if (
            isinstance(threshold, bool)
            or not isinstance(threshold, (int, float))
            or not 0 < threshold <= 1
            or not math.isfinite(threshold)
        ):
            raise ValueError("Threshold must be finite and in (0, 1].")

        placeholders = ",".join("?" for _ in ids)
        scope = " AND alpha_owner = ?" if owner else ""
        args: tuple[Any, ...] = (*ids, owner) if owner else tuple(ids)
        with self.db.connect() as conn:
            evidence_map = {
                aid: raw
                for _, aid, raw in conn.execute(
                    f"""SELECT id, alpha_id, evidence_json FROM sim_results WHERE id IN (
                        SELECT id FROM (
                            SELECT id, row_number() OVER (
                                PARTITION BY alpha_id ORDER BY created_at DESC, id DESC
                            ) rn FROM sim_results WHERE alpha_id IN ({placeholders}){scope}
                        ) WHERE rn = 1
                    )""",
                    args,
                )
            }

        missing: list[str] = []
        invalid: list[str] = []
        daily_by_alpha: dict[str, dict[str, float]] = {}
        for aid in ids:
            _, _, _, points = _cached_evidence(evidence_map.get(aid))
            if not points:
                missing.append(aid)
                continue
            dates = _pnl_dates(points)
            if not dates:
                invalid.append(aid)
                continue
            # Preserve latest value per ISO date before computing daily increments.
            cum: dict[str, float] = {}
            for iso, pt in zip(dates, points, strict=True):
                val = _finite(pt.get("pnl"))
                if val is not None:
                    cum[iso] = val
            ordered = sorted(cum)
            if len(ordered) < 3:
                continue
            diffs: dict[str, float] = {}
            for idx in range(1, len(ordered)):
                d_prev, d_cur = ordered[idx - 1], ordered[idx]
                diffs[d_cur] = cum[d_cur] - cum[d_prev]
            if len(set(diffs.values())) >= 2:
                daily_by_alpha[aid] = diffs

        candidates = list(daily_by_alpha)
        raw_corr: dict[tuple[str, str], float] = {}
        for i, a in enumerate(candidates):
            for b in candidates[i + 1 :]:
                common = sorted(daily_by_alpha[a].keys() & daily_by_alpha[b].keys())
                if len(common) < 2:
                    continue
                val = _pearson(
                    [daily_by_alpha[a][d] for d in common],
                    [daily_by_alpha[b][d] for d in common],
                )
                if val is not None:
                    raw_corr[(a, b)] = raw_corr[(b, a)] = val

        usable = [
            a for a in candidates if any((a, b) in raw_corr for b in candidates if b != a)
        ]
        edges: dict[str, set[str]] = {a: set() for a in usable}
        pairs: list[dict[str, Any]] = []
        matrix: dict[str, dict[str, float | None]] = {}
        for i, a in enumerate(usable):
            matrix[a] = {}
            for j, b in enumerate(usable):
                if a == b:
                    matrix[a][b] = 1.0
                    continue
                val = raw_corr.get((a, b))
                matrix[a][b] = round(val, 4) if val is not None else None
                if j > i and val is not None:
                    if abs(val) < threshold:
                        edges[a].add(b)
                        edges[b].add(a)
                    else:
                        pairs.append({"a": a, "b": b, "correlation": round(val, 4)})
        pairs.sort(key=lambda p: -abs(p["correlation"]))
        cliques = sorted(_max_cliques(usable, edges), key=lambda g: (-len(g), g))[:20]
        all_days: set[str] = set()
        for aid in usable:
            all_days.update(daily_by_alpha[aid])
        available = len(usable) >= 2
        note = (
            "Pearson correlation of date-aligned daily PnL increments."
            if available
            else "Need at least two date-aligned PnL series with overlapping, non-constant daily increments."
        )
        if invalid:
            note += " Excluded cached series without valid calendar dates. Refresh PnL."
        return {
            "available": available,
            "available_ids": usable,
            "missing_pnl_ids": missing,
            "invalid_date_ids": invalid,
            "date_aligned": available,
            "days": len(all_days),
            "matrix": matrix,
            "pairs_above_threshold": pairs,
            "max_uncorrelated_sets": cliques,
            "recommended_set": cliques[0] if cliques else [],
            "threshold": float(threshold),
            "note": note,
            "brain_calls": 0,
            "zero_auto_submit": zero_auto_submit(self.db),
        }
