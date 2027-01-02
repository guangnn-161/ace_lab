"""Tests for durable AI Mission blueprints, lifecycle, 5-stage progress, and safety contract."""

from __future__ import annotations

import hashlib
import json
import time
from queue import Queue
from threading import Event
from unittest.mock import Mock

import httpx
import pytest
from ace_lab.api.app import create_app
from ace_lab.orchestrator.missions import MissionService
from ace_lab.quant.db import QuantDB
from ace_lab.quant.jobs import JobRunner
from fastapi.testclient import TestClient


def test_studio_telegram_capability_tracks_notifier(client, monkeypatch):
    url = "/api/studio/meta/capabilities"
    assert client.get(url).json()["telegram_enabled"] is False
    monkeypatch.setattr(client.app.state.telegram, "effective_enabled", True)
    assert client.get(url).json()["telegram_enabled"] is True


def test_mission_lifecycle_and_stage_progress(settings):
    app = create_app(settings)
    with TestClient(app) as client:
        pid = app.state.workspace.create_project("MissionsQA")["id"]

        bps = client.get("/api/v1/missions/blueprints").json()["blueprints"]
        assert len(bps) == 6
        bp_ids = {b["id"] for b in bps}
        assert {"power_pool_hunt", "regular_evolve", "atom_single_dataset", "super_alpha_combo", "rescue_and_tune", "submission_prep"} == bp_ids

        # Launch with auto_start=False (verifies durable record + thread creation).
        res = client.post(
            f"/api/v1/projects/{pid}/missions",
            json={
                "blueprint_id": "power_pool_hunt",
                "objective": "Screen virgin sentiment fields",
                "scope": {"region": "USA", "delay": 1, "universe": "TOP3000", "neutralization": "SUBINDUSTRY"},
                "datasets": ["snt1"],
                "fields": ["snt_score"],
                "send_cap": 12,
                "auto_start": False,
            },
        )
        assert res.status_code == 201, res.text
        created = res.json()["mission"]
        tid = created["thread_id"]
        assert created["status"] == "queued"
        assert created["track"] == "POWER_POOL"
        assert created["autonomy_mode"] == "zero_spend_auto"

        # Verify generated mission brief enforces 0-spend auto + ZERO_AUTO_SUBMIT.
        brief = app.state.missions.build_mission_brief(created)
        assert len(brief) <= 900
        assert "0-Spend Auto" in brief
        assert "ZERO_AUTO_SUBMIT" in brief
        assert "Pinned Datasets: snt1" in brief
        assert "Pinned Fields: snt_score" in brief
        assert "wqb-master-regular" in brief
        assert "ace_lab_master_feed" in brief and "ace_lab_master_propose_*" in brief
        assert "ace_lab_super_propose_*" not in brief and "ace_lab_hub_propose_*" not in brief
        long_objective = "Screen sentiment fields. " * 60
        long_pins = [f"sentiment_field_{index}" for index in range(70)]
        configured = {**created, "objective": long_objective, "fields": long_pins}
        brief = app.state.missions.build_mission_brief(configured)
        launch = app.state.missions.build_mission_brief(configured, include_details=True)
        assert len(brief) <= 800
        assert launch.startswith(brief + "\n\n[Mission details]\n")
        assert long_objective.strip() in launch and ", ".join(long_pins) in launch

        # Record tool calls + pending proposal to verify live 5-stage computation.
        digest = hashlib.sha256(b"{}").hexdigest()
        for tool in (
            "ace_lab_lab_overview",
            "ace_lab_master_feed",
            "ace_lab_master_quote",
        ):
            app.state.repo.record_tool_call(tid, "agent", tool, "ok", 10, digest, 20, False)
        app.state.repo.add_message(tid, "assistant", "Drafted run and queued proposal.")
        pw, _ = app.state.repo.create_pending_write(
            pid, "agent", "master_proposal", "Start PP round", {"action": "start"}, "m-pw-1", thread_id=tid
        )

        listed = client.get(f"/api/v1/projects/{pid}/missions").json()["missions"]
        assert len(listed) == 1
        m = listed[0]
        assert m["status"] == "waiting_approval"
        assert m["pending_approvals"]["pending_count"] == 1
        stages = {s["id"]: s["state"] for s in m["stages"]}
        assert stages == {
            "discover": "done",
            "synthesize": "done",
            "orchestrate": "done",
            "gate": "waiting",
            "triage": "pending",
        }

        # Verify auto_start=True calls supervisor.send_message in background.
        called = []

        def fake_send(thread_id, content):
            called.append((thread_id, content))
            return {"thread": app.state.repo.get("agent_threads", thread_id), "message": None}

        app.state.supervisor.send_message = fake_send
        cont = client.post(
            f"/api/v1/projects/{pid}/missions/{m['id']}/continue",
            json={"instruction": "Proceed to triage", "auto_start": True},
        )
        assert cont.status_code == 200
        for _ in range(20):
            if called:
                break
            time.sleep(0.05)
        assert called and called[0] == (tid, "Proceed to triage")

        # Stop and delete mission cleanly.
        stopped = client.post(f"/api/v1/projects/{pid}/missions/{m['id']}/stop")
        assert stopped.status_code == 200
        assert stopped.json()["mission"]["id"] == m["id"]

        deleted = client.delete(f"/api/v1/projects/{pid}/missions/{m['id']}")
        assert deleted.status_code == 200 and deleted.json()["deleted"] == m["id"]
        assert client.get(f"/api/v1/projects/{pid}/missions").json()["missions"] == []
        # Linked pending write remains untouched in Approvals.
        assert app.state.repo.get("pending_writes", pw["id"]) is not None


@pytest.fixture
def mission(client, monkeypatch):
    state = client.app.state
    pid = state.workspace.create_project("Orchestration")["id"]
    turns = Queue()
    monkeypatch.setattr(state.supervisor, "send_message", lambda tid, text: turns.put((tid, text)))
    response = client.post(
        f"/api/v1/projects/{pid}/missions",
        json={"blueprint_id": "regular_evolve", "auto_start": False},
    )
    assert response.status_code == 201
    return state, response.json()["mission"], turns


def _note(state, m, slug="note"):
    row, _ = state.pending.propose(
        m["project_id"], "agent", "note", slug, {"slug": slug, "body": "Research"},
        slug, thread_id=m["thread_id"],
    )
    return row["id"]


def test_approval_resumes_only_after_last_pending(mission, monkeypatch):
    state, m, turns = mission
    pid, tid = m["project_id"], m["thread_id"]
    assert m["auto_orchestrate"] and not m["paused"]
    assert m["cycle"] == 1 and m["max_cycles"] == 3
    assert m["orchestrator_log"][0]["event"] == "launched"
    note = _note(state, m)
    proposal, _ = state.pending.propose(
        pid, "agent", "master_proposal", "Start round",
        {"action": "start", "params": {
            "run_id": "run1", "expected_revision": 1, "quote_id": "q1", "seal": "a" * 64,
        }},
        "start", thread_id=tid,
    )
    monkeypatch.setattr(state.master_regular, "execute_control", Mock(return_value={"ok": True}))
    state.pending.approve(note)
    current, = state.missions.list_missions(pid)
    assert current["cycle"] == 1 and turns.empty()
    assert current["orchestrator_log"][-1]["event"] == "waiting_remaining_approvals"
    state.pending.approve(proposal["id"])
    thread_id, prompt = turns.get(timeout=3)
    assert thread_id == tid
    for text in (
        "cycle 2/3", "master_proposal", "Start round", "action=start", proposal["id"],
        "receipts", "evaluations", "SQLite-first", "ace_lab_alpha_leaderboard",
        "ace_lab_alpha_dossier", "ace_lab_local_pnl_corr", "rescue/evolve", "submission prep",
        "Approvals", "STOP", "ZERO_AUTO_SUBMIT",
    ):
        assert text in prompt
    current, = state.missions.list_missions(pid)
    assert current["cycle"] == 2 and current["phase"] == "triage"
    entry = current["orchestrator_log"][-1]
    assert entry["event"] == "auto_resumed" and entry["cycle"] == 2
    assert proposal["id"] in entry["summary"]
    state.pending.undo(note)
    assert state.missions.list_missions(pid)[0]["cycle"] == 2 and turns.empty()


@pytest.mark.parametrize(("mode", "event"), [
    ("reject", "rejected_paused"),
    ("cap", "max_cycles_reached"),
    ("manual", "approved_manual_mode"),
    ("paused", "approved_manual_mode"),
    ("busy", "auto_approved_in_turn"),
])
def test_mission_resume_guards(mission, mode, event):
    state, m, turns = mission
    pid = m["project_id"]
    if mode == "busy":
        state.repo.update_thread(m["thread_id"], status="running")
    elif mode != "reject":
        state.missions.update_orchestration(
            pid, m["id"], auto_orchestrate=mode != "manual", paused=mode == "paused",
            max_cycles=1 if mode == "cap" else 3,
        )
    resolve = state.pending.reject if mode == "reject" else state.pending.approve
    resolve(_note(state, m))
    current, = state.missions.list_missions(pid)
    assert current["orchestrator_log"][-1]["event"] == event
    assert current["paused"] == (mode in {"cap", "reject", "paused"})
    assert current["cycle"] == 1 and turns.empty()


@pytest.mark.parametrize("guard", [None, "kill", "policy", "manual", "cap"])
def test_job_completed_during_turn(mission, monkeypatch, guard):
    state, m, turns = mission
    pid, tid = m["project_id"], m["thread_id"]
    job = {
        "id": "job1", "kind": "master-regular-run", "status": "COMPLETED",
        "result_json": json.dumps({"project_ref": pid, "run_id": "mr_a", "passed": 4}),
    }
    busy = []

    def send(thread_id, prompt):
        turns.put((thread_id, prompt))
        if prompt != "launch":
            return
        state.repo.update_thread(tid, status="running")
        state.missions.on_job_completed(job, auto_approve=state.auto_approve)
        busy.append(state.missions.list_missions(pid)[0])
        if guard == "kill":
            state.auto_approve.set_kill_switch(pid, True, missions=state.missions)
        elif guard == "policy":
            state.auto_approve.update_policy(pid, kill_switch=True)
        elif guard == "manual":
            state.missions.update_orchestration(pid, m["id"], auto_orchestrate=False)
        elif guard == "cap":
            state.missions.update_orchestration(pid, m["id"], max_cycles=1)
        state.repo.update_thread(tid, status="ready")

    monkeypatch.setattr(state.supervisor, "send_message", send)
    state.missions._run_turn(pid, m["id"], tid, "launch")
    assert turns.get_nowait() == (tid, "launch")
    queued, = busy
    assert queued["cycle"] == 1 and queued["orchestrator_log"][-1]["event"] == "job_completed_thread_busy"
    pending = queued["pending_job_resume"]
    assert pending["job_id"] == "job1" and pending["run_id"] == "mr_a"
    current, = state.missions.list_missions(pid)
    assert "pending_job_resume" not in current
    entry = current["orchestrator_log"][-1]
    if guard is None:
        assert turns.get_nowait() == (tid, pending["prompt"])
        assert "cycle 2/3" in pending["prompt"] and "passed=4" in pending["prompt"]
        assert current["cycle"] == 2 and entry["event"] == "auto_resumed_after_job"
        assert entry["summary"] == pending["detail"]
    else:
        assert current["cycle"] == 1
        assert current["paused"] == (guard != "manual")
        if guard == "cap":
            assert entry["event"] == "max_cycles_reached"
    assert turns.empty()


def test_final_dispatch_never_resumes(mission, monkeypatch):
    state, m, turns = mission
    dispatch = Mock(return_value={"ok": True})
    monkeypatch.setattr(state.submission_hub, "dispatch_review_batch", dispatch)
    pending, _ = state.pending.propose(
        m["project_id"], "agent", "submission_proposal", "Final batch",
        {"action": "dispatch_review_batch", "params": {
            "batch_id": "b1", "batch_hash": "h1", "pool_hash": "h2",
            "alpha_ids": ["a1"], "track": "REGULAR",
        }},
        "dispatch", thread_id=m["thread_id"],
    )
    other = _note(state, m)
    dispatch.assert_not_called()
    state.pending.approve(pending["id"])
    dispatch.assert_called_once()
    current, = state.missions.list_missions(m["project_id"])
    assert current["orchestrator_log"][-1]["event"] == "submission_dispatched"
    # Even after the final event ages out of the log, another approval cannot restart it.
    for i in range(30):
        state.missions.update_orchestration(m["project_id"], m["id"], paused=i % 2 == 0)
    state.pending.approve(other)
    current, = state.missions.list_missions(m["project_id"])
    assert len(current["orchestrator_log"]) == 30
    assert all(e["event"] != "submission_dispatched" for e in current["orchestrator_log"])
    assert current["phase"] == "completed" and current["cycle"] == 1 and turns.empty()


def test_patch_orchestration_and_legacy_defaults(client, mission):
    state, m, _ = mission
    pid = m["project_id"]
    key = f"missions.project.{pid}"
    legacy, = state.repo.kv_get(key)
    for field in ("cycle", "max_cycles", "paused", "auto_orchestrate", "orchestrator_log"):
        legacy.pop(field)
    state.repo.kv_set(key, [legacy])
    current, = state.missions.list_missions(pid)
    assert current["cycle"] == 1 and current["auto_orchestrate"] and not current["orchestrator_log"]
    url = f"/api/v1/projects/{pid}/missions/{m['id']}/orchestration"
    for limit in (0, -1, True, 1.5, "11"):
        assert client.patch(url, json={"max_cycles": limit}).status_code == 422
    changes = {"max_cycles": 7, "paused": True, "auto_orchestrate": False}
    patched = client.patch(url, json=changes).json()["mission"]
    assert changes.items() <= patched.items() and patched["phase"] == "paused"
    assert client.patch(url, json={"paused": False}).json()["mission"]["max_cycles"] == 7
    saved, = state.repo.kv_get(key)
    assert not saved["paused"] and not saved["auto_orchestrate"]
    assert len(saved["orchestrator_log"]) == 2


def test_job_telemetry_and_failure_isolation(tmp_path):
    updates = []

    def observe(job):
        updates.append(job)
        if job["status"] == "QUEUED":
            raise RuntimeError("observer offline")

    def work(progress):
        for i in range(1, 52):
            progress(i, 100, "Simulating", {"cursor": i})
        progress(51, 100, "Simulating")
        return {
            "count": 12, "passed": 10, "failed": 2, "submittable": ["a1"],
            "results": [{"alpha_id": f"a{i}", "pnl": [1, 2, 3]} for i in range(12)],
            "pnl": [4, 5, 6],
        }

    runner = JobRunner(QuantDB(tmp_path / "jobs.db"), on_update=observe)
    jid = runner.submit("simulation", work)
    runner.close()
    job = runner.get(jid)
    assert job == runner.list()[0] == updates[-1]
    assert [j["status"] for j in updates[:2]] == ["QUEUED", "RUNNING"]
    progress = updates[-2]
    assert progress["percent"] == 51.0 and progress["eta_seconds"] > 0
    assert progress["logs"] == updates[-3]["logs"]
    assert job["status"] == "COMPLETED" and job["percent"] == 100.0
    assert job["eta_seconds"] is None and job["elapsed_ms"] > 0
    assert job["created_at"] <= job["started_at"] <= job["finished_at"]
    assert json.loads(job["checkpoint_json"])["meta"] == {"cursor": 51}
    assert len(job["logs"]) == 50 and job["logs"][-1]["level"] == "info"
    assert job["result_summary"] == {
        "count": 12, "passed": 10, "failed": 2, "submittable": ["a1"],
        "alpha_ids": [f"a{i}" for i in range(10)],
    }
    assert "pnl" in job["result_json"]
    runner = JobRunner(runner.db, on_update=observe)
    failed = runner.submit("failure", lambda: 1 / 0)
    runner.close()
    job = runner.get(failed)
    assert job["status"] == "FAILED" and job["error"] == "ZeroDivisionError"
    assert job["finished_at"] and job["logs"][-1]["level"] == "error"


def test_activity_and_cancel_job(client, mission, monkeypatch):
    state, m, _ = mission
    pid, tid = m["project_id"], m["thread_id"]
    state.repo.record_tool_call(tid, "agent", "ace_lab_master_quote", "ok", 1, "a" * 64, 1, False)
    state.repo.record_turn_tokens(tid, "agent", input_tokens=11, output_tokens=7)
    state.repo.update_thread(tid, status="running")
    _note(state, m)
    quant = state.quant
    monkeypatch.setattr(quant.brain, "verified_identity", lambda: None)
    quant.master_regular.create_run("mr", {"project_ref": pid})
    quant.master_super.create_run("ms", {"project_ref": pid})
    events = Mock()
    monkeypatch.setattr(state.events, "publish_sync", events)
    ready, release, stopped = Event(), Event(), Event()

    def work(progress, should_cancel):
        progress(1, 3, "Checking")
        ready.set()
        release.wait(10)
        if should_cancel():
            stopped.set()
        progress(3, 3, "Late progress")

    jid = quant.jobs.submit("check", work)
    url = f"/api/v1/jobs/{jid}"
    try:
        assert ready.wait(3)
        events.assert_called_with("job.updated", {
            "id": jid, "kind": "check", "status": "RUNNING", "done": 1, "total": 3, "percent": 33.3,
        })
        assert client.get(url).json()["percent"] == 33.3
        with TestClient(quant.app) as embedded:
            assert embedded.get("/api/meta/capabilities").json()["active_jobs"] == 1
            assert embedded.get(f"/api/meta/jobs/{jid}").json()["logs"][-1]["done"] == 1
            assert embedded.get("/api/meta/jobs").json()["jobs"][0]["percent"] == 33.3
            assert embedded.get("/api/meta/jobs/missing").status_code == 404
        activity = client.get(f"/api/v1/projects/{pid}/activity").json()
        assert activity["summary"] == {
            "active_total": 2, "active_quant_jobs": 1, "running_threads": 1,
            "active_missions": 1, "waiting_approvals": 1, "completed_24h": 0, "failed_24h": 0,
        }
        assert activity["missions"][0]["id"] == m["id"]
        assert activity["quant_jobs"][0]["id"] == jid
        assert {r["kind"] for r in activity["master_runs"]} == {"regular", "super"}
        thread, = activity["agent_threads"]
        assert thread["tokens_total"] == 18 and thread["elapsed_ms"] >= 0
        assert thread["last_tool"] == "ace_lab_master_quote" and thread["tool_calls_count"] == 1
        result = client.post(url + "/cancel").json()
        assert result["cancelled"] and result["job"]["status"] == "CANCELLED"
        assert result["job"]["logs"][-1]["level"] == "warn"
        assert result["job"]["finished_at"] and result["job"]["eta_seconds"] is None
    finally:
        release.set()
    assert stopped.wait(3)
    assert client.get(url).json() == result["job"]
    assert not client.post(url + "/cancel").json()["cancelled"]
    assert client.get("/api/v1/jobs/missing").status_code == 404
    assert client.post("/api/v1/jobs/missing/cancel").status_code == 404
    now = time.time()
    with quant.db.connect() as db:
        db.executemany(
            "INSERT INTO job_runs(id,kind,status,created_at,updated_at) VALUES (?,'test',?,?,?)",
            [
                ("old", "FAILED", now - 90000, now - 90000),
                ("recent", "FAILED", now, now),
                ("done", "COMPLETED", now, now),
            ],
        )
        db.execute(
            "INSERT INTO job_runs(id,kind,status,done,total,created_at,updated_at) "
            "VALUES ('legacy_done','test','DONE',1,2,?,?)",
            (now - 100.0, now - 87.5),
        )
    summary = client.get(f"/api/v1/projects/{pid}/activity").json()["summary"]
    assert summary["completed_24h"] == 2
    assert summary["failed_24h"] == 1
    assert summary["active_quant_jobs"] == 0
    legacy = client.get("/api/v1/jobs/legacy_done").json()
    assert legacy["percent"] == 100.0
    assert legacy["elapsed_ms"] == 12500
    assert legacy["finished_at"] == pytest.approx(now - 87.5)


def test_activity_without_embedded_quant(settings):
    def offline(request):
        raise AssertionError("Activity must not call BRAIN")

    with TestClient(create_app(settings, transport=httpx.MockTransport(offline))) as client:
        pid = client.app.state.workspace.create_project("Offline")["id"]
        activity = client.get(f"/api/v1/projects/{pid}/activity").json()
        assert activity["quant_jobs"] == activity["master_runs"] == []
        assert not any(activity["summary"].values())
        assert client.get("/api/v1/jobs/missing").status_code == 404
        assert client.post("/api/v1/jobs/missing/cancel").status_code == 404


@pytest.mark.parametrize("super_run", [False, True])
def test_unlimited_chain_and_terminal_replays(client, mission, super_run):
    state, base, turns = mission
    pid = base["project_id"]
    url = f"/api/v1/projects/{pid}/missions"
    blueprint = "super_alpha_combo" if super_run else "regular_evolve"
    launch = {"blueprint_id": blueprint, "auto_start": False, "send_cap": None, "max_cycles": None}
    for field, bad in (("send_cap", -1), ("send_cap", False), ("send_cap", 1.5), ("max_cycles", 0)):
        assert client.post(url, json={**launch, field: bad}).status_code == 422
    m = client.post(url, json=launch).json()["mission"]
    assert m["send_cap"] is None and m["max_cycles"] is None
    kind = "super" if super_run else "master"
    run = {"run_id": "run", "project_ref": pid, "count": 1}
    jobs = []
    for n in range(18):
        response = {**run, "job_id": f"job-{n}"}
        row = {"project_id": pid, "thread_id": m["thread_id"], "status": "approved",
               "kind": f"{kind}_proposal", "id": f"pw-{n}", "title": "Run"}
        state.missions.on_pending_resolved(row, {"action": "resume", "response": response})
        assert turns.empty()
        job = {"id": response["job_id"], "kind": "master-super-run" if super_run else "master-regular-run",
               "status": "COMPLETED", "result_json": json.dumps({**run, "round_no": n + 1})}
        jobs.append(job)
        state.missions.on_job_completed(job)
        tid, prompt = turns.get(timeout=3)
        assert tid == m["thread_id"] and f"ace_lab_{kind}_propose_resume" in prompt
    # Replay after the first entries roll off the log, without a round number or in-memory state.
    restarted = MissionService(state.repo, state.workspace, state.supervisor, state.events)
    for job in reversed(jobs):
        restarted.on_job_completed({**job, "result_json": json.dumps(run)})
    restarted.on_pending_resolved(row, {"action": "resume", "response": {**run, "job_id": "job-0"}})
    current = restarted._find(pid, m["id"])
    assert len(current["orchestrator_log"]) == 30 and "active_job_id" not in current
    assert current["cycle"] == 19 and not current["paused"] and turns.empty()


@pytest.mark.parametrize(("kind", "status", "error"), [
    ("master-regular-run", "COMPLETED", "WAITING_AUTH"),
    ("master-super-run", "FAILED", "SessionExpired"),
    ("master-super-run", "FAILED", "HTTP_429"),
    ("master-regular-run", "COMPLETED", "HTTP_429"),
])
def test_pause_then_resume_after_recovery(client, mission, kind, status, error):
    state, base, turns = mission
    pid = base["project_id"]
    super_run = kind == "master-super-run"
    blueprint = "super_alpha_combo" if super_run else "regular_evolve"
    m = state.missions.launch_mission(
        pid, blueprint_id=blueprint, auto_start=False, send_cap=None, max_cycles=None,
    )["mission"]
    url = f"/api/v1/projects/{pid}/missions/{m['id']}"
    row = {"project_id": pid, "thread_id": m["thread_id"], "status": "approved",
           "kind": "super_proposal" if super_run else "master_proposal", "id": "pw", "title": "Run"}
    meta = {"run_id": "run", "project_ref": pid}
    state.missions.on_pending_resolved(row, {"action": "start", "response": {**meta, "job_id": "first"}})
    failure = {"id": "first", "kind": kind, "status": status, "error": error,
               "checkpoint_json": json.dumps({"meta": meta}),
               "result_json": json.dumps({"final_state": error} if status == "COMPLETED" else {})}
    state.missions.on_job_completed(failure)
    current = state.missions._find(pid, m["id"])
    assert current["paused"] and current["cycle"] == 1 and turns.empty()
    state.auto_approve.set_kill_switch(pid, True, state.missions)
    assert client.patch(url + "/orchestration", json={"paused": False}).status_code >= 400
    assert client.post(url + "/continue", json={}).status_code >= 400
    state.auto_approve.set_kill_switch(pid, False, state.missions)
    resumed = client.patch(url + "/orchestration", json={"paused": False}).json()["mission"]
    assert not resumed["paused"] and resumed["max_cycles"] is None
    state.missions.on_pending_resolved(
        {**row, "id": "next"}, {"action": "resume", "response": {**meta, "job_id": "second"}}
    )
    state.missions.on_job_completed({"id": "second", "kind": kind, "status": "COMPLETED",
                                     "result_json": json.dumps({**meta, "count": 1})})
    assert turns.get(timeout=3)[0] == m["thread_id"]
    state.missions.on_job_completed(failure)
    current = state.missions._find(pid, m["id"])
    assert not current["paused"] and current["cycle"] == 2 and turns.empty()


def test_explicit_null_and_large_mission_limits(client, mission):
    state, base, _ = mission
    assert base["send_cap"] == 100
    url = f"/api/v1/projects/{base['project_id']}/missions"
    body = {"blueprint_id": "regular_evolve", "auto_start": False, "send_cap": 6001, "max_cycles": 51}
    m = client.post(url, json=body).json()["mission"]
    assert m["send_cap"] == 6001 and m["max_cycles"] == 51
    updated = client.patch(f"{url}/{m['id']}/orchestration", json={"max_cycles": None}).json()["mission"]
    assert updated["max_cycles"] is None
    assert state.missions._find(base["project_id"], m["id"])["max_cycles"] is None
