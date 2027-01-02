"""Offline integration tests for the embedded standalone QuantEngine."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from ace_lab.config import Settings
from ace_lab.quant.alpha_store import AlphaStore
from ace_lab.quant.router import QuantEngine


def _make_engine(tmp_path, submit_response=None):
    settings = Settings(home=tmp_path / "lab", config_dir=tmp_path / "cfg")
    (settings.home / "secrets").mkdir(parents=True, exist_ok=True)
    (settings.home / "data").mkdir(parents=True, exist_ok=True)
    settings.config_dir.mkdir(parents=True, exist_ok=True)

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/submit"):
            if callable(submit_response):
                return submit_response(req)
            return submit_response or httpx.Response(200, json={"status": "SUBMITTED"})
        return httpx.Response(404, json={})

    eng = QuantEngine(settings, brain_transport=httpx.MockTransport(handler))
    eng.brain._account = "U1"
    eng.brain._expires = time.time() + 3600
    eng.brain._regions = ["USA", "KOR"]
    with eng.db.connect() as conn:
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
            "(10,'pp1','rank(ts_backfill(close, 5))','USA',1,'TOP3000','SUBINDUSTRY',2.2,2.1,0.06,0.12,0.0040,0.05,0.4,0.3,0.2,0,1,'[]',2,'','P0Y0M0D',0,'{}','{}',0,'U1','simulation','{}'),"
            "(11,'cf1','rank(close)','USA',1,'TOP3000','SUBINDUSTRY',4.0,4.0,0.05,0.15,0.0050,0.03,0.85,0.3,0.2,0,1,'[]',1,'','P0Y0M0D',0,'{}','{}',0,'U1','simulation','{}'),"
            "(12,'sp1','own && in(datacategories, \"pv\") -> 1','USA',1,'TOP3000','FAST',3.5,4.2,0.07,None,None,None,0.4,0.4,None,0,1,'[]',0,'','P0Y0M0D',0,'{}','{}',0,'U1','simulation','{}')"
            .replace("None", "NULL")
        )
    # The confirmation fixture must carry current, resolved official checks.
    AlphaStore(eng.db).upsert("U1", {
        "id": "pp1", "status": "UNSUBMITTED", "regular": "rank(ts_backfill(close, 5))", "self_corr": .4, "prod_corr": .3,
        "powerpool_corr": .2, "checks": [{"name": "LOW_SHARPE", "result": "PASS"}],
    }, source="evidence", official=True)
    return eng


def test_budget_templates_rankings_and_executive(tmp_path):
    eng = _make_engine(tmp_path)
    try:
        with httpx.Client(transport=eng.sync_transport(), base_url="http://quant.local") as c:
            assert c.get("/api/healthz").json()["ok"] is True
            assert c.get("/api/meta/capabilities").status_code == 200
            budget = c.post("/api/generate/budget", json={"expression": "rank(ts_backfill(close, 5))"}).json()
            assert budget["pp_budget_ok"] is True
            assert budget["operators_pp"] == 1
            assert budget["single_dataset"] is True

            saved = c.post("/api/generate/templates/saved", json={"name": "T1", "template_text": "rank({field})"}).json()
            assert c.get("/api/generate/templates/saved").json()["templates"][0]["name"] == "T1"
            assert c.delete(f"/api/generate/templates/saved/{saved['id']}").json()["deleted"] is True

            pp = c.get("/api/analytics/rankings?track=POWER_POOL").json()
            assert pp["brain_calls"] == 0
            assert pp["track_counts"]["POWER_POOL"] == 2
            assert pp["track_counts"]["SUPER"] == 1
            by_id = {x["alpha_id"]: x for x in pp["items"]}
            assert by_id["pp1"]["grade"] == "S"
            assert by_id["cf1"]["readiness"] == "CONFLICT"
            assert by_id["cf1"]["h_score"] <= 45.0
            assert by_id["cf1"]["grade"] == "C"
            assert "sp1" not in by_id

            dos = c.get("/api/analytics/alpha/pp1/dossier").json()
            assert dos["brain_calls"] == 0 and '"points"' not in json.dumps(dos)

            exec_data = c.get("/api/analytics/executive").json()
            assert exec_data["brain_calls"] == 0
            assert "POWER_POOL" in exec_data["ranked_top"]
    finally:
        eng.close()


def test_local_pnl_corr_and_legacy_invalid_dates(tmp_path):
    eng = _make_engine(tmp_path)
    try:
        pts_a = [{"date": f"2024-01-0{d}", "pnl": float(v)} for d, v in [(1, 0), (2, 10), (3, 15), (4, 30), (5, 32)]]
        pts_b = [{"date": f"2024-01-0{d}", "pnl": float(v)} for d, v in [(1, 0), (2, 20), (3, 30), (4, 60), (5, 64)]]
        pts_bad = [{"date": "0.0", "pnl": 0.0}, {"date": "2842.0", "pnl": 2842.0}]
        with eng.db.connect() as conn:
            conn.execute("UPDATE sim_results SET evidence_json=? WHERE alpha_id='pp1'", (json.dumps({"pnl_cache": {"pnl": {"points": pts_a}}}),))
            conn.execute("UPDATE sim_results SET evidence_json=? WHERE alpha_id='cf1'", (json.dumps({"pnl_cache": {"pnl": {"points": pts_b}}}),))
            conn.execute("UPDATE sim_results SET evidence_json=? WHERE alpha_id='sp1'", (json.dumps({"pnl_cache": {"pnl": {"points": pts_bad}}}),))
        with httpx.Client(transport=eng.sync_transport(), base_url="http://quant.local") as c:
            res = c.post("/api/analytics/local-corr", json={"alpha_ids": ["pp1", "cf1"], "threshold": 0.7}).json()
            assert res["available"] is True and res["date_aligned"] is True
            assert res["matrix"]["pp1"]["cf1"] == pytest.approx(1.0, abs=0.01)
            bad = c.post("/api/analytics/local-corr", json={"alpha_ids": ["pp1", "sp1"], "threshold": 0.7}).json()
            assert bad["available"] is False and bad["invalid_date_ids"] == ["sp1"]
    finally:
        eng.close()


def test_executive_unlimited_and_finite_caps(tmp_path):
    eng = _make_engine(tmp_path)
    try:
        eng.master_regular.create_run("r1", {"send_cap": 7})
        eng.master_super.create_run("s1", {"send_cap": 5, "preview_cap": 0})
        finite = eng.rankings.executive("U1")
        assert finite["master_regular"]["send_cap"] == 7
        assert finite["master_super"]["send_cap"] == 5
        assert finite["master_super"]["runs"][0]["preview_cap"] == 0
        eng.master_regular.create_run("r2", {"send_cap": None})
        eng.master_super.create_run("s2", {"send_cap": None, "preview_cap": None})
        mixed = eng.rankings.executive("U1")
        for key, cap in (("master_regular", 7), ("master_super", 5)):
            assert mixed[key]["send_cap"] is None
            assert {r["send_cap"] for r in mixed[key]["runs"]} == {cap, None}
        assert {r["preview_cap"] for r in mixed["master_super"]["runs"]} == {0, None}
    finally:
        eng.close()


@pytest.mark.parametrize(("code", "payload", "confirmed"), [
    (201, None, True),
    (200, {"status": "SUBMITTED"}, True),
    (200, {"status": "ACTIVE"}, True),
    (200, {"submitted": True}, True),
    (200, {"ok": True}, True),
    (200, {"success": True, "message": "Successfully submitted", "detail": "no errors"}, True),
    (200, {"status": "ACTIVE", "checks": [{"result": "PASS", "message": "No errors"}]}, True),
    (200, {"status": 201, "result": "FAILED"}, False),
    (200, {"ok": True, "result": "FAIL"}, False),
    (200, {"status": 201, "foo": "bar"}, False),
    (201, {"status": 201}, False),
    (200, {"status": 200}, False),
    (200, {"submitted": True, "verdict": "DENIED"}, False),
    (200, {"ok": True, "outcome": "CANCELLED"}, False),
    (200, {"success": True, "state": "PENDING"}, False),
    (200, {"status": "ACTIVE", "checks": [{"result": "PASS"}, {"result": "INVALID"}]}, False),
    (200, {"ok": True, "result": {"checks": ["PASS", "CONFLICT"]}}, False),
    (200, {"status": "SUBMITTED", "checks": {"validation": "CANCELED"}}, False),
    (200, {"ok": True, "message": "Submission failed: private diagnostic"}, False),
    (200, {"ok": True, "detail": "Not submitted"}, False),
    (200, {"status": "SUBMITTED", "ok": False}, False),
    (200, {"status": "ACTIVE", "success": False}, False),
    (200, {"status": 201, "submitted": False}, False),
    (200, {"status": "REJECTED", "success": True}, False),
    (200, {"status": "UNSUBMITTED"}, False),
    (200, {"status": "SUBMITTED", "error": "private diagnostic"}, False),
    (200, {"status": "SUBMITTED", "errors": ["private diagnostic"]}, False),
    (200, {"status": "SUBMITTED", "detail": "private diagnostic"}, False),
    (200, {"unexpected": "private diagnostic"}, False),
    (200, ["private diagnostic"], False),
    (200, {}, False),
    (200, None, False),
])
def test_http_submit_requires_confirmation(tmp_path, code, payload, confirmed):
    eng = _make_engine(tmp_path, httpx.Response(code, json=payload))
    try:
        hub = eng.hub
        hub.add_staging(hub.classify_alpha("pp1")["id"], "POWER_POOL")
        review = hub.create_review_preview("USA", ["pp1"], daily_submit_cap=1)
        result = hub.confirm_review_batch(review["id"], confirmation_id=review["id"],
                                          batch_hash=review["batch_hash"], pool_hash=review["pool_hash"])
        outcome = result["outcomes"][0]
        stage = hub.list_staging()["items"][0]
        record = AlphaStore(eng.db).dossier("U1", "pp1")
        if confirmed:
            assert result["status"] == outcome["status"] == stage["status"] == "SUBMITTED"
            assert record["status"] == (payload or {}).get("status", "SUBMITTED")
        else:
            assert result["status"] == "BLOCKED"
            assert outcome == {"alpha_id": "pp1", "status": "ERROR", "error": "SUBMISSION_UNCONFIRMED"}
            assert "private diagnostic" not in result["preflight_json"]
            assert stage["status"] == "STAGED" and stage["submitted_at"] is None
            assert record["status"] == "UNSUBMITTED"
        assert hub._submitted_today("U1") == int(confirmed)
        with eng.db.connect() as conn:
            receipts = conn.execute(
                "SELECT count(*) FROM submission_audit_events WHERE event_type='SUBMISSION_RECEIPT'"
            ).fetchone()[0]
            assert receipts == int(confirmed)
    finally:
        eng.close()


@pytest.mark.parametrize("failed_method", ["POST", "GET"])
def test_submit_retry_cannot_override_failure(tmp_path, failed_method):
    methods = []

    def respond(req):
        methods.append(req.method)
        if len(methods) > 1 and methods[-2] == failed_method:
            return httpx.Response(201)
        payload = {"ok": True, "result": "FAIL"} if req.method == failed_method else {}
        return httpx.Response(200, json=payload, headers={"Retry-After": "0.001"})

    eng = _make_engine(tmp_path, respond)
    try:
        hub = eng.hub
        review = hub.create_review_preview("USA", ["pp1"], daily_submit_cap=1)
        result = hub.confirm_review_batch(review["id"], confirmation_id=review["id"],
                                          batch_hash=review["batch_hash"], pool_hash=review["pool_hash"])
        assert result["status"] == "BLOCKED"
        assert methods == (["POST"] if failed_method == "POST" else ["POST", "GET"])
        assert hub._submitted_today("U1") == 0
    finally:
        eng.close()


def test_master_hub_confirmation_token_and_rpc(tmp_path):
    eng = _make_engine(tmp_path)
    try:
        with pytest.raises(PermissionError):
            eng.brain.submit_alpha("pp1")

        with httpx.Client(transport=eng.sync_transport(), base_url="http://quant.local") as c:
            assert len(c.get("/api/master-regular/strategies").json()["strategies"]) == 7
            mr = c.post("/api/master-regular/runs", json={"request_id": "r1", "draft": {"region": "USA", "strategy_id": "staged_batch"}}).json()
            stg = c.post(f"/api/master-regular/runs/{mr['run_id']}/candidates", json={"request_id": "r2", "expected_revision": 1, "expressions": ["rank(close)"], "scope_ids": [], "allow_duplicates": True}).json()
            assert stg["staged"] == 1
            assert c.get(f"/api/master-regular/runs/{mr['run_id']}/candidates").json()["candidates"][0]["expression"] == "rank(close)"
            assert len(c.get("/api/master-super/vocab").json()["selection_attributes"]) > 5
            ms = c.post("/api/master-super/runs", json={"request_id": "s1", "draft": {"region": "USA"}}).json()
            assert ms["state"] == "DRAFT"

            cls = c.post("/api/submission-hub/classifications/evaluate", json={"alpha_id": "pp1"}).json()
            item = c.post("/api/submission-hub/staging", json={"classification_id": cls["id"], "track": "POWER_POOL"}).json()
            assert item["status"] == "STAGED"
            prev = c.post("/api/submission-hub/review/preview", json={"region": "USA", "selected_alpha_ids": ["pp1"]}).json()
            conf = c.post(
                f"/api/submission-hub/review/{prev['id']}/confirm",
                json={"confirmation_id": "human_1", "batch_hash": prev["batch_hash"], "pool_hash": prev["pool_hash"]},
            ).json()
            assert conf["status"] == "SUBMITTED"

            rpc_ok = c.post(
                "/api/ops-center/mcp/rpc",
                json={"jsonrpc": "2.0", "id": "1", "method": "tools/call", "params": {"name": "katyusha_alpha_dossier", "arguments": {"alpha_id": "pp1"}}},
            ).json()
            assert rpc_ok["result"]["isError"] is False
            rpc_deny = c.post(
                "/api/ops-center/mcp/rpc",
                json={"jsonrpc": "2.0", "id": "2", "method": "tools/call", "params": {"name": "submit_alpha", "arguments": {}}},
            ).json()
            assert "error" in rpc_deny
    finally:
        eng.close()
