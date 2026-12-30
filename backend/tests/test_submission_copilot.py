"""Exercise the real MCP policy, pending queue and human routes against a fake hub."""

import json

import httpx
import pytest
from ace_lab.mcp_server.server import dispatch_tool

HASHES = {"batch_hash": "a" * 64, "pool_hash": "b" * 64}
STAGE = {"alpha_id": "a1", "track": "REGULAR", "region": "USA"}
REVIEW = {"region": "USA", "selected_alpha_ids": ["a1"]}
DISPATCH = {"batch_id": "b1", **HASHES, "alpha_ids": ["a1"], "track": "REGULAR"}


def test_existing_pending_writes_survive_upgrade(tmp_path, monkeypatch):
    from ace_lab.db.repository import LabRepository
    from ace_lab.db.schema import TABLES, init_db

    path = tmp_path / "legacy.db"
    legacy = tuple(col.replace(",'submission_proposal'", "") for col in TABLES["pending_writes"])
    with monkeypatch.context() as patch:
        patch.setitem(TABLES, "pending_writes", legacy)
        repo = LabRepository(path)
        pid = repo.create_project("Old", tmp_path)["id"]
        prior, _ = repo.create_pending_write(pid, "user", "super_proposal", "Old", {}, "old")
    init_db(path)
    assert repo.get("pending_writes", prior["id"]) == prior
    row, _ = repo.create_pending_write(pid, "user", "submission_proposal", "New", {}, "new")
    assert row["status"] == "pending"


@pytest.fixture
def hub(client):
    state = client.app.state
    pid = state.workspace.create_project("Hub")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Lead")["id"]
    calls = []

    def upstream(request):
        path = request.url.path.removeprefix("/api/submission-hub/")
        payload = json.loads(request.content) if request.content else None
        calls.append((request.method, path, payload))
        if request.method == "GET":
            assert request.url.params["region"] == "USA"
            return httpx.Response(200, json={"items": [path]})
        return httpx.Response(
            200, json={"id": "c1" if path.startswith("classifications/") else "b1"}
        )

    state.submission_hub.transport = httpx.MockTransport(upstream)

    def call(tool, **params):
        if tool.startswith("propose_"):
            params.update(title="Check before submit", idempotency_key=tool)
        return dispatch_tool(
            "ace_lab_hub_" + tool, params, state=state, project_id=pid, thread_id=tid
        )

    return pid, calls, call


def test_overview(hub):
    _, calls, call = hub
    data = call("overview", region="USA")
    assert data == {
        "brain_calls": 0,
        "region": "USA",
        "staging": {"items": ["staging"]},
        "classifications": {"items": ["classifications"]},
        "pyramids": {"items": ["pyramids"]},
        "reviews": {"items": ["review"]},
    }
    assert len(calls) == 4 and all(method == "GET" for method, _, _ in calls)


@pytest.mark.parametrize("status,code", [(401, "WAITING_AUTH"), (422, "INVALID_INPUT")])
def test_hub_errors(client, hub, status, code):
    pid, _, _ = hub
    client.app.state.submission_hub.transport = httpx.MockTransport(
        lambda _: httpx.Response(
            status, json={"error": {"code": "INVALID_INPUT", "message": "Check account scope"}}
        )
    )
    response = client.post(f"/api/v1/projects/{pid}/submission-hub/review/b1/reconcile")
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "Check account scope" in response.text


def test_local_evaluation_and_missing_classification(client, hub):
    from ace_lab.bridge.katyusha import BridgeError

    _, calls, _ = hub
    bridge = client.app.state.submission_hub
    bridge.classify_and_stage(**STAGE, live_classify=False)
    assert calls[0][1] == "classifications/evaluate"
    bridge.transport = httpx.MockTransport(lambda _: httpx.Response(200, json={}))
    with pytest.raises(BridgeError, match="Missing classification"):
        bridge.classify_and_stage(**STAGE)


def test_human_approval_and_receipts(client, hub):
    pid, calls, call = hub
    for tool, args, action, expected in [
        (
            "propose_stage",
            dict(STAGE, idea_rationale="submit later", priority_order=0),
            "classify_and_stage",
            [
                ("classifications/classify", {"alpha_id": "a1", "idea_rationale": "submit later"}),
                (
                    "staging",
                    {
                        "classification_id": "c1",
                        "track": "REGULAR",
                        "priority_order": 0,
                        "allow_diversity_override": False,
                    },
                ),
            ],
        ),
        (
            "propose_review",
            dict(REVIEW, daily_cap=2),
            "create_review_preview",
            [("review/preview", dict(REVIEW, daily_submit_cap=2))],
        ),
        (
            "propose_dispatch",
            dict(DISPATCH, rationale="Ready to submit"),
            "dispatch_review_batch",
            [("review/b1/confirm", HASHES.copy())],
        ),
    ]:
        calls.clear()
        queued = call(tool, **args)
        assert queued["status"] == "pending"
        key = queued["pending_write_id"]
        assert call(tool, **args)["deduplicated"] and not calls
        if tool == "propose_dispatch":
            expected[0][1]["confirmation_id"] = "human_pw_" + key
        route = f"/api/v1/pending-writes/{key}/approve"
        response = client.post(route)
        assert response.status_code == 200, response.text
        receipt = response.json()["receipt"]
        assert receipt["action"] == action and receipt["pending_id"] == key
        rows = client.get(f"/api/v1/projects/{pid}/pending-writes").json()
        row = next(r for r in rows if r["id"] == key)
        assert row["kind"] == "submission_proposal" and row["receipt"] == receipt
        assert client.post(route).status_code == 409
        assert calls == [("POST", path, payload) for path, payload in expected]


def test_direct_human_routes(client, hub):
    pid, calls, _ = hub
    base = f"/api/v1/projects/{pid}/submission-hub/review/b1"
    for extra in (
        {},
        {"human_confirmed": False},
        {"human_confirmed": 1},
        {"human_confirmed": True, "confirmation_id": "agent"},
    ):
        assert client.post(base + "/dispatch", json=HASHES | extra).status_code == 422
    body = dict(HASHES, human_confirmed=True)
    assert client.post(base.replace(pid, "missing") + "/dispatch", json=body).status_code == 404
    assert not calls
    assert client.post(base + "/dispatch", json=body).json()["id"] == "b1"
    assert calls[0][:2] == ("POST", "review/b1/confirm")
    payload = calls[0][2]
    assert payload.pop("confirmation_id").startswith("human_ui_") and payload == HASHES
    assert client.post(base + "/reconcile").status_code == 200
    assert calls[1][:2] == ("POST", "review/b1/reconcile")


def test_no_agent_shortcut(client, hub):
    pid, calls, call = hub
    state = client.app.state
    for path in ("submission-hub/review/b1/confirm", "alphas/a1/submit"):
        response = client.post("/api/studio/" + path, json=HASHES)
        assert (
            response.status_code == 403 and response.json()["error"]["code"] == "zero_auto_submit"
        )
    for name in ("ace_lab_hub_confirm", "ace_lab_hub_dispatch", "submit", "katyusha_submit"):
        assert state.permissions.evaluator(name, "execute", {}) == ("deny", "zero_auto_submit")
    assert call("confirm")["error"]["code"] == "zero_auto_submit"
    assert state.permissions.evaluator("ace_lab_hub_propose_stage", "bridge", {})[0] == "deny"
    assert state.permissions.evaluator("ace_lab_hub_overview", "propose", {})[0] == "deny"
    assert (
        state.permissions.evaluator("ace_lab_propose_note", "propose", {"title": "submit"})[0]
        == "deny"
    )
    for key, value in (("batch_id", "confirm"), ("alpha_ids", ["submit"]), ("pool_hash", "submit")):
        assert (
            call("propose_dispatch", **(DISPATCH | {key: value}))["error"]["code"]
            == "zero_auto_submit"
        )
    for extra in (
        {"human_confirmed": True},
        {"batch_id": "../b1"},
        {"alpha_ids": []},
        {"track": "SUPER"},
        {"confirmation_id": "fake"},
    ):
        assert call("propose_dispatch", **(DISPATCH | extra))["isError"]
        with pytest.raises(ValueError):
            state.pending.propose(
                pid,
                "agent",
                "submission_proposal",
                "Bad",
                {
                    "action": "dispatch_review_batch",
                    "params": DISPATCH | extra,
                },
                "bad",
            )
    assert not calls and not state.repo.list_pending_writes(pid)


def test_conflict_is_visible_and_redacted(client, hub, monkeypatch):
    pid, _, call = hub
    monkeypatch.setenv("ACE_LAB_KATYUSHA_TOKEN", "private-token")
    client.app.state.submission_hub.transport = httpx.MockTransport(
        lambda _: httpx.Response(
            409, json={"error": {"code": "POOL_CHANGED", "message": "Refresh pool private-token"}}
        )
    )
    key = call("propose_dispatch", **DISPATCH)["pending_write_id"]
    response = client.post(f"/api/v1/pending-writes/{key}/approve")
    assert response.status_code == 409 and response.json()["error"]["code"] == "POOL_CHANGED"
    assert "Refresh pool" in response.text and "private-token" not in response.text
    assert client.app.state.repo.list_pending_writes(pid)[0]["status"] == "pending"
