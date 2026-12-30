"""Exercise the Studio gateway and scoped tools without a live quant engine."""

import json
import re
from datetime import datetime, timedelta

import httpx
import pytest
from ace_lab.mcp_server.server import dispatch_tool


def test_proxy_methods_headers_and_query(client, monkeypatch):
    monkeypatch.setenv("ACE_LAB_KATYUSHA_TOKEN", "engine-private")
    monkeypatch.setenv("ACE_LAB_WEBVIEW_RPC_TOKEN", "desktop-private")
    headers = {
        "Authorization": "Bearer other",
        "Cookie": "sid=123",
        "ACE_LAB_KATYUSHA_TOKEN": "other",
        "ACE_LAB_WEBVIEW_RPC_TOKEN": "other",
        "X-Custom": "engine-private",
        "X-Rpc": "prefix desktop-private",
        "Connection": "X-Hop",
        "X-Hop": "private",
        "X-Trace": "ok",
    }
    methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
    seen = []

    def handle(req):
        seen.append(req.method)
        assert req.url.raw_path == b"/api/catalog/fields?q=a%2Bb&q=c+d&empty="
        assert req.content == b"payload" and req.headers["x-trace"] == "ok"
        assert req.headers["host"] == "127.0.0.1:8766"
        assert (
            not {k.lower() for k in headers if k not in ("Connection", "X-Trace")}
            & req.headers.keys()
        )
        return httpx.Response(201, content=b"ok", headers={"Content-Type": "text/custom"})

    client.app.state.studio_proxy_transport = httpx.MockTransport(handle)
    for method in methods:
        r = client.request(
            method,
            "/api/studio/catalog/fields?q=a%2Bb&q=c+d&empty=",
            headers=headers,
            content=b"payload",
        )
        assert (r.status_code, r.content, r.headers["content-type"]) == (201, b"ok", "text/custom")
    assert seen == methods


def test_proxy_boundaries(client):
    client.app.state.studio_proxy_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"path": req.url.path})
    )
    for path in ("x..y", "%2e%2e/x", "%252e%252e/x", "x\\y", "x%5Cy", "%00", "/x", "%2Fx"):
        r = client.get("/api/studio/" + path)
        assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_path"
    for path in ("ops-center/mcp/rpc", "OPS-CENTER/mcp/RpC/x", "ops-center/%6dcp//rpc"):
        r = client.get("/api/studio/" + path)
        assert r.status_code == 403 and r.json()["error"]["code"] == "proxy_forbidden"
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        for path in ("submission-hub/a/resubmit", "alphas/abc/SUBMIT/x", "%73ubmit", "x/submit/"):
            r = client.request(method, "/api/studio/" + path)
            assert r.status_code == 403 and r.json()["error"]["code"] == "zero_auto_submit"
    assert client.get("/api/studio/alphas/a/submit").status_code == 200
    assert client.post("/api/studio/submission-hub/preview").status_code == 200


def test_final_actions_never_forward(client, caplog):
    seen = []

    def capture(request):
        seen.append(request.method)
        return httpx.Response(200)

    client.app.state.studio_proxy_transport = httpx.MockTransport(capture)
    review = "submission-hub/review/batch-1"
    paths = [review + suffix for suffix in ("/confirm", "%2fconfirm", "/confirm/",
                                           "//CONFIRM", "/./confirm/extra", "%252f%2563onfirm")]
    paths.append("SubMission-Hub//ReView/batch-1/ConFiRm?q=private-proof")
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        for path in paths + (["alphas/a/%2573ubmit"] if method != "GET" else []):
            response = client.request(method, "/api/studio/" + path)
            assert response.status_code == 403
            assert response.json()["error"] == {
                "code": "zero_auto_submit",
                "message": "Alpha submission is unavailable through Studio.",
            }
    for target in (review + "/confirm", "alphas/a/submit"):
        response = client.get("/api/studio/" + target, headers={"X-HTTP-Method-Override": "POST"})
        assert response.status_code == 403 and response.json()["error"]["code"] == "zero_auto_submit"
    assert seen == []
    assert "private-proof" not in caplog.text and "batch-1" not in caplog.text


def test_indirect_confirmation_selectors(client):
    for selector in ({"confirmReviewBatch": True}, {"nested": ["review/batch-1/%2563onfirm"]},
                     {"batch_id": "1", "confirm": True}, {"path": "alphas/a/%2573ubmit"}):
        assert client.app.state.permissions.evaluator(
            "ace_lab_propose_bridge_action", "propose", {"action": "stage_draft", "params": selector}
        ) == ("deny", "zero_auto_submit")


def test_proxy_stream_and_errors(client, monkeypatch):
    monkeypatch.setenv("ACE_LAB_WEBVIEW_RPC_TOKEN", "desktop-private")
    closed = []

    class Events(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"data: one\n\n"
            yield b"data: two\n\n"

        async def aclose(self):
            closed.append(True)

    def handle(req):
        match req.url.path:
            case "/api/events":
                return httpx.Response(
                    200, stream=Events(), headers={"Content-Type": "text/event-stream"}
                )
            case "/api/session":
                return httpx.Response(401, json={"detail": "SESSION_REQUIRED"})
            case "/api/error":
                return httpx.Response(502, json={"detail": "desktop-private"})
            case "/api/timeout":
                raise httpx.ReadTimeout("desktop-private")
            case _:
                raise httpx.ConnectError("desktop-private")

    client.app.state.studio_proxy_transport = httpx.MockTransport(handle)
    with client.stream("GET", "/api/studio/events") as r:
        assert r.headers["content-type"] == "text/event-stream"
        assert list(r.iter_lines()) == ["data: one", "", "data: two", ""]
    assert closed
    r = client.get("/api/studio/session")
    assert r.status_code == 401 and r.json() == {"detail": "SESSION_REQUIRED"}
    assert "desktop-private" not in client.get("/api/studio/error").json()["detail"]
    for path in ("offline", "timeout"):
        r = client.get("/api/studio/" + path)
        assert r.status_code == 503 and r.json()["error"]["code"] == "studio_offline"
        assert r.json()["trace_id"] and "desktop-private" not in r.text


@pytest.fixture
def project(client, monkeypatch):
    state = client.app.state
    pid = state.workspace.create_project("Studio")["id"]
    tid = state.repo.create_thread(pid, "mock-acp", "Lead")["id"]
    monkeypatch.setenv("ACE_LAB_PROJECT_ID", pid)
    monkeypatch.setenv("ACE_LAB_THREAD_ID", tid)
    return pid


def test_context(client, project):
    url = f"/api/v1/projects/{project}/studio-context"
    assert client.get(url.replace(project, "missing")).status_code == 404
    assert client.put(url.replace(project, "missing"), json={}).status_code == 404
    defaults = client.get(url).json()
    assert defaults["region"] == "USA" and defaults["draft_expressions"] == []
    with client.websocket_connect("/ws/events") as ws:
        response = client.put(
            url,
            json={"region": "EUR", "delay": 0, "draft_expressions": [{"expression": " rank(x) "}]},
        )
        assert response.status_code == 200
        saved = response.json()
        event = ws.receive_json()
        assert event["event"] == "studio.context" and event["project_id"] == project
        assert saved == event["data"] == client.app.state.repo.kv_get("studio.context." + project)
    draft = saved["draft_expressions"][0]
    assert draft["expression"] == "rank(x)" and re.fullmatch("[a-f0-9]{12}", draft["id"])
    assert draft["source"] == "user" and draft["validation_status"] == "unvalidated"
    assert datetime.fromisoformat(draft["created_at"]).utcoffset() == timedelta(0)
    for bad in (
        {"region": "usa"},
        {"delay": 6},
        {"decay": -1},
        {"truncation": 1.01},
        {"selected_datasets": ["a"] * 101},
        {"selected_fields": ["x" * 129]},
        {"draft_expressions": [{"expression": " "}]},
        {"active_run_id": ""},
        {"draft_expressions": [{"expression": "x", "created_at": "yesterday"}]},
    ):
        assert client.put(url, json=bad).status_code == 422
    assert client.get(url).json() == saved


def test_staging_and_permissions(client, project, monkeypatch):
    state = client.app.state

    def stage(expressions, **kwargs):
        return dispatch_tool(
            "ace_lab_studio_stage_expressions", {"expressions": expressions, **kwargs}, state=state
        )

    with client.websocket_connect("/ws/events") as ws:
        result = stage(
            ["a", " a ", {"expression": "b", "hypothesis": "specific"}], hypothesis="base"
        )
        assert result["added"] == 2 and ws.receive_json()["data"] == result["context"]
    drafts = result["context"]["draft_expressions"]
    assert [d["hypothesis"] for d in drafts] == ["base", "specific"]
    assert all(d["source"] == "agent" for d in drafts)
    assert stage(["b"])["added"] == 0
    assert stage(["c"], replace=True)["added"] == 1
    for bad in ([], ["x"] * 51, [" "], [{"expression": "a", "source": "user"}]):
        assert stage(bad)["error"]["code"] == "invalid_arguments"
    for bad in (
        [{"expression": "x", "autoSubmit": True}],
        ["SuB_mit"],
        [{"expression": "a", "hypothesis": "submit"}],
    ):
        assert stage(bad)["error"]["code"] == "zero_auto_submit"
    assert state.permissions.evaluator("ace_lab_studio_stage_expressions", "read", {})[0] == "deny"
    critic = state.repo.create_thread(project, "mock-acp", "Critic", persona_id="critic")
    monkeypatch.setenv("ACE_LAB_THREAD_ID", critic["id"])
    assert stage(["x"])["error"]["code"] == "access_denied"
    context = dispatch_tool("ace_lab_studio_context", {}, state=state)["context"]
    assert [d["expression"] for d in context["draft_expressions"]] == ["c"]
    state.studio.stage_expressions(project, [str(i) for i in range(199)])
    with pytest.raises(ValueError):
        state.studio.stage_expressions(project, ["overflow"])
    assert len(state.studio.get_context(project)["draft_expressions"]) == 200


def test_studio_reads(client, project, monkeypatch):
    state = client.app.state
    monkeypatch.setenv("ACE_LAB_KATYUSHA_TOKEN", "engine-private")
    monkeypatch.setenv("ACE_LAB_WEBVIEW_RPC_TOKEN", "desktop-private")
    scope = {"region": "EUR", "delay": 0, "universe": "TOP500"}
    queries = {k: str(v) for k, v in scope.items()}
    row = {"region": "EUR", "passed": True, "sharpe": 1.5}
    paths = []

    def handle(req):
        paths.append(req.url.path)
        assert "authorization" not in req.headers and "private" not in str(req.headers)
        params = dict(req.url.params)
        assert req.method == ("POST" if req.url.path == "/api/generate/validate" else "GET")
        match req.url.path:
            case "/api/catalog/datasets":
                assert params == queries | {"category": "news", "search": "x"}
                body = {"datasets": ["a", "b"], "count": 2, "source": "local"}
            case "/api/catalog/fields":
                assert params == queries | {
                    "dataset_ids": "a",
                    "data_type": "VECTOR",
                    "limit": "50",
                }
                body = {"fields": [{"id": "x"}], "count": 1, "source": "local"}
            case "/api/generate/validate":
                assert json.loads(req.content) == {"expressions": ["rank(x)"]} and not params
                body = {"results": [{"ok": False, "issues": [{"code": "bad_field"}]}]}
            case "/api/analytics/results":
                assert params == {"limit": "50"}
                body = {
                    "results": [
                        row,
                        row | {"region": "USA"},
                        row | {"passed": False},
                        row | {"sharpe": None},
                        row | {"sharpe": 0.9},
                    ]
                }
            case "/api/analytics/summary":
                body = {"count": 5}
            case "/api/experiments/control/runs":
                body = {"runs": ["r1"]}
            case "/api/experiments/control/r1/triage":
                body = {"blocked": 1}
            case _:
                pytest.fail(str(req.url))
        return httpx.Response(200, json=body)

    state.studio.transport = httpx.MockTransport(handle)

    def call(tool, **args):
        data = dispatch_tool("ace_lab_studio_" + tool, args, state=state)
        assert data["brain_calls"] == 0
        return data

    datasets = call("datasets", **scope, category="news", search="x", limit=1)
    assert datasets == {"items": ["a"], "total": 2, "source": "local", "brain_calls": 0}
    assert call("fields", **scope, dataset_id="a", field_type="VECTOR")["items"] == [{"id": "x"}]
    validation = call("validate_expr", expression="rank(x)", **scope)
    assert validation == {"valid": False, "diagnostics": [{"code": "bad_field"}], "brain_calls": 0}
    results = call("results", region="EUR", status="passed", min_sharpe=1)
    assert results["items"] == [row] and results["summary"] == {"count": 5}
    assert call("triage")["runs"] == ["r1"]
    assert call("triage", run_id="r1")["triage"] == {"blocked": 1}
    before = len(paths)
    for run_id in ("../x", "a/b", "r" * 129):
        error = dispatch_tool("ace_lab_studio_triage", {"run_id": run_id}, state=state)
        assert error["error"]["code"] == "invalid_arguments"
    assert len(paths) == before


def test_studio_read_errors(client, monkeypatch):
    studio = client.app.state.studio
    monkeypatch.setenv("ACE_LAB_WEBVIEW_RPC_TOKEN", "private-rpc")

    def handle(req):
        assert "private-rpc" not in str(req.url) and b"private-rpc" not in req.content
        if req.url.path == "/api/catalog/datasets":
            return httpx.Response(401, json={"detail": "private-rpc"})
        if req.url.path == "/api/catalog/fields":
            raise httpx.ReadTimeout("private-rpc")
        raise httpx.ConnectError("private-rpc")

    studio.transport = httpx.MockTransport(handle)
    for result, code in (
        (studio.list_datasets(), "session_required"),
        (studio.list_fields(), "studio_timeout"),
        (studio.list_results(), "studio_offline"),
        (studio.validate_expr("private-rpc"), "secret_forbidden"),
    ):
        assert result["isError"] and result["error"]["code"] == code
        assert result["brain_calls"] == 0 and "private-rpc" not in str(result)
