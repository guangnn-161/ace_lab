import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

BASE = "/api/v1"
GATES = {
    "data_integrity": {
        "row_count": 100,
        "missing_ratio": 0.05,
        "date_start": "2020-01-01",
        "date_end": "2021-01-01",
        "has_source": True,
    },
    "hypothesis_register": {},
    "causality_check": {
        "cutoff_invariant_count": 3,
        "future_leak_detected": False,
        "execution_lag_bars": 1,
    },
    "overfit_check": {"sharpe_oos": 0.5, "wfe": 0.5, "deflated_sharpe": 0.5, "trials_count": 1},
}


@pytest.fixture
def project(client):
    return client.app.state.workspace.create_project("Governance")


def test_permissions(client, project, tmp_path, settings):
    from ace_lab.governance.permissions import PermissionService

    state = client.app.state
    pid = project["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Test")["id"]
    critic = state.repo.create_thread(pid, "mock-acp", "Critic", persona_id="critic")["id"]
    permissions = PermissionService(replace(settings, config_dir=tmp_path), state.repo)
    for mode in ("auto", "edits", "ask"):
        (tmp_path / "permissions.toml").write_text(f'mode = "{mode}"')
        assert permissions.evaluator(
            "ace_lab_alpha_leaderboard", "bridge", {"preset": "submit_ready"}
        ) == ("allow", f"mode:{mode}")
        for name, args in (
            ("ace_lab_alpha_dossier", {"alpha_id": "a1"}),
            ("ace_lab_local_pnl_corr", {"alpha_ids": ["a1", "a2"]}),
        ):
            assert permissions.evaluator(name, "bridge", args) == ("allow", f"mode:{mode}")
            assert permissions.evaluator(name, "bridge", {"submit": True}) == (
                "deny", "zero_auto_submit"
            )
        assert permissions.check(critic, "edit", "edit") == ("deny", "access:read")
        assert permissions.check(tid, "read", "read")[0] == "allow"
        assert permissions.check(tid, "edit", "edit")[0] == ("deny" if mode == "ask" else "allow")
        assert permissions.check(tid, "run", "execute")[0] == (
            "allow" if mode == "auto" else "deny"
        )
        for tool in ("katyusha_submit", "osmosis_apply", "mutate", "queue_enqueue"):
            assert permissions.check(tid, tool, "execute") == ("deny", "zero_auto_submit")
    rows = client.get(f"{BASE}/projects/{pid}/permission-log").json()
    assert len(rows) == 24 and rows[0]["policy_source"] == "zero_auto_submit"


@pytest.mark.parametrize(
    "kind,payload,target",
    [
        ("note", {"slug": "draft", "body": "New note"}, "notes/draft.md"),
        ("memory", {"lesson": "Avoid leaks", "rationale": "Bias"}, "profile/memory/lessons.md"),
        (
            "watch",
            {
                "watch_id": "daily",
                "script": "scripts/check.py",
                "script_content": "print(1)",
                "schedule": "daily",
            },
            ".ace-lab/config/watches.toml",
        ),
        (
            "dashboard",
            {"slug": "view", "blocks": [{"kind": "suggest", "width": 12, "title": 'A "quote"'}]},
            ".ace-lab/config/dashboards/view.toml",
        ),
        (
            "bridge_proposal",
            {"action": "stage_draft", "region": "USA", "params": {}},
            ".ace-lab/state/bridge_proposals/{id}.json",
        ),
    ],
)
def test_durable_writes(client, project, kind, payload, target, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Approval or undo contacted Katyusha")

    state = client.app.state
    monkeypatch.setattr(state.bridge, "query", offline)
    pid = project["id"]
    root = state.settings.home if kind == "memory" else Path(project["workspace_path"])
    args = (pid, "agent", kind, "Title", payload, "once")
    with client.websocket_connect("/ws/events") as socket:
        row, duplicate = state.pending.propose(*args)
        assert not duplicate and socket.receive_json()["event"] == "pending.created"
        assert state.pending.propose(*args) == (row, True)
        path = root / target.format(id=row["id"])
        assert not path.exists()
        before = b"# old\r\n# exact\n"
        if kind != "bridge_proposal":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(before)
        url = f"{BASE}/pending-writes/{row['id']}"
        assert client.get(f"{BASE}/projects/{pid}/pending-writes?status=pending").json() == [row]
        result = client.post(url + "/approve").raise_for_status().json()
        assert socket.receive_json()["event"] == "pending.resolved"
        assert result["pending_write"]["status"] == "approved"
        changes = json.loads(result["undo"]["changes_json"])
        assert path.read_bytes() != before and changes[0]["new_content_hash"]
        if kind == "watch":
            assert state.watches.load_watches(pid)[0]["id"] == "daily"
            assert (root / "scripts/check.py").read_text() == "print(1)"
        if kind == "dashboard":
            assert state.dashboards.list_dashboards(pid)[0]["blocks"] == payload["blocks"]
        if kind == "memory":
            assert path.read_bytes().startswith(before) and "Avoid leaks" in path.read_text()
        if kind == "note":
            assert path.read_text() == "New note"
        if kind == "bridge_proposal":
            assert json.loads(path.read_bytes())["status"] == "staged"
        assert client.post(url + "/approve").is_error
        assert client.post(url + "/undo").raise_for_status().json()["status"] == "undone"
        assert socket.receive_json()["event"] == "pending.resolved"
        assert state.repo.get_write_undo(row["id"])["undone_at"]
        if kind == "bridge_proposal":
            assert json.loads(path.read_bytes())["status"] == "undone"
        else:
            assert path.read_bytes() == before
        assert not (root / "scripts/check.py").exists()
        assert client.post(url + "/undo").is_error
    other, _ = state.pending.propose(*args[:-1], "second")
    url = f"{BASE}/pending-writes/{other['id']}"
    assert client.post(url + "/reject").json()["status"] == "rejected"
    assert client.post(url + "/approve").is_error and not state.repo.get_write_undo(other["id"])


def test_unsafe_proposals(client, project):
    state = client.app.state
    pid = project["id"]
    for kind, data in [
        ("note", {"slug": "../escape", "body": "x"}),
        ("watch", {"watch_id": "x", "script": "scripts/../bad.py", "script_content": "x"}),
        ("dashboard", {"slug": "x", "blocks": [{"kind": "embed", "width": 1, "path": "../file"}]}),
        ("dashboard", {"slug": "x", "blocks": [{"kind": "suggest", "width": True}]}),
        ("note", {"slug": "x", "body": "password=hunter2"}),
    ]:
        with pytest.raises(ValueError):
            state.pending.propose(pid, "me", kind, "test", data, "invalid")
    assert not state.repo.list_pending_writes(pid)


def test_undo_protects_later_edits_and_secret_snapshots(client, project):
    state = client.app.state
    pid = project["id"]
    proposal, _ = state.pending.propose(
        pid, "me", "note", "Draft", {"slug": "draft", "body": "reviewed"}, "draft"
    )
    path = state.workspace.write_note(pid, "draft", "password=hunter2")
    url = f"{BASE}/pending-writes/{proposal['id']}"
    assert client.post(url + "/approve").json()["error"]["code"] == "secret_forbidden"
    assert not state.repo.get_write_undo(proposal["id"])
    path.write_text("safe")
    client.post(url + "/approve").raise_for_status()
    path.write_text("later version")
    assert client.post(url + "/undo").status_code == 409
    assert path.read_text() == "later version"
    assert state.repo.get("pending_writes", proposal["id"])["status"] == "approved"
    assert state.repo.get_write_undo(proposal["id"])["undone_at"] is None


def test_gate_history_and_http(client, project):
    state = client.app.state
    url = f"{BASE}/projects/{project['id']}/research-items"
    data = {
        "kind": "hypothesis",
        "title": "Trend",
        "body": "Predict the return over five days",
        "horizon": "5d",
        "benchmark": "index",
        "author": "me",
        "falsification_rule": "No excess return",
        "evidence": GATES["data_integrity"],
    }
    response = client.post(url, json=data)
    assert response.status_code == 201
    iid = response.json()["id"]
    endpoint = f"{BASE}/research-items/{iid}/gates/"

    def verdict():
        return client.get(url).json()[0]["verdict"]

    with client.websocket_connect("/ws/events") as socket:
        for index, (name, values) in enumerate(GATES.items()):
            payload = {} if not index else values
            run = client.post(endpoint + name, json={"payload": payload}).raise_for_status().json()
            assert socket.receive_json()["event"] == "gate.completed"
            assert run["passed"] == 1
            assert all(
                set(c) == {"name", "value", "threshold", "ok", "note"} and c["ok"]
                for c in json.loads(run["checks_json"])
            )
            assert verdict() == ("pass" if index == 3 else "inconclusive")
    for key in ("passed", "result", "override", "thresholds", "verdict"):
        response = client.post(
            endpoint + "overfit_check", json={"payload": {"nested": [{key: True}]}}
        )
        assert response.json()["error"]["code"] == "gate_override_forbidden"
    assert len(state.repo.list_rows("gate_runs")) == 4
    state.gates.run_gate(iid, "overfit_check", {"wfe": True})
    state.gates.run_gate(iid, "data_integrity")
    assert verdict() == "fail"
    state.gates.run_gate(iid, "overfit_check", GATES["overfit_check"])
    assert verdict() == "pass"
    incomplete = state.gates.create_item(project["id"], "idea", "x", "y", "me")
    for name in GATES:
        failed = state.gates.run_gate(incomplete["id"], name)
        assert failed["passed"] == 0 and failed["summary"]


def test_bridge_routes(client):
    from ace_lab.bridge.katyusha import KatyushaBridge

    state = client.app.state
    state.bridge = KatyushaBridge(
        state.settings,
        transport=httpx.MockTransport(
            lambda req: (
                httpx.Response(200, json={"ok": True})
                if req.method == "GET"
                else httpx.Response(403)
            )
        ),
    )
    url = BASE + "/bridge/katyusha/"
    assert client.get(url + "status").json()["status"] == "online"
    for tool, code in [("submit", "bridge_forbidden"), ("katyusha_radar_status", "bridge_auth")]:
        assert (
            client.post(url + "query", json={"tool": tool, "region": "USA"}).json()["error"]["code"]
            == code
        )


def test_cli(client):
    def run(*args):
        return json.loads(
            subprocess.check_output(
                [sys.executable, "-B", "-m", "ace_lab", *args],
                cwd=Path(__file__).resolve().parents[2],
                timeout=30,
            )
        )

    assert run("status", "--json")["adapters"]["mock-acp"]["available"]
    tools = run("mcp", "--list-tools")
    assert len(tools) == 85
    assert {t["name"] for t in tools if t["name"].startswith("ace_lab_hub_")} == {
        "ace_lab_hub_overview", "ace_lab_hub_propose_stage",
        "ace_lab_hub_propose_review", "ace_lab_hub_propose_dispatch",
    }
    project = run("init", "--name", "CLI test")
    state = client.app.state
    pid = project["id"]
    item = state.gates.create_item(pid, "idea", "CLI", "Sample", "me")
    gate = run(
        "gate",
        "--item",
        item["id"],
        "--gate",
        "overfit_check",
        "--payload",
        json.dumps(GATES["overfit_check"]),
    )
    assert gate["passed"] == 1
    script = (
        "print('"
        + json.dumps({"as_of": "2026-01-01", "source": "local", "status": "ok", "cards": {}})
        + "')"
    )
    watch, _ = state.pending.propose(
        pid,
        "me",
        "watch",
        "CLI",
        {"watch_id": "cli", "script": "scripts/cli.py", "script_content": script},
        "watch",
    )
    state.pending.approve(watch["id"])
    assert run("watch", "run", "--project", pid, "--watch", "cli")["status"] == "ok"
    assert run("watch", "tick")["checked"] == 1
    assert Path(run("export", "--project", pid)["archive_path"]).is_file()


QUEUE = {
    "action": "katyusha_queue_enqueue",
    "region": "USA",
    "params": {
        "alpha_id": "a",
        "check_kind": "PRODUCTION",
        "source_ref": "r",
    },
}


def test_zero_auto_submit(client, project, studio):
    state = client.app.state
    pid = project["id"]
    name = "ace_lab_propose_bridge_action"
    for args in [
        {"action": "submit"},
        {"action": "unknown"},
        {"action": []},
        QUEUE | {"params": {"x": [{"op": "OsMoSiS.Apply"}]}},
        {"action": "stage_draft", "params": {"x": [{"autoSubmit": True}]}},
        {"action": "stage_draft", "params": {"steps": ["MUTATE"]}},
    ]:
        with pytest.raises(ValueError):
            state.pending.propose(pid, "test", "bridge_proposal", "t", args, "bad")
        assert state.permissions.evaluator(name, "propose", args) == ("deny", "zero_auto_submit")
    for args in [QUEUE, {"tool": "katyusha_radar_status", "params": {"x": ["enqueue"]}}]:
        assert state.permissions.evaluator("ace_lab_katyusha_query", "bridge", args) == (
            "deny",
            "zero_auto_submit",
        )
    for kwargs in ({"persona_id": "critic"}, {"access": "read"}):
        tid = state.repo.create_thread(pid, "mock-acp", "review", **kwargs)["id"]
        assert state.permissions.check(tid, name, "propose", QUEUE) == ("deny", "access:read")
    assert not studio.calls and not state.repo.list_pending_writes(pid)

    # Simulate a legacy row that bypassed today's creation checks.
    unsafe, _ = state.repo.create_pending_write(
        pid, "test", "bridge_proposal", "old", {"action": "submit"}, "old"
    )
    with pytest.raises(ValueError):
        state.pending.approve(unsafe["id"])
    assert not studio.calls and not state.repo.get_write_undo(unsafe["id"])


def test_legacy_and_missing_bridge(client, project, studio):
    from ace_lab.bridge.katyusha import BridgeError
    from ace_lab.governance.pending import PendingWriteService

    pending = PendingWriteService(client.app.state.workspace)
    args = (project["id"], "me", "bridge_proposal", "Draft")
    for i, draft in enumerate(({"note": "keep"}, {"action": "stage_draft"})):
        row, _ = pending.propose(*args, draft, str(i))
        staged = pending.approve(row["id"])
        assert pending.receipt(staged)["status"] == "staged"
    row, _ = pending.propose(*args, QUEUE, "remote")
    with pytest.raises(BridgeError) as exc:
        pending.approve(row["id"])
    assert exc.value.code == "bridge_offline"
    assert pending.reject(row["id"])["status"] == "rejected"
    assert not studio.paths


def test_review_replay_and_local_undo(client, project, studio, monkeypatch):
    from uuid import NAMESPACE_URL, uuid5

    from ace_lab.mcp_server.server import dispatch_tool

    state = client.app.state
    pid = project["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "review")["id"]
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", pid)
    monkeypatch.setenv("ACE_LAB_THREAD_ID", tid)
    args = QUEUE | {"title": "Review", "idempotency_key": "review"}
    proposal = dispatch_tool("ace_lab_propose_bridge_action", args, state=state)
    key = proposal["pending_write_id"]
    assert proposal["status"] == "pending" and not studio.calls
    url = f"{BASE}/pending-writes/{key}"
    listing = f"{BASE}/projects/{pid}/pending-writes"
    path = state.workspace.root(pid) / ".ace-lab/state/bridge_proposals" / f"{key}.json"
    events = []
    monkeypatch.setattr(state.pending, "_publish", lambda event, row: events.append(event))
    for flag, code in [("deny", "bridge_policy_denied"), ("lost", "bridge_offline")]:
        setattr(studio, flag, True)
        response = client.post(url + "/approve")
        assert response.status_code == (403 if flag == "deny" else 503)
        assert response.json()["error"]["code"] == code
        assert client.get(listing).json()[0]["status"] == "pending"
        assert not state.repo.get_write_undo(key) and not events and not path.exists()
        setattr(studio, flag, False)
    receipt = client.post(url + "/approve").raise_for_status().json()["receipt"]
    assert receipt == client.get(listing).json()[0]["receipt"] == json.loads(path.read_bytes())
    assert receipt["status"] == "dispatched"
    other = state.workspace.create_project("Other")
    assert client.get(f"{BASE}/projects/{other['id']}/pending-writes").json() == []
    assert receipt["request_id"] == str(uuid5(NAMESPACE_URL, f"ace-lab-pending:{key}"))
    assert events == ["pending.resolved"] and len(studio.effects) == 1
    assert studio.calls[-1] == studio.calls[-2]
    client.post(url + "/undo").raise_for_status()
    assert client.get(listing).json()[0]["receipt"]["status"] == "undone"
    assert len(studio.calls) == 3
    path.write_text(json.dumps(receipt | {"pending_id": "foreign"}))
    assert "receipt" not in client.get(listing).json()[0]


def test_serialized_preview_and_compensation(client, project, studio, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager

    state = client.app.state
    pid = project["id"]
    preview = {
        "action": "katyusha_osmosis_preview",
        "region": "USA",
        "params": {"scope_key": "USA/D1", "plan_ref": "p"},
    }
    row, _ = state.pending.propose(pid, "me", "bridge_proposal", "Review", preview, "once")
    key = row["id"]
    original = state.repo.connection

    @contextmanager
    def fail_commit(*, write=False):
        with original(write=write) as db:
            yield db
            if write:
                raise RuntimeError("commit failed")

    with monkeypatch.context() as patch:
        patch.setattr(state.repo, "connection", fail_commit)
        with pytest.raises(RuntimeError, match="commit failed"):
            state.pending.approve(key)
    assert not state.repo.get_write_undo(key)
    assert not (state.workspace.root(pid) / f".ace-lab/state/bridge_proposals/{key}.json").exists()
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(client.post, [f"{BASE}/pending-writes/{key}/approve"] * 2))
    assert sorted(r.status_code for r in replies) == [200, 409]
    assert len(studio.calls) == 2 and len(studio.effects) == 1
