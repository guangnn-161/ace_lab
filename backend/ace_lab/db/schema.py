"""Canonical SQLite schema. All identifiers and DDL below are internal constants."""

import sqlite3
from contextlib import closing
from pathlib import Path


def _utc(name: str, *, optional: bool = False) -> str:
    required = "" if optional else " NOT NULL"
    return (
        f"{name} TEXT{required} CHECK ({name} IS NULL OR (length({name}) = 24 "
        f"AND substr({name}, 12, 2) < '24' AND {name} IS "
        f"strftime('%Y-%m-%dT%H:%M:%fZ', {name}, '+0 seconds')))"
    )


_HEX = "[0-9a-f]"
_UUID = f"{_HEX * 8}-{_HEX * 4}-4{_HEX * 3}-[89ab]{_HEX * 3}-{_HEX * 12}"
ID = f"id TEXT PRIMARY KEY NOT NULL CHECK (length(id) = 36 AND id GLOB '{_UUID}')"
SEQUENCE = "id INTEGER PRIMARY KEY AUTOINCREMENT"
PROJECT = "project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE"
THREAD = "thread_id TEXT NOT NULL REFERENCES agent_threads(id) ON DELETE CASCADE"
ORIGIN = "thread_id TEXT REFERENCES agent_threads(id) ON DELETE SET NULL"
AGENT = "agent_id TEXT NOT NULL CHECK (length(agent_id) BETWEEN 1 AND 64)"
TOOL = "tool_name TEXT NOT NULL CHECK (length(tool_name) BETWEEN 1 AND 120)"
AUTHOR = "author TEXT NOT NULL CHECK (length(author) BETWEEN 1 AND 100)"
TITLE = "title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 200)"
CREATED = _utc("created_at")
UPDATED = _utc("updated_at")
RAN = _utc("ran_at")


def _json(name: str, kinds: str) -> str:
    return f"{name} TEXT NOT NULL CHECK (json_valid({name}) AND json_type({name}) IN ({kinds}))"


TABLES = {
    "projects": (
        ID,
        "name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 120)",
        (
            "research_type TEXT NOT NULL DEFAULT 'general' "
            "CHECK (research_type IN ('alpha','market','workflow','general'))"
        ),
        "workspace_path TEXT NOT NULL UNIQUE CHECK (length(workspace_path) BETWEEN 1 AND 500)",
        "schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version >= 1)",
        CREATED,
        UPDATED,
    ),
    "workspace_snapshots": (
        ID,
        PROJECT,
        ORIGIN,
        "message_id INTEGER REFERENCES thread_messages(id) ON DELETE SET NULL",
        "phase TEXT NOT NULL CHECK (phase IN ('before','after','manual','pre_rollback'))",
        (
            "git_ref TEXT NOT NULL CHECK (git_ref GLOB 'refs/ace-lab/?*' "
            "AND git_ref NOT GLOB '*[^A-Za-z0-9._/-]*')"
        ),
        (
            "commit_sha TEXT NOT NULL CHECK (length(commit_sha) = 40 "
            "AND commit_sha NOT GLOB '*[^0-9a-f]*')"
        ),
        CREATED,
    ),
    "agent_threads": (
        ID,
        PROJECT,
        "agent_id TEXT CHECK (length(agent_id) BETWEEN 1 AND 64)",
        "model_id TEXT CHECK (model_id IS NULL OR length(model_id) BETWEEN 1 AND 160)",
        "effort TEXT CHECK (effort IS NULL OR effort IN ('low','medium','high','xhigh','max','ultra','persistent'))",
        "persona_id TEXT CHECK (length(persona_id) BETWEEN 1 AND 64)",
        "title TEXT NOT NULL CHECK (length(title) BETWEEN 1 AND 160)",
        "status TEXT NOT NULL CHECK (status IN ('ready','running','stopped','error'))",
        (
            "access TEXT NOT NULL CHECK (access IN ('read','read_write') "
            "AND (persona_id IS NOT 'critic' OR access = 'read'))"
        ),
        "acp_session_id TEXT CHECK (length(acp_session_id) BETWEEN 1 AND 200)",
        "parent_thread_id TEXT REFERENCES agent_threads(id) ON DELETE SET NULL",
        "last_error TEXT CHECK (length(last_error) <= 1000)",
        CREATED,
        UPDATED,
    ),
    "thread_messages": (
        SEQUENCE,
        THREAD,
        "role TEXT NOT NULL CHECK (role IN ('user','assistant','system','tool'))",
        "kind TEXT NOT NULL CHECK (kind IN ('text','thinking','tool_call','tool_result','error','handoff'))",
        "content TEXT NOT NULL",
        CREATED,
    ),
    "split_runs": (
        ID,
        "parent_thread_id TEXT NOT NULL REFERENCES agent_threads(id) ON DELETE CASCADE",
        "mode TEXT NOT NULL CHECK (mode IN ('parallel','sequential'))",
        "max_workers INTEGER NOT NULL CHECK (max_workers BETWEEN 1 AND 8)",
        "verifier_agent_id TEXT CHECK (length(verifier_agent_id) BETWEEN 1 AND 64)",
        "state TEXT NOT NULL CHECK (state IN ('pending','running','verifying','done','failed','rejected'))",
        _json("parts_json", "'array'"),
        CREATED,
        _utc("completed_at", optional=True),
    ),
    "tool_calls": (
        SEQUENCE,
        THREAD,
        "source TEXT NOT NULL CHECK (source IN ('lab','agent','bridge'))",
        TOOL,
        "outcome TEXT NOT NULL CHECK (outcome IN ('ok','error','denied'))",
        "error_code TEXT CHECK (length(error_code) BETWEEN 1 AND 64)",
        "duration_ms INTEGER NOT NULL CHECK (duration_ms >= 0)",
        (
            "args_hash TEXT NOT NULL CHECK (length(args_hash) BETWEEN 16 AND 64 "
            "AND args_hash NOT GLOB '*[^0-9a-f]*')"
        ),
        "payload_bytes INTEGER NOT NULL CHECK (payload_bytes >= 0)",
        "truncated INTEGER NOT NULL CHECK (truncated IN (0,1))",
        CREATED,
    ),
    "turn_tokens": (
        SEQUENCE,
        THREAD,
        AGENT,
        "model TEXT NOT NULL CHECK (length(model) BETWEEN 1 AND 160)",
        "input_tokens INTEGER NOT NULL CHECK (input_tokens >= 0)",
        "cache_read_tokens INTEGER NOT NULL CHECK (cache_read_tokens >= 0)",
        "cache_write_tokens INTEGER NOT NULL CHECK (cache_write_tokens >= 0)",
        "output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0)",
        "thought_tokens INTEGER NOT NULL CHECK (thought_tokens >= 0)",
        CREATED,
    ),
    "permission_log": (
        SEQUENCE,
        THREAD,
        TOOL,
        "tool_kind TEXT NOT NULL CHECK (tool_kind IN ('read','edit','execute','propose','split','bridge'))",
        "decision TEXT NOT NULL CHECK (decision IN ('allow','deny'))",
        "policy_source TEXT NOT NULL CHECK (length(policy_source) BETWEEN 1 AND 80)",
        CREATED,
    ),
    "pending_writes": (
        ID,
        PROJECT,
        ORIGIN,
        AUTHOR,
        "kind TEXT NOT NULL CHECK (kind IN ('note','memory','watch','dashboard','bridge_proposal','master_proposal','super_proposal','submission_proposal'))",
        TITLE,
        _json("payload_json", "'object'"),
        "status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected','undone'))",
        "idempotency_key TEXT NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 128)",
        "result_ref TEXT CHECK (length(result_ref) BETWEEN 1 AND 255)",
        CREATED,
        _utc("resolved_at", optional=True),
        "UNIQUE(project_id, idempotency_key)",
    ),
    "write_undo": (
        "pending_write_id TEXT PRIMARY KEY NOT NULL REFERENCES pending_writes(id) ON DELETE CASCADE",
        _json("changes_json", "'array'"),
        CREATED,
        _utc("undone_at", optional=True),
    ),
    "research_items": (
        ID,
        PROJECT,
        "kind TEXT NOT NULL CHECK (kind IN ('note','idea','hypothesis','lesson'))",
        TITLE,
        "body TEXT NOT NULL CHECK (length(body) BETWEEN 1 AND 50000)",
        "subject TEXT CHECK (length(subject) BETWEEN 1 AND 120)",
        "horizon TEXT CHECK (length(horizon) BETWEEN 1 AND 64)",
        "benchmark TEXT CHECK (length(benchmark) BETWEEN 1 AND 120)",
        "confidence REAL CHECK (confidence BETWEEN 0.0 AND 1.0)",
        _json("evidence_json", "'array','object'"),
        "falsification_rule TEXT CHECK (length(falsification_rule) <= 2000)",
        "status TEXT NOT NULL CHECK (status IN ('open','registered','verified','archived'))",
        "verdict TEXT CHECK (verdict IN ('pass','fail','inconclusive'))",
        AUTHOR,
        ORIGIN,
        CREATED,
    ),
    "gate_runs": (
        ID,
        PROJECT,
        "research_item_id TEXT NOT NULL REFERENCES research_items(id) ON DELETE CASCADE",
        (
            "gate_name TEXT NOT NULL CHECK (gate_name IN "
            "('data_integrity','hypothesis_register','causality_check','overfit_check'))"
        ),
        "passed INTEGER NOT NULL CHECK (passed IN (0,1))",
        _json("checks_json", "'array'"),
        "summary TEXT NOT NULL CHECK (length(summary) BETWEEN 1 AND 1000)",
        RAN,
    ),
    "watch_run_states": (
        ID,
        PROJECT,
        (
            "watch_id TEXT NOT NULL CHECK (length(watch_id) BETWEEN 1 AND 64 "
            "AND watch_id GLOB '[a-z0-9]*' AND watch_id NOT GLOB '*[^a-z0-9_-]*')"
        ),
        "status TEXT NOT NULL CHECK (status IN ('ok','error','timeout'))",
        (
            "as_of TEXT CHECK (as_of IS NULL OR (date(substr(as_of,1,10), '+0 days') IS substr(as_of,1,10) "
            "AND (length(as_of) = 10 OR (as_of GLOB '??????????T[0-2][0-9]:[0-5][0-9]*' "
            "AND substr(as_of,12,2) < '24' AND datetime(as_of) IS NOT NULL))))"
        ),
        "source TEXT CHECK (length(source) BETWEEN 1 AND 200)",
        _json("payload_json", "'object'"),
        "error_message TEXT CHECK (length(error_message) <= 1000)",
        RAN,
    ),
    "kv": (
        "key TEXT PRIMARY KEY NOT NULL CHECK (length(key) BETWEEN 1 AND 200)",
        "value_json TEXT NOT NULL CHECK (json_valid(value_json))",
        UPDATED,
    ),
}


def connect(path: Path | str) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=5000")
    db.execute("PRAGMA foreign_keys=ON")
    return db


def _ensure_columns(db: sqlite3.Connection) -> None:
    """Only add compatible columns. Never invent historical IDs or required values."""
    for table, definitions in TABLES.items():
        present = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for definition in definitions:
            name = definition.split()[0]
            if name in present or definition.startswith("UNIQUE("):
                continue
            if (
                "PRIMARY KEY" in definition
                or "UNIQUE" in definition
                or ("NOT NULL" in definition and "DEFAULT" not in definition)
            ):
                raise RuntimeError(f"Explicit migration required for {table}.{name}")
            db.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")


def _migrate_model_constraints(db: sqlite3.Connection) -> None:
    """SQLite cannot relax an existing NOT NULL or CHECK with ADD COLUMN."""
    for table, old in (
        ("agent_threads", AGENT),
        ("turn_tokens", "length(model) BETWEEN 1 AND 120"),
        ("pending_writes", "CHECK (kind IN ("),
    ):
        sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()[0]
        if old not in sql:
            continue
        if table == "pending_writes" and all(
            f"'{kind}'" in sql for kind in ("master_proposal", "super_proposal", "submission_proposal")
        ):
            continue
        columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
        definitions = TABLES[table]
        if set(columns) != {d.split()[0] for d in definitions if not d.startswith("UNIQUE(")}:
            raise RuntimeError(f"Unexpected columns in {table}")
        extras = db.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') "
            "AND sql IS NOT NULL",
            (table,),
        ).fetchall()
        fields = ", ".join(columns)
        db.execute(f"CREATE TABLE {table}_new ({', '.join(definitions)}) STRICT")
        db.execute(
            f"INSERT INTO {table}_new ({fields}) SELECT {fields} FROM {table} ORDER BY rowid"
        )
        db.execute(f"DROP TABLE {table}")
        db.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
        for row in extras:
            db.execute(row[0])
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("Invalid foreign key during thread migration")


def init_db(path: Path | str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        # Replacing a parent table must not cascade-delete its messages or child threads.
        # This connection is used only for the atomic schema transaction.
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        for table, definitions in TABLES.items():
            columns = ", ".join(definitions)
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns}) STRICT")
        _ensure_columns(db)
        _migrate_model_constraints(db)
