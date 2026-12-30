import sys

import pytest
from ace_lab.api import app
from ace_lab.config import Settings, ensure_safe_subpath
from ace_lab.orchestrator.acp_client import ACPClient
from ace_lab.redaction import is_secret_filename, redact_obj, redact_text
from fastapi.testclient import TestClient


def test_schema(repo):
    with repo.connection() as db:
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        assert {row[0] for row in tables if not row[0].startswith("sqlite_")} == {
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
        }
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_scrubbing(fake_secrets):
    assert redact_text("task-1 risk-adjusted") == "task-1 risk-adjusted"
    for secret in fake_secrets:
        assert secret.split("=")[-1].split()[-1] not in redact_text(secret)
    assert "hidden" not in str(redact_obj({"nested": [{"api_key": "hidden"}]}))
    assert all(
        map(
            is_secret_filename,
            [
                ".env.local",
                "auth.json",
                "account.json",
                "k.key",
                "k.pem",
                "session.pkl",
                r"work\secrets\a.txt",
            ],
        )
    )
    assert not is_secret_filename("notes/overview.md")


def test_proposal_retry_and_undo(repo, sample_project):
    project_id = repo.create_project("demo", sample_project)["id"]
    args = (project_id, "analyst", "note", "test", {"body": "first"}, "request-1")
    row, duplicate = repo.create_pending_write(*args)
    assert not duplicate
    assert repo.create_pending_write(*args) == (row, True)
    critic = repo.create_thread(project_id, "mock-acp", "review", persona_id="critic")
    assert critic["access"] == "read"
    with pytest.raises(PermissionError):
        repo.create_pending_write(*args, thread_id=critic["id"])
    repo.resolve_pending_write(row["id"], "approved", changes=[{"target": "notes/test.md"}])
    repo.resolve_pending_write(row["id"], "undone")
    assert repo.get_write_undo(row["id"])["undone_at"]
    with pytest.raises(ValueError):
        repo.resolve_pending_write(row["id"], "pending")


def test_paths(sample_project):
    assert ensure_safe_subpath(sample_project, "notes/a") == sample_project / "notes/a"
    for path in ("../x", "notes/../x", r"..\x", r"C:\outside", "/outside"):
        with pytest.raises(ValueError):
            ensure_safe_subpath(sample_project, path)


def test_system(client, settings):
    health = client.get("/api/v1/healthz").raise_for_status().json()
    assert health["ok"] and health["db_ready"] and health["version"]
    assert health["ace_lab_home"] == str(settings.home)
    assert "katyusha_status" in health
    status = client.get("/api/v1/status").raise_for_status().json()
    assert status["python_version"] and isinstance(status["git_available"], bool)
    assert status["routing"]["tasks"]["chat"]["agent"] == "antigravity-acp"
    assert "available" in status["adapters"]["mock-acp"]
    error = client.get("/api/v1/missing").json()
    assert error["trace_id"] and {"code", "message", "hint"} <= error["error"].keys()


def test_spa_keeps_api_errors(settings, monkeypatch, tmp_path):
    dist = tmp_path / "frontend" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("ACE Lab", encoding="utf-8")
    monkeypatch.setattr(app, "LAB_ROOT", tmp_path)
    with TestClient(app.create_app(settings)) as client:
        assert client.get("/projects/demo").text == "ACE Lab"
        response = client.get("/api/v1/missing")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


def test_acp_timeout_config_and_client(monkeypatch, tmp_path):
    assert Settings().acp_timeout == 600.0
    for bad in (0, -1, 9999, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="Invalid ACP timeout"):
            Settings(acp_timeout=bad)
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "lab.toml").write_text("acp_timeout = 300\n", encoding="utf-8")
    monkeypatch.setenv("ACE_LAB_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("ACE_LAB_ACP_TIMEOUT", raising=False)
    from_toml = Settings.from_env()
    assert from_toml.acp_timeout == 300.0
    monkeypatch.setenv("ACE_LAB_ACP_TIMEOUT", "450")
    assert Settings.from_env().acp_timeout == 450.0

    cmd = [sys.executable, "-c", "import sys; sys.stdin.read()"]
    default_client = ACPClient(
        cmd, from_toml, "p1", "t1", str(tmp_path), lambda *_: ("deny", "test"), lambda _: None
    )
    try:
        assert default_client.timeout == 300.0
        assert default_client.init_timeout == 120
    finally:
        default_client.close()

    fast_client = ACPClient(
        cmd,
        from_toml,
        "p1",
        "t1",
        str(tmp_path),
        lambda *_: ("deny", "test"),
        lambda _: None,
        timeout=1.5,
    )
    try:
        assert fast_client.timeout == 1.5
        assert fast_client.init_timeout == 1.5
    finally:
        fast_client.close()
