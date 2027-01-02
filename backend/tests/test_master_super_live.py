"""Offline single-simulation transport and Master SuperAlpha rounds."""

import json
import threading
import time
from concurrent.futures import CancelledError

import httpx
import pytest
from ace_lab.quant import brain
from ace_lab.quant.router import QuantEngine
from ace_lab.quant.simulate import _extract_expr


class FakeBrain:
    def __init__(self):
        self.posts = []
        self.patches = []
        self.patch_response = httpx.Response(204)
        self.lock = threading.Lock()
        self.on_post = None
        self.polls = []
        self.release = threading.Event()

    def __call__(self, request):
        if request.method == "PATCH":
            self.patches.append((request.url.path, json.loads(request.content)))
            return self.patch_response
        if request.method == "POST":
            assert request.url.path == "/simulations"
            payload = json.loads(request.content)
            assert isinstance(payload, dict) and payload["type"] == "SUPER"
            with self.lock:
                index = len(self.posts)
                self.posts.append(payload)
            if self.on_post and (response := self.on_post(index)):
                return response
            if payload["selection"] == "invalid":
                return httpx.Response(422)
            return httpx.Response(201, headers={"Location": f"/simulations/{index}"})
        assert request.method == "GET"
        _, kind, key = request.url.path.split("/")
        row = self.posts[int(key)]
        if kind == "simulations":
            self.polls.append(key)
            if row["selection"] == "slow" and self.polls.count(key) == 1:
                return httpx.Response(200, json={"status": "RUNNING"})
            if row["selection"] in {"ERROR", "FAIL", "CANCELLED"}:
                return httpx.Response(200, json={"status": row["selection"]})
            return httpx.Response(200, json={"status": "COMPLETED", "alpha": key})
        assert kind == "alphas"
        if row["selection"] == "missing":
            return httpx.Response(404)
        return httpx.Response(200, json={
            **row, "id": key, "selection": {"code": row["selection"]},
            "combo": {"code": row["combo"]},
            "is": {"sharpe": 2, "fitness": 1.5, "checks": [{"name": "WEIGHT", "result": "PASS"}]},
        })


@pytest.fixture
def engine(settings):
    fake = FakeBrain()
    quant = QuantEngine(settings, brain_transport=httpx.MockTransport(fake))
    try:
        yield quant, quant.master_super, fake
    finally:
        fake.release.set()
        quant.close()


def test_single_posts_poll_and_isolate_errors(engine, monkeypatch):
    quant, _, fake = engine
    monkeypatch.setattr(brain, "_sleep", lambda *_: None)
    settings = {"selectionLimit": 10}
    selections = ["slow", "invalid", "missing", "ERROR", "FAIL", "CANCELLED", "own"]
    progress = []
    results = quant.brain.simulate_super_detailed(
        [(settings, s, "combo_a()") for s in selections],
        on_item=lambda *args: progress.append(args),
    )
    assert progress == [(item, i, len(selections)) for i, item in enumerate(results, 1)]
    assert settings == {"selectionLimit": 10}
    assert len(fake.posts) == len(results) == len(selections)
    by_index = sorted(results, key=lambda item: item["index"])
    assert [r["error"] for r in by_index] == [
        None, "HTTP_422", "HTTP_404", "ERROR", "FAIL", "CANCELLED", None,
    ]
    assert [r["ok"] for r in by_index] == [True, False, False, False, False, False, True]
    first = by_index[0]
    aid = first["alpha_id"]
    assert fake.polls.count(aid) == 2 and first["raw"]["id"] == aid
    assert fake.posts[int(aid)] == {
        "type": "SUPER", "settings": {**settings, "selectionHandling": "POSITIVE"},
        "selection": "slow", "combo": "combo_a()",
    }
    assert first == {"ok": True, "index": 0, "alpha_id": aid, "selection": "slow",
                     "combo": "combo_a()", "raw": first["raw"], "error": None}


@pytest.mark.parametrize("limit", [None, True, 9, 10.0, "10"])
def test_validate_before_dispatch(engine, limit):
    quant, _, fake = engine
    valid = ({"selectionLimit": 10}, "own", "combo_a()")
    for bad in [
        ({"selectionLimit": limit}, "own", "combo_a()"),
        ({"selectionLimit": 10, "selectionHandling": " "}, "own", "combo_a()"),
        ({"selectionLimit": 10}, "", "combo_a()"),
        ({"selectionLimit": 10}, "own", None),
    ]:
        with pytest.raises(ValueError):
            quant.brain.simulate_super_detailed([valid, bad])
    assert not fake.posts


def test_super_concurrency(engine):
    quant, _, fake = engine
    barrier = threading.Barrier(3, timeout=5)
    workers = set()

    def sync(index):
        workers.add(threading.current_thread())
        if index < 3:
            barrier.wait()

    fake.on_post = sync
    items = [({"selectionLimit": 20}, str(i), "combo_a()") for i in range(9)]
    assert len(quant.brain.simulate_super_detailed(items, concurrency=99)) == 9
    assert len(workers) == 3


@pytest.mark.parametrize("status", [429, 503])
def test_backoff_and_retry_limit(engine, monkeypatch, status):
    quant, _, fake = engine
    waits = []
    retry = brain._SimQueue.on_rate_limit

    def immediate(queue, chunk, wait):
        waits.append(wait)
        retry(queue, chunk, 0)

    monkeypatch.setattr(brain._SimQueue, "on_rate_limit", immediate)
    fake.on_post = lambda i: httpx.Response(status, headers={"Retry-After": "7"}) if i != 1 else None
    items = [({"selectionLimit": 20}, "own", "combo_a()")]
    assert quant.brain.simulate_super_detailed(items)[0]["ok"]
    assert waits == [7] and fake.posts[0] == fake.posts[1]
    with pytest.raises(httpx.HTTPStatusError):
        quant.brain.simulate_super_detailed(items)
    assert len(fake.posts) == 22
    with pytest.raises(CancelledError):
        quant.brain.simulate_super_detailed(items, should_cancel=lambda: True)
    assert len(fake.posts) == 22


def test_expression_and_preserved_evidence(engine):
    quant, _, _ = engine
    for key, row, expr, source in [
        ("a", {"type": "super", "selection": {"code": "own"}, "combo": {"code": "x"}},
         "own -> x", "super"),
        ("b", {"selection": "own", "combo": "y"}, "own -> y", "super"),
        ("c", {"type": "REGULAR", "regular": {"code": "rank(close)"}}, "rank(close)", "simulation"),
    ]:
        assert _extract_expr(row) == expr
        raw = {"id": key, **row}
        assert quant.sim._upsert_alpha(raw, "owner")[0]
        with quant.db.connect() as db:
            db.execute("UPDATE sim_results SET powerpool_corr=0.4 WHERE alpha_id=?", (key,))
        assert not quant.sim._upsert_alpha(raw, "owner", preserve_evidence=True)[0]
        with quant.db.connect() as db:
            assert tuple(db.execute(
                "SELECT expression,alpha_source,powerpool_corr FROM sim_results WHERE alpha_id=?",
                (key,),
            ).fetchone()) == (expr, source, 0.4)


def _wait(quant, receipt, status="COMPLETED"):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = quant.jobs.get(receipt["job_id"])
        if job["status"] not in {"QUEUED", "RUNNING"}:
            assert job["status"] == status, job
            return job
        time.sleep(0.01)
    pytest.fail("Worker did not finish")


def _stage(ms, selections, **draft):
    run = ms.create_run("create", draft)
    ms.stage(run["id"], {"selections": selections, "combos": ["combo_a()"]})
    return run["id"]


def test_stage_reuses_overlapping_components_and_pairs(engine):
    _, ms, _ = engine
    run = ms.create_run("create", {"scopes": [{"region": "USA"}, {"region": "HKG"}]})
    rid = run["id"]
    first = ms.stage(rid, {"selections": ["own"], "combos": ["combo_a()"],
                           "scope_ids": run["scope_ids"][:1]})
    second = ms.stage(rid, {
        "selections": [" own ", "own", "other"], "combos": ["combo_a()", "rank(alpha)"],
        "scope_ids": run["scope_ids"] * 2,
    })
    assert second["selection_ids"][0] == first["selection_ids"][0]
    assert second["combo_ids"][0] == first["combo_ids"][0]
    assert second["pair_ids"][0] == first["pair_ids"][0]
    components = ms.list_components(rid)["items"]
    pairs = ms.list_pairs(rid)["items"]
    assert len(components) == 4 and len(pairs) == 8
    assert set(second["selection_ids"] + second["combo_ids"]) == {c["id"] for c in components}
    assert set(second["pair_ids"]) == {p["id"] for p in pairs}


def test_update_alpha_properties(engine):
    quant, _, fake = engine
    update = quant.brain.update_alpha_properties
    with pytest.raises(ValueError, match="alpha_id is required"):
        update("  ", name="test")
    with pytest.raises(ValueError, match="at least one property is required"):
        update("abc")
    assert not fake.patches
    assert update(" abc ", selection_description="s" * 100, combo_description="c" * 100) == {
        "alpha_id": "abc", "status": 204,
    }
    assert fake.patches == [("/alphas/abc", {
        "selection": {"description": "s" * 100}, "combo": {"description": "c" * 100},
    })]
    fake.patch_response = httpx.Response(200, text="OK")
    assert update("abc", tags=[]) == {"alpha_id": "abc", "status": 200}
    assert fake.patches[-1] == ("/alphas/abc", {"tags": []})


@pytest.mark.parametrize("method", ["PATCH", "POST"])
def test_alpha_properties_route(engine, method):
    quant, _, fake = engine
    fake.patch_response = httpx.Response(200, json={"id": "abc"})
    path = "/api/analytics/alpha/abc/properties"
    with httpx.Client(transport=quant.sync_transport(), base_url="http://quant.local") as client:
        response = client.request(method, path, json={
            "name": "example", "category": "VALUE", "tags": ["test"],
            "regular_description": "r" * 100, "selection_description": "s" * 100,
            "combo_description": "c" * 100,
        })
        assert response.status_code == 200 and response.json() == {"id": "abc"}
        empty = client.request(method, path, json={})
        assert empty.status_code == 400 and empty.json()["detail"] == "at least one property is required"
        assert client.request(method, path, json={"tags": "test"}).status_code == 400
    assert fake.patches == [("/alphas/abc", {
        "name": "example", "category": "VALUE", "tags": ["test"],
        "regular": {"description": "r" * 100}, "selection": {"description": "s" * 100},
        "combo": {"description": "c" * 100},
    })]


@pytest.mark.parametrize("patch_status", [204, 422])
def test_live_descriptions_preserve_receipt(engine, caplog, patch_status):
    quant, ms, fake = engine
    fake.patch_response = httpx.Response(patch_status)
    run = ms.create_run("create", {
        "policy": {"selection_description": "s" * 100, "concurrency": 1},
        "combo_description": "c" * 100,
    })
    rid = run["id"]
    assert run["policy"]["combo_description"] == "c" * 100
    ms.stage(rid, {"selections": ["own", "invalid"], "combos": ["combo_a()"],
                   "combo_description": "b" * 100})
    job = _wait(quant, ms.control("start", rid, {"selection_description": "a" * 100}))
    assert ms.get_run(rid)["policy"] == {
        "selection_description": "s" * 100, "combo_description": "b" * 100, "concurrency": 1,
    }
    assert fake.patches == [("/alphas/0", {
        "selection": {"description": "a" * 100}, "combo": {"description": "b" * 100},
    })]
    if patch_status == 422:
        assert "422" in caplog.text
    summary = json.loads(job["result_json"])
    assert summary["passed"] == 1 and summary["errors"] == 1 and summary["send_used"] == 2
    evaluations = {e["status"]: e for e in ms.list_evaluations(rid)["items"]}
    assert evaluations["PASS"]["alpha_id"] == "0"
    assert json.loads(evaluations["ERROR"]["reasons_json"]) == ["HTTP_422"]
    with quant.db.connect() as db:
        assert db.execute("SELECT alpha_id FROM sim_results").fetchone()[0] == "0"


def test_live_round(engine):
    quant, ms, fake = engine
    scope = {"selection_limit": 23, "selection_handling": "non_zero", "test_period": "P1Y0M0D",
             "region": "HKG", "universe": "TOP500", "delay": 0, "decay": 3, "truncation": 0.05}
    rid = _stage(ms, ["own", "invalid"], scopes=[scope], owner="tester")
    quote = ms.quote(rid, {"expected_revision": 2})
    receipt = ms.control("start", rid, {"expected_revision": quote["revision"],
                                        "quote_id": quote["quote_id"], "seal": quote["seal"]})
    assert receipt["round_no"] == 1
    job = _wait(quant, receipt)
    assert job["kind"] == "master-super-run" and job["done"] == job["total"] == 2
    assert fake.posts[0]["settings"] == {
        "instrumentType": "EQUITY", "region": "HKG", "universe": "TOP500", "delay": 0,
        "neutralization": "SUBINDUSTRY", "decay": 3, "truncation": 0.05, "pasteurization": "ON",
        "unitHandling": "VERIFY", "nanHandling": "OFF", "maxTrade": "OFF", "testPeriod": "P1Y0M0D",
        "selectionLimit": 23, "selectionHandling": "NON_ZERO", "language": "FASTEXPR",
        "visualization": False,
    }
    run = ms.get_run(rid)
    assert run["send_used"] == 2 and run["state"] == "COMPLETED"
    assert rid not in ms._active_jobs
    pairs = {r["state"]: r for r in ms.list_pairs(rid)["items"]}
    evaluations = {r["status"]: r for r in ms.list_evaluations(rid)["items"]}
    assert evaluations["PASS"]["pair_id"] == pairs["EVALUATED"]["id"]
    assert json.loads(evaluations["PASS"]["metrics_json"])["sharpe"] == 2
    assert json.loads(evaluations["PASS"]["checks_json"])[0]["name"] == "WEIGHT"
    assert evaluations["ERROR"]["pair_id"] == pairs["QUARANTINED"]["id"]
    assert json.loads(pairs["QUARANTINED"]["reasons_json"]) == ["HTTP_422"]
    row, = ms.list_rounds(rid)["items"]
    assert row["state"] == "CLOSED" and row["closed_at"] and row["quote_id"] == quote["quote_id"]
    assert json.loads(row["summary_json"]) == json.loads(job["result_json"])
    with quant.db.connect() as db:
        result, = db.execute("SELECT alpha_id,alpha_owner,expression,alpha_source,test_period FROM sim_results")
        assert tuple(result) == (
            evaluations["PASS"]["alpha_id"], "tester", "own -> combo_a()", "super", "P1Y0M0D",
        )
        assert db.execute("SELECT 1 FROM ms_transitions WHERE event='start'").fetchone()


@pytest.mark.parametrize("action, state", [("pause", "PAUSED"), ("stop", "STOPPED")])
def test_cancel_and_resume(engine, action, state):
    quant, ms, fake = engine
    entered = threading.Event()

    def block(_):
        entered.set()
        assert fake.release.wait(5)

    fake.on_post = block
    rid = _stage(ms, ["own", "other"], send_cap=1)
    receipt = ms.control("start", rid, {})
    assert entered.wait(3)
    assert ms.control("start", rid, {})["job_id"] == receipt["job_id"]
    assert ms.control(action, rid, {})["cancelled_job_id"] == receipt["job_id"]
    fake.release.set()
    _wait(quant, receipt, "CANCELLED")
    deadline = time.monotonic() + 5
    while rid in ms._active_jobs and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ms.get_run(rid)["state"] == state and ms.get_run(rid)["send_used"] == 0
    resume = ms.control("resume", rid, {})
    assert resume["round_no"] == 2
    _wait(quant, resume)
    assert ms.get_run(rid)["state"] == "COMPLETED" and ms.get_run(rid)["send_used"] == 1
    assert sorted(r["state"] for r in ms.list_pairs(rid)["items"]) == ["EVALUATED", "STAGED"]
    assert len(fake.posts) == 2


def test_invalid_limit_and_zero_budget(engine):
    _, ms, fake = engine
    with pytest.raises(ValueError, match="selection_limit"):
        ms.create_run("bad", {"scopes": [{"selection_limit": 9}]})
    rid = _stage(ms, ["own"], send_cap=0)
    assert "job_id" not in ms.control("start", rid, {})
    assert not fake.posts and not ms.list_rounds(rid)["items"]


def test_queued_cancel_closes_round_before_resume(engine):
    quant, ms, fake = engine
    for _ in range(4):
        quant.jobs.submit("block", lambda: fake.release.wait(5))
    rid = _stage(ms, ["own"])
    receipt = ms.control("start", rid, {})
    assert quant.jobs.get(receipt["job_id"])["status"] == "QUEUED"
    ms.control("pause", rid, {})
    assert ms.list_rounds(rid)["items"][0]["state"] == "CLOSED"
    assert rid not in ms._active_jobs and not fake.posts
    fake.release.set()
    _wait(quant, ms.control("resume", rid, {}))
    assert len(fake.posts) == 1 and ms.get_run(rid)["send_used"] == 1


def test_evaluation_failure_rolls_back_alpha_and_budget(engine):
    quant, ms, _ = engine
    rid = _stage(ms, ["own"])
    with quant.db.connect() as db:
        db.execute("""CREATE TRIGGER fail_eval BEFORE INSERT ON ms_evaluations
                      BEGIN SELECT RAISE(ABORT, 'test'); END""")
    _wait(quant, ms.control("start", rid, {}), "FAILED")
    with quant.db.connect() as db:
        assert not db.execute("SELECT 1 FROM sim_results").fetchone()
    assert ms.get_run(rid)["send_used"] == 0
    assert ms.list_pairs(rid)["items"][0]["state"] == "STAGED"


@pytest.mark.parametrize("status", [401, 500, 503])
def test_fatal_failure(engine, status):
    quant, ms, fake = engine
    fake.on_post = lambda _: httpx.Response(status)
    rid = _stage(ms, ["own"])
    job = _wait(quant, ms.control("start", rid, {}), "FAILED")
    assert job["error"] == ("SessionExpired" if status == 401 else "HTTPStatusError")
    assert ms.get_run(rid)["state"] == ("WAITING_AUTH" if status == 401 else "PAUSED")
    assert ms.get_run(rid)["send_used"] == 0 and rid not in ms._active_jobs
    assert ms.list_rounds(rid)["items"][0]["state"] == "FAILED"
    assert ms.list_pairs(rid)["items"][0]["state"] == "STAGED"


def test_unlimited_resume_after_session_expiry(engine):
    quant, ms, fake = engine
    rid = _stage(ms, ["own"], send_cap=None, project_ref="project")
    assert ms.get_run(rid)["send_cap"] is None
    with quant.db.connect() as db:
        db.execute("UPDATE ms_runs SET send_used=send_cap WHERE id=?", (rid,))
    used = ms.get_run(rid)["send_used"]
    fake.on_post = lambda _: httpx.Response(401)
    job = _wait(quant, ms.control("resume", rid, {}), "FAILED")
    assert job["error"] == "SessionExpired" and ms.get_run(rid)["state"] == "WAITING_AUTH"
    assert json.loads(job["checkpoint_json"])["meta"]["run_id"] == rid
    fake.on_post = None
    result = json.loads(_wait(quant, ms.control("resume", rid, {}))["result_json"])
    assert result["send_used"] == used + 1 and result["send_cap"] is None
    assert result["project_ref"] == "project"


def test_strict_super_caps_and_unlimited_snapshot(engine):
    quant, ms, fake = engine
    for key in ("send_cap", "preview_cap"):
        for bad in (-1, True, False, 1.5, "5"):
            with pytest.raises(ValueError, match=key):
                ms.create_run("bad", {key: bad})
    rid = _stage(ms, [f"s{i}" for i in range(21)], send_cap=None)
    job = _wait(quant, ms.control("start", rid, {}))
    assert json.loads(job["result_json"])["count"] == len(fake.posts) == 21


@pytest.mark.parametrize("cap", [0, 1, 6001, None])
def test_super_preview_budget(engine, cap):
    _, ms, fake = engine
    rid = _stage(ms, ["own", "other"], preview_cap=cap, policy={"unlimited_previews": True})
    assert ms.get_run(rid)["preview_cap"] == cap
    for n in range(1, 12):
        receipt = ms.control("preview_selections", rid, {})
        expected = n * 2 if cap is None else min(n * 2, cap)
        assert receipt["preview_used"] == ms.get_run(rid)["preview_used"] == expected
        assert receipt["preview_cap"] == cap
    assert not fake.posts and ms.get_run(rid)["send_used"] == 0
