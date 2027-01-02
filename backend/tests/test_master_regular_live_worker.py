"""Offline Master Regular rounds and mission completion callbacks."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
from uuid import uuid4

import httpx
import pytest
from ace_lab.api.app import create_app
from ace_lab.quant.db import QuantDB
from ace_lab.quant.fastexpr import validate_expression
from ace_lab.quant.router import QuantEngine
from fastapi.testclient import TestClient


class FakeBrain:
    def __init__(self):
        self.posts = []
        self.simulations = {}
        self.alphas = {}
        self.reject_batch = False
        self.cancel_first_batch = False
        self.status = 201
        self.block = False
        self.entered = Event()
        self.release = Event()

    def __call__(self, request):
        path = request.url.path
        if request.method == "POST":
            assert path == "/simulations"
            data = json.loads(request.content)
            self.posts.append(data)
            self.entered.set()
            if self.block:
                assert self.release.wait(5)
            if self.status != 201:
                return httpx.Response(self.status)
            if isinstance(data, list) and self.reject_batch:
                return httpx.Response(400)
            if isinstance(data, dict) and data["regular"] == "invalid":
                return httpx.Response(422)
            children = []
            for row in data if isinstance(data, list) else [data]:
                assert row["type"] == "REGULAR"
                expr = row["regular"]
                sid = str(len(self.alphas))
                aid = "alpha-" + sid
                children.append(sid if not children else "/simulations/" + sid)
                self.simulations["/simulations/" + sid] = (
                    {"status": "ERROR", "message": "bad expression"} if expr == "bad"
                    else {"status": "CANCELLED"} if self.cancel_first_batch and len(self.posts) == 1
                    else {"alpha": aid}
                )
                self.alphas["/alphas/" + aid] = {
                    "id": aid, "regular": {"code": expr}, "settings": row["settings"],
                    "is": {"sharpe": 0.1 if expr == "weak" else 2, "fitness": 1.5,
                           "checks": [{"name": "WEIGHT", "result": "PASS"}]},
                }
            location = "/simulations/" + children[0]
            if isinstance(data, list):
                location += "-parent"
                self.simulations[location] = {"children": children}
            return httpx.Response(201, headers={"Location": location})
        assert request.method == "GET"
        return httpx.Response(200, json=(self.alphas if path.startswith("/alphas/") else self.simulations)[path])


@pytest.fixture
def engine(settings, tmp_path):
    fake = FakeBrain()
    assert settings.home.is_relative_to(tmp_path)
    quant = QuantEngine(settings, brain_transport=httpx.MockTransport(fake))
    try:
        yield quant, quant.master_regular, fake
    finally:
        fake.release.set()
        quant.close()


def _stage(mr, expressions, **draft):
    rid = mr.create_run(uuid4().hex, draft)["id"]
    mr.stage_candidates(rid, {"expressions": expressions})
    return rid


def _wait(quant, receipt, status="COMPLETED"):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = quant.jobs.get(receipt["job_id"])
        if job["status"] not in {"QUEUED", "RUNNING"}:
            assert job["status"] == status, job
            return json.loads(job["result_json"] or "{}")
        time.sleep(0.01)
    pytest.fail("Worker did not finish")


def test_multi_scope_round_and_run_isolation(engine):
    quant, mr, fake = engine
    regions = {"HKG", "TWN", "KOR"}
    scopes = [{"region": r, "delay": 0, "universe": "TOP500", "settings": {"decay": 7}} for r in regions]
    rid = _stage(mr, ["rank(close)", "weak"], scopes=scopes, project_ref="project")
    receipt = mr.control("start", rid, {"expected_revision": 2})
    assert receipt["job_id"] and receipt["round_no"] == 1
    assert mr.list_rounds(rid)["items"][0]["job_id"] == receipt["job_id"]
    result = _wait(quant, receipt)
    assert result["project_ref"] == "project" and result["count"] == 6
    assert result["passed"] == result["failed"] == 3
    assert result["final_state"] == "PAUSED" and result["errors"] == 0
    assert mr.get_run(rid)["send_used"] == 6
    assert len(fake.posts) == 3 and all(p[0]["settings"]["decay"] == 7 for p in fake.posts)
    assert {c["state"] for c in mr.list_candidates(rid)["items"]} == {"EVALUATED"}
    with QuantDB(quant.db.path).connect() as db:
        assert db.execute("SELECT count(*) FROM sim_results").fetchone()[0] == 6
        assert db.execute("SELECT count(*) FROM mr_rounds").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM mr_transitions WHERE event='round_completed'").fetchone()[0] == 1
    other = _stage(mr, ["rank(close)"])
    _wait(quant, mr.control("start", other, {}))
    rows = mr.list_evaluations(rid)["items"]
    assert len(rows) == 6 and {r["region"] for r in rows} == regions
    assert all((r["instrument"], r["universe"], r["delay"]) == ("EQUITY", "TOP500", 0) for r in rows)
    assert all(r["trial_key"] == "r1" and r["attempt_key"] == "j" + receipt["job_id"][:8] for r in rows)
    assert {r["expression"] for r in rows if r["status"] == "FAIL"} == {"weak"}
    assert all(json.loads(r["checks_json"])[0]["name"] == "WEIGHT" for r in rows)
    round_row, = mr.list_rounds(rid)["rounds"]
    assert round_row["state"] == "COMPLETED" and round_row["finished_at"]
    assert round_row["staged_count"] == round_row["evaluated_count"] == round_row["dispatched_count"] == 6
    assert json.loads(round_row["summary_json"]) == result
    evidence, = mr.list_evidence(rid)["items"]
    assert evidence["kind"] == "round_summary" and json.loads(evidence["payload_json"]) == result
    with TestClient(quant.app) as client:
        caps = client.get("/api/meta/capabilities").json()
        assert all(caps[k] is True for k in ("campaign_live_enabled", "adaptive_search_enabled", "evolution_live_enabled"))


@pytest.mark.parametrize("fallback", [False, True])
def test_partial_error_preserves_siblings(engine, fallback):
    quant, mr, fake = engine
    fake.reject_batch = fallback
    bad = "invalid" if fallback else "bad"
    rid = _stage(mr, ["rank(close)", bad, "rank(open)"])
    result = _wait(quant, mr.control("start", rid, {}))
    assert len(fake.posts) == (4 if fallback else 1)
    assert result["count"] == result["send_used"] == 3
    assert result["errors"] == 1 and result["passed"] == 2
    rows = {r["expression"]: r for r in mr.list_evaluations(rid)["items"]}
    assert rows[bad]["status"] == "ERROR" and rows[bad]["partition"] == "UNKNOWN"
    assert rows[bad]["alpha_id"] is None and json.loads(rows[bad]["metrics_json"]) == {}
    message = "HTTP_422" if fallback else "bad expression"
    assert json.loads(rows[bad]["checks_json"]) == [{"name": "SIM_ERROR", "result": "FAIL", "message": message}]
    for cand in mr.list_candidates(rid)["items"]:
        if cand["expression"] == bad:
            assert cand["state"] == "QUARANTINED" and message in cand["reasons_json"]
        else:
            assert cand["state"] == "EVALUATED" and rows[cand["expression"]]["status"] == "PASS"


@pytest.mark.parametrize("cap", [0, 2, 5])
def test_budget_recovery_and_empty_resume(engine, cap):
    quant, mr, fake = engine
    rid = _stage(mr, ["close", "open", "returns"], send_cap=cap)
    with quant.db.connect() as db:
        db.execute("UPDATE mr_runs SET state='RUNNING' WHERE id=?", (rid,))
    count = min(3, cap)
    expected = "COMPLETED" if count == cap else "PAUSED"
    for number in (1, 2):
        receipt = mr.control("resume", rid, {})
        assert receipt["round_no"] == number
        result = _wait(quant, receipt)
        assert result["count"] == (count if number == 1 else 0)
        assert result["final_state"] == mr.get_run(rid)["state"] == expected
        assert mr.get_run(rid)["send_used"] == count
    assert len(fake.alphas) == count
    assert len(mr.list_candidates(rid, state="STAGED")["items"]) == 3 - count
    assert [r["round_no"] for r in mr.list_rounds(rid)["items"]] == [2, 1]


@pytest.mark.parametrize(("action", "expected"), [("pause", "PAUSED"), ("stop", "STOPPED")])
def test_cancel_and_duplicate_start(engine, action, expected):
    quant, mr, fake = engine
    fake.block = True
    rid = _stage(mr, ["close"])
    receipt = mr.control("start", rid, {})
    assert fake.entered.wait(3)
    duplicate = mr.control("resume", rid, {})
    assert duplicate["already_running"] and duplicate["job_id"] == receipt["job_id"]
    with pytest.raises(ValueError, match="REVISION_CONFLICT"):
        mr.control(action, rid, {"expected_revision": 1})
    assert mr.control(action, rid, {})["cancelled_job_id"] == receipt["job_id"]
    assert mr.list_rounds(rid)["items"][0]["state"] == expected
    fake.release.set()
    quant.jobs.close()
    assert quant.jobs.get(receipt["job_id"])["status"] == "CANCELLED"
    row, = mr.list_rounds(rid)["items"]
    assert row["state"] == mr.get_run(rid)["state"] == expected and row["finished_at"]
    assert mr.get_run(rid)["send_used"] == 0 and len(fake.posts) == 1


def test_cancel_before_task_start_and_resume(engine):
    quant, mr, fake = engine
    for _ in range(4):
        quant.jobs.submit("block", lambda: fake.release.wait(5))
    rid = _stage(mr, ["close"])
    receipt = mr.control("start", rid, {})
    assert quant.jobs.get(receipt["job_id"])["status"] == "QUEUED"
    mr.control("stop", rid, {})
    assert mr.list_rounds(rid)["items"][0]["state"] == "STOPPED"
    fake.release.set()
    result = _wait(quant, mr.control("resume", rid, {}))
    assert result["round_no"] == 2 and result["count"] == len(fake.posts) == 1


def test_external_cancel_on_final_progress(engine):
    quant, mr, _ = engine

    def cancel_last(job):
        if job["done"] == 1 and job["status"] == "RUNNING":
            quant.jobs.cancel(job["id"])

    quant.jobs.on_update = cancel_last
    rid = _stage(mr, ["close"], send_cap=1)
    receipt = mr.control("start", rid, {})
    quant.jobs.close()
    assert quant.jobs.get(receipt["job_id"])["status"] == "CANCELLED"
    assert mr.get_run(rid)["state"] == mr.list_rounds(rid)["items"][0]["state"] == "PAUSED"


@pytest.mark.parametrize("status", [401, 500])
def test_auth_and_unexpected_failure(engine, status):
    quant, mr, fake = engine
    fake.status = status
    rid = _stage(mr, ["close", "open"])
    result = _wait(quant, mr.control("start", rid, {}), "COMPLETED" if status == 401 else "FAILED")
    row, = mr.list_rounds(rid)["items"]
    assert row["finished_at"] and row["state"] == ("WAITING_AUTH" if status == 401 else "FAILED")
    assert mr.get_run(rid)["state"] == ("WAITING_AUTH" if status == 401 else "PAUSED")
    assert mr.get_run(rid)["send_used"] == 0 and len(fake.posts) == 1
    if status == 401:
        assert result["final_state"] == "WAITING_AUTH"
        assert json.loads(mr.list_evidence(rid)["items"][0]["payload_json"]) == result
    fake.status = 201
    assert _wait(quant, mr.control("resume", rid, {}))["count"] == 2


def test_upsert_and_evaluation_roll_back_together(engine):
    quant, mr, _ = engine
    rid = _stage(mr, ["close"])
    with quant.db.connect() as db:
        db.execute("""CREATE TRIGGER fail_eval BEFORE INSERT ON mr_evaluations
                      BEGIN SELECT RAISE(ABORT, 'test'); END""")
    _wait(quant, mr.control("start", rid, {}), "FAILED")
    assert mr.get_run(rid)["send_used"] == 0
    assert mr.list_candidates(rid)["items"][0]["state"] == "STAGED"
    with quant.db.connect() as db:
        assert not db.execute("SELECT 1 FROM sim_results").fetchone()


def test_ts_ir_rejected_even_with_old_catalog(engine):
    quant, _, _ = engine
    expr = "rank(ts_ir(close, 20))"
    with quant.db.connect() as db:
        db.execute("INSERT OR IGNORE INTO operator_ref(name, signature) VALUES ('ts_ir', 'ts_ir(x, d)')")
    cached, = quant.catalog.validate_expressions([expr], fields=["close"])["results"]
    for verdict in (validate_expression(expr), cached):
        assert not verdict["ok"] and "Unknown operator ts_ir" in verdict["issues"]


def test_detailed_batch_retries_only_cancelled_siblings(engine):
    quant, _, fake = engine
    fake.cancel_first_batch = True
    good = [f"x{i}" for i in range(9)]
    calls = []
    items = quant.brain.simulate_batch_detailed(
        [*good, "bad"], {},
        on_item=lambda item, done, total: calls.append((item["expression"], done, total)),
    )
    assert [[row["regular"] for row in post] for post in fake.posts] == [[*good, "bad"], good]
    assert calls == [(expr, i, 10) for i, expr in enumerate(["bad", *good], 1)]
    assert not items[0]["ok"] and items[0]["error"] == "bad expression"
    assert [item["raw"]["regular"]["code"] for item in items if item["ok"]] == good


def test_detailed_batch_splits_unattributed_cancellations(engine):
    quant, _, fake = engine
    fake.cancel_first_batch = True
    exprs = ["a", "b", "c", "d", "e"]
    items = quant.brain.simulate_batch_detailed(exprs, {})
    assert [[row["regular"] for row in post] for post in fake.posts] == [exprs, exprs[:2], exprs[2:]]
    assert [item["expression"] for item in items if item["ok"]] == exprs
    assert len(items) == len(exprs)


def test_detailed_batch_user_cancel_prevents_retry(engine):
    quant, _, fake = engine
    fake.cancel_first_batch = True
    stop = Event()
    items = quant.brain.simulate_batch_detailed(
        ["bad", "a", "b"], {}, on_item=lambda *_: stop.set(), should_cancel=stop.is_set,
    )
    assert len(fake.posts) == 1
    assert [item["error"] for item in items] == ["bad expression", "CANCELLED", "CANCELLED"]


def test_detailed_batch_normalizes_chunks_and_counts(engine):
    quant, _, fake = engine
    calls = []
    result = quant.brain.simulate_batch_detailed(
        ["   "] + [f"  x{i} " for i in range(11)], {}, batch_size=20,
        on_item=lambda item, done, total: calls.append((item["expression"], done, total)),
    )
    # Different chunks can post and finish in either order.
    batch, single = sorted(fake.posts, key=lambda post: isinstance(post, dict))
    assert [item["regular"] for item in batch] == [f"x{i}" for i in range(10)]
    assert single["regular"] == "x10"
    assert len(result) == 11 and all(item["ok"] for item in result)
    assert {item["expression"] for item in result} == {f"x{i}" for i in range(11)}
    assert calls == [(item["expression"], i, 11) for i, item in enumerate(result, 1)]


@pytest.mark.parametrize("missing", ["MISSING_LOCATION", "MISSING_CHILD"])
def test_incomplete_simulation_response(settings, missing):
    def handle(req):
        if req.method == "POST":
            return httpx.Response(201, headers={} if missing == "MISSING_LOCATION" else {"Location": "/parent"})
        return httpx.Response(200, json={"children": ["one"]} if req.url.path == "/parent" else {"status": "FAIL"})

    quant = QuantEngine(settings, brain_transport=httpx.MockTransport(handle))
    try:
        items = quant.brain.simulate_batch_detailed(["a", "b"], {})
        assert len(items) == 2 and all(not i["ok"] for i in items)
        assert items[1]["error"] == missing
    finally:
        quant.close()


@pytest.fixture
def mission(engine, settings, monkeypatch):
    quant, _, _ = engine
    monkeypatch.setattr("ace_lab.api.app.QuantEngine", lambda settings: quant)
    state = create_app(settings).state
    pid = state.workspace.create_project("Round callback")["id"]
    turns = Queue()
    monkeypatch.setattr(state.supervisor, "send_message", lambda tid, prompt: turns.put((tid, prompt)))
    m = state.missions.launch_mission(pid, blueprint_id="regular_evolve", auto_start=False)["mission"]
    return state, m, turns


def _completion(pid, **changes):
    result = {"run_id": "mr_a", "round_no": 2, "project_ref": pid, "passed": 4, "failed": 1,
              "errors": 2, "send_used": 7, "send_cap": 10, "final_state": "PAUSED"}
    return {"kind": "master-regular-run", "id": "job1", "status": "COMPLETED",
            "result_json": json.dumps({**result, **changes})}


@pytest.mark.parametrize("action", ["start", "resume"])
def test_wait_for_job_then_resume_once(mission, action):
    state, m, turns = mission
    pid, tid = m["project_id"], m["thread_id"]
    row = {"project_id": pid, "thread_id": tid, "id": "pw", "title": "Run",
           "kind": "master_proposal", "status": "approved"}
    receipt = {"action": action, "response": {"run_id": "mr_a", "job_id": "job1"}}
    state.missions.on_pending_resolved(row, receipt)
    current, = state.missions.list_missions(pid)
    assert current["active_run_id"] == "mr_a" and current["cycle"] == 1 and turns.empty()
    assert current["orchestrator_log"][-1]["event"] == "waiting_for_sim_job"
    state.missions.on_job_completed(_completion("different-project"))
    assert turns.empty()
    job = _completion(pid)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(state.missions.on_job_completed, [job, job]))
    thread, prompt = turns.get(timeout=3)
    assert thread == tid
    for text in ("mr_a", "round_no=2", "passed=4", "failed=1", "errors=2", "7/10",
                 "ace_lab_master_evaluations", "ace_lab_alpha_leaderboard",
                 "ace_lab_master_propose_resume", "ZERO_AUTO_SUBMIT"):
        assert text in prompt
    current, = state.missions.list_missions(pid)
    assert current["cycle"] == 2 and current["last_completed_job_id"] == "job1" and turns.empty()
    assert current["orchestrator_log"][-1]["event"] == "auto_resumed_after_job"


@pytest.mark.parametrize(("mode", "event", "paused"), [
    ("FAILED", "job_failed_paused", True), ("WAITING_AUTH", "job_failed_paused", True),
    ("cap", "max_cycles_reached", True), ("kill", "kill_switch_blocked", True),
    ("manual", "job_completed_manual", False), ("busy", "job_completed_thread_busy", False),
    ("CANCELLED", "job_cancelled", False), ("STOPPED", "job_cancelled", False),
])
def test_job_completion_guards(mission, mode, event, paused):
    state, m, turns = mission
    pid = m["project_id"]
    job = _completion(pid, final_state=mode)
    if mode in {"FAILED", "CANCELLED"}:
        job.update(status=mode, result_json="invalid",
                   checkpoint_json=json.dumps({"meta": {"run_id": "mr_a", "project_ref": pid}}))
    elif mode == "busy":
        state.repo.update_thread(m["thread_id"], status="running")
    elif mode == "kill":
        state.auto_approve.update_policy(pid, kill_switch=True)
    elif mode in {"cap", "manual"}:
        state.missions.update_orchestration(pid, m["id"], auto_orchestrate=mode != "manual", max_cycles=1)
    state.missions.on_job_completed(job, auto_approve=state.auto_approve)
    current, = state.missions.list_missions(pid)
    assert current["orchestrator_log"][-1]["event"] == event
    assert current["paused"] is paused and current["cycle"] == 1 and turns.empty()


def test_integrated_job_notification_matches_pending_run_before_fallback(mission):
    state, m, turns = mission
    pid = m["project_id"]
    state.missions.launch_mission(pid, blueprint_id="regular_evolve", auto_start=False)
    mr = state.quant.master_regular
    rid = _stage(mr, ["close"], project_ref=pid)
    state.repo.create_pending_write(pid, "agent", "master_proposal", "Resume",
                                    {"action": "resume", "params": {"run_id": rid}}, "run", thread_id=m["thread_id"])
    _wait(state.quant, mr.control("resume", rid, {}))
    state.quant.jobs.close()
    assert turns.get(timeout=3)[0] == m["thread_id"] and turns.empty()
    assert sorted(x["cycle"] for x in state.missions.list_missions(pid)) == [1, 2]


def test_approved_resume_waits_for_actual_worker(mission, engine):
    state, m, turns = mission
    quant, mr, fake = engine
    fake.block = True
    pid, tid = m["project_id"], m["thread_id"]
    rid = _stage(mr, ["rank(close)"], project_ref=pid)
    row, _ = state.pending.propose(
        pid, "agent", "master_proposal", "Resume round",
        {"action": "resume", "params": {"run_id": rid, "expected_revision": 2}},
        "real-resume", thread_id=tid,
    )
    approved = state.pending.approve(row["id"])
    receipt = state.pending.receipt(approved)["response"]
    assert receipt["run_id"] == rid and fake.entered.wait(3)
    waiting, = state.missions.list_missions(pid)
    assert waiting["orchestrator_log"][-1]["event"] == "waiting_for_sim_job" and turns.empty()
    fake.release.set()
    _wait(quant, receipt)
    quant.jobs.close()
    assert turns.get(timeout=3)[0] == tid and turns.empty()
    state.missions.on_pending_resolved(approved, state.pending.receipt(approved))
    current, = state.missions.list_missions(pid)
    assert current["last_completed_job_id"] == receipt["job_id"]
    assert current["orchestrator_log"][-1]["event"] == "auto_resumed_after_job"


def test_ignored_events_and_final_dispatch_never_restart_mission(mission):
    state, m, turns = mission
    pid = m["project_id"]
    job = _completion(pid)
    for change in ({"kind": "simulation"}, {"status": "RUNNING"},
                   {"result_json": "[]", "checkpoint_json": '{"meta":42}'}):
        state.missions.on_job_completed({**job, **change})
    current, = state.missions.list_missions(pid)
    assert "last_completed_job_id" not in current and turns.empty()
    state.missions.on_pending_resolved(
        {"project_id": pid, "thread_id": m["thread_id"], "id": "pw", "title": "Human dispatch",
         "kind": "submission_proposal", "status": "approved"},
        {"action": "dispatch_review_batch"},
    )
    state.missions.on_job_completed(job)
    current, = state.missions.list_missions(pid)
    assert current["phase"] == "completed" and current["cycle"] == 1 and turns.empty()
    assert current["orchestrator_log"][-1]["event"] == "submission_dispatched"


def test_resume_after_partial_round_uses_remaining_budget(engine):
    quant, mr, _ = engine
    rid = _stage(mr, ["close", "open", "returns"], send_cap=2)

    def pause_first(job):
        if job["status"] == "RUNNING" and job["done"] == 1:
            mr.control("pause", rid, {})

    quant.jobs.on_update = pause_first
    first = mr.control("start", rid, {})
    _wait(quant, first, "CANCELLED")
    deadline = time.monotonic() + 5
    while not mr.list_evidence(rid)["items"]:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    quant.jobs.on_update = None
    assert mr.get_run(rid)["send_used"] == 1
    result = _wait(quant, mr.control("resume", rid, {}))
    assert result["final_state"] == "COMPLETED" and result["send_used"] == 2
    assert result["round_no"] == 2 and result["count"] == 1
    rows = mr.list_evaluations(rid)["items"]
    assert {r["trial_key"] for r in rows} == {"r1", "r2"}
    assert len({r["candidate_id"] for r in rows}) == 2
    assert len(mr.list_candidates(rid, state="STAGED")["items"]) == 1


def test_unlimited_resume_and_trial_dedup(engine):
    quant, mr, fake = engine
    rid = _stage(mr, ["close"], send_cap=None)
    assert mr.get_run(rid)["send_cap"] is None
    with quant.db.connect() as db:
        db.execute("UPDATE mr_runs SET send_used=send_cap WHERE id=?", (rid,))
    used = mr.get_run(rid)["send_used"]
    result = _wait(quant, mr.control("resume", rid, {}))
    assert result["send_used"] == used + 1 and result["send_cap"] is None
    mr.stage_candidates(rid, {"expressions": ["open", "returns"]})
    assert _wait(quant, mr.control("resume", rid, {}))["send_used"] == used + 3
    duplicate = _stage(mr, ["close"], send_cap=6001)
    assert _wait(quant, mr.control("start", duplicate, {}))["count"] == 0
    assert len(fake.alphas) == 3


def test_strict_regular_caps(engine):
    _, mr, _ = engine
    for bad in (-1, True, False, 1.5, "5"):
        with pytest.raises(ValueError, match="send_cap"):
            mr.create_run("bad", {"send_cap": bad})
    run = mr.create_run("zero", {"send_cap": 0, "policy": {"unlimited_round_size": 100}})
    assert run["send_cap"] == 0
