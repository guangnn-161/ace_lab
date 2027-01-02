"""Project and mission approval policy with immutable human gates and UTC budgets."""

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from types import EllipsisType, MappingProxyType
from typing import TypedDict

from ..db.repository import LabRepository, Row, utc_now
from ..redaction import redact_obj


class AutoApprovePolicy(TypedDict):
    enabled: bool
    kill_switch: bool
    allow_bot_submit: bool
    daily_submit_cap: int | None
    preset: str
    rules: Row
    max_sims_per_approval: int | None
    max_daily_auto_sims: int | None
    updated_at: str


# Internal context only. Neither MCP arguments nor HTTP request bodies select an actor.
_context: ContextVar[Row | None] = ContextVar("submission_context", default=None)


def submission_context() -> Row:
    return _context.get() or {}


@contextmanager
def submission_scope(service, project_id, *, actor="human", row=None):
    token = _context.set({"service": service, "project_id": project_id, "actor": actor, "row": row})
    try:
        yield
    finally:
        _context.reset(token)


def zero_auto_submit(db) -> bool:
    context = submission_context()
    service = context.get("service") or getattr(db, "auto_approve", None)
    if service is None:
        return True
    project_id = context.get("project_id")
    if not project_id:
        projects = service.repo.list_projects()
        if len(projects) != 1:
            return True
        project_id = projects[0]["id"]
    return not service.submission_policy(project_id)["bot_submit_effective_enabled"]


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
    if not isinstance(payload, dict):
        return "unknown", None, "unknown_proposal_type"
    action = payload.get("action")
    if not isinstance(action, str):
        action = None
    if kind == "submission_proposal" and action == "dispatch_review_batch":
        return "bot_submit", action, None
    if kind == "bridge_proposal" and action != "stage_draft":
        return "blocked_external", action, "external_bridge_requires_human"
    words = set(re.findall(r"[a-z0-9]+", f"{kind} {action or ''}".lower()))
    if words & {"submit", "dispatch", "confirm"}:
        return "blocked_submit", action, "zero_auto_submit"
    if words & {"credential", "credentials", "auth", "authentication", "security", "permission",
                "permissions", "signout", "logout", "forget", "password", "token", "secret",
                "login", "signin", "reauth", "oauth"} or {"sign", "out"} <= words:
        return "blocked_security", action, "security_requires_human"
    if words & {"scope", "scopes"}:
        return "blocked_scope", action, "scope_change_requires_human"
    if words & {"external", "cost", "purchase", "billing", "charge", "payment"}:
        return "blocked_external", action, "external_bridge_requires_human"
    if words & {"delete", "clear", "prune", "drop", "reset", "destroy", "wipe"}:
        return "blocked_destructive", action, "destructive_requires_human"
    match kind, action:
        case "bridge_proposal", "stage_draft":
            return "local_writes", action, None
        case (("note" | "memory" | "watch" | "dashboard"), None) if "action" not in payload:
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

    def _policy(self, project_id: str) -> AutoApprovePolicy:
        policy = self.repo.kv_get(
            f"auto_approve.policy.{project_id}",
            {
                "enabled": False,
                "kill_switch": False,
                "preset": "full_research",
                "rules": dict(PRESETS["full_research"]),
                "max_sims_per_approval": None,
                "max_daily_auto_sims": None,
                "updated_at": utc_now(),
            },
        )

        policy.setdefault("allow_bot_submit", False)
        policy.setdefault("daily_submit_cap", 4)
        return policy

    def submission_policy(self, project_id: str, policy: AutoApprovePolicy | None = None) -> Row:
        if policy is None:
            policy = self._policy(project_id)
        settings = self.workspace.settings
        override = settings.bot_submit_env_override
        global_enabled = settings.bot_submit_enabled if override is None else override
        effective = (
            override is not False and policy["enabled"] is True and policy["kill_switch"] is False
            and (global_enabled or policy["allow_bot_submit"] is True)
        )
        return {
            "enabled": policy["enabled"], "kill_switch": policy["kill_switch"],
            "allow_bot_submit": policy["allow_bot_submit"],
            "daily_submit_cap": policy["daily_submit_cap"],
            "bot_submit_effective_enabled": effective,
            "bot_submit_global_enabled": global_enabled,
            "bot_submit_global_locked": override is False,
            "bot_submit_env_override": override,
        }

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
        if ev["category"] == "bot_submit":
            entry.update(actor="bot_auto_submit", thread_id=row.get("thread_id"), outcome=ev.get("outcome"),
                         proposal_id=row.get("id"), policy=self.submission_policy(project_id))
        safe = redact_obj(entry, self.workspace.settings.katyusha_token)
        _put(db, key, [safe, *self.repo.kv_get(key, [])[:99]])

    def get_state(self, project_id: str) -> Row:
        self.workspace.get_project(project_id)
        with self._lock:
            policy = self._policy(project_id)
            submit = self.submission_policy(project_id, policy)
            return {
                **submit,
                "policy": {**policy, **submit},
                "usage_today": self._usage(project_id, utc_now()[:10]),
                "recent_log": self.repo.kv_get(f"auto_approve.log.{project_id}", [])[:100],
                "hard_blocked": [] if submit["bot_submit_effective_enabled"] else ["submission_proposal:dispatch_review_batch"],
            }

    def update_policy(
        self,
        project_id: str,
        *,
        enabled: bool | None = None,
        kill_switch: bool | None = None,
        allow_bot_submit: bool | None = None,
        daily_submit_cap: int | None | EllipsisType = ...,
        preset: str | None = None,
        rules: Row | None = None,
        max_sims_per_approval: int | None | EllipsisType = ...,
        max_daily_auto_sims: int | None | EllipsisType = ...,
        missions=None,
    ) -> Row:
        self.workspace.get_project(project_id)
        with self._lock, self.repo.connection(write=True) as db:
            policy = self._policy(project_id)
            if enabled and policy["kill_switch"] and kill_switch is not False:
                raise ValueError("kill_switch_active")
            if allow_bot_submit is not None:
                if type(allow_bot_submit) is not bool:
                    raise ValueError("Invalid allow_bot_submit")
                policy["allow_bot_submit"] = allow_bot_submit
            if daily_submit_cap is not ...:
                if daily_submit_cap is not None and (
                    type(daily_submit_cap) is not int or not 0 <= daily_submit_cap < 2**63
                ):
                    raise ValueError("Invalid daily_submit_cap")
                policy["daily_submit_cap"] = daily_submit_cap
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
            for key, cap in (("max_sims_per_approval", max_sims_per_approval),
                             ("max_daily_auto_sims", max_daily_auto_sims)):
                if cap is ...:
                    continue
                if cap is not None and (type(cap) is not int or cap < 0):
                    raise ValueError(f"Invalid {key}")
                policy[key] = cap
            paused = missions.pause_for_kill_switch(db, project_id) if kill_switch and missions else []
            policy["updated_at"] = utc_now()
            _put(db, f"auto_approve.policy.{project_id}", policy)
        for mission in paused:
            missions._publish_update(mission)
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
                    policy = json.loads(run["policy_json"])
                    if action == "preview_selections":
                        count = db.execute(
                            "SELECT count(*) FROM ms_components WHERE owner=? AND run_id=? AND kind='SELECTION'",
                            (run["owner"], run_id),
                        ).fetchone()[0]
                        if policy.get("unlimited_previews"):
                            return count
                        return min(count, run["preview_cap"] - run["preview_used"])
                    unlimited = bool(policy.get("unlimited_round_size"))
                    remaining = max(0, run["send_cap"] - run["send_used"])
                    if not unlimited and not remaining:
                        return 0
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
                    # A quote cannot shrink the actual staged worker snapshot.
                    table = "mr_run_candidates" if prefix == "mr" else "ms_pairs"
                    staged = db.execute(
                        f"SELECT count(*) FROM {table} WHERE owner=? AND run_id=? AND state='STAGED'",
                        (run["owner"], run_id),
                    ).fetchone()[0]
                    if staged:
                        return staged if unlimited else min(remaining, staged)
                    if prefix == "mr" and policy.get("auto_feed_spec") is not None:
                        from ..quant.formula_search import FormulaSpec

                        count = FormulaSpec.from_dict(policy["auto_feed_spec"]).count
                        return count if unlimited else min(count, remaining)
                    if unlimited:
                        return fresh
                    return min(fresh, remaining) if fresh and remaining else max(1, remaining or fresh)
        for value in (
            params.get("estimated_sims"),
            params.get("send_cap"),
            (mission or {}).get("send_cap"),
        ):
            if type(value) is int and value > 0:
                return value
        return 1

    def _in_scope(self, project_id: str, kind: str, payload: Row, mission: Row | None) -> bool:
        def matches(data: Row) -> bool:
            if any(data.get(key, project_id) != project_id for key in ("project_id", "project_ref")):
                return False
            if not mission:
                return not data.get("mission_id")
            if data.get("mission_id", mission["id"]) != mission["id"]:
                return False
            if data.get("track", mission["track"]) != mission["track"]:
                return False
            return all(data.get(k, v) == v for k, v in mission["scope"].items())

        params = payload.get("params", {})
        if not isinstance(params, dict):
            return False
        for data in (payload, params):
            if not matches(data):
                return False
            scopes = data.get("scopes", [])
            if not isinstance(scopes, list) or any(not isinstance(s, dict) or not matches(s) for s in scopes):
                return False
            for key in ("scope", "settings"):
                if key in data and (not isinstance(data[key], dict) or not matches(data[key])):
                    return False
        if kind not in {"master_proposal", "super_proposal"}:
            return True
        regular = kind == "master_proposal"
        if mission and mission["target_view"] != ("master" if regular else "super"):
            return False
        run_id = params.get("run_id") or payload.get("run_id")
        if not run_id:
            return True
        if self.quant is None:
            return mission is None
        prefix = "mr" if regular else "ms"
        with self.quant.db.connect() as db:
            run = db.execute(f"SELECT * FROM {prefix}_runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                return mission is None
            if run["project_ref"] != project_id and (mission or run["project_ref"] != "ace-lab"):
                return False
            if not mission:
                return True
            if regular and run["track"] != mission["track"]:
                return False
            scopes = db.execute(
                f"SELECT * FROM {prefix}_run_scopes WHERE owner=? AND run_id=?", (run["owner"], run_id)
            ).fetchall()
            if regular:
                from ..quant.trial_ledger import scope_settings

                for scope in scopes:
                    settings = scope_settings(scope)
                    settings["instrument"] = settings["instrumentType"]
                    if not matches(settings):
                        return False
                return bool(scopes)
            return bool(scopes) and all(matches(dict(s)) for s in scopes)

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
        if category == "bot_submit":
            submit = self.submission_policy(project_id, policy)
            if submit["bot_submit_global_locked"]:
                return result("denied", "bot_submit_global_locked")
            if not (submit["allow_bot_submit"] or submit["bot_submit_global_enabled"]):
                return result("denied", "zero_auto_submit")
            if not submit["bot_submit_effective_enabled"]:
                return result("denied", "kill_switch_active" if submit["kill_switch"] else "policy_disabled")
            thread = self.repo.get("agent_threads", row.get("thread_id"))
            if (not thread or thread["access"] != "read_write" or thread["project_id"] != project_id
                    or row.get("project_id") != project_id or not self.repo.get("projects", project_id)):
                return result("denied", "scope_change_requires_human")
            if self.quant is None:
                return result("denied", "external_bridge_requires_human")
        if policy["kill_switch"]:
            return result("denied", "kill_switch_active")
        if mission and mission.get("paused"):
            return result("skipped", "mission_paused")
        if row.get("project_id", project_id) != project_id or not isinstance(payload, dict):
            return result("denied", "scope_change_requires_human")
        try:
            if not self._in_scope(project_id, kind, payload, mission):
                return result("denied", "scope_change_requires_human")
        except (sqlite3.Error, ValueError, TypeError) as exc:
            return result("error", type(exc).__name__)
        mode = (mission or {}).get("auto_approve_mode", "inherit")
        cap = policy["max_sims_per_approval"]
        if mode == "off":
            return result("skipped", "mission_manual_only")
        if category == "bot_submit":
            return result("approved", "bot_auto_submit")
        if mode in PRESETS:
            rules = PRESETS[mode]
            reason = "mission_override"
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
            except (sqlite3.Error, ValueError, TypeError) as exc:
                return result("error", type(exc).__name__)
            if sims == 0:
                return result("skipped", "no_remaining_work")
            if mission and mission.get("send_cap") is not None:
                used = self.repo.kv_get(f"auto_approve.campaign.{mission['id']}", 0)
                remaining = mission["send_cap"] - used
                cap = remaining if cap is None else min(cap, remaining)
            if cap is not None and sims > cap:
                return result("skipped", "exceeds_per_approval_sim_cap", sims)
            usage = self._usage(project_id, utc_now()[:10])
            daily = policy["max_daily_auto_sims"]
            if daily is not None and usage["auto_sims_used"] + sims > daily:
                return result("skipped", "exceeds_daily_sim_cap", sims)
        return result("approved", reason, sims)

    def maybe_approve(self, pending_service, row: Row) -> Row:
        project_id = row["project_id"]
        ev: Row = {}

        def reserve(db, current: Row) -> bool:
            if current["project_id"] != project_id:
                raise ValueError("invalid_pending_status")
            ev.update(self.evaluate(project_id, current))
            # Hub dispatch has its own per-alpha reservations. Count only completed approvals.
            if ev["allowed"] and ev["category"] == "bot_submit":
                return True
            return record(db, current)

        def record(db, current: Row) -> bool:
            policy = self._policy(project_id)
            if ev["allowed"]:
                usage = self._usage(project_id, utc_now()[:10])
                sims = ev["estimated_sims"]
                daily = policy["max_daily_auto_sims"]
                if sims and daily is not None and usage["auto_sims_used"] + sims > daily:
                    ev.update(allowed=False, decision="skipped", reason="exceeds_daily_sim_cap")
                else:
                    usage["auto_sims_used"] += sims
                    usage["auto_approved_count"] += 1
                    counts, category = usage["by_category"], ev["category"]
                    counts[category] = counts.get(category, 0) + 1
                    _put(db, f"auto_approve.usage.{project_id}.{usage['date']}", usage)
                    if sims and ev["mission_id"]:
                        key = f"auto_approve.campaign.{ev['mission_id']}"
                        _put(db, key, self.repo.kv_get(key, 0) + sims)
            if policy["enabled"] or ev["decision"] != "skipped" or ev["mission_id"]:
                self._audit(db, project_id, current, ev)
            return ev["allowed"]

        try:
            resolved = pending_service.approve(row["id"], reserve=reserve)
        except Exception as exc:  # Never log upstream exception text.
            if isinstance(exc, ValueError) and str(exc) == "invalid_pending_status":
                return {"approved": False, "decision": "skipped", "reason": "already_resolved"}
            if not ev:
                raise
            reason = getattr(exc, "code", type(exc).__name__)
            ev.update(allowed=False, decision="error", reason=reason, error=reason)
            with self.repo.connection(write=True) as db:
                self._audit(db, project_id, row, ev)
        else:
            if ev["allowed"]:
                if ev["category"] == "bot_submit":
                    receipt = pending_service.receipt(resolved) or {}
                    ev["outcome"] = receipt.get("response", {}).get("status")
                    with self.repo.connection(write=True) as db:
                        record(db, resolved)
                ev["row"] = resolved
        if ev["reason"] != "policy_disabled":
            self._publish(project_id, self._policy(project_id))
        return {**ev, "approved": ev["allowed"]}

    def sweep_pending(self, pending_service, project_id: str) -> Row:
        self.workspace.get_project(project_id)
        groups = {"approved": [], "skipped": [], "denied": [], "errors": []}
        rows = self.repo.list_pending_writes(project_id, "pending")
        # list_pending_writes returns rowid order, retained for equal timestamps.
        for row in sorted(rows, key=lambda item: item["created_at"]):
            decision = self.maybe_approve(pending_service, row)["decision"]
            groups["errors" if decision == "error" else decision].append(row["id"])
        return {**groups, "state": self.get_state(project_id)}
