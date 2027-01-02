"""In-process FastAPI sub-app assembling all standalone ACE Lab Quant Engine services."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..config import Settings
from .alpha_store import LEGACY_OWNER, AlphaStore
from .brain import BrainClient, SessionExpired
from .catalog import CatalogService
from .db import QuantDB
from .guards import GuardsOpsService
from .jobs import JobRunner
from .master_regular import MasterRegularService
from .master_super import MasterSuperService
from .rankings import RankingsService
from .simulate import SimulationService
from .submission_hub import SubmissionHubService


class LocalCorrReq(BaseModel):
    alpha_ids: list[str]
    threshold: float = 0.7


class _SyncASGITransport(httpx.BaseTransport):
    """Safely execute ASGI requests synchronously even when called inside an active event loop."""

    def __init__(self, app: FastAPI):
        self._app = app
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="quant-asgi")

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def _send() -> tuple[int, list[tuple[str, str]], bytes]:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self._app),
                base_url="http://quant.local",
            ) as client:
                resp = await client.request(
                    request.method,
                    request.url,
                    headers=request.headers,
                    content=request.content,
                )
                body = await resp.aread()
                headers = [
                    (k, v)
                    for k, v in resp.headers.raw
                    if k.lower() not in (b"content-length", b"transfer-encoding", b"content-encoding")
                ]
                return resp.status_code, [(k.decode("latin-1"), v.decode("latin-1")) for k, v in headers], body

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            status, headers, body = asyncio.run(_send())
        else:
            status, headers, body = self._pool.submit(copy_context().run, asyncio.run, _send()).result()
        return httpx.Response(status_code=status, headers=headers, content=body, request=request)

    def close(self) -> None:
        self._pool.shutdown(wait=False)


class QuantEngine:
    def __init__(self, settings: Settings, *, brain_transport: httpx.BaseTransport | None = None,
                 telegram_status: Callable[[], bool | dict] | None = None):
        self.settings = settings
        self.telegram_status = telegram_status
        self.db = QuantDB(settings.home / "data" / "quant.db")
        self.jobs = JobRunner(self.db)
        self.catalog = CatalogService(self.db, None)
        self.hub = SubmissionHubService(self.db, None, self.catalog)
        self.brain = BrainClient(settings, transport=brain_transport, submission_hub=self.hub)
        self.catalog.brain = self.brain
        self.hub.brain = self.brain
        self.rankings = RankingsService(self.db, self.catalog)
        self.sim = SimulationService(self.db, self.brain, self.jobs, self.catalog, self.rankings)
        self.master_regular = MasterRegularService(
            self.db, self.brain, self.catalog, jobs=self.jobs, sim=self.sim
        )
        self.master_super = MasterSuperService(
            self.db, self.brain, self.catalog, jobs=self.jobs, sim=self.sim
        )
        self.guards = GuardsOpsService(self.db, self.catalog, self.rankings, self.hub, self.jobs)
        self.app = self._build_app()
        self._sync_transport = _SyncASGITransport(self.app)
        self._async_transport = httpx.ASGITransport(app=self.app)

    def sync_transport(self) -> httpx.BaseTransport:
        return self._sync_transport

    def async_transport(self) -> httpx.AsyncBaseTransport:
        return self._async_transport

    def warm_on_startup(self) -> None:
        self.brain.session_status(passive=False)

    def close(self) -> None:
        self.jobs.close()
        self.brain.close()
        self._sync_transport.close()

    def _owner(self) -> str | None:
        ident = self.brain.verified_identity()
        return str(ident.get("account")) if ident and ident.get("account") else None

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="ACE Lab Embedded Quant Engine", version="1.0.0")

        @app.exception_handler(KeyError)
        async def _not_found(_req: Request, exc: KeyError):
            return JSONResponse({"error": {"code": "NOT_FOUND", "message": str(exc)}}, status_code=404)

        @app.exception_handler(ValueError)
        async def _bad_req(_req: Request, exc: ValueError):
            return JSONResponse({"error": {"code": "INVALID_REQUEST", "message": str(exc)}}, status_code=400)

        @app.exception_handler(PermissionError)
        async def _forbidden(_req: Request, exc: PermissionError):
            code = str(exc) or "FORBIDDEN"
            status = 401 if code == "WAITING_AUTH" else 409 if code == "POOL_CHANGED" else 403
            return JSONResponse({"error": {"code": code, "message": code}}, status_code=status)

        @app.exception_handler(SessionExpired)
        async def _expired(_req: Request, exc: SessionExpired):
            return JSONResponse({"error": {"code": "SESSION_REQUIRED", "message": str(exc)}}, status_code=401)

        r = APIRouter(prefix="/api")

        @r.get("/healthz")
        def healthz():
            return {"ok": True, "engine": "embedded", "version": "1.0.0"}

        @r.get("/meta/info")
        def meta_info():
            return {"ok": True, "engine": "embedded", "version": "1.0.0", "standalone": True}

        @r.get("/meta/capabilities")
        def capabilities():
            telegram = self.telegram_status() if self.telegram_status else False
            if isinstance(telegram, dict):
                telegram = telegram.get("effective_enabled", False)
            return {
                "memetic_enabled": False,
                "evolution_live_enabled": True,
                "adaptive_search_enabled": True,
                "campaign_live_enabled": True,
                "campaign_admission_enabled": True,
                "telegram_enabled": bool(telegram),
                "campaign_service_configured": True,
                "active_jobs": sum(
                    1 for j in self.jobs.list(100)
                    if str(j.get("status") or "").upper() in {"QUEUED", "RUNNING"}
                ),
                "version": "1.0.0",
                "engine": "embedded",
            }

        @r.get("/meta/jobs")
        def meta_jobs(limit: int = 50):
            return {"jobs": self.jobs.list(limit)}

        @r.get("/session/status")
        def session_status(passive: bool = True):
            return self.brain.session_status(passive=passive)

        @r.get("/settings/login/status")
        def login_status():
            return self.brain.login_status()

        @r.post("/settings/login/begin")
        async def login_begin(request: Request):
            body = await request.json() if await request.body() else {}
            return self.brain.begin_login(
                body.get("email"), body.get("password"), remember=bool(body.get("remember", True))
            )

        @r.post("/settings/login/complete")
        async def login_complete(request: Request):
            body = await request.json() if await request.body() else {}
            return self.brain.complete_login(body.get("ticket_id") or body.get("auth_id"))

        @r.post("/settings/login/signout")
        async def login_signout(request: Request):
            body = await request.json() if await request.body() else {}
            return self.brain.sign_out(forget_credentials=body.get("forget_credentials") is True)

        @r.post("/settings/login/forget")
        def login_forget():
            return self.brain.forget_credentials()

        @r.get("/data/options")
        def data_options(refresh: bool = False):
            return self.brain.get_options(refresh=refresh)

        @r.get("/catalog/health")
        def catalog_health():
            return self.catalog.health()

        @r.get("/catalog/datasets")
        def catalog_datasets(
            region: str | None = None, delay: int | None = None, universe: str | None = None,
            instrument: str = "EQUITY", category: str | None = None, search: str | None = None,
            limit: int = 100, offset: int = 0,
        ):
            return self.catalog.list_datasets(region, delay, universe, instrument, category, search, limit, offset)

        @r.get("/catalog/fields")
        def catalog_fields(
            dataset_ids: str | None = None, field_ids: str | None = None,
            region: str | None = None, delay: int | None = None, universe: str | None = None,
            instrument: str = "EQUITY", data_type: str | None = None, search: str | None = None,
            limit: int = 100, offset: int = 0,
        ):
            ds = [x for x in dataset_ids.split(",") if x] if dataset_ids else None
            fs = [x for x in field_ids.split(",") if x] if field_ids else None
            return self.catalog.list_fields(ds, fs, region, delay, universe, instrument, data_type, search, limit, offset)

        @r.get("/operators/list")
        @r.get("/generate/operators")
        def operators_list(scope: str = "REGULAR"):
            return self.catalog.list_operators(scope)

        @r.post("/generate/validate")
        async def generate_validate(request: Request):
            body = await request.json()
            return self.catalog.validate_expressions(
                body.get("expressions") or [],
                fields=body.get("fields"),
                multi_field=bool(body.get("multi_field", True)),
            )

        @r.post("/generate/budget")
        async def generate_budget(request: Request):
            body = await request.json()
            return self.catalog.expression_budget(
                str(body.get("expression") or ""),
                region=body.get("region"),
                delay=body.get("delay"),
            )

        @r.post("/generate/templates/expand")
        async def generate_expand(request: Request):
            body = await request.json()
            return self.catalog.expand_templates(
                body.get("templates") or [],
                body.get("field_ids") or [],
                body.get("field2_ids"),
                fields=body.get("fields"),
                max_combos=int(body.get("max_combos") or 100),
                sample=int(body.get("sample") or 100),
            )

        @r.get("/generate/templates/saved")
        def templates_list():
            return self.catalog.list_saved_templates()

        @r.post("/generate/templates/saved")
        async def templates_save(request: Request):
            body = await request.json()
            name = str(body.get("name") or "").strip()
            text = str(body.get("template_text") or "").strip()
            if not name or not text:
                raise HTTPException(400, "Name and template_text are required.")
            return self.catalog.save_template(name, text, str(body.get("description") or ""))

        @r.delete("/generate/templates/saved/{template_id}")
        def templates_delete(template_id: int):
            return {"deleted": self.catalog.delete_template(template_id)}

        @r.post("/simulate/quick")
        async def simulate_quick(request: Request):
            body = await request.json()
            return self.sim.quick_simulate(
                body.get("expressions") or [], body.get("settings") or {}, owner=self._owner(),
                allow_duplicates=body.get("allow_duplicates") is True,
                batch_size=body.get("batch_size"), concurrency=body.get("concurrency"),
            )

        @r.post("/simulate/batch")
        async def simulate_batch(request: Request):
            body = await request.json()
            return self.sim.batch_simulate(body, owner=self._owner())

        @r.get("/meta/jobs/{jid}")
        @r.get("/simulate/jobs/{jid}")
        @r.get("/analytics/jobs/{jid}")
        def get_job(jid: str):
            job = self.jobs.get(jid)
            if not job:
                raise HTTPException(404, "no such job")
            return job

        @r.post("/simulate/jobs/{jid}/cancel")
        def cancel_job(jid: str):
            return {"cancelled": self.jobs.cancel(jid)}

        @r.get("/analytics/summary")
        def analytics_summary():
            return self.sim.summary()

        @r.get("/analytics/executive")
        def analytics_executive():
            return self.rankings.executive(owner=self._owner())

        @r.get("/analytics/intelligence")
        def analytics_intel(limit: int = 5000):
            return {"items": [], "limit": limit}

        @r.get("/analytics/results")
        def analytics_results(limit: int = 300):
            return self.sim.list_results(limit, owner=self._owner())

        @r.get("/analytics/rankings")
        def analytics_rankings(
            track: str = "REGULAR", preset: str = "h_margin_turn", region: str | None = None,
            delay: int | None = None, readiness: str | None = None,
            dedupe_clusters: bool = True, include_conflicts: bool = True, limit: int = 100,
        ):
            return self.rankings.rank_passed_alphas(
                owner=self._owner(), track=track, preset=preset, region=region,
                delay=delay, readiness=readiness, dedupe_clusters=dedupe_clusters,
                include_conflicts=include_conflicts, limit=limit,
            )

        @r.get("/analytics/passed")
        def analytics_passed(limit: int = 40):
            return {"alpha_ids": self.sim.passed_alpha_ids(limit, owner=self._owner())}

        @r.get("/analytics/alpha/{alpha_id}/pnl")
        def analytics_pnl(alpha_id: str, refresh: bool = False):
            return self.sim.alpha_pnl(alpha_id, refresh=refresh, owner=self._owner())

        @r.get("/analytics/alphas")
        def analytics_alphas(
            status: str = "", alpha_type: str = "", region: str = "", universe: str = "",
            delay: int | None = None, dataset: str = "", field: str = "", theme: str = "",
            freshness: str = "", check_result: str = "", search: str = "",
            sort_by: str = "updated_at", sort_dir: str = "desc", limit: int = 50, offset: int = 0,
            legacy: bool = False,
        ):
            return AlphaStore(self.db).query(
                LEGACY_OWNER if legacy else self._owner() or "", status=status, alpha_type=alpha_type,
                region=region, universe=universe, delay=delay, dataset=dataset, field=field, theme=theme,
                freshness=freshness, check_result=check_result, search=search, sort_by=sort_by,
                sort_dir=sort_dir, limit=limit, offset=offset)

        @r.get("/analytics/alpha/{alpha_id}/dossier")
        def analytics_dossier(alpha_id: str, legacy: bool = False):
            return self.rankings.alpha_dossier(alpha_id, owner=LEGACY_OWNER if legacy else self._owner() or "")

        @r.patch("/analytics/alpha/{alpha_id}/properties")
        @r.post("/analytics/alpha/{alpha_id}/properties")
        def analytics_alpha_properties(alpha_id: str, body: dict | None = None):
            body = body or {}
            if "tags" in body and not isinstance(body["tags"], list):
                raise HTTPException(status_code=400, detail="tags must be a list")
            try:
                return self.brain.update_alpha_properties(
                    alpha_id, name=body.get("name"), category=body.get("category"),
                    tags=body.get("tags"), regular_description=body.get("regular_description"),
                    selection_description=body.get("selection_description"),
                    combo_description=body.get("combo_description"),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        @r.post("/analytics/local-corr")
        def analytics_local_corr(req: LocalCorrReq):
            return self.rankings.local_pnl_correlation(req.alpha_ids, req.threshold, owner=self._owner())

        @r.post("/analytics/evidence")
        async def analytics_evidence(request: Request):
            body = await request.json()
            ids = body.get("alpha_ids") or []
            thresh = float(body.get("threshold") or 0.7)
            inc_pnl = bool(body.get("include_pnl", False))
            corr_timeout = body.get("corr_timeout")
            corr_timeout = max(10.0, min(900.0, float(corr_timeout if corr_timeout is not None else 360.0)))
            fail_fast = bool(body.get("fail_fast", False))
            skip_checks = bool(body.get("skip_checks", False))
            concurrency = body.get("concurrency")
            concurrency = max(1, min(4, int(concurrency if concurrency is not None else 2)))
            corr_concurrency = body.get("corr_concurrency")
            corr_concurrency = max(1, min(2, int(corr_concurrency if corr_concurrency is not None else 1)))
            return {
                "job_id": self.jobs.submit(
                    "alpha-evidence",
                    lambda p, c: self.sim.evidence_check(
                        ids, thresh, inc_pnl, progress=p, should_cancel=c,
                        concurrency=concurrency, corr_concurrency=corr_concurrency,
                        corr_timeout=corr_timeout, fail_fast=fail_fast, skip_checks=skip_checks,
                    ),
                )
            }

        @r.post("/analytics/prodcorr")
        async def analytics_prodcorr(request: Request):
            body = await request.json()
            ids = body.get("alpha_ids") or []
            thresh = float(body.get("threshold") or 0.7)
            corr_timeout = body.get("corr_timeout")
            corr_timeout = max(
                10.0, min(900.0, float(corr_timeout if corr_timeout is not None else 360.0))
            )
            return {
                "job_id": self.jobs.submit(
                    "prod-corr",
                    lambda p, _c: self.sim.prod_corr_check(
                        ids, thresh, progress=p, should_cancel=_c, corr_timeout=corr_timeout,
                    ),
                )
            }

        @r.post("/analytics/correlation")
        async def analytics_correlation(request: Request):
            body = await request.json()
            return self.rankings.local_pnl_correlation(body.get("alpha_ids") or [], float(body.get("threshold") or 0.7), owner=self._owner())

        @r.get("/my-alphas")
        def my_alphas():
            return self.sim.my_alphas_report()

        @r.post("/my-alphas/sync")
        def my_alphas_sync():
            return {"job_id": self.jobs.submit("my-alphas-sync", lambda p, c: self.sim.sync_submitted_alphas(progress=p, should_cancel=c))}

        @r.post("/my-alphas/sync-incremental")
        def my_alphas_incremental():
            owner = self._owner()
            if not owner:
                raise SessionExpired("BRAIN session required")
            return {"job_id": self.jobs.submit("alpha-incremental", lambda p, c: self.sim.sync_incremental(
                progress=p, should_cancel=c, expected_owner=owner))}

        @r.post("/my-alphas/sync-unsubmitted")
        async def my_alphas_sync_unsub(request: Request):
            body = await request.json() if await request.body() else {}
            return {
                "job_id": self.jobs.submit(
                    "unsubmitted-alphas-sync",
                    lambda p, c: self.sim.sync_unsubmitted_alphas(
                        region=body.get("region"), delay=body.get("delay"),
                        days=int(body.get("days") or 90), limit=int(body.get("limit") or 500),
                        passed_only=bool(body.get("passed_only", True)), progress=p, should_cancel=c,
                    ),
                )
            }

        # ── Master Regular ──
        @r.get("/master-regular/strategies")
        def mr_strategies():
            return self.master_regular.strategies()

        @r.get("/master-regular/runs")
        def mr_runs(state: str | None = None, limit: int = 50, cursor: str | None = None):
            return self.master_regular.list_runs(state=state, limit=limit, cursor=cursor)

        @r.post("/master-regular/runs")
        async def mr_create(request: Request):
            body = await request.json()
            return self.master_regular.create_run(str(body.get("request_id") or ""), body.get("draft") or {})

        @r.get("/master-regular/runs/{run_id}")
        def mr_get(run_id: str):
            return self.master_regular.get_run(run_id)

        @r.get("/master-regular/runs/{run_id}/candidates")
        def mr_candidates(run_id: str, state: str | None = None, scope_id: str | None = None, limit: int = 100):
            return self.master_regular.list_candidates(run_id, state=state, scope_id=scope_id, limit=limit)

        @r.post("/master-regular/runs/{run_id}/candidates")
        async def mr_stage(run_id: str, request: Request):
            return self.master_regular.stage_candidates(run_id, await request.json())

        @r.post("/master-regular/runs/{run_id}/imports")
        async def mr_import(run_id: str, request: Request):
            return self.master_regular.import_history(run_id, await request.json())

        @r.get("/master-regular/runs/{run_id}/evaluations")
        def mr_evals(run_id: str, limit: int = 100):
            return self.master_regular.list_evaluations(run_id, limit=limit)

        @r.get("/master-regular/runs/{run_id}/terms")
        def mr_terms(run_id: str, limit: int = 100):
            return self.master_regular.list_terms(run_id, limit=limit)

        @r.get("/master-regular/runs/{run_id}/lineage")
        def mr_lineage(run_id: str, candidate_id: str | None = None):
            return self.master_regular.list_lineage(run_id, candidate_id)

        @r.get("/master-regular/runs/{run_id}/rounds")
        def mr_rounds(run_id: str):
            return self.master_regular.list_rounds(run_id)

        @r.get("/master-regular/runs/{run_id}/evidence")
        def mr_evidence(run_id: str, limit: int = 100):
            return self.master_regular.list_evidence(run_id, limit=limit)

        @r.post("/master-regular/runs/{run_id}/feed")
        async def mr_feed(run_id: str, request: Request):
            return self.master_regular.feed(run_id, await request.json())

        @r.post("/master-regular/runs/{run_id}/preflight")
        async def mr_preflight(run_id: str, request: Request):
            return self.master_regular.preflight(run_id, await request.json())

        @r.post("/master-regular/runs/{run_id}/quotes")
        async def mr_quote(run_id: str, request: Request):
            return self.master_regular.quote(run_id, await request.json())

        @r.post("/master-regular/runs/{run_id}/{action}")
        async def mr_control(run_id: str, action: str, request: Request):
            body = await request.json() if await request.body() else {}
            return self.master_regular.control(action.replace("-", "_"), run_id, body)

        # ── Master SuperAlphas ──
        @r.get("/master-super/vocab")
        def ms_vocab():
            return self.master_super.vocab()

        @r.get("/master-super/strategies")
        def ms_strategies():
            return self.master_super.strategies()

        @r.get("/master-super/runs")
        def ms_runs(state: str | None = None, limit: int = 50):
            return self.master_super.list_runs(state=state, limit=limit)

        @r.post("/master-super/runs")
        async def ms_create(request: Request):
            body = await request.json()
            return self.master_super.create_run(str(body.get("request_id") or ""), body.get("draft") or {})

        @r.get("/master-super/runs/{run_id}")
        def ms_get(run_id: str):
            return self.master_super.get_run(run_id)

        @r.post("/master-super/validate")
        async def ms_validate(request: Request):
            return self.master_super.validate(await request.json())

        @r.post("/master-super/expand-templates")
        async def ms_expand(request: Request):
            return self.master_super.expand_templates(await request.json())

        @r.post("/master-super/runs/{run_id}/stage")
        async def ms_stage(run_id: str, request: Request):
            return self.master_super.stage(run_id, await request.json())

        @r.post("/master-super/runs/{run_id}/import-history")
        async def ms_import(run_id: str, request: Request):
            return self.master_super.import_history(run_id, await request.json())

        @r.get("/master-super/runs/{run_id}/components")
        def ms_components(run_id: str, kind: str | None = None, limit: int = 100):
            return self.master_super.list_components(run_id, kind=kind, limit=limit)

        @r.get("/master-super/runs/{run_id}/pairs")
        def ms_pairs(run_id: str, limit: int = 100):
            return self.master_super.list_pairs(run_id, limit=limit)

        @r.get("/master-super/runs/{run_id}/evaluations")
        def ms_evals(run_id: str, limit: int = 100):
            return self.master_super.list_evaluations(run_id, limit=limit)

        @r.get("/master-super/runs/{run_id}/map")
        def ms_map(run_id: str):
            return self.master_super.get_map(run_id)

        @r.get("/master-super/runs/{run_id}/rounds")
        def ms_rounds(run_id: str):
            return self.master_super.list_rounds(run_id)

        @r.get("/master-super/runs/{run_id}/manifests")
        def ms_manifests(run_id: str):
            return self.master_super.list_manifests(run_id)

        @r.post("/master-super/runs/{run_id}/source-manifest")
        async def ms_src_manifest(run_id: str, request: Request):
            return self.master_super.source_manifest(run_id, await request.json())

        @r.get("/master-super/runs/{run_id}/evidence")
        def ms_evidence(run_id: str):
            return self.master_super.list_evidence(run_id)

        @r.post("/master-super/runs/{run_id}/quote")
        async def ms_quote(run_id: str, request: Request):
            return self.master_super.quote(run_id, await request.json())

        @r.post("/master-super/runs/{run_id}/{action}")
        async def ms_control(run_id: str, action: str, request: Request):
            body = await request.json() if await request.body() else {}
            return self.master_super.control(action.replace("-", "_"), run_id, body)

        # ── Submission Hub ──
        @r.get("/submission-hub/os-pools")
        @r.get("/submission-hub/os-pool/snapshots")
        def sh_pools(region: str | None = None):
            return self.hub.list_os_pools(region)

        @r.post("/submission-hub/classifications/evaluate")
        async def sh_eval(request: Request):
            body = await request.json()
            return self.hub.classify_alpha(str(body.get("alpha_id") or ""), live=False, idea_rationale=body.get("idea_rationale"), snapshot_id=body.get("snapshot_id"))

        @r.post("/submission-hub/classifications/classify")
        async def sh_classify(request: Request):
            body = await request.json()
            return self.hub.classify_alpha(str(body.get("alpha_id") or ""), live=True, idea_rationale=body.get("idea_rationale"), snapshot_id=body.get("snapshot_id"))

        @r.get("/submission-hub/classifications")
        def sh_cls_list(region: str | None = None):
            return self.hub.list_classifications(region)

        @r.get("/submission-hub/classifications/{cid}")
        def sh_cls_get(cid: str):
            return self.hub.get_classification(cid)

        @r.get("/submission-hub/staging")
        def sh_staging(region: str | None = None, status: str | None = None):
            return self.hub.list_staging(region, status)

        @r.post("/submission-hub/staging")
        async def sh_staging_add(request: Request):
            body = await request.json()
            return self.hub.add_staging(
                str(body.get("classification_id") or ""), str(body.get("track") or "REGULAR"),
                priority_order=body.get("priority_order"),
                allow_diversity_override=bool(body.get("allow_diversity_override", False)),
                diversity_override_reason=body.get("diversity_override_reason"),
            )

        @r.post("/submission-hub/staging/reorder")
        async def sh_reorder(request: Request):
            body = await request.json()
            return self.hub.reorder_staging(body.get("items") or [])

        @r.patch("/submission-hub/staging/{item_id}")
        async def sh_patch(item_id: str, request: Request):
            body = await request.json()
            return self.hub.update_staging(item_id, track=body.get("track"), priority_order=body.get("priority_order"))

        @r.post("/submission-hub/staging/{item_id}/remove")
        def sh_remove(item_id: str):
            return self.hub.remove_staging(item_id)

        @r.get("/submission-hub/pyramids")
        def sh_pyramids(region: str | None = None):
            return self.hub.pyramids(region)

        @r.post("/submission-hub/review/preview", status_code=201)
        async def sh_preview(request: Request):
            body = await request.json()
            return self.hub.create_review_preview(
                str(body.get("region") or "USA"), body.get("selected_alpha_ids") or [],
                daily_submit_cap=body.get("daily_submit_cap"),
            )

        @r.get("/submission-hub/review")
        def sh_reviews(region: str | None = None):
            return self.hub.list_reviews(region)

        @r.get("/submission-hub/review/{batch_id}")
        def sh_review_get(batch_id: str):
            return self.hub.get_review(batch_id)

        @r.post("/submission-hub/review/{batch_id}/confirm")
        async def sh_confirm(batch_id: str, request: Request):
            body = await request.json()
            return self.hub.confirm_review_batch(
                batch_id,
                confirmation_id=str(body.get("confirmation_id") or ""),
                batch_hash=str(body.get("batch_hash") or ""),
                pool_hash=str(body.get("pool_hash") or ""),
            )

        @r.post("/submission-hub/review/{batch_id}/reconcile")
        def sh_reconcile(batch_id: str):
            return self.hub.reconcile_review_batch(batch_id)

        @r.get("/submission-hub/history")
        def sh_history(region: str | None = None):
            return self.hub.history(region)

        # ── Quality Guards & Ops Center ──
        @r.get("/quality-guards/policy")
        def qg_policy(region: str | None = None):
            return self.guards.policy(region)

        @r.get("/quality-guards/dead-cores")
        def qg_dead(region: str | None = None):
            return self.guards.dead_cores(region)

        @r.get("/quality-guards/field-blacklist")
        def qg_bl(region: str | None = None):
            return self.guards.field_blacklist(region)

        @r.get("/quality-guards/radar/snapshots")
        def qg_radar(region: str | None = None):
            return self.guards.radar_snapshots(region)

        @r.post("/quality-guards/preflight")
        async def qg_preflight(request: Request):
            return self.guards.preflight(await request.json())

        @r.get("/ops-center/policy")
        def oc_policy():
            return self.guards.ops_policy()

        @r.get("/ops-center/correlation-queue")
        def oc_queue(region: str | None = None):
            return self.guards.correlation_queue(region)

        @r.get("/ops-center/overfit/reports")
        def oc_overfit(region: str | None = None):
            return self.guards.overfit_reports(region)

        @r.get("/ops-center/knowledge/cost-roi")
        def oc_roi(region: str | None = None):
            return self.guards.cost_roi(region)

        @r.get("/ops-center/campaigns")
        def oc_campaigns(region: str | None = None):
            return self.guards.campaigns(region)

        @r.post("/ops-center/mcp/rpc")
        async def oc_rpc(request: Request):
            return self.guards.mcp_rpc(await request.json())

        app.include_router(r)
        return app
