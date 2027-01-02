import json
import time
from unittest.mock import Mock

import httpx
import pytest
from ace_lab.quant.alpha_store import LEGACY_OWNER, AlphaStore
from ace_lab.quant.catalog import CatalogService
from ace_lab.quant.db import QuantDB
from ace_lab.quant.rankings import RankingsService
from ace_lab.quant.router import QuantEngine
from ace_lab.quant.simulate import SimulationService, _gate_verdict
from ace_lab.quant.submission_hub import SubmissionHubService


@pytest.mark.parametrize("status", ["PENDING", "ERROR"])
def test_unresolved_gate(status):
    checks = [{"name": "LOW_SHARPE", "result": "PASS"}, {"name": "OTHER_TEST", "result": status}]
    assert _gate_verdict(2, 1.5, checks)[1] == 0
    assert _gate_verdict(2, 1.5, [])[1] == 1


@pytest.fixture
def store(tmp_path):
    db = QuantDB(tmp_path / "alpha.db")
    with db.connect() as conn:
        conn.execute("INSERT INTO catalog_field_concepts(field_id,dataset_id) VALUES ('close','pv1')")
    return AlphaStore(db)


@pytest.mark.parametrize("result", ["PENDING", "ERROR", "FAIL"])
def test_top_level_check_blocks_strong_simulation(store, result):
    sim = SimulationService(store.db, Mock(), Mock(), CatalogService(store.db, None), Mock())
    raw = {"id": "A", "regular": "rank(close)", "checks": [{"name": "X", "result": result}],
           "is": {"sharpe": 3, "fitness": 2, "turnover": .2, "margin": .004}}
    _, passed, summary = sim._upsert_alpha(raw, "U")
    assert not passed and summary["tests_failed"] == int(result == "FAIL")
    detail = store.dossier("U", "A")
    assert detail["test_counts"][result] == 1 and detail["test_counts"]["OTHER"] == 0


def test_mixed_checks_keep_blockers_from_both_lists(store):
    sim = SimulationService(store.db, Mock(), Mock(), CatalogService(store.db, None), Mock())
    shared = {"name": "X", "result": "PASS"}
    raw = {"id": "A", "regular": "rank(close)", "self_corr": .2, "prod_corr": .1,
           "is": {"sharpe": 3, "fitness": 2, "checks": [shared, {"name": "Y", "result": "ERROR"}]},
           "checks": [shared, {"name": "Y", "result": "PASS"}, {"name": "X", "status": "PENDING"},
                      {"name": "Z", "result": "FAIL"}]}
    _, passed, summary = sim._upsert_alpha(raw, "U")
    assert not passed and summary["tests_failed"] == 1
    store.upsert("U", raw, source="hub", official=True)
    detail = store.dossier("U", "A")
    assert not detail["all_checks_pass"]
    assert detail["n_error"] == detail["n_pending"] == detail["n_fail"] == 1
    with store.db.connect() as conn:
        evidence = json.loads(conn.execute("SELECT evidence_json FROM sim_results").fetchone()[0])
    assert evidence["submission_tests"].count(shared) == 1


@pytest.fixture
def hub(store):
    brain = Mock()
    brain.verified_identity.return_value = {"account": "U", "generation": "G"}
    brain.submit_alpha.return_value = {"status": 201}
    for aid in ("A", "B", "C"):
        store.upsert("U", {"id": aid, "status": "UNSUBMITTED", "regular": "rank(close)",
                           "sharpe": 2, "self_corr": .2, "prod_corr": .3,
                           "checks": [{"name": "X", "result": "PASS"}]}, source="evidence", official=True)
    return SubmissionHubService(store.db, brain, Mock())


def confirm(hub, ids, cap):
    review = hub.create_review_preview("USA", ids, daily_submit_cap=cap)
    return hub.confirm_review_batch(review["id"], confirmation_id=review["id"],
                                    batch_hash=review["batch_hash"], pool_hash=review["pool_hash"])


@pytest.mark.parametrize("cap", [-1, False, True])
def test_invalid_daily_cap(hub, cap):
    with pytest.raises(ValueError, match="daily_submit_cap"):
        hub.create_review_preview("USA", ["A"], daily_submit_cap=cap)


def test_zero_daily_cap(hub):
    assert hub.create_review_preview("USA", ["A"])["daily_submit_cap"] == 4
    result = confirm(hub, ["A"], 0)
    assert result["daily_submit_cap"] == json.loads(result["quota_json"])["daily_cap"] == 0
    assert result["status"] == "BLOCKED"
    assert result["outcomes"][0]["error"] == "DAILY_SUBMIT_CAP_REACHED"
    hub.brain.submit_alpha.assert_not_called()
    assert not hub.consume_confirmation("A", "U", "G")


def test_daily_cap_counts_unstaged_success_within_and_across_reviews(hub, store):
    result = confirm(hub, ["A", "B"], 1)
    assert result["status"] == "PARTIAL_SUBMITTED"
    assert [o["status"] for o in result["outcomes"]] == ["SUBMITTED", "BLOCKED"]
    assert store.dossier("U", "A")["status"] == "SUBMITTED"
    assert store.dossier("U", "B")["status"] == "UNSUBMITTED"
    blocked = confirm(hub, ["C"], 1)
    assert blocked["status"] == "BLOCKED" and blocked["outcomes"][0]["submitted_today"] == 1
    hub.brain.submit_alpha.assert_called_once_with("A")


def test_submit_updates_status_without_renewing_checks(hub, store):
    store.lineage("U", "A", source="MR", run_id="R")
    before = store.dossier("U", "A")
    hub.brain.submit_alpha.return_value = {"status": "ACTIVE"}
    assert confirm(hub, ["A"], 1)["status"] == "SUBMITTED"
    after = store.dossier("U", "A")
    assert after["status"] == "ACTIVE" and after["source"] == "submission_hub"
    assert after["updated_at"] >= before["updated_at"] and after["freshness"] == "official"
    for key in ("formula", "sharpe", "submission_tests", "lineage", "evidence_at"):
        assert after[key] == before[key]


def test_evidence_merge_and_expiry(store):
    now = time.time()
    raw = {"id": "A", "regular": "rank(close)", "self_corr": .2, "prod_corr": -.4,
           "checks": [{"name": "X", "result": "PASS"}]}
    store.upsert("U", raw, source="simulation")
    assert store.dossier("U", "A")["freshness"] == "cached"
    store.upsert("U", raw, source="evidence", official=True, evidence_at=now)
    store.upsert("U", {"id": "A", "checks": [{"name": "Y", "result": "PENDING"}]},
                 source="sync", evidence_at=now - 5)
    store.upsert("U", {"id": "A", "prod_corr": .99}, source="old", official=True, evidence_at=now - 10)
    detail = store.dossier("U", "A")
    assert detail["freshness"] == "official" and detail["all_checks_pass"]
    assert detail["prod_corr"] == -.4
    stale = AlphaStore(store.db, ttl=0)
    assert stale.query("U", freshness="stale")["total"] == 1
    assert not stale.dossier("U", "A")["all_checks_pass"]
    store.upsert("U", {"id": "A", "checks": [{"name": "Y", "result": "ERROR"}]},
                 source="evidence", official=True)
    detail = store.dossier("U", "A")
    assert detail["n_error"] == detail["n_pass"] == 1 and not detail["all_checks_pass"]


def test_explorer_and_local_dossier(store):
    row = {"id": "A", "type": "SUPER", "selection": {"code": "rank(close)"}, "combo": "rank(volume)",
           "settings": {"region": "USA", "delay": 0, "universe": "TOP3000"}, "status": "ACTIVE",
           "is": {"sharpe": 3, "checks": [{"name": "X", "result": "ERROR"},
                   {"name": "Y", "result": "UNKNOWN"}, {"name": "Z", "result": "PENDING"},
                   {"name": "MATCHES_THEMES", "result": "PASS", "multiplier": 2,
                    "themes": [{"id": "T", "name": "Momentum"}]}]}}
    for _ in range(2):
        store.upsert("U", row, source="sync")
        store.lineage("U", "A", source="MS", run_id="R", round_no=1, candidate_id="C", job_id="J")
    store.upsert("U", {"id": "B", "sharpe": 1}, source="sync")
    assert store.query("U", sort_by="sharpe", limit=1, offset=1)["items"][0]["alpha_id"] == "B"
    assert not store.query("other")["total"]
    for term in ("close", "pv1", "momentum", "volume"):
        assert store.query("U", status="ACTIVE", alpha_type="SUPER", region="USA", universe="TOP3000",
                           delay=0, field="close", dataset="pv1", theme="T", check_result="PENDING",
                           search=term)["total"] == 1
    with pytest.raises(ValueError):
        store.query("U", sort_by="1; DROP TABLE sim_results")
    catalog = Mock()
    detail = RankingsService(store.db, catalog).alpha_dossier("A", "U")
    assert not catalog.mock_calls and detail["brain_calls"] == 0
    assert detail["test_counts"]["ERROR"] == detail["test_counts"]["OTHER"] == 1
    assert detail["datasets"] == ["pv1"] and detail["theme_multiplier"] == 2
    assert detail["combo"] == "rank(volume)" and len(detail["lineage"]) == 1


def test_super_dataset_selector(store):
    store.upsert("U", {"id": "S", "selection": 'own && in(datasets, "analyst1")',
                       "combo": "rank(close)"}, source="simulation")
    assert store.query("U", dataset="analyst1")["total"] == 1
    assert store.dossier("U", "S")["datasets"] == ["analyst1", "pv1"]


@pytest.mark.parametrize(("status", "age", "corr"), [
    ("PENDING", 0, .2), ("ERROR", 0, .2), ("PASS", 90000, .2),
    ("PASS", 0, -.7), ("PASS", 0, float("nan")), ("PASS", 0, None),
])
def test_not_ready_in_rankings_or_hub(store, status, age, corr):
    with store.db.connect() as conn:
        conn.execute("INSERT INTO sim_results(alpha_owner,alpha_id,expression,region,sharpe,fitness,"
                     "passed_gate,self_corr,prod_corr,powerpool_corr) "
                     "VALUES('U','A','rank(close)','USA',2,2,1,.2,.3,.1)")
    raw = {"id": "A", "regular": "rank(close)", "self_corr": corr, "prod_corr": .3,
           "powerpool_corr": .1, "checks": [{"name": "X", "result": status}]}
    store.upsert("U", raw, source="evidence", official=True, evidence_at=time.time() - age)
    store.upsert("U", {"id": "A", "checks": [{"name": "Y", "result": "PASS"}]},
                 source="evidence", official=True)
    catalog = CatalogService(store.db, None)
    detail = RankingsService(store.db, catalog).alpha_dossier("A", "U")
    assert detail["readiness"] != "READY" and not detail["all_checks_pass"]
    cls = SubmissionHubService(store.db, None, catalog).classify_alpha("A", account="U")
    assert all(not t["eligible"] for t in json.loads(cls["track_results_json"]).values())


def test_studio_routes_and_cached_pnl(settings):
    requests = []

    def respond(request):
        requests.append(request.url.path)
        return httpx.Response(200, json={"results": [], "count": 0})

    engine = QuantEngine(settings, brain_transport=httpx.MockTransport(respond))
    try:
        with httpx.Client(transport=engine.sync_transport(), base_url="http://quant.local/api/") as client:
            assert client.get("meta/capabilities").json()["telegram_enabled"] is False
            engine.telegram_status = lambda: {"effective_enabled": True}
            assert client.get("meta/capabilities").json()["telegram_enabled"] is True
            assert client.post("my-alphas/sync-incremental").status_code == 401
            engine.brain._account = "U"
            engine.brain._expires = time.time() + 3600
            engine.brain._regions = ["USA"]
            engine.sim._upsert_alpha({"id": "A", "regular": "rank(close)", "is": {"sharpe": 2, "fitness": 2}}, "U")
            AlphaStore(engine.db).upsert(LEGACY_OWNER, {"id": "A", "regular": "rank(high)"}, source="snapshot")
            points = [{"date": "2026-01-01", "pnl": 3}]
            with engine.db.connect() as conn:
                conn.execute("UPDATE sim_results SET evidence_json=?", (json.dumps({"pnl_cache": {"pnl": {"points": points}}}),))
            assert client.get("analytics/alphas?sort_by=invalid").status_code == 400
            assert client.get("analytics/alphas?search=close").json()["total"] == 1
            assert client.get("analytics/alphas?search=high").json()["total"] == 0
            path = "analytics/alpha/A/dossier"
            assert client.get(path).json()["pnl_points"] == points
            assert client.get(path + "?legacy=true").json()["formula"] == "rank(high)"
            assert not requests
            job_id = client.post("my-alphas/sync-incremental").json()["job_id"]
            engine.jobs.close()
            assert client.get(f"analytics/jobs/{job_id}").json()["status"] == "COMPLETED"
            assert requests == ["/users/self/alphas"] * 3
    finally:
        engine.close()
