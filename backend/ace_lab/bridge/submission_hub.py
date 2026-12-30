"""Closed Submission Hub operations. Only the human approval paths call confirm."""

import re
from typing import Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..config import Settings
from ..redaction import redact_obj
from .katyusha import BridgeError, forbidden
from .studio_context import studio_tokens

Track = Literal["REGULAR", "POWER_POOL", "ATOM"]
Region = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Selection = Annotated[list[Identifier], Field(min_length=1)]
Priority = Annotated[int, Field(ge=0, le=2**63 - 1)]


class _Params(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    @field_validator("selected_alpha_ids", "alpha_ids", check_fields=False)
    @classmethod
    def distinct(cls, ids):
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate alpha IDs")
        return ids


class _Stage(_Params):
    alpha_id: Identifier
    track: Track
    region: Region
    idea_rationale: str | None = None
    priority_order: Priority | None = None
    live_classify: bool = True


class _Preview(_Params):
    region: Region
    selected_alpha_ids: Selection
    daily_cap: Priority | None = None


class _Dispatch(_Params):
    batch_id: Identifier
    batch_hash: Identifier
    pool_hash: Identifier
    alpha_ids: Selection
    track: Track
    rationale: str | None = None


_ACTIONS = {
    "classify_and_stage": _Stage,
    "create_review_preview": _Preview,
    "dispatch_review_batch": _Dispatch,
}


def validate_submission_proposal(data: dict) -> dict:
    if not isinstance(data, dict) or data.keys() != {"action", "params"}:
        raise ValueError("Invalid submission proposal")
    action = data["action"]
    if not isinstance(action, str) or action not in _ACTIONS:
        raise ValueError("Invalid submission action")
    params = _ACTIONS[action].model_validate(data["params"]).model_dump(exclude_unset=True)
    selectors = {k: v for k, v in params.items() if k not in {"rationale", "idea_rationale"}}
    if forbidden(selectors) or "confirm" in re.sub("[^a-z]", "", str(selectors).lower()):
        raise ValueError("zero_auto_submit")
    return {"action": action, "params": params}


def _check(value: str, pattern: str, label: str):
    if not isinstance(value, str) or not re.fullmatch(pattern, value) or forbidden(value):
        raise BridgeError("invalid_arguments", f"Invalid {label}")


class SubmissionHubBridge:
    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        self.transport = transport

    def _redact(self, value: Any) -> Any:
        value = redact_obj(value)
        for token in studio_tokens(self.settings):
            value = redact_obj(value, token)
        return value

    def _call(self, method: str, path: str, *, region=None, body=None) -> dict:
        if self._redact([path, region, body]) != [path, region, body]:
            raise BridgeError("secret_forbidden", "Private credentials are not accepted.")
        url = self.settings.katyusha_url.rstrip("/") + "/api/submission-hub/" + path
        try:
            with httpx.Client(timeout=30, trust_env=False, transport=self.transport) as client:
                response = client.request(
                    method, url, params={"region": region} if region else None, json=body
                )
        except httpx.TimeoutException:
            raise BridgeError("studio_timeout", "Submission Hub timed out.") from None
        except httpx.TransportError:
            raise BridgeError("studio_offline", "Katyusha Submission Hub is offline.") from None
        try:
            data = self._redact(response.json())
        except ValueError:
            data = None
        if response.is_success:
            if not isinstance(data, dict):
                raise BridgeError("bridge_contract", "Invalid Submission Hub response.")
            return data

        data = data if isinstance(data, dict) else {}
        detail = data.get("error") or data.get("detail") or data
        error = detail if isinstance(detail, dict) else data
        code = error.get("code") or data.get("code")
        message = error.get("message") or data.get("message")
        if isinstance(detail, list) and detail and isinstance(detail[0], dict):
            message = detail[0].get("msg")
        if isinstance(detail, str):
            message = message or detail
            if detail == "POOL_CHANGED":
                code = detail
        if response.status_code == 401 or code == "SESSION_REQUIRED":
            code = "WAITING_AUTH"
        if not isinstance(code, str) or not code:
            code = f"http_{response.status_code}"
        exc = BridgeError(code, str(message or f"HTTP {response.status_code}"))
        exc.status_code = response.status_code
        raise exc

    def overview(self, region=None) -> dict:
        if region is not None:
            _check(region, r"[A-Z]{3}", "region")
        return {
            "region": region,
            "staging": self._call("GET", "staging", region=region),
            "classifications": self._call("GET", "classifications", region=region),
            "pyramids": self._call("GET", "pyramids", region=region),
            "reviews": self._call("GET", "review", region=region),
            "brain_calls": 0,
        }

    def classify_and_stage(
        self,
        alpha_id,
        track,
        region,
        *,
        idea_rationale=None,
        priority_order=None,
        live_classify=True,
        allow_diversity_override=False,
        diversity_override_reason=None,
    ) -> dict:
        _check(alpha_id, r"[A-Za-z0-9_-]{1,128}", "alpha_id")
        _check(region, r"[A-Z]{3}", "region")
        if track not in ("REGULAR", "POWER_POOL", "ATOM"):
            raise BridgeError("invalid_arguments", "Invalid track")
        body = {"alpha_id": alpha_id}
        if idea_rationale is not None:
            body["idea_rationale"] = idea_rationale
        op = "classify" if live_classify else "evaluate"
        classification = self._call("POST", f"classifications/{op}", body=body)
        classification_id = classification.get("id")
        if not isinstance(classification_id, str) or not classification_id.strip():
            raise BridgeError("bridge_contract", "Missing classification ID.")
        if (
            classification.get("region", region) != region
            or classification.get("alpha_id", alpha_id) != alpha_id
        ):
            raise BridgeError("bridge_contract", "Classification does not match approved scope.")
        stage = {
            "classification_id": classification_id,
            "track": track,
            "priority_order": priority_order,
            "allow_diversity_override": allow_diversity_override,
            "diversity_override_reason": diversity_override_reason,
        }
        item = self._call("POST", "staging", body={k: v for k, v in stage.items() if v is not None})
        return {"classification": classification, "staging_item": item}

    def create_review_preview(self, region, selected_alpha_ids, *, daily_cap=None) -> dict:
        body = {"region": region, "selected_alpha_ids": selected_alpha_ids}
        if daily_cap is not None:
            body["daily_submit_cap"] = daily_cap
        return self._call("POST", "review/preview", body=body)

    def dispatch_review_batch(
        self, batch_id, batch_hash, pool_hash, *, confirmation_id: str
    ) -> dict:
        _check(batch_id, r"[A-Za-z0-9_-]{1,128}", "batch_id")
        return self._call(
            "POST",
            f"review/{batch_id}/confirm",
            body={
                "confirmation_id": confirmation_id,
                "batch_hash": batch_hash,
                "pool_hash": pool_hash,
            },
        )

    def reconcile_review_batch(self, batch_id) -> dict:
        _check(batch_id, r"[A-Za-z0-9_-]{1,128}", "batch_id")
        return self._call("POST", f"review/{batch_id}/reconcile")
