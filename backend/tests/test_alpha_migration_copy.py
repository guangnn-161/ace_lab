import sqlite3
from contextlib import closing

import pytest
from ace_lab.quant.alpha_migrations import backup_sqlite_ro, migrate_alpha_db
from ace_lab.quant.alpha_store import LEGACY_OWNER
from ace_lab.quant.db import TABLES, QuantDB


def test_schema_and_late_legacy_import(tmp_path):
    db = QuantDB(tmp_path / "empty.db")
    with db.connect() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert set(TABLES) <= names
        assert {f"alpha_{table}" for table in (
            "schema_migrations", "records", "checks", "themes", "fields", "lineage", "sync_state"
        )} <= names
        conn.execute("INSERT INTO sim_results(alpha_id, alpha_owner, expression) VALUES ('a','U','rank(close)')")
    migrate_alpha_db(db.path, create_backup=False)
    with db.connect() as conn:
        assert tuple(conn.execute("SELECT owner,alpha_id FROM alpha_records").fetchone()) == ("U", "a")
        assert conn.execute("SELECT count(*) FROM alpha_schema_migrations").fetchone()[0] == 1
        assert list(conn.execute("PRAGMA foreign_key_check")) == []


def test_synthetic_copy(tmp_path):
    src, dest = tmp_path / "original.db", tmp_path / "copy.db"
    with closing(sqlite3.connect(src)) as conn:
        conn.executescript("""
            CREATE TABLE sim_results(alpha_owner,alpha_id,expression,created_at,sharpe);
            INSERT INTO sim_results VALUES ('U','A','rank(close)',42,3),('U','A','rank(high)',10,1);
            CREATE TABLE account_alpha_snapshots(alpha_id,expression,status);
            INSERT INTO account_alpha_snapshots VALUES ('A','rank(low)','ACTIVE');
            CREATE TABLE mr_evaluations(owner,alpha_id,run_id,candidate_id,trial_key);
            INSERT INTO mr_evaluations VALUES ('U','A','R','C','r1');
            CREATE TABLE ms_evaluations(owner,alpha_id,run_id,pair_id,trial_key);
            INSERT INTO ms_evaluations VALUES ('U','B','S','P','r2');
        """)
    before = src.stat()
    with pytest.raises(ValueError):
        backup_sqlite_ro(src, src)
    backup_sqlite_ro(src, dest)
    with pytest.raises(FileExistsError):
        backup_sqlite_ro(src, dest)
    first = migrate_alpha_db(dest, backup_dir=tmp_path)
    second = migrate_alpha_db(dest, backup_dir=tmp_path)
    assert first != second and first.exists() and second.exists()
    assert before.st_mtime_ns == src.stat().st_mtime_ns and before.st_size == src.stat().st_size
    with closing(sqlite3.connect(dest)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute("SELECT count(*) FROM alpha_schema_migrations").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM sim_results").fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM account_alpha_snapshots").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM alpha_lineage").fetchone() == (2,)
        assert conn.execute("SELECT count(*) FROM alpha_records").fetchone() == (3,)
        assert conn.execute("SELECT owner FROM alpha_records WHERE status='ACTIVE'").fetchone() == (LEGACY_OWNER,)
        assert conn.execute("SELECT sharpe FROM alpha_records WHERE owner='U' AND alpha_id='A'").fetchone() == (3,)
