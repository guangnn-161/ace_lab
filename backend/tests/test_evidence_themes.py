import json
from concurrent.futures import CancelledError, ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock, call

import httpx
import pytest
from ace_lab.quant import BrainClient, CatalogService, QuantDB
from ace_lab.quant import brain as brain_module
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


@pytest.mark.parametrize("status", ["PENDING", "ERROR", "FAIL"])
def test_refresh_revokes_passed_gate_and_filters_stale_flags(sim, status):
    with sim.db.connect() as conn:
        conn.execute("UPDATE sim_results SET sharpe=2, fitness=2, passed_gate=1")
    sim.evidence_check(["A"])
    assert sim.passed_alpha_ids(owner="U") == ["A"]
    assert sim.rankings.rank_passed_alphas(owner="U")["total_passing"] == 1

    sim.brain.get_submission_checks.return_value = {"checks": [{"name": "X", "status": status}]}
    sim.evidence_check(["A"])
    with sim.db.connect() as conn:
        gate, failed, reasons = conn.execute("SELECT passed_gate, tests_failed, gate_reasons FROM sim_results").fetchone()
        assert gate == 0 and failed == int(status == "FAIL")
        assert json.loads(reasons) == ["X" if status == "FAIL" else f"X:{status}"]
        assert conn.execute("SELECT all_checks_pass FROM alpha_records").fetchone()[0] == 0
        # Simulate a stale flag left by an older writer.
        conn.execute("UPDATE sim_results SET passed_gate=1")
    assert sim.passed_alpha_ids(owner="U") == []
    assert sim.rankings.rank_passed_alphas(owner="U")["total_passing"] == 0

    sim.brain.get_submission_checks.return_value = {"checks": [THEME_CHECK]}
    sim.evidence_check(["A"])
    assert not sim.rankings.alpha_dossier("A", "U")["passed_gate"]
    sim.brain.get_submission_checks.return_value = {"checks": [{"name": "X", "result": "PASS"}]}
    sim.evidence_check(["A"])
    assert sim.passed_alpha_ids(owner="U") == ["A"]


def test_passed_queries_guard_unindexed_evidence_by_owner(sim):
    with sim.db.connect() as conn:
        evidence = {"submission_tests": [{"name": "X", "status": "pending"}]}
        conn.execute("UPDATE sim_results SET passed_gate=1, evidence_json=?", (json.dumps(evidence),))
        conn.execute("INSERT INTO sim_results(alpha_id,alpha_owner,expression,passed_gate) "
                     "VALUES ('A','other','rank(close)',1)")
    assert sim.passed_alpha_ids(owner="U") == []
    assert sim.rankings.rank_passed_alphas(owner="U")["total_passing"] == 0
    assert sim.passed_alpha_ids(owner="other") == ["A"]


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
    assert dossier["test_counts"]["ERROR"] == int(status == "ERROR")
    assert dossier["test_counts"]["OTHER"] == 0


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


def test_evidence_continues_after_prod_corr_timeout(sim, settings):
    with sim.db.connect() as conn:
        conn.execute("UPDATE sim_results SET prod_corr = 0.6 WHERE alpha_id = 'A'")
        conn.execute(
            "INSERT INTO sim_results(alpha_id, expression, alpha_owner) VALUES ('B', 'rank(open)', 'U')"
        )
    queued = Event()

    def respond(request):
        if "/A/" in request.url.path and not queued.is_set():
            queued.set()
            return httpx.Response(200, headers={"Retry-After": "1.0"})
        return httpx.Response(200, json={"alpha_max_prod_corr": 0.55})

    brain = BrainClient(settings, transport=httpx.MockTransport(respond))
    sim.brain.get_self_corr.side_effect = lambda aid, **_: {
        "alpha_max_self_corr": 0.45 if aid == "A" else 0.35
    }
    sim.brain.get_prod_corr.side_effect = brain.get_prod_corr
    progress = Mock()
    should_cancel = Mock(return_value=False)

    try:
        first, second = sim.evidence_check(
            ["A", "B"], progress=progress, should_cancel=should_cancel, corr_timeout=0.1
        )["results"]
    finally:
        brain.close()

    assert first["alpha_id"] == "A"
    assert first["error"] == "prod_corr: TimeoutError: BRAIN request timed out after 0.1s"
    assert (first["self_corr"], first["prod_corr"]) == (0.45, None)
    assert first["submission_tests"] == [THEME_CHECK, PYRAMID_CHECK]
    assert second["alpha_id"] == "B"
    assert "error" not in second
    assert (second["self_corr"], second["prod_corr"]) == (0.35, 0.55)
    assert second["all_checks_pass"] is True
    for fetch in (sim.brain.get_self_corr, sim.brain.get_prod_corr, sim.brain.get_submission_checks):
        cancel = fetch.call_args.kwargs["should_cancel"]
        fetch_calls = [call(aid, should_cancel=cancel, max_wait=0.1) for aid in ("A", "B")]
        fetch.assert_has_calls(fetch_calls, any_order=True)
        assert fetch.call_count == 2
    should_cancel.assert_called()
    assert [(c.kwargs["done"], c.kwargs["total"]) for c in progress.call_args_list] == [
        (0, 2), (1, 2), (2, 2),
    ]
    with sim.db.connect() as conn:
        rows = conn.execute(
            "SELECT alpha_id, self_corr, prod_corr, evidence_json FROM sim_results ORDER BY alpha_id"
        ).fetchall()
    assert [tuple(row)[:3] for row in rows] == [("A", 0.45, 0.6), ("B", 0.35, 0.55)]
    assert [json.loads(row[3])["submission_tests"] for row in rows] == [[THEME_CHECK, PYRAMID_CHECK]] * 2


def test_evidence_runs_alphas_and_pnl_in_parallel_and_returns_input_order(sim):
    with sim.db.connect() as conn:
        conn.execute(
            "INSERT INTO sim_results(alpha_id, expression, alpha_owner) VALUES ('B', 'rank(open)', 'U')"
        )
    started = Barrier(8)
    release_a = Event()
    progress_calls = []
    pnl = {"points": [{"date": "2025-01-01", "pnl": 5}]}

    def fetch(value, *, wait_for_b=False):
        def run(aid, **kwargs):
            started.wait(timeout=3)
            if wait_for_b and aid == "A":
                assert release_a.wait(3)
            return value

        return run

    def progress(done, total, message):
        progress_calls.append((done, total, message))
        if done == 1:
            assert message.endswith("· B")
            release_a.set()

    sim.brain.get_self_corr.side_effect = fetch({"alpha_max_self_corr": 0.45})
    sim.brain.get_prod_corr.side_effect = fetch({"alpha_max_prod_corr": 0.55}, wait_for_b=True)
    sim.brain.get_submission_checks.side_effect = fetch({"checks": [THEME_CHECK]})
    sim.brain.get_alpha_pnl.side_effect = fetch(pnl)
    sim.brain.get_alpha_yearly.return_value = {}

    result = sim.evidence_check(["A", "B"], 0.7, True, progress, None, concurrency=2, corr_concurrency=4)

    assert [item["alpha_id"] for item in result["results"]] == ["A", "B"]
    assert all("error" not in item for item in result["results"])
    assert [(done, total) for done, total, _ in progress_calls] == [(0, 2), (1, 2), (2, 2)]
    with sim.db.connect() as conn:
        rows = conn.execute("SELECT evidence_json FROM sim_results").fetchall()
    for (raw,) in rows:
        evidence = json.loads(raw)
        assert evidence["pnl_cache"]["pnl"] == pnl
        assert evidence["production"]["focus"] == 0.55
        assert evidence["submission_tests"] == [THEME_CHECK]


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
def test_evidence_propagates_fatal_fetch_errors_without_waiting_for_slow_alpha(sim, error):
    slow_started = Event()
    release_slow = Event()
    slow_cancelled = Event()
    stop = Event()

    def self_corr(aid, *, should_cancel, **kwargs):
        if aid == "A":
            assert slow_started.wait(3)
            if error is CancelledError:
                stop.set()
                assert should_cancel()
            raise error("fatal fetch")
        return {"alpha_max_self_corr": 0.45}

    def prod_corr(aid, *, should_cancel, **kwargs):
        if aid == "B":
            slow_started.set()
            assert release_slow.wait(5)
            if should_cancel():
                slow_cancelled.set()
                raise CancelledError()
        return {"alpha_max_prod_corr": 0.55}

    sim.brain.get_self_corr.side_effect = self_corr
    sim.brain.get_prod_corr.side_effect = prod_corr
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            sim.evidence_check, ["A", "B", "C"], should_cancel=stop.is_set, concurrency=2, corr_concurrency=4
        )
        try:
            with pytest.raises(error, match="fatal fetch"):
                future.result(timeout=4)
        finally:
            release_slow.set()

    assert slow_cancelled.wait(3)
    for fetch in (sim.brain.get_self_corr, sim.brain.get_prod_corr, sim.brain.get_submission_checks):
        assert all(args.args[0] != "C" for args in fetch.call_args_list)


def test_evidence_should_cancel_stops_dispatching_alphas(sim):
    stop = Event()

    def progress(done, **kwargs):
        if done == 1:
            stop.set()

    result = sim.evidence_check(
        ["A", "B", "C"], progress=progress, should_cancel=stop.is_set, concurrency=1
    )

    assert [item["alpha_id"] for item in result["results"]] == ["A"]
    for fetch in (sim.brain.get_self_corr, sim.brain.get_prod_corr, sim.brain.get_submission_checks):
        fetch.assert_called_once()
        assert fetch.call_args.args == ("A",)


@pytest.mark.parametrize(
    ("name", "status", "skip_corr"),
    [
        ("LOW_SUB_UNIVERSE_SHARPE", "FAIL", True),
        ("LOW_SUB_UNIVERSE_SHARPE", "ERROR", True),
        ("REGULAR_SUBMISSION", "FAIL", False),
    ],
)
def test_evidence_fail_fast_quality_checks(sim, name, status, skip_corr):
    sim.brain.get_submission_checks.return_value = {"checks": [{"name": name, "result": status}]}

    result = sim.evidence_check(["A"], fail_fast=True)["results"][0]

    assert sim.brain.get_submission_checks.call_args.kwargs["max_wait"] == 360.0
    assert "error" not in result
    assert result["all_checks_pass"] is False
    if skip_corr:
        sim.brain.get_self_corr.assert_not_called()
        sim.brain.get_prod_corr.assert_not_called()
        assert result["skipped"] == ["self_corr", "prod_corr"]
    else:
        sim.brain.get_self_corr.assert_called_once()
        sim.brain.get_prod_corr.assert_called_once()
        assert "skipped" not in result


def test_evidence_fail_fast_self_corr_preserves_saved_prod_corr(sim):
    production = {"min": -0.2, "max": 0.6, "focus": 0.6}
    with sim.db.connect() as conn:
        conn.execute(
            "UPDATE sim_results SET prod_corr = 0.6, evidence_json = ? WHERE alpha_id = 'A'",
            (json.dumps({"production": production}),),
        )
    sim.brain.get_self_corr.return_value = {"alpha_max_self_corr": 0.85}

    result = sim.evidence_check(["A"], threshold=0.70, fail_fast=True)["results"][0]

    sim.brain.get_self_corr.assert_called_once()
    sim.brain.get_prod_corr.assert_not_called()
    assert result["skipped"] == ["prod_corr"]
    assert result["self_corr"] == 0.85
    assert result["prod_corr"] is None
    assert result["all_checks_pass"] is False
    assert "error" not in result
    with sim.db.connect() as conn:
        self_corr, prod_corr, raw = conn.execute(
            "SELECT self_corr, prod_corr, evidence_json FROM sim_results WHERE alpha_id = 'A'"
        ).fetchone()
    assert (self_corr, prod_corr) == (0.85, 0.6)
    assert json.loads(raw)["production"] == production


def test_evidence_fail_fast_uses_submission_check_correlations(sim):
    checks = [
        {"name": "SELF_CORRELATION", "result": "PASS", "value": 0.0},
        {"name": "PROD_CORRELATION", "result": "PASS", "value": -0.55},
    ]
    sim.brain.get_submission_checks.return_value = {"is": {"checks": checks}}

    result = sim.evidence_check(["A"], fail_fast=True)["results"][0]

    sim.brain.get_self_corr.assert_not_called()
    sim.brain.get_prod_corr.assert_not_called()
    assert result["skipped"] == ["self_corr", "prod_corr"]
    assert (result["self_corr"], result["prod_corr"]) == (0.0, -0.55)
    assert result["all_checks_pass"] is True
    with sim.db.connect() as conn:
        self_corr, prod_corr, raw = conn.execute(
            "SELECT self_corr, prod_corr, evidence_json FROM sim_results WHERE alpha_id = 'A'"
        ).fetchone()
    assert (self_corr, prod_corr) == (0.0, -0.55)
    evidence = json.loads(raw)
    assert evidence["submission_tests"] == checks
    assert evidence["check_summary"] == extract_check_summary(checks)


@pytest.mark.parametrize("saved_self_status", ["ERROR", "PASS"])
@pytest.mark.parametrize(("self_corr", "skip_prod"), [(-0.7, True), (0.45, False)])
def test_evidence_skip_checks_fail_fast_uses_fresh_self_corr(
    sim, saved_self_status, self_corr, skip_prod,
):
    checks = [
        THEME_CHECK,
        PYRAMID_CHECK,
        {"name": "SELF_CORRELATION", "result": saved_self_status, "value": 0.9},
        {"name": "PROD_CORRELATION", "result": "PASS", "value": 0.65},
        {"name": "POWER_POOL_CORRELATION", "result": "PASS", "value": 0.2},
        {"name": "LOW_SHARPE", "result": "FAIL"},
        {"name": "LOW_FITNESS", "result": "PENDING"},
    ]
    sim.brain.get_submission_checks.return_value = {"checks": checks}
    sim.evidence_check(["A"])
    # The stored column can hold a newer value than the saved check payload.
    with sim.db.connect() as conn:
        conn.execute("UPDATE sim_results SET powerpool_corr = 0.25")
    sim.brain.reset_mock()
    sim.brain.get_self_corr.return_value = {"alpha_max_self_corr": self_corr}
    sim.brain.get_prod_corr.return_value = {"alpha_max_prod_corr": 0.5}

    result = sim.evidence_check(["A"], skip_checks=True, fail_fast=True)["results"][0]

    sim.brain.get_submission_checks.assert_not_called()
    corr_calls = [c[0] for c in sim.brain.method_calls if c[0] != "verified_identity"]
    assert corr_calls == (["get_self_corr"] if skip_prod else ["get_self_corr", "get_prod_corr"])
    assert result["skipped"] == ["submission_checks", *(["prod_corr"] if skip_prod else [])]
    assert (result["self_corr"], result["prod_corr"]) == (self_corr, None if skip_prod else 0.5)
    assert result["submission_tests"] == checks
    assert result["theme_multiplier"] == 3.43
    assert result["themes"] == THEME_CHECK["themes"]
    assert result["pyramids"] == PYRAMID_CHECK["pyramids"]
    assert (result["n_fail"], result["n_error"], result["n_pending"]) == (
        1, int(saved_self_status == "ERROR"), 1,
    )
    with sim.db.connect() as conn:
        row = conn.execute(
            "SELECT self_corr, prod_corr, powerpool_corr, tests_failed, evidence_json "
            "FROM sim_results"
        ).fetchone()
    assert tuple(row)[:4] == (self_corr, 0.55 if skip_prod else 0.5, 0.25, 1)
    evidence = json.loads(row[4])
    assert evidence["submission_tests"] == checks
    assert evidence["check_summary"] == extract_check_summary(checks)
    assert evidence["theme_multiplier"] == 3.43
    assert evidence["themes"] == THEME_CHECK["themes"]
    assert evidence["pyramids"] == PYRAMID_CHECK["pyramids"]
    assert evidence["production"]["focus"] == (0.55 if skip_prod else 0.5)


def test_evidence_skip_checks_without_fail_fast_fetches_both_correlations(sim):
    sim.brain.get_self_corr.return_value = {"alpha_max_self_corr": 0.85}

    result = sim.evidence_check(["A"], skip_checks=True, fail_fast=False)["results"][0]

    sim.brain.get_submission_checks.assert_not_called()
    sim.brain.get_self_corr.assert_called_once()
    sim.brain.get_prod_corr.assert_called_once()
    assert result["skipped"] == ["submission_checks"]
    assert (result["self_corr"], result["prod_corr"]) == (0.85, 0.55)


@pytest.mark.parametrize("fail_fast", [False, True])
def test_evidence_skip_checks_keeps_prior_corr_when_fetches_fail(sim, fail_fast):
    checks = [
        {"name": "SELF_CORRELATION", "result": "PASS", "value": 0.95},
        {"name": "PROD_CORRELATION", "result": "PASS", "value": 0.85},
    ]
    sim.brain.get_submission_checks.return_value = {"checks": checks}
    sim.evidence_check(["A"])
    sim.brain.reset_mock()
    sim.brain.get_self_corr.side_effect = TimeoutError("self unavailable")
    sim.brain.get_prod_corr.side_effect = TimeoutError("prod unavailable")

    result = sim.evidence_check(["A"], skip_checks=True, fail_fast=fail_fast)["results"][0]

    sim.brain.get_submission_checks.assert_not_called()
    sim.brain.get_self_corr.assert_called_once()
    sim.brain.get_prod_corr.assert_called_once()
    assert result["skipped"] == ["submission_checks"]
    assert result["submission_tests"] == checks
    assert result["self_corr"] is result["prod_corr"] is None
    with sim.db.connect() as conn:
        row = conn.execute("SELECT self_corr, prod_corr FROM sim_results").fetchone()
    assert tuple(row) == (0.45, 0.55)


def test_prod_corr_check_passes_timeout_and_stops_on_cancel(sim):
    should_cancel = Mock(side_effect=[False, True])

    result = sim.prod_corr_check(["A", "B"], should_cancel=should_cancel, corr_timeout=42.0)

    sim.brain.get_prod_corr.assert_called_once_with("A", should_cancel=should_cancel, max_wait=42.0)
    assert [item["alpha_id"] for item in result["results"]] == ["A"]


@pytest.mark.parametrize(
    ("max_wait", "polls", "message"),
    [
        (3.0, 2, "BRAIN request timed out after 3.0s"),
        (None, 240, "BRAIN polling limit exceeded"),
    ],
)
def test_brain_request_logs_pending_and_timeout(
    settings, monkeypatch, caplog, max_wait, polls, message,
):
    now = 0.0

    def sleep(delay, should_cancel):
        nonlocal now
        now += delay

    responses = Mock(side_effect=[
        httpx.Response(202, headers={"Retry-After": "1"}, content=b"wait"),
        *(
            httpx.Response(200, headers={"Retry-After": "2"}, content=b"pending")
            for _ in range(polls - 1)
        ),
    ])
    brain = BrainClient(settings, transport=httpx.MockTransport(responses))
    monkeypatch.setattr(brain_module, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(brain_module, "_sleep", sleep)
    caplog.set_level("INFO", logger=brain_module.__name__)
    path = "/alphas/A/correlations/prod"
    try:
        with pytest.raises(TimeoutError) as exc:
            brain._request("GET", path, max_wait=max_wait)
    finally:
        brain.close()

    assert str(exc.value) == message
    assert responses.call_count == polls
    records = [(r.levelname, r.message) for r in caplog.records if r.name == brain_module.__name__]
    pending = f"BRAIN GET {path} pending (status=202 retry_after=1 body_len=4 max_wait={max_wait})"
    timeout = (
        f"BRAIN GET {path} timed out (polls={polls} last_status=200 last_retry_after=2 "
        f"body_len=7 max_wait={max_wait})"
    )
    assert records == [("INFO", pending), ("WARNING", timeout)]


@pytest.mark.parametrize(
    ("params", "timeout", "fail_fast", "concurrency", "corr_concurrency", "skip_checks"),
    [
        ({}, 360.0, False, 2, 1, False),
        ({"corr_timeout": 5, "fail_fast": True}, 10.0, True, 2, 1, False),
        ({"corr_timeout": 5000, "concurrency": 10, "corr_concurrency": 9}, 900.0, False, 4, 2, False),
        ({"corr_timeout": 0, "concurrency": 0, "corr_concurrency": 0}, 10.0, False, 1, 1, False),
        ({"skip_checks": True}, 360.0, False, 2, 1, True),
    ],
)
def test_evidence_route_clamps_job_options(
    client, monkeypatch, params, timeout, fail_fast, concurrency, corr_concurrency, skip_checks,
):
    quant = client.app.state.quant
    submit = Mock(return_value="evidence-job")
    evidence_check = Mock()
    monkeypatch.setattr(quant.jobs, "submit", submit)
    monkeypatch.setattr(quant.sim, "evidence_check", evidence_check)

    response = client.post(
        "/api/studio/analytics/evidence",
        json={"alpha_ids": ["A"], "threshold": 0.8, "include_pnl": True, **params},
    )

    assert response.status_code == 200
    assert response.json() == {"job_id": "evidence-job"}
    submit.assert_called_once()
    job_name, run = submit.call_args.args
    assert job_name == "alpha-evidence"
    progress, should_cancel = Mock(), Mock()
    run(progress, should_cancel)
    evidence_check.assert_called_once_with(
        ["A"], 0.8, True, progress=progress, should_cancel=should_cancel,
        concurrency=concurrency, corr_concurrency=corr_concurrency,
        corr_timeout=timeout, fail_fast=fail_fast, skip_checks=skip_checks,
    )


@pytest.mark.parametrize(
    ("params", "timeout"),
    [({}, 360.0), ({"corr_timeout": 0}, 10.0), ({"corr_timeout": 5000}, 900.0)],
)
def test_prod_corr_route_clamps_timeout(client, monkeypatch, params, timeout):
    quant = client.app.state.quant
    submit = Mock(return_value="prod-corr-job")
    prod_corr_check = Mock()
    monkeypatch.setattr(quant.jobs, "submit", submit)
    monkeypatch.setattr(quant.sim, "prod_corr_check", prod_corr_check)

    response = client.post(
        "/api/studio/analytics/prodcorr", json={"alpha_ids": ["A"], "threshold": 0.8, **params},
    )

    assert response.status_code == 200
    assert response.json() == {"job_id": "prod-corr-job"}
    submit.assert_called_once()
    job_name, run = submit.call_args.args
    assert job_name == "prod-corr"
    progress, should_cancel = Mock(), Mock()
    run(progress, should_cancel)
    prod_corr_check.assert_called_once_with(
        ["A"], 0.8, progress=progress, should_cancel=should_cancel, corr_timeout=timeout,
    )
