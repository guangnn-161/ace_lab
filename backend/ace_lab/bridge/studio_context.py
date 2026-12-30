"""Project-local Studio drafts and token-free Katyusha observations."""

import os
import re
from datetime import datetime, timedelta
from functools import wraps
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ..config import Settings
from ..db.repository import LabRepository, utc_now
from ..redaction import redact_obj
from .katyusha import BridgeError

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Expression = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
_ALPHA_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class DraftExpr(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(default_factory=lambda: uuid4().hex[:12], min_length=1, max_length=64)
    expression: Expression
    hypothesis: str | None = Field(None, max_length=1000)
    source: Literal["user", "agent", "template", "rescue"] = "user"
    validation_status: Literal["unvalidated", "valid", "invalid"] = "unvalidated"
    created_at: str = Field(default_factory=utc_now)

    @field_validator("created_at")
    @classmethod
    def utc_timestamp(cls, value: str) -> str:
        if datetime.fromisoformat(value).utcoffset() != timedelta(0):
            raise ValueError("Expected a UTC timestamp")
        return value


class StudioContext(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    instrument: str = Field("EQUITY", min_length=1, max_length=32)
    region: str = Field("USA", pattern=r"^[A-Z0-9_]{1,16}$")
    delay: int = Field(1, ge=0, le=5)
    universe: str = Field("TOP3000", min_length=1, max_length=32)
    neutralization: str = Field("SUBINDUSTRY", min_length=1, max_length=48)
    decay: int = Field(4, ge=0, le=120)
    truncation: float = Field(0.08, ge=0, le=1)
    selected_datasets: list[Identifier] = Field(default_factory=list, max_length=100)
    selected_fields: list[Identifier] = Field(default_factory=list, max_length=200)
    draft_expressions: list[DraftExpr] = Field(default_factory=list, max_length=200)
    active_run_id: Identifier | None = None
    active_alpha_id: Identifier | None = None
    active_master_run_id: Identifier | None = None
    active_super_run_id: Identifier | None = None
    selected_candidate_ids: list[Identifier] = Field(default_factory=list, max_length=200)
    research_track: Literal["REGULAR", "POWER_POOL", "ATOM"] = "REGULAR"
    active_strategy: Identifier = "staged_batch"


def studio_tokens(settings: Settings) -> set[str]:
    return {
        token
        for token in (
            settings.katyusha_token,
            settings.webview_rpc_token,
            settings.master_bridge_secret,
            os.getenv("ACE_LAB_KATYUSHA_TOKEN"),
            os.getenv("ACE_LAB_WEBVIEW_RPC_TOKEN"),
            os.getenv("ACE_MASTER_BRIDGE_SECRET"),
            os.getenv("ACE_LAB_MASTER_SECRET"),
        )
        if token
    }


def _collect_values(obj):
    if isinstance(obj, dict):
        for value in obj.values():
            yield from _collect_values(value)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            yield from _collect_values(value)
    else:
        yield obj


def _observation(fn):
    @wraps(fn)
    def read(*args, **kwargs):
        try:
            return {**fn(*args, **kwargs), "brain_calls": 0}
        except BridgeError as exc:
            return {
                "isError": True,
                "error": {"code": exc.code, "message": str(exc)},
                "brain_calls": 0,
            }

    return read


class StudioContextService:
    def __init__(self, settings: Settings, repo: LabRepository, events, transport=None):
        self.settings = settings
        self.repo = repo
        self.events = events
        self.transport = transport

    def get_context(self, project_id: str) -> dict:
        data = self.repo.kv_get("studio.context." + project_id, {})
        return StudioContext.model_validate(data).model_dump()

    def set_context(self, project_id: str, payload: dict | StudioContext) -> dict:
        context = StudioContext.model_validate(payload).model_dump()
        self.repo.kv_set("studio.context." + project_id, context)
        self.events.publish_sync("studio.context", context, project_id=project_id)
        return context

    def stage_expressions(
        self,
        project_id: str,
        expressions: list[str | dict],
        hypothesis: str | None = None,
        replace: bool = False,
    ) -> dict:
        key = "studio.context." + project_id
        # Serialize appends across API and stdio processes, including the capacity check.
        with self.repo.connection(write=True) as db:
            row = db.execute("SELECT value_json FROM kv WHERE key=?", (key,)).fetchone()
            current = StudioContext.model_validate_json(row[0]) if row else StudioContext()
            drafts = [] if replace else current.draft_expressions.copy()
            seen = {draft.expression for draft in drafts}
            before = len(drafts)
            for item in expressions:
                fields = {"expression": item} if isinstance(item, str) else item
                if not isinstance(fields, dict) or fields.keys() - {"expression", "hypothesis"}:
                    raise ValueError("Invalid draft")
                draft = DraftExpr(
                    expression=fields.get("expression"),
                    hypothesis=fields.get("hypothesis", hypothesis),
                    source="agent",
                )
                if replace or draft.expression not in seen:
                    drafts.append(draft)
                    seen.add(draft.expression)
            updated = StudioContext(**(current.model_dump() | {"draft_expressions": drafts}))
            db.execute(
                "INSERT INTO kv(key,value_json,updated_at) VALUES (?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, "
                "updated_at=excluded.updated_at",
                (key, updated.model_dump_json(), utc_now()),
            )
        context = updated.model_dump()
        self.events.publish_sync("studio.context", context, project_id=project_id)
        return {"context": context, "added": len(drafts) - before}

    def _request(self, path, *, body=None, **params):
        url = self.settings.katyusha_url.rstrip("/") + "/api/" + path
        params = {k: v for k, v in params.items() if v is not None}
        tokens = studio_tokens(self.settings)
        values = [path, *params.values()]
        if body is not None:
            values.extend(_collect_values(body))
        if any(token in str(value) for token in tokens for value in values):
            raise BridgeError("secret_forbidden", "Private credentials are not accepted")
        try:
            with httpx.Client(timeout=15, trust_env=False, transport=self.transport) as client:
                response = client.request(
                    "GET" if body is None else "POST", url, params=params, json=body
                )
            if response.status_code == 401:
                raise BridgeError("session_required", "Katyusha session required")
            if response.status_code == 404:
                raise BridgeError("not_found", "Katyusha resource not found")
            if response.is_success:
                data = response.json()
                if isinstance(data, dict):
                    return redact_obj(data, self.settings.katyusha_token)
        except httpx.TimeoutException:
            raise BridgeError("studio_timeout", "Katyusha timed out") from None
        except httpx.NetworkError:
            raise BridgeError("studio_offline", "Katyusha is offline") from None
        except (httpx.HTTPError, ValueError):
            pass
        raise BridgeError("studio_error", "Invalid Katyusha response")

    def _catalog(self, name, page_size, **params):
        data = self._request("catalog/" + name, **params)
        items = data.get(name, data.get("items"))
        if not isinstance(items, list):
            raise BridgeError("studio_error", "Invalid catalog response")
        return {
            "items": items[:page_size],
            "total": data.get("total", data.get("count", len(items))),
            "source": data.get("source", "local"),
        }

    @_observation
    def list_datasets(
        self, region=None, delay=None, universe=None, category=None, search=None, limit=50
    ):
        return self._catalog(
            "datasets",
            limit,
            region=region,
            delay=delay,
            universe=universe,
            category=category,
            search=search,
        )

    @_observation
    def list_fields(
        self,
        dataset_id=None,
        region=None,
        delay=None,
        universe=None,
        field_type=None,
        search=None,
        limit=50,
    ):
        return self._catalog(
            "fields",
            limit,
            dataset_ids=dataset_id,
            region=region,
            delay=delay,
            universe=universe,
            data_type=field_type,
            search=search,
            limit=limit,
        )

    @_observation
    def validate_expr(self, expression, region=None, delay=None, universe=None):
        # GenerateValidateReq takes a batch and has no market scope parameters.
        expr = DraftExpr(expression=expression).expression
        data = self._request("generate/validate", body={"expressions": [expr]})
        results = data.get("results")
        if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
            raise BridgeError("studio_error", "Invalid validation response")
        result = results[0]
        return {"valid": result.get("ok") is True, "diagnostics": result.get("issues", [])}

    @_observation
    def list_results(self, region=None, status=None, min_sharpe=None, limit=50):
        data = self._request("analytics/results", limit=limit)
        items = []
        rows = data.get("results")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise BridgeError("studio_error", "Invalid analytics response")
        for row in rows:
            if region and str(row.get("region")).casefold() != region.casefold():
                continue
            if status:
                actual = row.get("status")
                if actual is None and isinstance(row.get("passed"), bool):
                    actual = "passed" if row["passed"] else "failed"
                if str(actual).casefold() != status.casefold():
                    continue
            if min_sharpe is not None:
                sharpe = row.get("sharpe")
                if type(sharpe) not in (int, float) or sharpe < min_sharpe:
                    continue
            items.append(row)
        try:
            summary = self._request("analytics/summary")
        except BridgeError:
            summary = None
        return {"items": items[:limit], "summary": summary}

    @_observation
    def alpha_rankings(
        self,
        track="REGULAR",
        preset="h_margin_turn",
        region=None,
        delay=None,
        readiness=None,
        dedupe_clusters=True,
        include_conflicts=True,
        limit=100,
    ):
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("Limit must be an integer from 1 to 500")
        return self._request(
            "analytics/rankings",
            track=track,
            preset=preset,
            region=region,
            delay=delay,
            readiness=readiness,
            dedupe_clusters=dedupe_clusters,
            include_conflicts=include_conflicts,
            limit=limit,
        )

    @_observation
    def alpha_dossier(self, alpha_id: str):
        if not isinstance(alpha_id, str) or not _ALPHA_ID.fullmatch(alpha_id):
            raise ValueError("Invalid alpha_id")
        return self._request(f"analytics/alpha/{quote(alpha_id, safe='')}/dossier")

    @_observation
    def local_pnl_corr(self, alpha_ids: list[str], threshold: float = 0.7):
        if not isinstance(alpha_ids, list) or not 2 <= len(alpha_ids) <= 60:
            raise ValueError("Expected 2 to 60 alpha_ids")
        if not all(isinstance(a, str) and _ALPHA_ID.fullmatch(a.strip()) for a in alpha_ids):
            raise ValueError("Invalid alpha_id")
        if type(threshold) not in (int, float) or not 0 < threshold <= 1:
            raise ValueError("Invalid threshold")
        return self._request(
            "analytics/local-corr",
            body={"alpha_ids": [a.strip() for a in alpha_ids], "threshold": float(threshold)},
        )

    @_observation
    def triage(self, run_id=None):
        if run_id is not None and not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", run_id):
            raise ValueError("Invalid run id")
        data = self._request("experiments/control/runs")
        result = {"runs": data.get("runs", [])}
        if run_id is not None:
            result["triage"] = self._request(f"experiments/control/{run_id}/triage")
        return result
