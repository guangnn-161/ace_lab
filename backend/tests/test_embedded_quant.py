"""End-to-end tests for ACE Lab running with the embedded standalone QuantEngine."""

from __future__ import annotations

import json
import time

import httpx
from ace_lab.api.app import create_app
from ace_lab.mcp_server.server import dispatch_tool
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
