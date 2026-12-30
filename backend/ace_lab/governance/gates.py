"""Evaluate research evidence with fixed machine checks."""

import json
import math
from datetime import datetime
from typing import Any

from ..api.events import EventHub
from ..db.repository import LabRepository, Row
from ..redaction import redact_obj

GATES = ("data_integrity", "hypothesis_register", "causality_check", "overfit_check")
FORBIDDEN = {"passed", "verdict", "thresholds", "override", "result"}


def contains_key(value: Any, keys: set[str]) -> bool:
    if isinstance(value, dict):
        return bool(value.keys() & keys) or any(contains_key(v, keys) for v in value.values())
    return isinstance(value, list) and any(contains_key(v, keys) for v in value)


def _checks(item: Row, gate: str, inputs: Row) -> list[Row]:
    checks = []

    def check(name, value, threshold, ok):
        note = "" if ok else "Missing input" if value is None else "Invalid or outside threshold"
        checks.append(
            {"name": name, "value": value, "threshold": threshold, "ok": ok, "note": note}
        )

    def numeric(name, minimum, maximum=None):
        value = inputs.get(name)
        valid = type(value) is int or (type(value) is float and math.isfinite(value))
        ok = valid and value >= minimum and (maximum is None or value <= maximum)
        check(name, value if valid else None, maximum if maximum is not None else minimum, ok)

    if gate == "data_integrity":
        numeric("row_count", 100)
        numeric("missing_ratio", 0, 0.05)
        start, end = inputs.get("date_start"), inputs.get("date_end")
        try:
            ordered = datetime.fromisoformat(start) < datetime.fromisoformat(end)
        except (TypeError, ValueError):
            ordered = False
        check("date_range", [start, end], "date_start < date_end", ordered)
        check("has_source", inputs.get("has_source"), True, inputs.get("has_source") is True)
    elif gate == "hypothesis_register":
        for name, minimum in (("title", 5), ("body", 20), ("falsification_rule", 10)):
            text = item[name] or ""
            length = len(text.strip() if name == "falsification_rule" else text)
            check(name, length, minimum, length >= minimum)
        for name in ("horizon", "benchmark"):
            check(name, bool(item[name]), True, bool(item[name]))
    elif gate == "causality_check":
        numeric("cutoff_invariant_count", 3)
        leak = inputs.get("future_leak_detected")
        check("future_leak_detected", leak, False, leak is False)
        numeric("execution_lag_bars", 1)
    elif gate == "overfit_check":
        for name in ("sharpe_oos", "wfe", "deflated_sharpe"):
            numeric(name, 0.5)
        numeric("trials_count", 1)
    else:
        raise ValueError("unknown_gate")
    return checks


class GateService:
    def __init__(
        self, repo: LabRepository, events: EventHub | None = None, *, token: str | None = None
    ):
        self.repo = repo
        self.events = events
        self.token = token

    def create_item(
        self, project_id: str, kind: str, title: str, body: str, author: str, **fields
    ) -> Row:
        if fields.keys() & FORBIDDEN:
            raise ValueError("gate_override_forbidden")
        if fields.get("thread_id") is not None:
            thread = self.repo.get("agent_threads", fields["thread_id"])
            if not thread or thread["project_id"] != project_id:
                raise ValueError("invalid_thread")
        return self.repo.create_research_item(
            project_id,
            kind,
            **redact_obj(dict(title=title, body=body, author=author, **fields), self.token),
        )

    def list_items(self, project_id: str) -> list[Row]:
        return self.repo.list_rows("research_items", project_id=project_id)

    def run_gate(self, research_item_id: str, gate_name: str, payload: Row | None = None) -> Row:
        if contains_key(payload, FORBIDDEN):
            raise ValueError("gate_override_forbidden")
        if payload is not None and not isinstance(payload, dict):
            raise ValueError("invalid_payload")
        item = self.repo.get("research_items", research_item_id)
        if not item:
            raise KeyError(research_item_id)
        evidence = json.loads(item["evidence_json"])
        inputs = evidence if isinstance(evidence, dict) else {}
        checks = _checks(item, gate_name, {**inputs, **(payload or {})})
        failed = [c["name"] for c in checks if not c["ok"]]
        summary = "Failed checks: " + ", ".join(failed) if failed else "All checks passed"
        run = self.repo.record_gate_run(
            item["project_id"],
            research_item_id,
            gate_name,
            not failed,
            redact_obj(checks, self.token),
            summary,
        )
        if self.events:
            self.events.publish_sync("gate.completed", run, project_id=item["project_id"])
        return run
