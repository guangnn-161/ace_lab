"""End-to-end tests for ACE Lab running with the embedded standalone QuantEngine."""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import httpx
import pytest
from ace_lab.api.app import create_app
from ace_lab.mcp_server.server import dispatch_tool
from ace_lab.quant.alpha_store import AlphaStore
from fastapi.testclient import TestClient


def _seed_embedded(app):
    quant = app.state.quant
    assert quant is not None

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/submit"):
            return httpx.Response(200, json={"status": "SUBMITTED"})
        return httpx.Response(404, json={})

    quant.brain._transport = httpx.MockTransport(handler)
    quant.brain._client = quant.brain._new_client()
    quant.brain._account = "U1"
    quant.brain._expires = time.time() + 3600
    quant.brain._regions = ["USA", "KOR"]

    AlphaStore(quant.db).upsert("U1", {
        "id": "emb1", "status": "UNSUBMITTED", "region": "USA", "self_corr": .3,
        "prod_corr": .3, "powerpool_corr": .2, "checks": [{"name": "QUALITY", "result": "PASS"}],
    }, source="evidence", official=True)
    pts_a = [{"date": f"2024-01-0{d}", "pnl": float(v)} for d, v in [(1, 0), (2, 10), (3, 15), (4, 30), (5, 32)]]
    pts_b = [{"date": f"2024-01-0{d}", "pnl": float(v)} for d, v in [(1, 0), (2, 20), (3, 30), (4, 60), (5, 64)]]
    with quant.db.connect() as conn:
        conn.execute(
            "INSERT INTO catalog_field_concepts(field_id, dataset_id, description, type, prefix, nature, first_seen, last_seen) "
            "VALUES ('close','pv1','Close','MATRIX','','',0,0),('returns','pv1','Ret','MATRIX','','',0,0)"
        )
        conn.execute(
            "INSERT INTO sim_results(created_at, alpha_id, expression, region, delay, universe, neutralization, "
            "sharpe, fitness, turnover, returns, margin, drawdown, self_corr, prod_corr, powerpool_corr, "
            "tests_failed, passed_gate, gate_reasons, n_ops, tagged, test_period, inversion_candidate, "
            "evidence_json, metrics_json, transfer_study_id, alpha_owner, alpha_source, configuration_json) "
            "VALUES "
            "(10,'emb1','rank(ts_backfill(close, 5))','USA',1,'TOP3000','SUBINDUSTRY',2.4,2.2,0.06,0.12,0.0040,0.05,0.3,0.3,0.2,0,1,'[]',2,'','P0Y0M0D',0,?,'{}',0,'U1','simulation','{}'),"
            "(11,'emb2','rank(returns)','USA',1,'TOP3000','SUBINDUSTRY',2.0,1.9,0.08,0.11,0.0030,0.06,0.4,0.3,0.2,0,1,'[]',1,'','P0Y0M0D',0,?,'{}',0,'U1','simulation','{}')",
            (
                json.dumps({"pnl_cache": {"pnl": {"points": pts_a}}}),
                json.dumps({"pnl_cache": {"pnl": {"points": pts_b}}}),
            ),
        )


def test_embedded_quant_end_to_end(settings, monkeypatch):
    app = create_app(settings)
    _seed_embedded(app)
    with TestClient(app) as client:
        pid = app.state.workspace.create_project("Embedded")["id"]
        tid = app.state.repo.create_thread(pid, "mock-acp", "Lead")["id"]
        monkeypatch.setenv("ACE_LAB_PROJECT_ID", pid)
        monkeypatch.setenv("ACE_LAB_THREAD_ID", tid)

        health = client.get("/api/v1/healthz").json()
        assert health["ok"] is True and health["katyusha_status"] == "embedded"
        studio_h = client.get("/api/studio/healthz").json()
        assert studio_h["ok"] is True and studio_h["engine"] == "embedded"
        bridge_ov = client.get("/api/v1/bridge/katyusha/overview").json()
        assert bridge_ov["status"] == "online"

        budget = client.post("/api/studio/generate/budget", json={"expression": "rank(ts_backfill(close, 5))"}).json()
        assert budget["pp_budget_ok"] is True and budget["operators_pp"] == 1
        assert len(client.get("/api/studio/operators/list?scope=REGULAR").json()["operators"]) >= 60
        assert len(client.get("/api/studio/generate/operators").json()["operators"]) >= 60

        saved = client.post("/api/studio/generate/templates/saved", json={"name": "Mom", "template_text": "rank({field})"}).json()
        assert client.get("/api/studio/generate/templates/saved").json()["templates"][0]["name"] == "Mom"
        assert client.delete(f"/api/studio/generate/templates/saved/{saved['id']}").json()["deleted"] is True

        ranks = client.get("/api/studio/analytics/rankings?track=POWER_POOL").json()
        assert ranks["brain_calls"] == 0 and ranks["track_counts"]["POWER_POOL"] == 2
        dos = client.get("/api/studio/analytics/alpha/emb1/dossier").json()
        assert dos["brain_calls"] == 0 and dos["alpha_id"] == "emb1"
        corr = client.post("/api/studio/analytics/local-corr", json={"alpha_ids": ["emb1", "emb2"], "threshold": 0.7}).json()
        assert corr["available"] is True and corr["date_aligned"] is True

        assert len(client.get("/api/studio/master-regular/strategies").json()["strategies"]) == 7
        mr = client.post("/api/studio/master-regular/runs", json={"request_id": "mr1", "draft": {"region": "USA"}}).json()
        stg = client.post(
            f"/api/studio/master-regular/runs/{mr['run_id']}/candidates",
            json={"request_id": "mr2", "expected_revision": 1, "expressions": ["rank(close)"], "scope_ids": []},
        ).json()
        assert stg["staged"] == 1
        assert len(client.get("/api/studio/master-super/vocab").json()["selection_attributes"]) > 5
        ms = client.post("/api/studio/master-super/runs", json={"request_id": "ms1", "draft": {"region": "USA"}}).json()
        assert ms["state"] == "DRAFT"

        # Proxy confirm must remain strictly blocked (zero auto-submit).
        deny = client.post("/api/studio/submission-hub/review/test/confirm", json={})
        assert deny.status_code == 403 and deny.json()["error"]["code"] == "zero_auto_submit"

        # Human-approved two-step submission proposal dispatch succeeds end-to-end.
        stage_pw, _ = app.state.pending.propose(
            pid,
            "agent",
            "submission_proposal",
            "Stage emb1",
            {
                "action": "classify_and_stage",
                "params": {"alpha_id": "emb1", "track": "POWER_POOL", "region": "USA", "live_classify": False},
            },
            idempotency_key="emb-stage",
        )
        assert client.post(f"/api/v1/pending-writes/{stage_pw['id']}/approve").status_code == 200
        rev_pw, _ = app.state.pending.propose(
            pid,
            "agent",
            "submission_proposal",
            "Preview emb1",
            {"action": "create_review_preview", "params": {"region": "USA", "selected_alpha_ids": ["emb1"]}},
            idempotency_key="emb-prev",
        )
        rev_res = client.post(f"/api/v1/pending-writes/{rev_pw['id']}/approve")
        assert rev_res.status_code == 200, rev_res.text
        batch = rev_res.json()["receipt"]["response"]
        disp_pw, _ = app.state.pending.propose(
            pid,
            "agent",
            "submission_proposal",
            "Dispatch emb1",
            {
                "action": "dispatch_review_batch",
                "params": {
                    "batch_id": batch["id"],
                    "batch_hash": batch["batch_hash"],
                    "pool_hash": batch["pool_hash"],
                    "alpha_ids": ["emb1"],
                    "track": "POWER_POOL",
                },
            },
            idempotency_key="emb-disp",
        )
        disp_res = client.post(f"/api/v1/pending-writes/{disp_pw['id']}/approve")
        assert disp_res.status_code == 200, disp_res.text
        assert disp_res.json()["receipt"]["response"]["status"] == "SUBMITTED"

        ov = client.get(f"/api/v1/projects/{pid}/overview").json()
        assert ov["engine"]["katyusha_status"] == "online"
        assert ov["executive"] is not None and ov["executive"]["brain_calls"] == 0

        lb = dispatch_tool("ace_lab_alpha_leaderboard", {"track": "POWER_POOL"}, state=app.state)
        assert not lb.get("isError") and lb["brain_calls"] == 0
        hub = dispatch_tool("ace_lab_hub_overview", {"region": "USA"}, state=app.state)
        assert not hub.get("isError") and hub["brain_calls"] == 0


@pytest.fixture
def governed(client, monkeypatch):
    state = client.app.state
    _seed_embedded(client.app)
    pid = state.workspace.create_project("Hub policy")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Research")["id"]
    api = f"/api/v1/projects/{pid}/auto-approve"
    client.patch(api, json={"enabled": True, "allow_bot_submit": True}).raise_for_status()
    store = AlphaStore(state.quant.db)
    store.upsert("U1", {
        "id": "emb2", "status": "UNSUBMITTED", "region": "USA", "self_corr": .4,
        "prod_corr": .3, "powerpool_corr": .2, "checks": [{"name": "QUALITY", "result": "PASS"}],
    }, source="evidence", official=True)
    submit = Mock(return_value={"status": "ACTIVE"})
    monkeypatch.setattr(state.quant.brain, "submit_alpha", submit)

    def call(tool, key, **params):
        return dispatch_tool("ace_lab_hub_propose_" + tool, dict(title=key, idempotency_key=key, **params),
                             state=state, project_id=pid, thread_id=tid)

    for aid in ("emb1", "emb2"):
        stage = call("stage", aid, region="USA", track="REGULAR", alpha_id=aid, live_classify=False)
        assert stage["auto_approved"], stage

    def preview(key="review", cap=99, ids=("emb1", "emb2")):
        result = call("review", key, region="USA", selected_alpha_ids=list(ids), daily_cap=cap)
        batch = result["receipt"]["response"]
        assert batch["selection"] == [{"alpha_id": aid, "track": "REGULAR"} for aid in ids]
        assert json.loads(batch["selection_json"]) == batch["selected_alpha_ids"] == list(ids)
        return batch

    def dispatch(batch, key="final", **changes):
        args = {"batch_id": batch["id"], "batch_hash": batch["batch_hash"], "pool_hash": batch["pool_hash"],
                    "alpha_ids": batch["selected_alpha_ids"], "track": "REGULAR"}
        return call("dispatch", key, **(args | changes))

    return state, pid, tid, api, submit, preview, dispatch


@pytest.mark.parametrize(("operator", "agent", "count"), [(4, 99, 2), (1, 99, 1), (4, 1, 1), (0, 99, 0), (4, 0, 0)])
def test_bot_dispatch_cap_actor_and_scope(governed, client, operator, agent, count):
    state, pid, tid, api, submit, preview, dispatch = governed
    policy = client.patch(api, json={"daily_submit_cap": operator}).json()
    assert policy["bot_submit_effective_enabled"] and policy["daily_submit_cap"] == operator
    assert not policy["hard_blocked"]
    assert not AlphaStore(state.quant.db).dossier("U1", "emb1")["zero_auto_submit"]
    assert not state.quant.rankings.rank_passed_alphas(owner="U1")["zero_auto_submit"]
    batch = preview(cap=agent)
    assert batch["daily_submit_cap"] == min(operator, agent)
    assert dispatch(batch, "wrong-ids", alpha_ids=["emb2"])["status"] == "pending"
    assert not submit.called
    result = dispatch(batch)
    assert result["auto_approved"] and submit.call_count == count
    receipt = result["receipt"]
    assert receipt["actor"] == receipt["response"]["confirmed_by"] == "bot_auto_submit"
    assert state.quant.hub._submitted_today("U1") == count
    events = state.quant.hub.history()["items"]
    attempts = [e for e in events if e["batch_id"] == batch["id"] and e["alpha_id"]]
    assert attempts
    for event in attempts:
        assert event["actor_id"] == "bot_auto_submit"
        info = json.loads(event["evidence_json"])
        assert info["thread_id"] == tid and info["project_id"] == pid
        assert info["proposal_id"] == result["pending_write_id"]
        assert info["policy"]["bot_submit_effective_enabled"]
        assert info["quota"]["daily_submit_cap"] == min(operator, agent)
        assert info["alpha"]["checks"][0]["result"] == "PASS"
    assert client.post("/api/studio/alphas/emb1/submit").status_code == 403
    assert client.post("/api/studio/submission-hub/review/x/confirm").status_code == 403


@pytest.mark.parametrize("change", [{"kill_switch": True}, {"allow_bot_submit": False}, {"daily_submit_cap": 0}])
def test_live_abort_between_submissions(governed, change):
    state, pid, _, _, submit, preview, dispatch = governed

    def submit_first(aid):
        assert aid == "emb1"
        state.auto_approve.update_policy(pid, **change)
        return {"status": "SUBMITTED"}

    submit.side_effect = submit_first
    batch = dispatch(preview())["receipt"]["response"]
    assert [o["status"] for o in batch["outcomes"]] == ["SUBMITTED", "BLOCKED"]
    submit.assert_called_once_with("emb1")


@pytest.mark.parametrize("problem", [
    "WARNING", "PENDING", "ERROR", "FAIL", "OTHER", "missing", "empty", "stale", "partial",
    "ACTIVE", "SUBMITTED", "receipted", "unresolved", "UNKNOWN",
])
def test_bot_denies_incomplete_or_duplicate(governed, problem):
    state, _, _, _, submit, preview, dispatch = governed
    batch = preview(ids=["emb1"])
    db = state.quant.db
    if problem in {"receipted", "unresolved"}:
        with db.connect() as conn:
            state.quant.hub._audit(conn, "U1", "USA",
                                   "SUBMISSION_RECEIPT" if problem == "receipted" else "REVIEW_CONFIRM",
                                   "OK" if problem == "receipted" else "AMBIGUOUS", alpha_id="emb1")
    elif problem in {"ACTIVE", "SUBMITTED", "UNKNOWN"}:
        with db.connect() as conn:
            conn.execute("UPDATE alpha_records SET status=? WHERE alpha_id='emb1'", (problem,))
    elif problem == "stale":
        with db.connect() as conn:
            conn.execute("UPDATE alpha_records SET evidence_at=1 WHERE alpha_id='emb1'")
    elif problem == "missing":
        with db.connect() as conn:
            conn.execute("UPDATE alpha_records SET freshness='cached' WHERE alpha_id='emb1'")
    else:
        checks = [{"name": "QUALITY", "result": problem}]
        if problem == "empty":
            checks = []
        if problem == "partial":
            checks = [{"name": "NEW", "result": "PASS"}]
        AlphaStore(db).upsert("U1", {"id": "emb1", "checks": checks}, source="evidence", official=True)
    result = dispatch(batch)
    assert result["status"] == "pending" and not submit.called
    event = state.quant.hub.history()["items"][0]
    assert event["status"] == "BLOCKED" and event["reason"]
    assert event["actor_id"] == "bot_auto_submit"


def test_human_dispatch_audit_and_unconfirmed_retry(governed, client):
    state, pid, tid, _, submit, preview, dispatch = governed
    review = preview(ids=["emb1"])
    state.auto_approve.update_policy(pid, allow_bot_submit=False)
    submit.return_value = {}
    key = dispatch(review)["pending_write_id"]
    receipt = client.post(f"/api/v1/pending-writes/{key}/approve").json()["receipt"]
    assert receipt["actor"] == receipt["response"]["confirmed_by"] == "human"
    event = next(e for e in state.quant.hub.history()["items"] if e["status"] == "AMBIGUOUS")
    assert event["actor_id"] == "human" and json.loads(event["evidence_json"])["thread_id"] == tid
    state.auto_approve.update_policy(pid, allow_bot_submit=True)
    assert dispatch(preview("again", ids=["emb1"]), "retry")["status"] == "pending"
    submit.assert_called_once_with("emb1")


def test_two_batches_share_the_last_slot(governed):
    state, pid, _, _, submit, preview, dispatch = governed
    batches = [preview("review-" + aid, ids=[aid]) for aid in ("emb1", "emb2")]
    state.auto_approve.update_policy(pid, daily_submit_cap=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda batch: dispatch(batch, batch["id"]), batches))
    assert {result["receipt"]["response"]["status"] for result in results} == {"SUBMITTED", "BLOCKED"}
    assert submit.call_count == state.quant.hub._submitted_today("U1") == 1


def test_sealed_project_and_scoped_metadata(governed, client):
    state, _, _, _, submit, preview, _ = governed
    batch = preview(ids=["emb1"])
    other = state.workspace.create_project("Other")["id"]
    tid = state.repo.create_thread(other, "mock-acp", "Other")["id"]
    state.auto_approve.update_policy(other, enabled=True)
    url = "/api/studio/analytics/alpha/emb1/dossier"
    headers = {"x-ace-lab-project-id": other}
    assert client.get(url, headers=headers).json()["zero_auto_submit"]
    state.auto_approve.update_policy(other, allow_bot_submit=True)
    assert not client.get(url, headers=headers).json()["zero_auto_submit"]
    result = dispatch_tool("ace_lab_hub_propose_dispatch", {
        "title": "Cross project", "idempotency_key": "cross", "batch_id": batch["id"],
        "batch_hash": batch["batch_hash"], "pool_hash": batch["pool_hash"],
        "alpha_ids": ["emb1"], "track": "REGULAR",
    }, state=state, project_id=other, thread_id=tid)
    assert result["status"] == "pending"
    assert state.auto_approve.get_state(other)["recent_log"][0]["reason"] == "SCOPE_MISMATCH"
    submit.assert_not_called()
