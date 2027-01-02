"""Loopback API factory and lifecycle hooks."""

import asyncio
import inspect
import logging
import os
from contextlib import asynccontextmanager, suppress
from http import HTTPStatus
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.datastructures import State
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles

from .. import __version__
from ..bridge.katyusha import KatyushaBridge
from ..bridge.master_regular import MasterRegularBridge
from ..bridge.master_super import MasterSuperBridge
from ..bridge.studio_context import StudioContextService
from ..bridge.submission_hub import SubmissionHubBridge
from ..bridge.webview import WebViewBridge
from ..config import LAB_ROOT, Settings
from ..dashboards.parser import DashboardService
from ..dashboards.watches import WatchService
from ..db.repository import LabRepository, new_id
from ..governance.auto_approve import AutoApproveService
from ..governance.gates import GateService
from ..governance.pending import PendingWriteService
from ..governance.permissions import PermissionService
from ..notifications import TelegramNotifier
from ..orchestrator.missions import MissionService
from ..orchestrator.models import ModelCatalogService
from ..orchestrator.personas import PersonaService
from ..orchestrator.routing import RoutingService
from ..orchestrator.skills import SkillService
from ..orchestrator.split import SplitOrchestrator
from ..orchestrator.supervisor import AgentSupervisor
from ..quant.router import QuantEngine
from ..redaction import redact_text
from ..workspace.checkpoints import CheckpointManager
from ..workspace.exporter import ProjectExporter
from ..workspace.manager import WorkspaceManager
from .events import EventHub
from .routes import (
    governance,
    mcp_http,
    missions,
    overview,
    projects,
    studio_proxy,
    system,
    threads,
    ui_context,
    webview,
)


async def _watch_loop(app: FastAPI) -> None:
    """An optional app.state.watches service supplies a zero-argument tick()."""
    while True:
        await asyncio.sleep(app.state.settings.watch_tick_seconds)
        try:
            tick = app.state.watches.tick
            if inspect.iscoroutinefunction(tick):
                await tick()
            else:
                await asyncio.to_thread(tick)
        except Exception:  # noqa: BLE001 - keep later ticks running without logging private data
            logging.getLogger(__name__).warning("Watch tick failed")


@asynccontextmanager
async def _lifespan(app: FastAPI):
    task = None
    warm_task = None
    if app.state.settings.watch_tick_seconds > 0 and hasattr(app.state, "watches"):
        task = asyncio.create_task(_watch_loop(app))
    quant = getattr(app.state, "quant", None)
    app.state.telegram.start()
    if quant is not None and not os.getenv("PYTEST_CURRENT_TEST"):

        async def _warm() -> None:
            try:
                await asyncio.to_thread(quant.warm_on_startup)
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).debug("Quant warm_on_startup failed: %s", exc)

        warm_task = asyncio.create_task(_warm())
    try:
        yield
    finally:
        if warm_task is not None:
            warm_task.cancel()
            with suppress(asyncio.CancelledError):
                await warm_task
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await asyncio.to_thread(app.state.telegram.stop)
        if quant is not None:
            quant.close()


def _error(
    status: int, code: str, message: str, hint: str | None = None, headers: dict | None = None
) -> JSONResponse:
    error = {
        "code": redact_text(code),
        "message": redact_text(message),
        "hint": redact_text(hint) if hint else None,
    }
    return JSONResponse({"error": error, "trace_id": new_id()}, status_code=status, headers=headers)


class _SPA(StaticFiles):
    async def get_response(self, path, scope):
        # StaticFiles normalizes URL paths with the host OS separator.
        if Path(path).parts[:1] in {("api",), ("ws",)}:
            raise HTTPException(404)
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or "." in Path(path).name:
                raise
            return await super().get_response("index.html", scope)


def build_services(settings: Settings, *, relay: bool = False, transport=None) -> State:
    state = State()
    state.settings = settings
    state.repo = LabRepository(settings.db_path)
    state.events = EventHub(state.repo if relay else None)
    explicit_external = bool(os.getenv("ACE_LAB_EXTERNAL_QUANT_URL")) or (
        settings.katyusha_url.rstrip("/") != "http://127.0.0.1:8766"
    )
    use_embedded = transport is None and not explicit_external
    if use_embedded:
        state.quant = QuantEngine(settings)
        sync_t = state.quant.sync_transport()
        async_t = state.quant.async_transport()
        state.katyusha_status = "embedded"
    else:
        state.quant = None
        sync_t = transport
        async_t = transport
        state.katyusha_status = "external" if explicit_external else "mock"
    state.quant_sync_transport = sync_t
    state.studio_proxy_transport = async_t
    state.studio = StudioContextService(settings, state.repo, state.events, transport=sync_t)
    state.checkpoints = CheckpointManager(settings, state.repo)
    state.workspace = WorkspaceManager(settings, state.repo, state.checkpoints)
    state.exporter = ProjectExporter(state.workspace)
    state.watches = WatchService(state.workspace, state.events)
    state.dashboards = DashboardService(state.watches)
    state.routing = RoutingService(settings)
    state.models = ModelCatalogService(state.routing, state.repo, settings)
    state.webview = WebViewBridge(settings)
    state.personas = PersonaService(settings)
    state.skills = SkillService(state.workspace)
    state.permissions = PermissionService(settings, state.repo)
    state.gates = GateService(state.repo, state.events, token=settings.katyusha_token)
    # The local Ops Center mounts its stateless dispatcher under /mcp/rpc.
    state.bridge = KatyushaBridge(
        settings,
        transport=sync_t,
        endpoint=os.getenv("ACE_LAB_KATYUSHA_ENDPOINT", "/api/ops-center/mcp/rpc"),
    )
    state.master_regular = MasterRegularBridge(settings, transport=sync_t)
    state.master_super = MasterSuperBridge(settings, transport=sync_t)
    state.submission_hub = SubmissionHubBridge(settings, transport=sync_t)
    state.auto_approve = AutoApproveService(
        state.repo, state.workspace, state.events, quant=state.quant
    )
    if state.quant is not None:
        state.quant.db.auto_approve = state.auto_approve
    state.pending = PendingWriteService(
        state.workspace,
        state.events,
        bridge=state.bridge,
        master_regular=state.master_regular,
        master_super=state.master_super,
        submission_hub=state.submission_hub,
        auto_approve=state.auto_approve,
    )
    state.supervisor = AgentSupervisor(
        state.workspace,
        state.routing,
        state.personas,
        state.events,
        state.permissions.evaluator,
        skills=state.skills,
        auto_approve=state.auto_approve,
    )
    state.splits = SplitOrchestrator(state.supervisor)
    state.missions = MissionService(
        state.repo, state.workspace, state.supervisor, state.events, receipt=state.pending.receipt
    )
    state.pending.on_resolved = state.missions.on_pending_resolved
    state.telegram = TelegramNotifier(settings, state.repo, state.quant.brain if state.quant else None)
    if state.quant is not None:
        state.quant.telegram_status = state.telegram.status_summary
        state.quant.brain.auth_event_hook = state.telegram.on_auth_event

        def publish_job(job: dict) -> None:
            fields = ("id", "kind", "status", "done", "total", "percent")
            state.events.publish_sync("job.updated", {key: job[key] for key in fields})
            try:
                state.telegram.on_job_updated(job)
            except Exception:  # noqa: BLE001 - isolate observers from jobs and missions
                logging.getLogger(__name__).warning("Job notification failed")
            if str(job.get("status") or "").upper() in {"COMPLETED", "FAILED", "CANCELLED"}:
                try:
                    state.missions.on_job_completed(job, auto_approve=state.auto_approve)
                except Exception:  # noqa: BLE001 - isolate mission observers from job updates
                    logging.getLogger(__name__).warning("Mission update failed for job %s", job["id"])

        state.quant.jobs.on_update = publish_job
    return state


def create_app(settings: Settings | None = None, *, transport=None) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="ACE Lab", version=__version__, lifespan=_lifespan)
    app.state = build_services(settings, transport=transport)
    if transport is not None:
        app.state.studio_proxy_transport = transport
        app.state.quant_sync_transport = transport
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5188", "http://127.0.0.1:5188"],
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
        code = HTTPStatus(exc.status_code).name.lower()
        return _error(
            exc.status_code,
            detail.get("code", code),
            detail.get("message", code),
            detail.get("hint"),
            exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return _error(422, "validation_error", "Invalid request", "Check the request fields")

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception):
        return _error(500, "internal_error", "Internal server error")

    app.include_router(system.router)
    app.include_router(mcp_http.router)
    app.include_router(webview.router)
    app.include_router(studio_proxy.router)
    app.include_router(projects.router)
    app.include_router(overview.router)
    app.include_router(missions.router)
    app.include_router(threads.router)
    app.include_router(governance.router)
    app.include_router(ui_context.router)
    app.add_api_websocket_route("/ws/events", app.state.events.serve)
    dist = LAB_ROOT / "frontend" / "dist"
    if (dist / "index.html").is_file():
        app.mount("/", _SPA(directory=dist, html=True), name="frontend")
    return app
