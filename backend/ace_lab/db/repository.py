"""Typed writes and parameterized reads, one short-lived connection per transaction."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from ..redaction import redact_text
from .schema import ID, TABLES, connect, init_db

type Row = dict[str, Any]
type Table = Literal[
    "projects",
    "workspace_snapshots",
    "agent_threads",
    "thread_messages",
    "split_runs",
    "tool_calls",
    "turn_tokens",
    "permission_log",
    "pending_writes",
    "write_undo",
    "research_items",
    "gate_runs",
    "watch_run_states",
    "kv",
]
type Key = str | int
_UNSET = object()

_COLUMNS = {
    table: tuple(d.split()[0] for d in definitions if not d.startswith("UNIQUE("))
    for table, definitions in TABLES.items()
}
_THREAD = {
    "ready": {"running"},
    "running": {"ready", "error", "stopped"},
    "error": {"ready", "running"},
    "stopped": {"ready"},
}
_WRITE = {"pending": {"approved", "rejected"}, "approved": {"undone"}}
_SPLIT = {
    "pending": {"running", "rejected", "failed"},
    "running": {"verifying", "done", "failed"},
    "verifying": {"done", "failed"},
}


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_id() -> str:
    return str(uuid4())


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _check(table: Table, fields: Row) -> None:
    if table not in _COLUMNS or not fields.keys() <= set(_COLUMNS[table]):
        raise ValueError("Unknown table or column")


def _insert(db: sqlite3.Connection, table: Table, fields: Row) -> Row:
    _check(table, fields)
    if TABLES[table][0] == ID and fields.get("id") is None:
        fields["id"] = new_id()
    now = utc_now()
    for column in ("created_at", "updated_at", "ran_at"):
        if column in _COLUMNS[table] and fields.get(column) is None:
            fields[column] = now
    names = ", ".join(fields)
    placeholders = ", ".join("?" for _ in fields)
    return dict(
        db.execute(
            f"INSERT INTO {table} ({names}) VALUES ({placeholders}) RETURNING *",
            tuple(fields.values()),
        ).fetchone()
    )


def _update(db: sqlite3.Connection, table: Table, key: Key, **fields: Any) -> Row:
    _check(table, fields)
    if "updated_at" in _COLUMNS[table]:
        fields["updated_at"] = utc_now()
    assignments = ", ".join(f"{column} = ?" for column in fields)
    row = db.execute(
        f"UPDATE {table} SET {assignments} WHERE {_COLUMNS[table][0]} = ? RETURNING *",
        (*fields.values(), key),
    ).fetchone()
    if row is None:
        raise KeyError(key)
    return dict(row)


def _guard(current: str, target: str, transitions: dict[str, set[str]]) -> None:
    if target not in transitions.get(current, set()):
        raise ValueError(f"Invalid transition from {current} to {target}")


def _require(db: sqlite3.Connection, table: Table, key: Key) -> Row:
    column = _COLUMNS[table][0]
    row = db.execute(f"SELECT * FROM {table} WHERE {column} = ?", (key,)).fetchone()
    if row is None:
        raise KeyError(key)
    return dict(row)


class LabRepository:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        init_db(self.db_path)

    @contextmanager
    def connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(connect(self.db_path)) as db, db:
            if write:
                # Serialize read/check/write operations, including cross-process retries.
                db.execute("BEGIN IMMEDIATE")
            yield db

    def get(self, table: Table, key: Key) -> Row | None:
        return next(iter(self.list_rows(table, **{_COLUMNS[table][0]: key})), None)

    def list_rows(self, table: Table, **filters: Any) -> list[Row]:
        _check(table, filters)
        where = " AND ".join(f"{column} IS ?" for column in filters) or "1"
        with self.connection() as db:
            rows = db.execute(
                f"SELECT * FROM {table} WHERE {where} ORDER BY rowid", tuple(filters.values())
            )
            return [dict(row) for row in rows]

    def delete(self, table: Table, key: Key) -> bool:
        column = _COLUMNS[table][0]
        with self.connection(write=True) as db:
            return db.execute(f"DELETE FROM {table} WHERE {column} = ?", (key,)).rowcount == 1

    def _create(self, table: Table, **fields: Any) -> Row:
        with self.connection(write=True) as db:
            return _insert(db, table, fields)

    def create_project(
        self,
        name: str,
        workspace_path: Path | str,
        research_type: str = "general",
        schema_version: int = 1,
        *,
        project_id: str | None = None,
    ) -> Row:
        path = Path(workspace_path)
        if not path.is_absolute():
            raise ValueError("Workspace path must be absolute")
        return self._create(
            "projects",
            id=project_id,
            name=name,
            workspace_path=str(path.resolve()),
            research_type=research_type,
            schema_version=schema_version,
        )

    def update_project(
        self,
        project_id: str,
        *,
        name: str | None = None,
        research_type: str | None = None,
        schema_version: int | None = None,
    ) -> Row:
        values = {"name": name, "research_type": research_type, "schema_version": schema_version}
        with self.connection(write=True) as db:
            return _update(
                db, "projects", project_id, **{k: v for k, v in values.items() if v is not None}
            )

    def list_projects(self) -> list[Row]:
        return self.list_rows("projects")

    def create_snapshot(
        self,
        project_id: str,
        phase: str,
        git_ref: str,
        commit_sha: str,
        thread_id: str | None = None,
        message_id: int | None = None,
        *,
        snapshot_id: str | None = None,
    ) -> Row:
        return self._create(
            "workspace_snapshots",
            id=snapshot_id,
            project_id=project_id,
            phase=phase,
            git_ref=git_ref,
            commit_sha=commit_sha,
            thread_id=thread_id,
            message_id=message_id,
        )

    def list_snapshots(self, project_id: str) -> list[Row]:
        return self.list_rows("workspace_snapshots", project_id=project_id)[::-1]

    def create_thread(
        self,
        project_id: str,
        agent_id: str,
        title: str,
        *,
        persona_id: str | None = None,
        access: str = "read_write",
        parent_thread_id: str | None = None,
        acp_session_id: str | None = None,
        model_id: str | None = None,
        effort: str | None = None,
    ) -> Row:
        return self._create(
            "agent_threads",
            project_id=project_id,
            agent_id=agent_id,
            title=title,
            persona_id=persona_id,
            status="ready",
            access="read" if persona_id == "critic" else access,
            parent_thread_id=parent_thread_id,
            acp_session_id=acp_session_id,
            model_id=model_id,
            effort=effort,
        )

    def update_thread(
        self,
        thread_id: str,
        *,
        status: str | None = None,
        title: str | None = None,
        acp_session_id: str | None = None,
        last_error: str | None = None,
        agent_id: str | None | object = _UNSET,
        model_id: str | None | object = _UNSET,
        effort: str | None | object = _UNSET,
        clear_acp_session: bool = False,
    ) -> Row:
        changes = {"agent_id": agent_id, "model_id": model_id, "effort": effort}
        fields = {key: value for key, value in changes.items() if value is not _UNSET}
        with self.connection(write=True) as db:
            if status is not None:
                _guard(_require(db, "agent_threads", thread_id)["status"], status, _THREAD)
                fields.update(status=status, last_error=None)
            if last_error is not None:
                fields["last_error"] = redact_text(last_error)[:1000]
            if title is not None:
                fields["title"] = title
            if clear_acp_session or acp_session_id is not None:
                fields["acp_session_id"] = None if clear_acp_session else acp_session_id
            return _update(db, "agent_threads", thread_id, **fields)

    def add_message(self, thread_id: str, role: str, content: str, kind: str = "text") -> Row:
        return self._create(
            "thread_messages",
            thread_id=thread_id,
            role=role,
            kind=kind,
            content=redact_text(content),
        )

    def list_messages(self, thread_id: str) -> list[Row]:
        return self.list_rows("thread_messages", thread_id=thread_id)

    def create_split_run(
        self,
        parent_thread_id: str,
        mode: str,
        max_workers: int,
        parts: list[Row],
        verifier_agent_id: str | None = None,
        state: Literal["pending", "running"] = "running",
    ) -> Row:
        if state not in ("pending", "running") or not 1 <= len(parts) <= max_workers:
            raise ValueError("Invalid initial split state or part count")
        with self.connection(write=True) as db:
            if _require(db, "agent_threads", parent_thread_id)["access"] != "read_write":
                raise PermissionError("access_denied")
            grant = db.execute(
                "SELECT value_json FROM kv WHERE key = ?",
                (f"thread.split_grant.{parent_thread_id}",),
            ).fetchone()
            ceiling = json.loads(grant[0])["max_workers"] if grant else 2
            if max_workers > ceiling:
                raise ValueError("split_limit_exceeded")
            return _insert(
                db,
                "split_runs",
                {
                    "parent_thread_id": parent_thread_id,
                    "mode": mode,
                    "max_workers": max_workers,
                    "parts_json": _json(parts),
                    "verifier_agent_id": verifier_agent_id,
                    "state": state,
                },
            )

    def update_split_run(
        self, run_id: str, *, state: str | None = None, parts: list[Row] | None = None
    ) -> Row:
        with self.connection(write=True) as db:
            run = _require(db, "split_runs", run_id)
            fields: Row = {}
            if parts is not None:
                if run["state"] not in _SPLIT or not 1 <= len(parts) <= run["max_workers"]:
                    raise ValueError("Invalid split update")
                fields["parts_json"] = _json(parts)
            if state is not None:
                _guard(run["state"], state, _SPLIT)
                fields["state"] = state
                if state not in _SPLIT:
                    fields["completed_at"] = utc_now()
            return _update(db, "split_runs", run_id, **fields) if fields else run

    def record_tool_call(
        self,
        thread_id: str,
        source: str,
        tool_name: str,
        outcome: str,
        duration_ms: int,
        args_hash: str,
        payload_bytes: int,
        truncated: bool = False,
        error_code: str | None = None,
    ) -> Row:
        return self._create(
            "tool_calls",
            thread_id=thread_id,
            source=source,
            tool_name=tool_name,
            outcome=outcome,
            duration_ms=duration_ms,
            args_hash=args_hash,
            payload_bytes=payload_bytes,
            truncated=truncated,
            error_code=error_code,
        )

    def record_turn_tokens(
        self,
        thread_id: str,
        agent_id: str,
        model: str = "unknown",
        *,
        input_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        output_tokens: int = 0,
        thought_tokens: int = 0,
    ) -> Row:
        return self._create(
            "turn_tokens",
            thread_id=thread_id,
            agent_id=agent_id,
            model=model,
            input_tokens=input_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            output_tokens=output_tokens,
            thought_tokens=thought_tokens,
        )

    def log_permission(
        self, thread_id: str, tool_name: str, tool_kind: str, decision: str, policy_source: str
    ) -> Row:
        return self._create(
            "permission_log",
            thread_id=thread_id,
            tool_name=tool_name,
            tool_kind=tool_kind,
            decision=decision,
            policy_source=policy_source,
        )

    def create_pending_write(
        self,
        project_id: str,
        author: str,
        kind: str,
        title: str,
        payload: Row,
        idempotency_key: str,
        thread_id: str | None = None,
    ) -> tuple[Row, bool]:
        with self.connection(write=True) as db:
            if thread_id is not None:
                thread = _require(db, "agent_threads", thread_id)
                if thread["project_id"] != project_id or thread["access"] != "read_write":
                    raise PermissionError("access_denied")
            existing = db.execute(
                "SELECT * FROM pending_writes WHERE project_id = ? AND idempotency_key = ?",
                (project_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                return dict(existing), True
            row = _insert(
                db,
                "pending_writes",
                {
                    "project_id": project_id,
                    "thread_id": thread_id,
                    "author": author,
                    "kind": kind,
                    "title": title,
                    "payload_json": _json(payload),
                    "status": "pending",
                    "idempotency_key": idempotency_key,
                },
            )
            return row, False

    def list_pending_writes(self, project_id: str, status: str | None = None) -> list[Row]:
        filters = {"status": status} if status is not None else {}
        return self.list_rows("pending_writes", project_id=project_id, **filters)

    def resolve_pending_write(
        self,
        pending_write_id: str,
        status: str,
        *,
        result_ref: str | None = None,
        changes: list[Row] | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> Row:
        # The applier can hold the write lock across snapshot, file I/O and transition.
        with (
            nullcontext(connection) if connection is not None else self.connection(write=True)
        ) as db:
            pending = _require(db, "pending_writes", pending_write_id)
            _guard(pending["status"], status, _WRITE)
            now = utc_now()
            if status == "approved":
                _insert(
                    db,
                    "write_undo",
                    {
                        "pending_write_id": pending_write_id,
                        "changes_json": _json([] if changes is None else changes),
                    },
                )
            elif status == "undone":
                _update(db, "write_undo", pending_write_id, undone_at=now)
                result_ref = pending["result_ref"]
            return _update(
                db,
                "pending_writes",
                pending_write_id,
                status=status,
                result_ref=result_ref,
                resolved_at=now,
            )

    def get_write_undo(self, pending_write_id: str) -> Row | None:
        return self.get("write_undo", pending_write_id)

    def create_research_item(
        self,
        project_id: str,
        kind: str,
        title: str,
        body: str,
        author: str,
        *,
        subject: str | None = None,
        horizon: str | None = None,
        benchmark: str | None = None,
        confidence: float | None = None,
        evidence: list | Row | None = None,
        falsification_rule: str | None = None,
        thread_id: str | None = None,
        status: str = "open",
    ) -> Row:
        return self._create(
            "research_items",
            project_id=project_id,
            kind=kind,
            title=title,
            body=body,
            author=author,
            subject=subject,
            horizon=horizon,
            benchmark=benchmark,
            confidence=confidence,
            evidence_json=_json([] if evidence is None else evidence),
            falsification_rule=falsification_rule,
            thread_id=thread_id,
            status=status,
        )

    def set_research_status(self, item_id: str, status: str) -> Row:
        with self.connection(write=True) as db:
            return _update(db, "research_items", item_id, status=status)

    def record_gate_run(
        self,
        project_id: str,
        research_item_id: str,
        gate_name: str,
        passed: bool,
        checks: list[Row],
        summary: str,
    ) -> Row:
        with self.connection(write=True) as db:
            if _require(db, "research_items", research_item_id)["project_id"] != project_id:
                raise ValueError("Research item belongs to another project")
            run = _insert(
                db,
                "gate_runs",
                {
                    "project_id": project_id,
                    "research_item_id": research_item_id,
                    "gate_name": gate_name,
                    "passed": passed,
                    "checks_json": _json(checks),
                    "summary": redact_text(summary),
                },
            )
            # rowid breaks ties when multiple runs share the same millisecond.
            latest = dict(
                db.execute(
                    "SELECT gate_name, passed FROM gate_runs WHERE research_item_id = ? "
                    "AND rowid IN (SELECT max(rowid) FROM gate_runs WHERE research_item_id = ? "
                    "GROUP BY gate_name)",
                    (research_item_id, research_item_id),
                )
            )
            verdict = (
                "fail"
                if not all(latest.values())
                else "pass"
                if len(latest) == 4
                else "inconclusive"
            )
            _update(db, "research_items", research_item_id, verdict=verdict)
            return run

    def record_watch_run(
        self,
        project_id: str,
        watch_id: str,
        status: str,
        payload: Row,
        *,
        as_of: str | None = None,
        source: str | None = None,
        error_message: str | None = None,
        ran_at: str | None = None,
    ) -> Row:
        return self._create(
            "watch_run_states",
            ran_at=ran_at,
            project_id=project_id,
            watch_id=watch_id,
            status=status,
            payload_json=_json(payload),
            as_of=as_of,
            source=source,
            error_message=redact_text(error_message)[:1000] if error_message else None,
        )

    def latest_watch_run(
        self, project_id: str, watch_id: str, *, ok_only: bool = False
    ) -> Row | None:
        query = "SELECT * FROM watch_run_states WHERE project_id = ? AND watch_id = ?"
        if ok_only:
            query += " AND status = 'ok'"
        with self.connection() as db:
            row = db.execute(
                query + " ORDER BY ran_at DESC, rowid DESC LIMIT 1", (project_id, watch_id)
            ).fetchone()
            return dict(row) if row else None

    def kv_get(self, key: str, default: Any = None) -> Any:
        row = self.get("kv", key)
        return json.loads(row["value_json"]) if row else default

    def kv_set(self, key: str, value: Any) -> None:
        if key.startswith("thread.split_grant."):
            if not isinstance(value, dict):
                raise ValueError("Expected a split grant object")
            agents = value.get("allowed_agents", [])
            verifier = value.get("verifier_agent_id")
            limit = value.get("max_workers", 2)
            if (
                type(limit) is not int
                or not 1 <= limit <= 8
                or not isinstance(agents, list)
                or not all(isinstance(a, str) and a for a in agents)
                or (
                    verifier is not None
                    and (not isinstance(verifier, str) or not 1 <= len(verifier) <= 64)
                )
            ):
                raise ValueError("Invalid split grant")
            value = {"max_workers": limit, "allowed_agents": agents, "verifier_agent_id": verifier}
        with self.connection(write=True) as db:
            db.execute(
                "INSERT INTO kv(key,value_json,updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, "
                "updated_at=excluded.updated_at",
                (key, _json(value), utc_now()),
            )

    def kv_delete(self, key: str) -> bool:
        return self.delete("kv", key)

    def kv_list_prefix(self, prefix: str) -> dict[str, Any]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT key,value_json FROM kv WHERE instr(key, ?) = 1 ORDER BY key", (prefix,)
            )
            return {key: json.loads(value) for key, value in rows}
