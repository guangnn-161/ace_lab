"""Cross-cutting security, secret-redaction, and path-traversal regression tests (T050)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import httpx
import pytest
from ace_lab.api.app import create_app
from ace_lab.bridge.katyusha import BridgeError, KatyushaBridge
from ace_lab.config import Settings
from ace_lab.dashboards.parser import DashboardService
from ace_lab.dashboards.watches import WatchService
from ace_lab.mcp_server.server import dispatch_tool
from ace_lab.redaction import redact_obj, redact_text
from fastapi.testclient import TestClient

_KATYUSHA_TOKEN = "katyusha-super-secret-loopback-token-998877"


def test_telegram_cookies_and_verification_secrets():
    token = "12345678:" + "a" * 26 + "-"
    raw = (
        f"{token} https://api.telegram.org/bot{token}/sendMessage api.telegram.org/botshort/path\n"
        "Cookie: extra=hidden; t=private\nSet-Cookie: other=hidden; Path=/\n"
        "t=abc sessionid=def SID=ghi ticket_id=xyz biometric_ticket=ticketValue inq_abc123\n"
        "https://verify.withpersona.com/check?inquiry=private "
        "https://api.worldquantbrain.com/authentication/secret-link"
    )
    cleaned = redact_text(raw)
    for value in (token, "api.telegram.org", "hidden", "private", "abc", "def", "ghi",
                  "xyz", "ticketValue", "inq_", "withpersona.com", "/authentication/"):
        assert value not in cleaned
    for key in ("Cookie", "Set-Cookie", "sessionid", "SID", "ticket_id", "auth_id"):
        assert redact_obj({key: "private"}) == {key: "[REDACTED]"}
    assert redact_text("count=10 status=valid") == "count=10 status=valid"


def _assert_no_secrets(text: str, secrets: list[str]) -> None:
    for secret in secrets:
        assert secret not in text, f"Secret leaked in output: {secret[:8]}..."


def test_http_error_envelopes_redact_secrets(settings: Settings, fake_secrets: list[str]):
    app = create_app(settings)
    with TestClient(app) as client:
        project = client.post("/api/v1/projects", json={"name": "SecAudit"}).json()
        pid = project["id"]

        # 400 error echoing invalid slug with secret
        r400 = client.get(f"/api/v1/projects/{pid}/notes/..%2F{fake_secrets[0]}")
        assert r400.status_code in (400, 404)
        _assert_no_secrets(r400.text, fake_secrets)

        # 400 secret_forbidden via research item / gate override
        r404 = client.get(f"/api/v1/projects/{fake_secrets[1]}")
        assert r404.status_code == 404
        _assert_no_secrets(r404.text, fake_secrets)

        # Trigger 500 internal error containing secret in exception message
        from fastapi.routing import APIRoute

        def boom():
            raise RuntimeError(f"boom {fake_secrets[2]} Bearer {fake_secrets[3]}")

        app.router.routes.insert(0, APIRoute("/api/v1/_test_boom", boom, methods=["GET"]))
        with TestClient(app, raise_server_exceptions=False) as err_client:
            r500 = err_client.get("/api/v1/_test_boom")
            assert r500.status_code == 500
            _assert_no_secrets(r500.text, fake_secrets)


def test_mcp_telemetry_and_proposals_never_leak_or_store_secrets(
    settings: Settings, fake_secrets: list[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("ACE_LAB_KATYUSHA_TOKEN", _KATYUSHA_TOKEN)
    s = Settings.from_env()
    app = create_app(s)
    state = app.state
    project = state.workspace.create_project("McpSec")
    thread = state.supervisor.create_thread(
        project["id"], "Lead Sec", agent_id="mock-acp", requested_access="read_write"
    )
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", project["id"])
    monkeypatch.setenv("ACE_LAB_THREAD_ID", thread["id"])

    all_secrets = [*fake_secrets, _KATYUSHA_TOKEN]

    # Proposing a note containing a secret must be rejected with secret_forbidden
    res = dispatch_tool(
        "ace_lab_propose_note",
        {
            "title": f"Leak test {fake_secrets[0]}",
            "slug": "leak-test",
            "body": f"Token inside body: {_KATYUSHA_TOKEN}",
            "idempotency_key": "sec-note-1",
        },
        state=state,
    )
    assert res.get("isError") is True
    assert res["error"]["code"] == "secret_forbidden"
    assert state.repo.list_pending_writes(project["id"]) == []

    # Calling unknown tool with secret inside args must be audited cleanly without leaking secrets
    bad = dispatch_tool(
        f"unknown_{fake_secrets[1]}",
        {"note": f"password=hunter2 {fake_secrets[2]} {_KATYUSHA_TOKEN}"},
        state=state,
    )
    assert bad.get("isError") is True
    _assert_no_secrets(json.dumps(bad), all_secrets)

    # Run a mock turn with secret text and inspect SQLite tables
    state.supervisor.send_message(thread["id"], f"Echo check {fake_secrets[0]} {_KATYUSHA_TOKEN}")

    with state.repo.connection() as db:
        for table in ("tool_calls", "permission_log", "thread_messages", "pending_writes"):
            rows = [dict(r) for r in db.execute(f"SELECT * FROM {table}")]
            _assert_no_secrets(json.dumps(rows), all_secrets)


def test_katyusha_bridge_errors_never_leak_token(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("ACE_LAB_KATYUSHA_TOKEN", _KATYUSHA_TOKEN)
    s = Settings.from_env()
    assert _KATYUSHA_TOKEN not in repr(s)

    for status_code, expected_code in ((401, "bridge_auth"), (500, "bridge_contract")):

        def handler(request: httpx.Request, code: int = status_code) -> httpx.Response:
            assert request.headers.get("Authorization") == f"Bearer {_KATYUSHA_TOKEN}"
            return httpx.Response(code, text=f"upstream failed token={_KATYUSHA_TOKEN}")

        bridge = KatyushaBridge(s, transport=httpx.MockTransport(handler))
        with pytest.raises(BridgeError) as exc:
            bridge.query("katyusha_catalog_search", "USA", {"query": "close"})
        assert exc.value.code == expected_code
        assert _KATYUSHA_TOKEN not in str(exc.value)

    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused {_KATYUSHA_TOKEN}", request=request)

    bridge = KatyushaBridge(s, transport=httpx.MockTransport(offline_handler))
    with pytest.raises(BridgeError) as exc:
        bridge.query("katyusha_catalog_search", "USA", {"query": "close"})
    assert exc.value.code == "bridge_offline"
    assert _KATYUSHA_TOKEN not in str(exc.value)


def test_export_excludes_secret_files_and_scrubs_content(
    settings: Settings, fake_secrets: list[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("ACE_LAB_KATYUSHA_TOKEN", _KATYUSHA_TOKEN)
    s = Settings.from_env()
    app = create_app(s)
    state = app.state
    project = state.workspace.create_project("ExportSec")
    root = Path(project["workspace_path"])

    # Secret files that MUST be excluded completely (both root-level and under work/)
    for rel in (
        ".env",
        "secrets/id.pem",
        "work/.env",
        "work/auth.json",
        "work/account.json",
        "work/private.key",
        "work/secrets/id.pem",
    ):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"SECRET={_KATYUSHA_TOKEN}\n{fake_secrets[0]}\n", encoding="utf-8")

    # Normal files containing embedded fake secrets that MUST be scrubbed
    (root / "notes" / "alpha.md").write_text(
        f"key={fake_secrets[0]}\n{fake_secrets[1]}\n{fake_secrets[2]}\n"
        f"{fake_secrets[4]}\n{fake_secrets[5]}\n{_KATYUSHA_TOKEN}\n",
        encoding="utf-8",
    )

    result = state.exporter.export_project(project["id"])
    assert result["scrubbed_patterns_count"] > 0
    excluded_norm = [p.replace("\\", "/") for p in result["excluded_files"]]
    for expected in (
        "work/.env",
        "work/auth.json",
        "work/account.json",
        "work/private.key",
        "work/secrets/id.pem",
    ):
        assert expected in excluded_norm

    all_secrets = [*fake_secrets, _KATYUSHA_TOKEN]
    with zipfile.ZipFile(result["archive_path"]) as zf:
        names = [n.replace("\\", "/") for n in zf.namelist()]
        assert "HANDOFF.md" in names
        assert "lab-data.json" in names
        for excluded in (
            ".env",
            "secrets/id.pem",
            "work/.env",
            "work/auth.json",
            "work/account.json",
            "work/private.key",
            "work/secrets/id.pem",
        ):
            assert not any(n == excluded or n.endswith("/" + excluded) for n in names), (
                f"Excluded file present: {excluded}"
            )
        for name in names:
            data = zf.read(name).decode("utf-8", errors="ignore")
            _assert_no_secrets(data, all_secrets)


def test_path_traversal_and_ads_blocked_across_subsystems(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
):
    app = create_app(settings)
    state = app.state
    project = state.workspace.create_project("TraversalSec")
    root = Path(project["workspace_path"])
    outside = root.parent / "outside.txt"
    outside.write_text("do not read", encoding="utf-8")

    # WorkspaceManager.read_note
    for bad_slug in ("../outside", "..\\outside", "C:\\Windows\\win.ini", "note:stream"):
        with pytest.raises((ValueError, FileNotFoundError)):
            state.workspace.read_note(project["id"], bad_slug)

    # MCP ace_lab_read_note
    thread = state.supervisor.create_thread(
        project["id"], "Read Sec", agent_id="mock-acp", persona_id="critic"
    )
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", project["id"])
    monkeypatch.setenv("ACE_LAB_THREAD_ID", thread["id"])
    for bad_slug in ("../outside", "..\\outside", "note:stream"):
        res = dispatch_tool("ace_lab_read_note", {"slug": bad_slug}, state=state)
        assert res.get("isError") is True

    # WatchService rejects script escaping scripts/
    watches_toml = root / ".ace-lab" / "config" / "watches.toml"
    watches_toml.parent.mkdir(parents=True, exist_ok=True)
    watches_toml.write_text(
        '[[watch]]\nid = "escape"\ntitle = "Escape"\nscript = "scripts/../../outside.txt"\n'
        'schedule = "manual"\ntimeout_seconds = 5\npaused = false\n',
        encoding="utf-8",
    )
    ws = WatchService(state.workspace, state.events)
    with pytest.raises((ValueError, KeyError)):
        ws.run_watch(project["id"], "escape")

    # DashboardService flags embed escaping workspace cleanly without crashing siblings
    dash_toml = root / ".ace-lab" / "config" / "dashboards" / "sec.toml"
    dash_toml.parent.mkdir(parents=True, exist_ok=True)
    dash_toml.write_text(
        'title = "Sec Dash"\n'
        '[[blocks]]\nid = "b1"\nkind = "embed"\ntitle = "Bad"\nwidth = 6\npath = "../outside.txt"\n'
        '[[blocks]]\nid = "b2"\nkind = "suggest"\ntitle = "OK"\nwidth = 6\nhint = "safe"\n',
        encoding="utf-8",
    )
    ds = DashboardService(ws)
    dashboards = ds.list_dashboards(project["id"])
    sec = next(d for d in dashboards if d.get("slug") == "sec")
    assert sec["blocks"][0].get("error")
    assert sec["blocks"][1]["kind"] == "suggest"
