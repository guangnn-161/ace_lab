"""Thread lifecycle, local permission ceiling and streamed turn persistence."""

import hashlib
import json
from contextlib import suppress
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import get_args

from pydantic import BaseModel, ConfigDict, Field

from ..api.events import EventHub
from ..config import load_toml
from ..db.repository import Row
from ..redaction import redact_obj, redact_text
from ..workspace.manager import WorkspaceManager
from .acp_client import ACPClient, PermissionHandler
from .personas import PersonaService
from .routing import Agent, Effort, RoutingService
from .skills import SkillService

_TOKENS = (
    "input_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "output_tokens",
    "thought_tokens",
)
_MUTATING = {"edit", "execute", "propose", "split"}
_DESKTOP_ENVIRONMENT = """[ACE Lab Desktop Environment]
Start research or coordination turns with ace_lab_lab_overview for a 1-call snapshot of project state,
BRAIN session, embedded Quant Engine status, active Master Regular / Master SuperAlphas runs, and pending approvals.
Tool families:
- Regular / Power Pool / Atom orchestration: use ace_lab_master_* (load playbook `wqb-master-regular`).
- SuperAlpha orchestration (selection, combo, MAP-Elites, 0-spend source manifests): use ace_lab_super_* (load playbook `wqb-master-super`).
- Ad-hoc catalog lookup, offline FastExpr validation, recent results, run triage and AI Missions / Candidate Queue staging: use ace_lab_studio_*.
- Embedded WebView Lab tabs (including WorldQuant BRAIN pages): always use ace_lab_webview_list,
  ace_lab_webview_inspect, ace_lab_webview_screenshot, ace_lab_webview_open and ace_lab_webview_act
  (load playbook `ace-webview-research`). Do not call chrome-devtools or ask for Chrome DevTools permission.
Hard rule: zero auto-submit — never submit any Regular or SuperAlpha to WorldQuant BRAIN.
Submission co-pilot (REGULAR, POWER_POOL, ATOM only): ace_lab_hub_overview → ace_lab_hub_propose_stage
→ ace_lab_hub_propose_review → ace_lab_hub_propose_dispatch. Wait for human approval in Approvals
after each proposal. Use the sealed batch's exact IDs, track and hashes. ZERO auto-submit.
Only a human may complete the two-step final dispatch. Never call approval or confirm endpoints.

[Data Pipeline & Output Contract]
- For passed-alpha filtering, ranking or triage, always call ace_lab_alpha_leaderboard first (SQLite-first, 0 BRAIN calls).
- Use ace_lab_alpha_dossier for one alpha's tests, yearly stats and diagnostics. Never dump raw PnL points.
- Use ace_lab_local_pnl_corr for date-aligned pairwise cached PnL correlations (0 BRAIN calls). It flags legacy caches missing dates.
- ACE Lab Quant DB (quant.db) is the single source of truth. Never query raw .db files via ad-hoc shell scripts or dump raw BRAIN JSON or PnL caches into work/.
- Default to concise Markdown tables, JSON or ace_lab_write_note where available. In ACE Lab, use ace_lab_propose_note for approval.
- NEVER generate .xlsx spreadsheets, invoke external spreadsheet plugins or run LibreOffice/workbook-render QA loops unless the user explicitly asks for an Excel file."""


def thread_title(value: str) -> str:
    title = redact_text(value.strip())
    if not 1 <= len(title) <= 160 or "\0" in title:
        raise ValueError("Invalid title")
    return title


class SplitGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    max_workers: int = Field(default=2, ge=1, le=8)
    allowed_agents: list[Agent] = []
    verifier_agent_id: Agent | None = None


@dataclass
class _Active:
    client: ACPClient | None = None
    cancelled: bool = False


class _Turn:
    def __init__(self, supervisor: "AgentSupervisor", thread: Row, active: _Active):
        self.supervisor = supervisor
        self.active = active
        self.repo = supervisor.repo
        self.thread = thread
        self.id = thread["id"]
        self.text = []
        self.thoughts = []
        self.usage = {}
        self.tools = {}

    def permission(self, name: str, kind: str, args: dict) -> tuple[str, str]:
        if kind not in _MUTATING | {"read", "bridge"}:
            kind, decision, source = "execute", "deny", "unknown_tool"
        elif self.thread["access"] == "read" and kind in _MUTATING:
            decision, source = "deny", "access:read"
        else:
            decision, source = self.supervisor.permission_handler(name, kind, args)
            if self.active.cancelled:
                decision, source = "deny", "cancelled"
        self.repo.log_permission(self.id, redact_text(name)[:120], kind, decision, source)
        return decision, source

    def update(self, update: dict):
        kind = update["sessionUpdate"]
        self.supervisor.publish(self.thread, "thread.delta", update)
        if kind in ("message_chunk", "agent_message_chunk", "thought_chunk", "agent_thought_chunk"):
            content = update["content"]
            text = content if isinstance(content, str) else content.get("text", "")
            (self.thoughts if "thought" in kind else self.text).append(text)
        elif kind == "usage":
            self.usage.update(update.get("usage", update))
        elif kind in ("tool_call", "tool_call_update"):
            key = update.get("toolCallId", len(self.tools))
            tool = self.tools.setdefault(key, {"started": monotonic()})
            tool.update(update)
            if kind == "tool_call":
                name = tool.get("tool_name") or tool.get("title", "unknown")
                self.repo.add_message(self.id, "tool", name, "tool_call")
            if tool.get("status") not in ("pending", "in_progress"):
                self._record_tool(self.tools.pop(key))

    def _record_tool(self, tool: dict):
        name = tool.get("tool_name") or tool.get("title", "unknown")
        args = tool.get("args", tool.get("rawInput", {}))
        canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        result = tool.get("result", tool.get("rawOutput", tool.get("content", "")))
        content = (
            result
            if isinstance(result, str)
            else json.dumps(redact_obj(result), ensure_ascii=False)
        )
        outcome = tool.get("outcome", "error" if tool.get("status") == "failed" else "ok")
        error = "access_denied" if outcome == "denied" else tool.get("error_code")
        elapsed = int((monotonic() - tool["started"]) * 1000)
        self.repo.record_tool_call(
            self.id,
            "agent",
            redact_text(name)[:120],
            outcome,
            tool.get("duration_ms", elapsed),
            hashlib.sha256(canonical.encode()).hexdigest(),
            len(content.encode()),
            bool(tool.get("truncated", False)),
            error,
        )
        self.repo.add_message(self.id, "tool", content, "tool_result")

    def finish(self) -> Row:
        for tool in self.tools.values():
            self._record_tool({**tool, "outcome": "error", "error_code": "incomplete"})
        if self.thoughts:
            self.repo.add_message(self.id, "assistant", "".join(self.thoughts), "thinking")
        self.repo.record_turn_tokens(
            self.id,
            self.thread["agent_id"],
            self.thread["model_id"] or self.usage.get("model") or "unknown",
            **{key: self.usage.get(key, 0) for key in _TOKENS},
        )
        return self.repo.add_message(self.id, "assistant", "".join(self.text))


class AgentSupervisor:
    def __init__(
        self,
        workspace: WorkspaceManager,
        routing: RoutingService,
        personas: PersonaService,
        events: EventHub,
        permission_handler: PermissionHandler | None = None,
        skills: SkillService | None = None,
    ):
        self.workspace = workspace
        self.skills = skills
        self.repo = workspace.repo
        self.routing = routing
        self.personas = personas
        self.events = events
        self.permission_handler = permission_handler or self._default_permission
        self._lock = Lock()
        self._active: dict[str, _Active] = {}

    def _default_permission(self, name: str, kind: str, args: dict) -> tuple[str, str]:
        path = self.workspace.settings.config_dir / "permissions.toml"
        mode = load_toml(path).get("mode", "ask") if path.is_file() else "ask"
        allow = kind == "read" or mode == "auto" or (mode == "edits" and kind == "edit")
        return ("allow" if allow else "deny"), f"mode:{mode}"

    def get_thread(self, thread_id: str) -> Row:
        thread = self.repo.get("agent_threads", thread_id)
        if thread is None:
            raise KeyError(thread_id)
        return thread

    def create_thread(
        self,
        project_id: str,
        title: str,
        task_type: str | None = None,
        agent_id: str | None = None,
        persona_id: str | None = None,
        requested_access: str = "read_write",
        parent_thread_id: str | None = None,
        split_grant: dict | None = None,
        model_id: str | None = None,
        effort: str | None = None,
    ) -> Row:
        self.workspace.get_project(project_id)
        title = thread_title(title)
        if self.skills is not None:
            self.skills.ensure_project_skills_synced(project_id)
        if (
            parent_thread_id is not None
            and self.get_thread(parent_thread_id)["project_id"] != project_id
        ):
            raise ValueError("Parent belongs to another project")
        grant = SplitGrant.model_validate(split_grant) if split_grant is not None else None
        role = "worker" if parent_thread_id else "lead" if grant else "solo"
        if agent_id is None or task_type is not None:
            routed = self.routing.resolve_agent(task_type, role)
            agent_id = routed if agent_id is None else agent_id
        self.routing.command(agent_id)
        if task_type and model_id is None:
            route = self.routing.load()["tasks"][task_type]
            if route["model"] != "default":
                model_id = route["model"]
            if effort is None and route["effort"] in get_args(Effort):
                effort = route["effort"]
        access = self.personas.clamp_access(persona_id, requested_access)
        thread = self.repo.create_thread(
            project_id,
            agent_id,
            title,
            persona_id=persona_id,
            access=access,
            parent_thread_id=parent_thread_id,
            model_id=model_id,
            effort=effort,
        )
        if grant:
            self.repo.kv_set(f"thread.split_grant.{thread['id']}", grant.model_dump())
        return thread

    def switch_thread_model(
        self,
        thread_id: str,
        *,
        agent_id: str | None = None,
        model_id: str | None = None,
        effort: str | None = None,
    ) -> Row:
        with self._lock:
            thread = self.get_thread(thread_id)
            if thread_id in self._active or thread["status"] == "running":
                raise ValueError("thread_busy")
            if agent_id is not None:
                self.routing.command(agent_id)
            else:
                agent_id = thread["agent_id"]
            switched = agent_id != thread["agent_id"]
            changed = (model_id, effort) != (thread["model_id"], thread["effort"])
            updated = self.repo.update_thread(
                thread_id,
                agent_id=agent_id,
                model_id=model_id,
                effort=effort,
                clear_acp_session=switched,
            )
            if switched:
                self.repo.kv_set("thread.handoff." + thread_id, True)
                note = f"Switched provider to {agent_id} ({model_id or 'default'})"
            elif changed:
                note = f"Switched model to {model_id or 'default'} (effort: {effort or 'default'})"
            if switched or changed:
                self.repo.add_message(thread_id, "system", note, "handoff")
            self.publish(
                updated,
                "thread.status",
                {
                    key: updated[key]
                    for key in ("status", "last_error", "agent_id", "model_id", "effort")
                },
            )
            return updated

    def publish(self, thread: Row, event: str, data: dict):
        self.events.publish_sync(
            event, data, project_id=thread["project_id"], thread_id=thread["id"]
        )

    def _status(self, thread_id: str, status: str, error: str | None = None) -> Row:
        thread = self.repo.update_thread(thread_id, status=status, last_error=error)
        self.publish(
            thread, "thread.status", {"status": status, "last_error": thread["last_error"]}
        )
        return thread

    def _prompt(self, thread: Row, content: str) -> str:
        if thread["parent_thread_id"]:
            role = "verifier" if thread["persona_id"] == "critic" else "worker"
        else:
            role = "lead" if self.repo.kv_get(f"thread.split_grant.{thread['id']}") else "solo"
        persona = thread["persona_id"]
        header = f"role={role} persona={persona or 'default'} access={thread['access']}"
        context = f"{_DESKTOP_ENVIRONMENT}\n\n{header}\n{self.personas.instructions(persona)}"
        if self.skills is not None:
            self.skills.ensure_project_skills_synced(thread["project_id"])
            context += "\n\n" + self.skills.prompt_skill_index(thread["project_id"], persona)
        if self.repo.kv_get("thread.handoff." + thread["id"]) is True:
            # The current user message has already been saved. Exclude thinking and tool data.
            with self.repo.connection() as db:
                rows = db.execute(
                    "SELECT role, content FROM thread_messages WHERE thread_id = ? "
                    "AND role IN ('user','assistant') AND kind = 'text' ORDER BY id DESC LIMIT 9",
                    (thread["id"],),
                ).fetchall()
            if rows and rows[0]["role"] == "user" and rows[0]["content"] == content:
                rows = rows[1:]
            history = "\n".join(f"{r['role']}: {r['content']}" for r in reversed(rows[:8]))
            heading = "[Conversation Handoff Summary]\n"
            settings = self.workspace.settings
            history = redact_text(
                redact_text(history, settings.katyusha_token), settings.webview_rpc_token
            )
            summary = heading + history[-(4000 - len(heading)) :]
            context = summary + "\n\n" + context
        return f"{context}\n\nUser:\n{content}"

    def _run(self, active: _Active, thread: Row, cwd: str, content: str) -> Row:
        agent = thread["agent_id"]
        if not self.routing.probe_adapters()[agent]["available"]:
            raise RuntimeError(f"Adapter unavailable: {agent}")
        turn = _Turn(self, thread, active)
        client = ACPClient(
            self.routing.command(agent),
            self.workspace.settings,
            thread["project_id"],
            thread["id"],
            cwd,
            turn.permission,
            turn.update,
        )
        try:
            active.client = client
            if active.cancelled:
                raise InterruptedError
            client.initialize()
            session_id = thread["acp_session_id"]
            if session_id:
                try:
                    client.session_load(session_id)
                except Exception:
                    if active.cancelled:
                        raise
                    self.repo.kv_set("thread.handoff." + thread["id"], True)
                    session_id = None
            if not session_id:
                self.repo.update_thread(thread["id"], acp_session_id=client.session_new())
            if thread["model_id"] and thread["model_id"] != "default":
                with suppress(NotImplementedError):
                    client.session_set_model(thread["model_id"])
            result = client.session_prompt(self._prompt(thread, content))
            if result.get("stopReason") == "cancelled":
                active.cancelled = True
                raise InterruptedError
            turn.usage.update(result.get("usage", {}))
            message = turn.finish()
            if self.repo.kv_get("thread.handoff." + thread["id"]) is True:
                self.repo.kv_delete("thread.handoff." + thread["id"])
            return message
        finally:
            client.close()

    def send_message(self, thread_id: str, content: str) -> Row:
        if not content.strip():
            raise ValueError("Empty message")
        active = _Active()
        with self._lock:
            thread = self.get_thread(thread_id)
            if thread_id in self._active or thread["status"] == "running":
                raise ValueError("thread_busy")
            if thread["status"] == "stopped":
                self._status(thread_id, "ready")
            thread = self._status(thread_id, "running")
            self._active[thread_id] = active

        project_id = thread["project_id"]
        error = message = None
        try:
            user = self.repo.add_message(thread_id, "user", content)
            cwd = str(self.workspace.root(project_id))
            writable = thread["access"] == "read_write"
            snapshot = self.workspace.checkpoints.create_snapshot
            if writable:
                snapshot(project_id, cwd, "before", thread_id, user["id"])
            try:
                message = self._run(active, thread, cwd, user["content"])
            finally:
                if writable:
                    snapshot(project_id, cwd, "after", thread_id, user["id"])
        except Exception as exc:  # noqa: BLE001 - always leave running on adapter/hook failure
            error = redact_text(str(exc) or type(exc).__name__)[:1000]
        finally:
            with self._lock:
                self._active.pop(thread_id)
                if active.cancelled:
                    thread = self.get_thread(thread_id)
                    if thread["status"] == "running":
                        thread = self._status(thread_id, "stopped")
                elif error:
                    thread = self._status(thread_id, "error", error)
                    message = self.repo.add_message(thread_id, "system", error, "error")
                else:
                    thread = self._status(thread_id, "ready")
        return {"thread": thread, "message": message}

    def cancel_thread(self, thread_id: str) -> Row:
        with self._lock:
            thread = self.get_thread(thread_id)
            active = self._active.get(thread_id)
            if active and not active.cancelled:
                active.cancelled = True
                if active.client:
                    active.client.session_cancel()
                return self._status(thread_id, "stopped")
            return thread

    def get_telemetry(self, thread_id: str) -> Row:
        self.get_thread(thread_id)
        return {
            table: self.repo.list_rows(table, thread_id=thread_id)
            for table in ("tool_calls", "turn_tokens", "permission_log")
        }
