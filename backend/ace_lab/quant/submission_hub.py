"""Governed Submission Hub with single-use confirmation tokens required for BRAIN submit."""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ..governance.auto_approve import submission_context
from .alpha_store import AlphaStore, extract_checks
from .brain import BrainClient, submit_failed
from .catalog import CatalogService
from .db import QuantDB
from .fastexpr import is_super_expression

TRACKS = ("REGULAR", "POWER_POOL", "ATOM")
# Serialize quota checks through receipt commit, separately from token consumption.
_DISPATCH_LOCK = threading.Lock()


def _confirmed_status(response: Any) -> str | None:
    if not isinstance(response, dict) or submit_failed(response):
        return None
    status = response.get("status")
    if isinstance(status, str):
        status = status.strip().upper()
        return status if status in {"SUBMITTED", "ACTIVE"} else None
    # BrainClient reserves this exact shape for an empty HTTP 201.
    if response == {"status": 201}:
        return "SUBMITTED"
    if ("status" not in response or status in (200, 201)) and any(
        response.get(key) is True for key in ("ok", "success", "submitted")
    ):
        return "SUBMITTED"
    return None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class SubmissionHubService:
    def __init__(self, db: QuantDB, brain: BrainClient | None, catalog: CatalogService):
        self.db = db
        self.brain = brain
        self.catalog = catalog
        self._lock = threading.Lock()
        # One-time in-memory confirmation tokens bound to (alpha_id, account, generation).
        self._tokens: set[tuple[str, str, str]] = set()

    def consume_confirmation(self, alpha_id: str, account: str, generation: str) -> bool:
        key = (alpha_id, account, generation)
        with self._lock:
            if key not in self._tokens:
                return False
            self._tokens.remove(key)
            return True

    def _issue_confirmation(self, alpha_id: str, account: str, generation: str) -> None:
        with self._lock:
            self._tokens.add((alpha_id, account, generation))

    def _audit(
        self,
        conn,
        account: str,
        region: str,
        event_type: str,
        status: str,
        *,
        alpha_id: str | None = None,
        reason: str = "",
        batch_id: str | None = None,
        classification_id: str | None = None,
        staging_item_id: str | None = None,
        occurred_at: str | None = None,
        evidence: dict | None = None,
    ) -> str:
        context = submission_context()
        row = context.get("row") or {}
        audit_id = str(uuid4())
        info = dict(project_id=context.get("project_id"), proposal_id=row.get("id"),
                    thread_id=row.get("thread_id"), **(evidence or {}))
        conn.execute(
            """INSERT INTO submission_audit_events(id, account_id, region, alpha_id, occurred_at,
            actor_id, event_type, status, reason, evidence_json, classification_id,
            staging_item_id, batch_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                audit_id, account, region, alpha_id, occurred_at or _now_iso(), context.get("actor", "human"),
                event_type, status, reason, json.dumps(info), classification_id, staging_item_id, batch_id,
            ),
        )

        return audit_id

    def _account(self, explicit: str = "") -> str:
        if explicit:
            return explicit
        if self.brain:
            ident = self.brain.verified_identity()
            if ident and ident.get("account"):
                return str(ident["account"])
        return ""

    def list_os_pools(self, region: str | None = None, account: str = "") -> dict[str, Any]:
        acct = self._account(account)
        conds, args = [], []
        if acct:
            conds.append("account_id = ?")
            args.append(acct)
        if region:
            conds.append("region = ?")
            args.append(region.upper())
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT id, account_id, region, as_of, created_at, ttl_hours, source, status, "
                f"snapshot_hash FROM submission_os_pool_snapshots {where} ORDER BY created_at DESC",
                args,
            )
            return {"items": [dict(r) for r in rows]}

    def classify_alpha(
        self,
        alpha_id: str,
        *,
        live: bool = False,
        idea_rationale: str | None = None,
        account: str = "",
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        acct = self._account(account)
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, expression, region, delay, sharpe, fitness, turnover, self_corr, "
                "prod_corr, powerpool_corr, tests_failed, alpha_source, evidence_json "
                "FROM sim_results WHERE alpha_id = ? AND alpha_owner=? ORDER BY created_at DESC, id DESC LIMIT 1",
                (alpha_id, acct),
            ).fetchone()
        if not row:
            raise KeyError(alpha_id)
        expr, region, delay = row[1] or "", (row[2] or "USA").upper(), int(row[3])
        sharpe = row[4]
        self_c, prod_c, pp_c = row[7], row[8], row[9]
        tests_failed = int(row[10] or 0)
        is_super = is_super_expression(expr, row[11] or "")
        budget = self.catalog.expression_budget(expr, region=region, delay=delay)
        checks_json = json.loads(row[12] or "{}").get("submission_tests") or []
        try:
            detail = AlphaStore(self.db).dossier(acct, alpha_id)
        except KeyError:
            detail = {}
        if live and self.brain:
            checks_json = []
            try:
                live_chk = self.brain.get_submission_checks(alpha_id)
                if isinstance(live_chk, dict):
                    checks_json = extract_checks(live_chk)
                    store = AlphaStore(self.db)
                    store.upsert(acct, {"id": alpha_id, "checks": checks_json}, source="hub", official=True)
                    detail = store.dossier(acct, alpha_id)
            except Exception as exc:  # noqa: BLE001
                import logging
                logging.getLogger(__name__).debug("Live checks fetch failed for %s: %s", alpha_id, exc)
                checks_json = []
        if detail:
            if not live or checks_json:
                checks_json = detail["submission_tests"]
            self_c, prod_c, pp_c = (detail[k] for k in ("self_corr", "prod_corr", "powerpool_corr"))
            tests_failed = detail["n_fail"]
        reg_blockers = []
        if tests_failed > 0:
            reg_blockers.append(f"TESTS_FAILED:{tests_failed}")
        if self_c is None:
            reg_blockers.append("SELF_CORRELATION:MISSING")
        elif not math.isfinite(self_c) or abs(self_c) >= 0.70:
            reg_blockers.append("SELF_CORRELATION:CONFLICT")
        if prod_c is None:
            reg_blockers.append("PROD_CORRELATION:MISSING")
        elif not math.isfinite(prod_c) or abs(prod_c) >= 0.70:
            reg_blockers.append("PROD_CORRELATION:CONFLICT")
        pp_blockers = list(budget.get("issues") or [])
        if is_super:
            pp_blockers.append("SUPER_INELIGIBLE")
        if sharpe is None or sharpe < 1.0:
            pp_blockers.append("PP_SHARPE_BELOW_MIN")
        if pp_c is None:
            pp_blockers.append("POWER_POOL_CORRELATION:MISSING")
        elif not math.isfinite(pp_c) or abs(pp_c) >= 0.50:
            pp_blockers.append("POWER_POOL_CORRELATION:CONFLICT")
        atom_blockers = [] if budget.get("single_dataset") else ["ATOM_SINGLE_DATASET_UNVERIFIED"]
        if detail.get("status") in ("ACTIVE", "SUBMITTED") or not detail.get("all_checks_pass") or not checks_json or any(
            c.get("result") not in ("PASS", "WARNING") for c in checks_json
        ):
            for blockers in (reg_blockers, pp_blockers, atom_blockers):
                blockers.append("OFFICIAL_CHECKS_REQUIRED")
        reg_ok, pp_ok, atom_ok = not reg_blockers, not pp_blockers, not atom_blockers
        labels = [
            name for flag, name in ((pp_ok, "PP"), (atom_ok, "ATOM"), (reg_ok, "REGULAR")) if flag
        ]
        combined = "+".join(labels) if labels else "NONE"
        if combined == "PP":
            combined = "PURE_PP"
        now = _now_iso()
        cid = str(uuid4())
        desc_ok = bool(idea_rationale and len(idea_rationale.strip()) >= 100)
        result = {
            "id": cid,
            "account_id": acct,
            "alpha_id": alpha_id,
            "region": region,
            "delay": delay,
            "os_pool_snapshot_id": snapshot_id,
            "evidence_hash": _digest([alpha_id, self_c, prod_c, pp_c, tests_failed]),
            "evaluated_at": now,
            "created_at": now,
            "language": "FASTEXPR",
            "expression_hash": _digest(expr),
            "operator_count_source": "LOCAL",
            "operators_pp": budget.get("operators_pp"),
            "n_fields": budget.get("n_fields"),
            "expression_budget_json": json.dumps(budget),
            "free_operators_json": json.dumps({"items": budget.get("free_operators") or []}),
            "excluded_grouping_fields_json": json.dumps(budget.get("excluded_grouping_fields") or []),
            "fields_json": json.dumps(budget.get("fields") or []),
            "datasets_json": json.dumps({"ids": budget.get("datasets") or []}),
            "single_dataset": int(bool(budget.get("single_dataset"))),
            "combined_label": combined,
            "track_results_json": json.dumps(
                {
                    "REGULAR": {"eligible": reg_ok},
                    "POWER_POOL": {"eligible": pp_ok},
                    "ATOM": {"eligible": atom_ok, "atom_estimated": True},
                }
            ),
            "native_checks_json": json.dumps({"checks": checks_json}),
            "local_corr_json": json.dumps({"self_corr": self_c, "prod_corr": prod_c, "powerpool_corr": pp_c}),
            "ac10_submit_locked": int(bool(reg_blockers and pp_blockers)),
            "regular_blockers_json": json.dumps(reg_blockers),
            "pp_blockers_json": json.dumps(pp_blockers),
            "atom_blockers_json": json.dumps(atom_blockers),
            "pp_themes_matched_json": "[]",
            "description_missing": int(combined == "PURE_PP" and not desc_ok),
            "description_check_json": json.dumps({"ok": desc_ok, "length": len((idea_rationale or "").strip())}),
        }
        with self.db.connect() as conn:
            cols = ", ".join(result)
            qs = ", ".join("?" for _ in result)
            conn.execute(f"INSERT INTO submission_classifications({cols}) VALUES ({qs})", list(result.values()))
            self._audit(conn, acct, region, "CLASSIFICATION", "OK", alpha_id=alpha_id, classification_id=cid)
        return {**result, "reused": False}

    def list_classifications(self, region: str | None = None, account: str = "") -> dict[str, Any]:
        acct = self._account(account)
        conds, args = [], []
        if acct:
            conds.append("account_id = ?")
            args.append(acct)
        if region:
            conds.append("region = ?")
            args.append(region.upper())
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM submission_classifications {where} ORDER BY evaluated_at DESC LIMIT 200",
                args,
            )
            return {"items": [dict(r) for r in rows]}

    def get_classification(self, classification_id: str, account: str = "") -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM submission_classifications WHERE id = ?", (classification_id,)
            ).fetchone()
        if not row:
            raise KeyError(classification_id)
        return dict(row)

    def list_staging(
        self, region: str | None = None, status: str | None = None, account: str = ""
    ) -> dict[str, Any]:
        acct = self._account(account)
        conds, args = [], []
        if acct:
            conds.append("account_id = ?")
            args.append(acct)
        if region:
            conds.append("region = ?")
            args.append(region.upper())
        if status:
            conds.append("status = ?")
            args.append(status.upper())
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM submission_staging_items {where} ORDER BY priority_order ASC, staged_at DESC",
                args,
            )
            return {"items": [dict(r) for r in rows]}

    def add_staging(
        self,
        classification_id: str,
        track: str,
        *,
        priority_order: int | None = None,
        allow_diversity_override: bool = False,
        diversity_override_reason: str | None = None,
        account: str = "",
    ) -> dict[str, Any]:
        track = track.upper()
        if track not in TRACKS:
            raise ValueError("Invalid track")
        cls = self.get_classification(classification_id, account)
        acct = cls["account_id"] or self._account(account)
        now = _now_iso()
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT id, revision FROM submission_staging_items "
                "WHERE account_id = ? AND alpha_id = ? AND status = 'STAGED'",
                (acct, cls["alpha_id"]),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE submission_staging_items SET classification_id=?, track=?, "
                    "priority_order=coalesce(?, priority_order), revision=revision+1, updated_at=? WHERE id=?",
                    (classification_id, track, priority_order, now, existing[0]),
                )
                row = dict(conn.execute("SELECT * FROM submission_staging_items WHERE id=?", (existing[0],)).fetchone())
                return row
            iid = str(uuid4())
            prio = int(priority_order) if priority_order is not None else int(time.time())
            item = {
                "id": iid, "account_id": acct, "classification_id": classification_id,
                "alpha_id": cls["alpha_id"], "region": cls["region"], "delay": cls["delay"],
                "track": track, "status": "STAGED", "pyramid": None, "pyramid_multiplier": None,
                "metrics_json": "{}", "native_checks_json": cls["native_checks_json"],
                "local_corr_json": cls["local_corr_json"], "mutual_corr_json": "{}",
                "diversity_override": int(bool(allow_diversity_override)),
                "diversity_override_reason": diversity_override_reason,
                "priority_order": prio, "revision": 1, "created_at": now, "updated_at": now,
                "staged_at": now, "removed_at": None, "submitted_at": None,
            }
            conn.execute(
                f"INSERT INTO submission_staging_items({', '.join(item)}) VALUES ({', '.join('?' for _ in item)})",
                list(item.values()),
            )
            self._audit(
                conn, acct, cls["region"], "STAGING_ADD", "OK",
                alpha_id=cls["alpha_id"], classification_id=classification_id, staging_item_id=iid,
            )
            return item

    def reorder_staging(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        now = _now_iso()
        with self.db.connect() as conn:
            for entry in items:
                conn.execute(
                    "UPDATE submission_staging_items SET priority_order=?, updated_at=?, revision=revision+1 WHERE id=?",
                    (int(entry["priority_order"]), now, entry["id"]),
                )
        return self.list_staging()

    def update_staging(self, item_id: str, *, track: str | None = None, priority_order: int | None = None) -> dict[str, Any]:
        now = _now_iso()
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM submission_staging_items WHERE id=?", (item_id,)).fetchone()
            if not row:
                raise KeyError(item_id)
            conn.execute(
                "UPDATE submission_staging_items SET track=coalesce(?, track), "
                "priority_order=coalesce(?, priority_order), revision=revision+1, updated_at=? WHERE id=?",
                (track.upper() if track else None, priority_order, now, item_id),
            )
            return dict(conn.execute("SELECT * FROM submission_staging_items WHERE id=?", (item_id,)).fetchone())

    def remove_staging(self, item_id: str) -> dict[str, Any]:
        now = _now_iso()
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM submission_staging_items WHERE id=?", (item_id,)).fetchone()
            if not row:
                raise KeyError(item_id)
            conn.execute(
                "UPDATE submission_staging_items SET status='REMOVED', removed_at=?, updated_at=?, revision=revision+1 WHERE id=?",
                (now, now, item_id),
            )
            return dict(conn.execute("SELECT * FROM submission_staging_items WHERE id=?", (item_id,)).fetchone())

    def pyramids(self, region: str | None = None, account: str = "") -> dict[str, Any]:
        acct = self._account(account)
        groups = ("pv", "risk", "earnings", "other", "option", "model", "fundamental", "institutions", "analyst", "shortinterest", "insider")
        cond = "WHERE status='STAGED'" + (" AND region=?" if region else "") + (" AND account_id=?" if acct else "")
        args = ([region.upper()] if region else []) + ([acct] if acct else [])
        with self.db.connect() as conn:
            staged = int(conn.execute(f"SELECT count(*) FROM submission_staging_items {cond}", args).fetchone()[0] or 0)
        return {
            "items": [
                {"pyramid": g, "status": "UNKNOWN", "submitted": 0, "staged": staged if g == "other" else 0, "total": 0, "pyramid_multiplier": None}
                for g in groups
            ]
        }

    @staticmethod
    def _policy():
        context = submission_context()
        if service := context.get("service"):
            return service.submission_policy(context["project_id"])
        return {}

    @staticmethod
    def _selection(conn, acct, region, ids):
        tracks = dict(conn.execute(
            "SELECT alpha_id,track FROM submission_staging_items "
            "WHERE account_id=? AND region=? AND status='STAGED'", (acct, region)))
        return [{"alpha_id": aid, "track": tracks.get(aid)} for aid in ids]

    def create_review_preview(
        self,
        region: str,
        selected_alpha_ids: list[str],
        *,
        daily_submit_cap: int | None = None,
        account: str = "",
    ) -> dict[str, Any]:
        ids = list(dict.fromkeys(str(a).strip() for a in selected_alpha_ids if str(a).strip()))
        if not ids:
            raise ValueError("Select at least one alpha.")
        operator_cap = self._policy().get("daily_submit_cap")
        if daily_submit_cap is None:
            daily_submit_cap = operator_cap if operator_cap is not None else 4
        if type(daily_submit_cap) is not int or not 0 <= daily_submit_cap < 2**63:
            raise ValueError("daily_submit_cap must be a non-negative integer in SQLite range")
        if operator_cap is not None:
            daily_submit_cap = min(daily_submit_cap, operator_cap)
        region = region.upper()
        acct = self._account(account)
        now = _now_iso()
        bid = str(uuid4())
        pool_hash = _digest([acct, region, "LOCAL_POOL"])
        context = submission_context()
        with self.db.connect() as conn:
            selection = self._selection(conn, acct, region, ids)
        basis = {"region": region, "alpha_ids": ids, "selection": selection, "project_id": context.get("project_id")}
        batch_hash = _digest([bid, acct, basis, pool_hash, daily_submit_cap])
        batch = {
            "id": bid, "account_id": acct, "region": region, "os_pool_snapshot_id": None,
            "pool_hash": pool_hash, "batch_hash": batch_hash, "expected_pool_hash": pool_hash,
            "daily_submit_cap": daily_submit_cap, "brain_day": now[:10],
            "quota_json": json.dumps({"daily_cap": daily_submit_cap, "selected": len(ids)}),
            "selected_alpha_ids_json": json.dumps(ids), "selection_json": json.dumps(ids),
            "seal_basis_json": json.dumps(basis),
            "projected_impact_json": "{}", "pyramid_after_json": "{}",
            "blockers_json": "[]", "preflight_json": "{}",
            "status": "SEALED", "created_by": context.get("actor", "human"), "confirmation_id": None,
            "confirmed_by": None, "confirmed_at": None, "sealed_at": now, "updated_at": now,
            "finished_at": None,
        }
        with self.db.connect() as conn:
            conn.execute(
                f"INSERT INTO submission_review_batches({', '.join(batch)}) VALUES ({', '.join('?' for _ in batch)})",
                list(batch.values()),
            )
            self._audit(conn, acct, region, "REVIEW_PREVIEW", "OK", batch_id=bid)
        return {**batch, "selected_alpha_ids": ids, "selection": selection}

    def list_reviews(self, region: str | None = None, account: str = "") -> dict[str, Any]:
        acct = self._account(account)
        conds, args = [], []
        if acct:
            conds.append("account_id = ?")
            args.append(acct)
        if region:
            conds.append("region = ?")
            args.append(region.upper())
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        with self.db.connect() as conn:
            rows = []
            for r in conn.execute(
                f"SELECT * FROM submission_review_batches {where} ORDER BY sealed_at DESC LIMIT 100", args
            ):
                d = dict(r)
                d["selected_alpha_ids"] = json.loads(d.get("selected_alpha_ids_json") or "[]")
                d["selection"] = json.loads(d["seal_basis_json"]).get("selection") or self._selection(
                    conn, d["account_id"], d["region"], d["selected_alpha_ids"])
                rows.append(d)
            return {"items": rows}

    def get_review(self, batch_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM submission_review_batches WHERE id = ?", (batch_id,)).fetchone()
        if not row:
            raise KeyError(batch_id)
        d = dict(row)
        d["selected_alpha_ids"] = json.loads(d.get("selected_alpha_ids_json") or "[]")
        d["selection"] = json.loads(d["seal_basis_json"]).get("selection")
        if not d["selection"]:
            with self.db.connect() as conn:
                d["selection"] = self._selection(conn, d["account_id"], d["region"], d["selected_alpha_ids"])
        return d

    def _submitted_today(self, account: str) -> int:
        # UTC timestamps are written by _now_iso. Include pre-receipt batches and
        # staging records, counting each successful alpha only once across sources.
        with self.db.connect() as conn:
            return conn.execute(
                """SELECT count(*) FROM (
                    SELECT alpha_id FROM submission_audit_events
                    WHERE account_id=?1 AND event_type='SUBMISSION_RECEIPT' AND status='OK'
                      AND substr(occurred_at,1,10)=?2
                    UNION SELECT alpha_id FROM submission_staging_items
                    WHERE account_id=?1 AND status='SUBMITTED' AND substr(submitted_at,1,10)=?2
                    UNION SELECT json_extract(o.value,'$.alpha_id')
                    FROM submission_review_batches b, json_each(b.preflight_json,'$.outcomes') o
                    WHERE b.account_id=?1 AND substr(b.finished_at,1,10)=?2
                      AND json_extract(o.value,'$.status')='SUBMITTED'
                      AND NOT EXISTS (SELECT 1 FROM submission_audit_events a
                                      WHERE a.batch_id=b.id AND a.event_type='SUBMISSION_RECEIPT')
                )""", (account, _now_iso()[:10]),
            ).fetchone()[0]

    def _evidence(self, conn, batch, aid, snapshot):
        acct = batch["account_id"]
        try:
            detail = AlphaStore(conn).dossier(acct, aid)
        except KeyError:
            raise PermissionError("OFFICIAL_CHECKS_REQUIRED") from None
        snapshot.update({k: detail[k] for k in (
            "status", "freshness", "evidence_at", "self_corr", "prod_corr", "powerpool_corr",
        )})
        snapshot["checks"] = [{k: c[k] for k in ("name", "result")} for c in detail["submission_tests"]]
        if detail["status"] in {"ACTIVE", "SUBMITTED"} or conn.execute(
            """SELECT 1 FROM submission_audit_events WHERE account_id=?1 AND alpha_id=?2
               AND (event_type='SUBMISSION_RECEIPT' OR status IN ('PENDING','AMBIGUOUS'))
               UNION ALL SELECT 1 FROM submission_staging_items WHERE account_id=?1 AND alpha_id=?2
               AND status='SUBMITTED'
               UNION ALL SELECT 1 FROM submission_review_batches b WHERE account_id=?1 AND
               ((status IN ('QUEUED','RUNNING','VERIFYING','NEEDS_RECONCILE','SUBMITTED')
                 AND EXISTS (SELECT 1 FROM json_each(b.selected_alpha_ids_json) WHERE value=?2))
                OR EXISTS (SELECT 1 FROM json_each(b.preflight_json,'$.outcomes')
                           WHERE value->>'alpha_id'=?2 AND value->>'status' IN ('SUBMITTED','ERROR'))) LIMIT 1""",
            (acct, aid),
        ).fetchone():
            raise PermissionError("ALREADY_SUBMITTED_OR_UNRESOLVED")
        if not detail["dispatch_checks_pass"]:
            raise PermissionError("OFFICIAL_CHECKS_REQUIRED")
        if detail.get("region") and detail["region"] != batch["region"]:
            raise PermissionError("SCOPE_MISMATCH")
        track = self._selection(conn, acct, batch["region"], [aid])[0]["track"]
        sealed = next(item["track"] for item in batch["selection"] if item["alpha_id"] == aid)
        if detail["status"] != "UNSUBMITTED" or (
            submission_context().get("actor") == "bot_auto_submit" and (not track or track != sealed)
        ):
            raise PermissionError("UNRESOLVED_ALPHA")
        if "POWER_POOL" in (sealed, track) and (
            detail["powerpool_corr"] is None or not abs(detail["powerpool_corr"]) < .5
        ):
            raise PermissionError("POWER_POOL_CORRELATION_REQUIRED")

    def confirm_review_batch(
        self, batch_id: str, *, confirmation_id: str, batch_hash: str, pool_hash: str,
    ) -> dict[str, Any]:
        if not confirmation_id.strip():
            raise ValueError("Missing confirmation_id")
        with _DISPATCH_LOCK:
            batch = self.get_review(batch_id)
            context = submission_context()
            actor = context.get("actor", "human")
            acct, region = batch["account_id"], batch["region"]
            ids = batch["selected_alpha_ids"]
            snapshot = {"policy": self._policy(), "quota": json.loads(batch["quota_json"])}
            aid = None
            try:
                if batch["pool_hash"] != pool_hash:
                    raise PermissionError("POOL_CHANGED")
                if batch["batch_hash"] != batch_hash:
                    raise ValueError("BATCH_HASH_MISMATCH")
                if batch["status"] != "SEALED" or not ids or len(ids) != len(set(ids)):
                    raise PermissionError("BATCH_NOT_DISPATCHABLE")
                project = json.loads(batch["seal_basis_json"]).get("project_id")
                if project and project != context.get("project_id"):
                    raise PermissionError("SCOPE_MISMATCH")
                if actor == "bot_auto_submit":
                    params = json.loads(context["row"]["payload_json"])["params"]
                    mission = context["service"]._mission(project, context["row"]["thread_id"])
                    if mission and mission["scope"].get("region", region) != region:
                        raise PermissionError("SCOPE_MISMATCH")
                    if not project or params["alpha_ids"] != ids or any(
                        item["track"] != params["track"] for item in batch["selection"]
                    ):
                        raise PermissionError("SCOPE_MISMATCH")
                ident = self.brain.verified_identity() if self.brain else None
                if not ident:
                    raise PermissionError("WAITING_AUTH")
                if str(ident["account"]) != acct:
                    raise PermissionError("ACCOUNT_CHANGED")
                with self.db.connect() as conn:
                    for aid in ids:
                        snapshot["alpha"] = {}
                        self._evidence(conn, batch, aid, snapshot["alpha"])
            except (ValueError, PermissionError) as exc:
                with self.db.connect() as conn:
                    self._audit(conn, acct, region, "REVIEW_CONFIRM", "BLOCKED", batch_id=batch_id,
                                alpha_id=aid, reason=str(exc), evidence=snapshot)
                raise
            return self._confirm(batch, confirmation_id, actor, str(ident["generation"]))

    def _confirm(self, batch, confirmation_id, actor_id, gen):
        batch_id, acct, region = batch["id"], batch["account_id"], batch["region"]
        ids = batch["selected_alpha_ids"]
        now = _now_iso()
        context = submission_context()
        outcomes = []
        cap = batch["daily_submit_cap"] if batch["daily_submit_cap"] is not None else 4
        abort = None
        for aid in ids:
            # Commit a durable reservation before network I/O, including across stdio workers.
            with self.db.transaction() as conn:
                policy = self._policy()
                if policy.get("daily_submit_cap") is not None:
                    cap = min(cap, policy["daily_submit_cap"])
                submitted = self._submitted_today(acct)
                reserved = conn.execute(
                    "SELECT count(*) FROM submission_audit_events WHERE account_id=? "
                    "AND event_type='REVIEW_CONFIRM' AND status IN ('PENDING','AMBIGUOUS') "
                    "AND substr(occurred_at,1,10)=?", (acct, _now_iso()[:10])).fetchone()[0]
                quota = {"daily_submit_cap": cap, "submitted_today": submitted, "reserved": reserved}
                evidence = {"policy": policy, "quota": quota, "alpha": {}}
                try:
                    self._evidence(conn, batch, aid, evidence["alpha"])
                except PermissionError as exc:
                    abort = str(exc)
                if actor_id == "bot_auto_submit":
                    decision = context["service"].evaluate(context["project_id"], context["row"])
                    if not decision["allowed"]:
                        abort = decision["reason"]
                reason = abort or ("DAILY_SUBMIT_CAP_REACHED" if submitted + reserved >= cap else "")
                if reason:
                    outcomes.append(dict(alpha_id=aid, status="BLOCKED", error=reason, **quota))
                    self._audit(conn, acct, region, "REVIEW_CONFIRM", "BLOCKED", batch_id=batch_id,
                                alpha_id=aid, reason=reason, evidence=evidence)
                    continue
                reservation = self._audit(conn, acct, region, "REVIEW_CONFIRM", "PENDING",
                                          batch_id=batch_id, alpha_id=aid, evidence=evidence)
            self._issue_confirmation(aid, acct, gen)
            try:
                res = self.brain.submit_alpha(aid)
                status = _confirmed_status(res)
                error = "SUBMISSION_UNCONFIRMED"
            except Exception:  # noqa: BLE001 - never persist upstream exception text
                status, error = None, "SUBMIT_REQUEST_FAILED"
            finally:
                self.consume_confirmation(aid, acct, gen)
            stamp, ts = _now_iso(), time.time()
            with self.db.connect() as conn:
                conn.execute("UPDATE submission_audit_events SET status=?,reason=? WHERE id=?",
                             ("OK" if status else "AMBIGUOUS", "" if status else error, reservation))
                if status is None:
                    outcomes.append({"alpha_id": aid, "status": "ERROR", "error": error})
                    continue
                self._audit(conn, acct, region, "SUBMISSION_RECEIPT", "OK", evidence=evidence,
                            alpha_id=aid, batch_id=batch_id, occurred_at=stamp)
                conn.execute(
                    "UPDATE submission_staging_items SET status='SUBMITTED', submitted_at=?, updated_at=? "
                    "WHERE account_id=? AND alpha_id=? AND status='STAGED'", (stamp, stamp, acct, aid))
                # Submission confirms status only. Preserve the official checks' original TTL.
                conn.execute(
                    "UPDATE alpha_records SET status=?, updated_at=?, synced_at=?, source='submission_hub' "
                    "WHERE owner=? AND alpha_id=?", (status, ts, ts, acct, aid))
            outcomes.append({"alpha_id": aid, "status": "SUBMITTED", "response": res})
        all_ok = bool(outcomes) and all(o["status"] == "SUBMITTED" for o in outcomes)
        final_status = "SUBMITTED" if all_ok else "PARTIAL_SUBMITTED"
        audit_status = "OK" if all_ok else "PARTIAL"
        if not any(o["status"] == "SUBMITTED" for o in outcomes):
            final_status = audit_status = "BLOCKED"
        finished = _now_iso()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE submission_review_batches SET status=?, quota_json=?, confirmation_id=?, confirmed_by=?, "
                "confirmed_at=?, updated_at=?, finished_at=?, preflight_json=? WHERE id=?",
                (final_status, json.dumps({**quota, "selected": len(ids), "daily_cap": cap}),
                 confirmation_id, actor_id, now, finished, finished, json.dumps({"outcomes": outcomes}), batch_id),
            )
            self._audit(conn, acct, region, "REVIEW_CONFIRM", audit_status, batch_id=batch_id,
                        evidence={"policy": policy, "quota": quota, "outcomes": [
                            {k: v for k, v in item.items() if k != "response"} for item in outcomes
                        ]})
        return {**self.get_review(batch_id), "outcomes": outcomes}

    def reconcile_review_batch(self, batch_id: str) -> dict[str, Any]:
        batch = self.get_review(batch_id)
        with self.db.connect() as conn:
            self._audit(conn, batch["account_id"], batch["region"], "REVIEW_CONFIRM", "OK", batch_id=batch_id)
        return batch

    def history(self, region: str | None = None, account: str = "") -> dict[str, Any]:
        acct = self._account(account)
        conds, args = [], []
        if acct:
            conds.append("account_id = ?")
            args.append(acct)
        if region:
            conds.append("region = ?")
            args.append(region.upper())
        where = ("WHERE " + " AND ".join(conds)) if conds else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM submission_audit_events {where} ORDER BY occurred_at DESC LIMIT 200",
                args,
            )
            return {"items": [dict(r) for r in rows]}
