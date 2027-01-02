"""Additive SQLite migrations. Legacy tables remain the source of historical PnL."""
import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .alpha_store import LEGACY_OWNER, AlphaStore

_SCHEMA = """
CREATE TABLE IF NOT EXISTS alpha_schema_migrations(version INTEGER PRIMARY KEY, name TEXT, applied_at REAL);
CREATE TABLE IF NOT EXISTS alpha_records(
 owner TEXT NOT NULL, alpha_id TEXT NOT NULL, formula TEXT, selection TEXT, combo TEXT,
 alpha_type TEXT NOT NULL CHECK(alpha_type IN ('REGULAR','SUPER')),
 region TEXT, universe TEXT, delay INTEGER, neutralization TEXT, decay REAL, truncation REAL, test_period TEXT,
 sharpe REAL, fitness REAL, turnover REAL, returns REAL, margin REAL, drawdown REAL,
 sub_universe_sharpe REAL, two_year_sharpe REAL, self_corr REAL, prod_corr REAL, powerpool_corr REAL,
 status TEXT NOT NULL CHECK(status IN ('UNSUBMITTED','SUBMITTED','ACTIVE','UNKNOWN')),
 freshness TEXT NOT NULL CHECK(freshness IN ('official','cached','stale')),
 all_checks_pass INTEGER DEFAULT 0, n_pass INTEGER DEFAULT 0, n_fail INTEGER DEFAULT 0,
 n_pending INTEGER DEFAULT 0, n_error INTEGER DEFAULT 0, n_warning INTEGER DEFAULT 0,
 theme_multiplier REAL, source TEXT, created_at REAL, synced_at REAL, evidence_at REAL,
 updated_at REAL, raw_meta_json TEXT, PRIMARY KEY(owner,alpha_id)
);
CREATE TABLE IF NOT EXISTS alpha_checks(
 owner TEXT NOT NULL, alpha_id TEXT NOT NULL, name TEXT NOT NULL,
 result TEXT CHECK(result IN ('PASS','FAIL','PENDING','ERROR','WARNING','OTHER')),
 value, limit_val, message TEXT, evidence_at REAL, source TEXT, PRIMARY KEY(owner,alpha_id,name),
 FOREIGN KEY(owner,alpha_id) REFERENCES alpha_records(owner,alpha_id)
);
CREATE TABLE IF NOT EXISTS alpha_fields(
 owner TEXT NOT NULL, alpha_id TEXT NOT NULL, field_id TEXT NOT NULL, dataset_id TEXT,
 PRIMARY KEY(owner,alpha_id,field_id), FOREIGN KEY(owner,alpha_id) REFERENCES alpha_records(owner,alpha_id)
);
CREATE TABLE IF NOT EXISTS alpha_themes(
 owner TEXT NOT NULL, alpha_id TEXT NOT NULL, kind TEXT CHECK(kind IN ('THEME','PYRAMID','COMPETITION')),
 theme_key TEXT NOT NULL, theme_name TEXT, multiplier REAL, PRIMARY KEY(owner,alpha_id,kind,theme_key),
 FOREIGN KEY(owner,alpha_id) REFERENCES alpha_records(owner,alpha_id)
);
CREATE TABLE IF NOT EXISTS alpha_lineage(
 owner TEXT NOT NULL, alpha_id TEXT NOT NULL, lineage_key TEXT NOT NULL, job_id TEXT, run_id TEXT,
 round_no INTEGER, candidate_id TEXT, parent_alpha_id TEXT, trial_id TEXT, source TEXT, recorded_at REAL,
 PRIMARY KEY(owner,alpha_id,lineage_key), FOREIGN KEY(owner,alpha_id) REFERENCES alpha_records(owner,alpha_id)
);
CREATE TABLE IF NOT EXISTS alpha_sync_state(
 owner TEXT NOT NULL, status_filter TEXT NOT NULL, cursor TEXT, watermark_ts REAL, last_sync_at REAL,
 last_error TEXT, synced_count INTEGER DEFAULT 0, PRIMARY KEY(owner,status_filter)
);
CREATE INDEX IF NOT EXISTS alpha_scope ON alpha_records(owner,status,region,delay,universe);
CREATE INDEX IF NOT EXISTS alpha_check_result ON alpha_checks(result,name);
CREATE INDEX IF NOT EXISTS alpha_dataset ON alpha_fields(dataset_id,field_id);
CREATE INDEX IF NOT EXISTS alpha_theme_multiplier ON alpha_themes(multiplier);
""" + "".join(
    f"CREATE INDEX IF NOT EXISTS alpha_{key} ON alpha_records({key});"
    for key in ("updated_at", "sharpe", "fitness", "self_corr", "prod_corr", "freshness")
)


def backup_sqlite_ro(source_path, dest_path) -> Path:
    source, dest = Path(source_path).resolve(), Path(dest_path).resolve()
    if source == dest or (dest.exists() and source.samefile(dest)):
        raise ValueError("Backup destination must differ from source")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.touch(exist_ok=False)
        with closing(sqlite3.connect(dest)) as dst:
            src.backup(dst)
    return dest


def _decode(raw, default):
    try:
        data = json.loads(raw or "")
        return data if isinstance(data, type(default)) else default
    except (ValueError, TypeError):
        return default


def _backfill(conn, tables):
    store = AlphaStore(conn)
    for table in ("sim_results", "account_alpha_snapshots", "mr_evaluations", "ms_evaluations"):
        if table not in tables:
            continue
        for item in conn.execute(f"SELECT * FROM {table} WHERE alpha_id IS NOT NULL"):
            row = dict(item)
            aid = row["alpha_id"]
            if not aid.strip():
                continue
            owner = row.get("alpha_owner") or row.get("owner") or ""
            metrics = _decode(row.get("metrics_json"), {})
            ts = row.get("fetched_at") or row.get("observed_at") or row.get("created_at") or 0
            if table == "account_alpha_snapshots":
                owner = owner or LEGACY_OWNER
                raw = {**metrics, **row, **_decode(row.get("payload_json"), {})}
            elif table == "sim_results":
                ev = _decode(row.get("evidence_json"), {})
                raw = {**metrics, **row, "settings": _decode(row.get("configuration_json"), {}),
                       "checks": ev.get("submission_tests"), "type": row.get("alpha_source")}
                ts = ev.get("evidence_at") or ts
            else:
                regular = table == "mr_evaluations"
                raw = {**metrics, "type": "REGULAR" if regular else "SUPER",
                       "checks": _decode(row.get("checks_json"), [])}
                scope = "mr_run_scopes" if regular else "ms_run_scopes"
                run_id = row.get("run_id")
                if scope in tables and row.get("scope_id"):
                    data = conn.execute(f"SELECT * FROM {scope} WHERE owner=? AND id=?",
                                        (owner, row["scope_id"])).fetchone()
                    if data:
                        run_id = data["run_id"]
                        raw["settings"] = dict(data)
            raw["id"] = aid
            store.upsert(owner, raw, source=table, synced_at=ts, evidence_at=ts)
            if table in ("mr_evaluations", "ms_evaluations"):
                trial = row.get("trial_key", "")
                number = str(trial).removeprefix("r")
                round_no = int(number) if number.isdigit() else None
                job = row.get("job_id")
                if regular and "mr_rounds" in tables:
                    match = conn.execute("SELECT job_id FROM mr_rounds WHERE owner=? AND run_id=? AND round_no=?",
                                         (owner, run_id, round_no)).fetchone()
                    if match:
                        job = match[0]
                store.lineage(owner, aid, source="MR" if regular else "MS", run_id=run_id,
                              job_id=job or row.get("attempt_key"), round_no=round_no, recorded_at=ts,
                              candidate_id=row.get("candidate_id") or row.get("pair_id"), trial_id=trial)


def needs_migration(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "alpha_schema_migrations" not in tables or not conn.execute(
        "SELECT 1 FROM alpha_schema_migrations WHERE version=1"
    ).fetchone():
        return True
    # The standalone legacy importer initializes QuantDB before copying its tables.
    return not conn.execute("SELECT 1 FROM alpha_records LIMIT 1").fetchone() and any(
        table in tables and conn.execute(f"SELECT 1 FROM {table} WHERE trim(alpha_id)<>'' LIMIT 1").fetchone()
        for table in ("sim_results", "account_alpha_snapshots", "mr_evaluations", "ms_evaluations")
    )


def apply_schema(conn):
    """Caller owns the transaction. executescript would commit before backfill."""
    if not needs_migration(conn):
        return
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for sql in _SCHEMA.split(";"):
        if sql.strip():
            conn.execute(sql)
    _backfill(conn, tables)
    conn.execute("INSERT OR IGNORE INTO alpha_schema_migrations VALUES (1,'durable_alphas',?)", (time.time(),))


def migrate_alpha_db(db_path, *, backup_dir=None, create_backup=True):
    path = Path(db_path).resolve(strict=True)
    backup = None
    if create_backup:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        dest = Path(backup_dir or path.parent) / f"{path.stem}-{stamp}-{uuid4().hex}.db"
        backup = backup_sqlite_ro(path, dest)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        apply_schema(conn)
    return backup
