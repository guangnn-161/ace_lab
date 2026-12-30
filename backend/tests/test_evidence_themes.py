import json
from concurrent.futures import CancelledError
from unittest.mock import Mock, call

import httpx
import pytest
from ace_lab.quant import BrainClient, CatalogService, QuantDB
from ace_lab.quant.brain import SessionExpired
from ace_lab.quant.rankings import RankingsService
from ace_lab.quant.simulate import SimulationService, extract_check_summary

THEME_CHECK = {
    "name": "MATCHES_THEMES",
    "result": "PASS",
    "multiplier": 3.43,
    "themes": [
        {"id": "V41YjW4", "multiplier": 2.0, "name": "KOR/D1 HKG/D1 TWN/D1 Theme"},
        {"id": "VDkpL4g", "multiplier": 1.6, "name": "KOR/D1/ANALYST Pyramid Theme"},
    ],
}
PYRAMID_CHECK = {
    "name": "MATCHES_PYRAMID",
    "result": "PASS",
    "pyramids": [{"name": "KOR/D1/ANALYST", "multiplier": 1.6}],
}


@pytest.fixture
def sim(tmp_path):
    db = QuantDB(tmp_path / "evidence.db")
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO sim_results(alpha_id, expression, alpha_owner) VALUES ('A', 'rank(close)', 'U')"
        )
    brain = Mock(spec=BrainClient)
    brain.verified_identity.return_value = {"account": "U"}
    brain.get_self_corr.return_value = {"alpha_max_self_corr": 0.45}
    brain.get_prod_corr.return_value = {"alpha_max_prod_corr": 0.55}
    brain.get_submission_checks.return_value = {"is": {"checks": [THEME_CHECK, PYRAMID_CHECK]}}
    catalog = CatalogService(db, brain)
    return SimulationService(db, brain, Mock(), catalog, RankingsService(db, catalog))


def test_summary_uses_max_per_check_and_deduplicates_themes():
    name_only = {"name": "Regional", "multiplier": 4.0}
    checks = [
        THEME_CHECK,
        {
            "name": "MATCHES_THEMES",
            "result": "PASS",
            "themes": [THEME_CHECK["themes"][0], name_only, name_only],
        },
        {**THEME_CHECK, "result": "FAIL", "multiplier": 8.0},
        {**PYRAMID_CHECK, "result": "PENDING"},
        {"name": "SELF_CORRELATION", "result": "ERROR", "value": 0.1},
        {"name": "PROD_CORRELATION", "result": "WARNING", "value": 1.1},
    ]
    assert extract_check_summary(checks) == {
        "n_fail": 1,
        "n_error": 1,
        "n_pending": 1,
        "n_warning": 1,
        "n_pass": 2,
        "theme_multiplier": 4.0,
        "themes": [*THEME_CHECK["themes"], {"id": None, **name_only}],
        "pyramids": [],
        "check_self_corr": None,
        "check_prod_corr": None,
    }
    assert extract_check_summary([{**THEME_CHECK, "multiplier": 1.5}])["theme_multiplier"] == 1.5


@pytest.mark.parametrize("status", ["PASS", "ERROR", "PENDING", "FAIL", "WARNING"])
def test_evidence_and_dossier_check_telemetry(sim, status):
    checks = sim.brain.get_submission_checks.return_value["is"]["checks"]
    checks.append({"name": "LOW_SHARPE", "result": status})
    expected = {
        "theme_multiplier": 3.43,
        "themes": THEME_CHECK["themes"],
        "pyramids": PYRAMID_CHECK["pyramids"],
        "n_fail": int(status == "FAIL"),
        "n_error": int(status == "ERROR"),
        "n_pending": int(status == "PENDING"),
        "all_checks_pass": status in {"PASS", "WARNING"},
    }
    result = sim.evidence_check(["A"])["results"][0]
    assert result["submission_tests"] == checks
    assert (result["self_corr"], result["prod_corr"]) == (0.45, 0.55)
    with sim.db.connect() as conn:
        failed, raw = conn.execute("SELECT tests_failed, evidence_json FROM sim_results").fetchone()
    evidence = json.loads(raw)
    assert failed == expected["n_fail"]
    assert evidence["check_summary"] == extract_check_summary(checks)
    for key in ("theme_multiplier", "themes", "pyramids", "all_checks_pass"):
        assert evidence[key] == expected[key]
    dossier = sim.rankings.alpha_dossier("A")
    for data in (result, dossier):
        assert {key: data[key] for key in expected} == expected
    assert dossier["submission_tests"][0] == {
        "name": "MATCHES_THEMES",
        "result": "PASS",
        "limit": None,
        "value": None,
    }
    assert dossier["test_counts"]["OTHER"] == int(status == "ERROR")


def test_empty_endpoints_fall_back_to_checks_and_preserve_previous_values(sim):
    sim.brain.get_self_corr.return_value = {}
    sim.brain.get_prod_corr.return_value = {"records": []}
    sim.brain.get_submission_checks.return_value = {
        "checks": [
            {"name": "SELF_CORRELATION", "result": "PASS", "value": -0.45},
            {"name": "PROD_CORRELATION", "result": "WARNING", "value": 0.55},
        ]
    }
    result = sim.evidence_check(["A"], threshold=0.55)["results"][0]
    assert result["self"]["focus"] is result["production"]["focus"] is None
    assert (result["self_corr"], result["prod_corr"]) == (-0.45, 0.55)
    assert result["all_checks_pass"] is False
    assert sim.rankings.alpha_dossier("A")["all_checks_pass"] is True
    assert sim.evidence_check(["A"])["results"][0]["all_checks_pass"] is True

    sim.brain.get_submission_checks.return_value = {"checks": [THEME_CHECK]}
    result = sim.evidence_check(["A"])["results"][0]
    assert result["self_corr"] is result["prod_corr"] is None
    assert result["all_checks_pass"] is False
    dossier = sim.rankings.alpha_dossier("A")
    assert (dossier["self_corr"], dossier["prod_corr"]) == (-0.45, 0.55)


def test_endpoint_precedence_absolute_limit_and_empty_checks(sim):
    sim.brain.get_self_corr.return_value = {"alpha_max_self_corr": 0.0}
    sim.brain.get_prod_corr.return_value = {"alpha_max_prod_corr": -0.7}
    sim.brain.get_submission_checks.return_value = {
        "checks": [
            {"name": "SELF_CORRELATION", "result": "PASS", "value": 0.4},
            {"name": "PROD_CORRELATION", "result": "PASS", "value": 0.5},
        ]
    }
    result = sim.evidence_check(["A"])["results"][0]
    assert (result["self_corr"], result["prod_corr"]) == (0.0, -0.7)
    assert result["all_checks_pass"] is False
    assert sim.rankings.alpha_dossier("A")["all_checks_pass"] is False

    sim.brain.get_prod_corr.return_value = {"max": 0.5}
    sim.brain.get_submission_checks.return_value = {"checks": []}
    result = sim.evidence_check(["A"])["results"][0]
    assert result["all_checks_pass"] is False
    assert result["theme_multiplier"] is None


def test_evidence_continues_after_prod_corr_timeout(sim):
    with sim.db.connect() as conn:
        conn.execute("UPDATE sim_results SET prod_corr = 0.6 WHERE alpha_id = 'A'")
        conn.execute(
            "INSERT INTO sim_results(alpha_id, expression, alpha_owner) VALUES ('B', 'rank(open)', 'U')"
        )
    sim.brain.get_self_corr.side_effect = [{"alpha_max_self_corr": 0.45}, {"alpha_max_self_corr": 0.35}]
    sim.brain.get_prod_corr.side_effect = [TimeoutError("polling limit"), {"alpha_max_prod_corr": 0.55}]
    progress = Mock()
    should_cancel = Mock(return_value=False)

    first, second = sim.evidence_check(["A", "B"], progress=progress, should_cancel=should_cancel)["results"]

    assert first["alpha_id"] == "A"
    assert first["error"] == "prod_corr: TimeoutError: polling limit"
    assert (first["self_corr"], first["prod_corr"]) == (0.45, None)
    assert first["submission_tests"] == [THEME_CHECK, PYRAMID_CHECK]
    assert second["alpha_id"] == "B"
    assert "error" not in second
    assert (second["self_corr"], second["prod_corr"]) == (0.35, 0.55)
    assert second["all_checks_pass"] is True
    for fetch in (sim.brain.get_self_corr, sim.brain.get_prod_corr, sim.brain.get_submission_checks):
        assert fetch.call_args_list == [call("A", should_cancel=should_cancel), call("B", should_cancel=should_cancel)]
    assert [(c.kwargs["done"], c.kwargs["total"]) for c in progress.call_args_list] == [
        (0, 2), (1, 2), (1, 2), (2, 2),
    ]
    with sim.db.connect() as conn:
        rows = conn.execute(
            "SELECT alpha_id, self_corr, prod_corr, evidence_json FROM sim_results ORDER BY alpha_id"
        ).fetchall()
    assert [tuple(row)[:3] for row in rows] == [("A", 0.45, 0.6), ("B", 0.35, 0.55)]
    assert [json.loads(row[3])["submission_tests"] for row in rows] == [[THEME_CHECK, PYRAMID_CHECK]] * 2


def test_evidence_keeps_saved_checks_when_fetches_fail(sim):
    checks = [
        {"name": "POWER_POOL_CORRELATION", "result": "PASS", "value": 0.2},
        {"name": "LOW_SHARPE", "result": "FAIL"},
    ]
    sim.brain.get_submission_checks.return_value = {"checks": checks}
    sim.evidence_check(["A"])
    sim.brain.get_self_corr.side_effect = ValueError("invalid response")
    sim.brain.get_prod_corr.return_value = {"alpha_max_prod_corr": 0.5}
    sim.brain.get_submission_checks.side_effect = httpx.HTTPError("checks unavailable")

    result = sim.evidence_check(["A"])["results"][0]

    assert result["error"] == "self_corr: ValueError: invalid response; submission_checks: HTTPError: checks unavailable"
    assert result["prod_corr"] == 0.5
    with sim.db.connect() as conn:
        row = conn.execute(
            "SELECT self_corr, prod_corr, powerpool_corr, tests_failed, evidence_json FROM sim_results"
        ).fetchone()
    assert tuple(row)[:4] == (0.45, 0.5, 0.2, 1)
    evidence = json.loads(row[4])
    assert evidence["submission_tests"] == checks
    assert evidence["check_summary"] == extract_check_summary(checks)


@pytest.mark.parametrize("error", [SessionExpired, CancelledError])
def test_evidence_propagates_fatal_fetch_errors(sim, error):
    sim.brain.get_self_corr.side_effect = error

    with pytest.raises(error):
        sim.evidence_check(["A", "B"])

    sim.brain.get_self_corr.assert_called_once_with("A", should_cancel=None)
    sim.brain.get_prod_corr.assert_not_called()
    sim.brain.get_submission_checks.assert_not_called()
