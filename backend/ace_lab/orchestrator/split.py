"""Bounded split execution with an optional independent read-only review."""

from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel, ConfigDict, Field

from ..db.repository import Row
from ..redaction import redact_text
from .routing import Agent
from .supervisor import AgentSupervisor, SplitGrant, thread_title


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=160)
    brief: str = Field(min_length=1)
    agent_id: Agent | None = None


class SplitOrchestrator:
    def __init__(self, supervisor: AgentSupervisor):
        self.supervisor = supervisor
        self.repo = supervisor.repo

    def _worker(self, part: Row):
        response = self.supervisor.send_message(part["child_thread_id"], part["brief"])
        part["state"] = "done" if response["thread"]["status"] == "ready" else "failed"
        part["summary"] = (response["message"] or {}).get("content", "")[:4000]

    def execute_split(
        self,
        parent_thread_id: str,
        mode: str,
        parts: list[Row],
        verifier_agent_id: str | None = None,
    ) -> Row:
        parent = self.supervisor.get_thread(parent_thread_id)
        if parent["access"] != "read_write":
            raise PermissionError("access_denied")
        grant = SplitGrant.model_validate(
            self.repo.kv_get(f"thread.split_grant.{parent_thread_id}", {})
        )
        if mode not in ("parallel", "sequential"):
            raise ValueError("invalid_split_mode")
        if not 1 <= len(parts) <= grant.max_workers:
            raise ValueError("split_limit_exceeded")

        routing = self.supervisor.routing
        verifier = grant.verifier_agent_id if verifier_agent_id is None else verifier_agent_id
        items = []
        for raw in parts:
            part = _Part.model_validate(raw)
            agent = part.agent_id or routing.resolve_agent(role="worker")
            items.append(
                {
                    "title": thread_title(part.title),
                    "brief": redact_text(part.brief),
                    "agent_id": agent,
                    "child_thread_id": None,
                    "state": "pending",
                    "summary": "",
                }
            )
        agents = {item["agent_id"] for item in items}
        if verifier is not None:
            agents.add(verifier)
        if grant.allowed_agents and not agents.issubset(grant.allowed_agents):
            raise PermissionError("agent_not_allowed")
        for agent in agents:
            routing.command(agent)
        if verifier is not None:
            self.supervisor.personas.clamp_access("critic", "read")

        run = self.repo.create_split_run(parent_thread_id, mode, grant.max_workers, items, verifier)
        run_id = run["id"]
        try:
            for item in items:
                child = self.supervisor.create_thread(
                    parent["project_id"],
                    item["title"],
                    agent_id=item["agent_id"],
                    parent_thread_id=parent_thread_id,
                )
                item.update(child_thread_id=child["id"], state="running")
            self.repo.update_split_run(run_id, parts=items)
            if mode == "parallel":
                with ThreadPoolExecutor(max_workers=grant.max_workers) as pool:
                    list(pool.map(self._worker, items))
            else:
                for item in items:
                    self._worker(item)
            if any(item["state"] != "done" for item in items):
                return self.repo.update_split_run(run_id, state="failed", parts=items)
            if verifier is not None:
                self.repo.update_split_run(run_id, state="verifying", parts=items)
                critic = self.supervisor.create_thread(
                    parent["project_id"],
                    "Cross-check",
                    agent_id=verifier,
                    persona_id="critic",
                    requested_access="read",
                    parent_thread_id=parent_thread_id,
                )
                prompt = "Cross-check these worker reports:\n" + "\n".join(
                    f"{item['title']}: {item['summary']}" for item in items
                )
                review = self.supervisor.send_message(critic["id"], prompt)
                # Store one review on the first part without counting it against the worker limit.
                items[0].update(
                    verifier_thread_id=critic["id"],
                    verifier_summary=(review["message"] or {}).get("content", ""),
                )
                if review["thread"]["status"] != "ready":
                    return self.repo.update_split_run(run_id, state="failed", parts=items)
            return self.repo.update_split_run(run_id, state="done", parts=items)
        except Exception:
            self.repo.update_split_run(run_id, state="failed", parts=items)
            raise
