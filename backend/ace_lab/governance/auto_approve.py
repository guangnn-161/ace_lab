"""Project and mission approval policy with immutable human gates and UTC budgets."""

import json
import sqlite3
import threading
from types import MappingProxyType

from ..db.repository import LabRepository, Row, utc_now
from ..redaction import redact_obj

PRESETS = MappingProxyType(
    {
        name: MappingProxyType(
            {
                "local_writes": True,
                "zero_spend_quant": True,
                "paid_simulations": paid,
            }
        )
        for name, paid in (("full_research", True), ("zero_spend", False))
    }
)


def classify(kind: str, payload: Row) -> tuple[str, str | None, str | None]:
    """Classify before consulting any configurable policy or mission override."""
    action = payload.get("action") if isinstance(payload, dict) else None
    if not isinstance(action, str):
        action = None
    match kind, action:
        case "submission_proposal", "dispatch_review_batch":
            return "blocked_submit", action, "zero_auto_submit"
        case "bridge_proposal", "stage_draft":
            return "local_writes", action, None
        case "bridge_proposal", _:
            return "blocked_external", action, "external_bridge_requires_human"
        case (("note" | "memory" | "watch" | "dashboard"), _):
            return "local_writes", action, None
        case (
            ("master_proposal" | "super_proposal"),
            ("pause" | "stop" | "switch_strategy" | "reconcile"),
        ):
            return "zero_spend_quant", action, None
        case "master_proposal", ("verify" | "catalog_refresh"):
            return "zero_spend_quant", action, None
        case "submission_proposal", ("classify_and_stage" | "create_review_preview"):
            return "zero_spend_quant", action, None
        case (("master_proposal" | "super_proposal"), ("start" | "resume")):
            return "paid_simulations", action, None
        case "super_proposal", "preview_selections":
            return "paid_simulations", action, None
        case _:
            return "unknown", action, "unknown_proposal_type"


def _put(db: sqlite3.Connection, key: str, value) -> None:
    db.execute(
        "INSERT INTO kv(key,value_json,updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, "
        "updated_at=excluded.updated_at",
        (key, json.dumps(value, ensure_ascii=False, allow_nan=False), utc_now()),
    )


class AutoApproveService:
    def __init__(self, repo: LabRepository, workspace, events, quant=None):
        self.repo = repo
        self.workspace = workspace
        self.events = events
        self.quant = quant
        self._lock = threading.RLock()

    def _policy(self, project_id: str) -> Row:
        return self.repo.kv_get(
            f"auto_approve.policy.{project_id}",
            {
                "enabled": False,
                "kill_switch": False,
                "preset": "full_research",
                "rules": dict(PRESETS["full_research"]),
                "max_sims_per_approval": 30,
                "max_daily_auto_sims": 120,
                "updated_at": utc_now(),
            },
        )

    def _usage(self, project_id: str, day: str) -> Row:
        return self.repo.kv_get(
            f"auto_approve.usage.{project_id}.{day}",
            {
                "date": day,
                "auto_approved_count": 0,
                "auto_sims_used": 0,
                "by_category": {},
            },
        )

    def _mission(self, project_id: str, thread_id: str | None) -> Row | None:
        if not thread_id:
            return None
        items = self.repo.kv_get(f"missions.project.{project_id}", [])
        return next((m for m in items if m.get("thread_id") == thread_id), None)

    def _publish(self, project_id: str, policy: Row) -> None:
        if self.events is not None:
            self.events.publish_sync(
                "auto_approve.updated",
                {
                    "project_id": project_id,
                    "enabled": policy["enabled"],
                    "kill_switch": policy["kill_switch"],
                },
                project_id=project_id,
            )

    def _audit(self, db, project_id: str, row: Row, ev: Row) -> None:
        key = f"auto_approve.log.{project_id}"
        entry = {
            "at": utc_now(),
            "pending_id": row.get("id"),
            "title": row["title"],
            "kind": row["kind"],
            "action": ev.get("action"),
            "category": ev["category"],
            "decision": ev["decision"],
            "reason": ev["reason"],
            "estimated_sims": ev.get("estimated_sims", 0),
            "mission_id": ev.get("mission_id"),
        }
        safe = redact_obj(entry, self.workspace.settings.katyusha_token)
        _put(db, key, [safe, *self.repo.kv_get(key, [])[:99]])

    def get_state(self, project_id: str) -> Row:
        self.workspace.get_project(project_id)
        with self._lock:
            return {
                "policy": self._policy(project_id),
                "usage_today": self._usage(project_id, utc_now()[:10]),
                "recent_log": self.repo.kv_get(f"auto_approve.log.{project_id}", [])[:100],
                "hard_blocked": ["submission_proposal:dispatch_review_batch"],
            }

    def update_policy(
        self,
        project_id: str,
        *,
        enabled: bool | None = None,
        kill_switch: bool | None = None,
        preset: str | None = None,
        rules: Row | None = None,
        max_sims_per_approval: int | None = None,
        max_daily_auto_sims: int | None = None,
    ) -> Row:
        self.workspace.get_project(project_id)
        with self._lock, self.repo.connection(write=True) as db:
            policy = self._policy(project_id)
            if enabled and policy["kill_switch"] and kill_switch is not False:
                raise ValueError("kill_switch_active")
            if kill_switch is not None:
                policy["kill_switch"] = kill_switch
            if enabled is not None:
                policy["enabled"] = enabled
            if policy["kill_switch"]:
                policy["enabled"] = False
            if preset is not None and preset not in (*PRESETS, "custom"):
                raise ValueError("Invalid preset")
            if rules is not None:
                for key, value in rules.items():
                    if key not in PRESETS["full_research"] or type(value) is not bool:
                        raise ValueError("Invalid auto-approve rule")
                    policy["rules"][key] = value
                policy["preset"] = next(
                    (name for name, values in PRESETS.items() if policy["rules"] == values),
                    "custom",
                )
            elif preset is not None:
                policy["preset"] = preset
                if preset in PRESETS:
                    policy["rules"] = dict(PRESETS[preset])
            if max_sims_per_approval is not None:
                policy["max_sims_per_approval"] = max(0, min(500, int(max_sims_per_approval)))
            if max_daily_auto_sims is not None:
                policy["max_daily_auto_sims"] = max(0, min(5000, int(max_daily_auto_sims)))
            policy["updated_at"] = utc_now()
            _put(db, f"auto_approve.policy.{project_id}", policy)
        self._publish(project_id, policy)
        return self.get_state(project_id)

    def set_kill_switch(self, project_id: str, active: bool, missions=None) -> Row:
        self.workspace.get_project(project_id)
        with self._lock, self.repo.connection(write=True) as db:
            policy = self._policy(project_id)
            policy.update(kill_switch=active, enabled=False, updated_at=utc_now())
            _put(db, f"auto_approve.policy.{project_id}", policy)
            paused = missions.pause_for_kill_switch(db, project_id) if active and missions else []
            self._audit(
                db,
                project_id,
                {"title": "Kill switch", "kind": "control"},
                {
                    "category": "control",
                    "decision": "denied" if active else "released",
                    "reason": "kill_switch_activated" if active else "kill_switch_released",
                },
            )
        for mission in paused:
            missions._publish_update(mission)
        self._publish(project_id, policy)
        return self.get_state(project_id)

    def estimate_sims(self, kind: str, payload: Row, mission: Row | None = None) -> int:
        category, action, _ = classify(kind, payload)
        if category != "paid_simulations":
            return 0
        params = payload.get("params")
        if not isinstance(params, dict):
            params = {}
        run_id = params.get("run_id")
        if self.quant is not None and isinstance(run_id, str) and run_id:
            prefix = "mr" if kind == "master_proposal" else "ms"
            with self.quant.db.connect() as db:
                run = db.execute(f"SELECT * FROM {prefix}_runs WHERE id=?", (run_id,)).fetchone()
                if run:
                    if action == "preview_selections":
                        return max(1, run["preview_cap"] - run["preview_used"])
                    remaining = max(0, run["send_cap"] - run["send_used"])
                    fresh = 0
                    if params.get("quote_id"):
                        quote = db.execute(
                            f"SELECT json_extract(response_json,'$.fresh') FROM {prefix}_transitions "
                            "WHERE owner=? AND run_id=? AND event='quote' "
                            "AND json_extract(response_json,'$.quote_id')=?",
                            (run["owner"], run_id, params["quote_id"]),
                        ).fetchone()
                        if quote and type(quote[0]) is int and quote[0] > 0:
                            fresh = quote[0]
                    return (
                        min(fresh, remaining) if fresh and remaining else max(1, remaining or fresh)
                    )
        for value in (
            params.get("estimated_sims"),
            params.get("send_cap"),
            (mission or {}).get("send_cap"),
        ):
            if type(value) is int and value > 0:
                return value
        return 1

    def evaluate(self, project_id: str, row: Row) -> Row:
        try:
            payload = json.loads(row.get("payload_json") or "{}")
        except (ValueError, TypeError, RecursionError):
            payload = {}
        mission = self._mission(project_id, row.get("thread_id"))
        kind = row["kind"]
        category, action, block = classify(kind, payload)

        def result(decision: str, reason: str, sims: int = 0) -> Row:
            return {
                "allowed": decision == "approved",
                "decision": decision,
                "reason": reason,
                "category": category,
                "action": action,
                "estimated_sims": sims,
                "mission_id": mission["id"] if mission else None,
            }

        if block:
            return result("denied", block)
        policy = self._policy(project_id)
        if policy["kill_switch"]:
            return result("denied", "kill_switch_active")
        mode = (mission or {}).get("auto_approve_mode", "inherit")
        cap = policy["max_sims_per_approval"]
        if mode == "off":
            return result("skipped", "mission_manual_only")
        if mode in PRESETS:
            rules = PRESETS[mode]
            reason = "mission_override"
            if mode == "full_research" and (send_cap := int(mission.get("send_cap") or 0)) > 0:
                cap = min(cap, send_cap)
        else:
            if not policy["enabled"]:
                return result("skipped", "policy_disabled")
            rules = policy["rules"]
            reason = "policy_matched"
        if not rules.get(category, False):
            return result("skipped", f"category_disabled:{category}")
        sims = 0
        if category == "paid_simulations":
            try:
                sims = self.estimate_sims(kind, payload, mission)
            except sqlite3.Error as exc:
                return result("error", type(exc).__name__)
            if sims > cap:
                return result("skipped", "exceeds_per_approval_sim_cap", sims)
            usage = self._usage(project_id, utc_now()[:10])
            if usage["auto_sims_used"] + sims > policy["max_daily_auto_sims"]:
                return result("skipped", "exceeds_daily_sim_cap", sims)
        return result("approved", reason, sims)

    @staticmethod
    def _adjust(db, project_id: str, usage: Row, ev: Row, delta: int) -> None:
        usage["auto_sims_used"] += delta * ev["estimated_sims"]
        usage["auto_approved_count"] += delta
        counts, category = usage["by_category"], ev["category"]
        counts[category] = counts.get(category, 0) + delta
        if not counts[category]:
            del counts[category]
        _put(db, f"auto_approve.usage.{project_id}.{usage['date']}", usage)

    def maybe_approve(self, pending_service, row: Row) -> Row:
        # BEGIN IMMEDIATE also serializes API and stdio workers sharing the repository.
        with self._lock, self.repo.connection(write=True) as db:
            current = db.execute(
                "SELECT * FROM pending_writes WHERE id=? AND project_id=? AND status='pending'",
                (row["id"], row["project_id"]),
            ).fetchone()
            if not current:
                return {"approved": False, "decision": "skipped", "reason": "already_resolved"}
            row = dict(current)
            project_id = row["project_id"]
            ev = self.evaluate(project_id, row)
            policy = self._policy(project_id)
            if ev["allowed"]:
                day = utc_now()[:10]
                usage = self._usage(project_id, day)
                sims = ev["estimated_sims"]
                if sims and usage["auto_sims_used"] + sims > policy["max_daily_auto_sims"]:
                    ev.update(allowed=False, decision="skipped", reason="exceeds_daily_sim_cap")
                else:
                    self._adjust(db, project_id, usage, ev, 1)
            if not ev["allowed"]:
                if not (policy["enabled"] or policy["kill_switch"] or ev["decision"] == "denied"):
                    mission = self._mission(project_id, row.get("thread_id")) or {}
                    if mission.get("auto_approve_mode", "inherit") == "inherit":
                        return {**ev, "approved": False}
                self._audit(db, project_id, row, ev)
        if not ev["allowed"]:
            self._publish(project_id, policy)
            return {**ev, "approved": False}

        # Approval commits separately and can synchronously call the mission orchestrator.
        try:
            approved_row = pending_service.approve(row["id"])
        except Exception as exc:  # noqa: BLE001 - preserve manual approval after adapter errors
            reason = getattr(exc, "code", type(exc).__name__)
            if isinstance(exc, ValueError) and str(exc) == "invalid_pending_status":
                ev.update(allowed=False, decision="skipped", reason="already_resolved")
            else:
                ev.update(decision="error", reason=reason, error=reason)
            outcome = {**ev, "approved": False}
        else:
            outcome = {**ev, "approved": True, "row": approved_row}
        with self._lock, self.repo.connection(write=True) as db:
            if not outcome["approved"]:
                # Roll back on the reservation's UTC day even if the call crossed midnight.
                self._adjust(db, project_id, self._usage(project_id, day), ev, -1)
            self._audit(db, project_id, row, ev)
        self._publish(project_id, self._policy(project_id))
        return outcome

    def sweep_pending(self, pending_service, project_id: str) -> Row:
        self.workspace.get_project(project_id)
        groups = {"approved": [], "skipped": [], "denied": [], "errors": []}
        rows = self.repo.list_pending_writes(project_id, "pending")
        # list_pending_writes returns rowid order, retained for equal timestamps.
        for row in sorted(rows, key=lambda item: item["created_at"]):
            decision = self.maybe_approve(pending_service, row)["decision"]
            groups["errors" if decision == "error" else decision].append(row["id"])
        return {**groups, "state": self.get_state(project_id)}
