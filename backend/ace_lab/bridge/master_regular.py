"""Typed, loopback-only client for Katyusha's /api/master-regular/* surface."""

import hashlib
import hmac
import json
import re
import time
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import httpx

from ..config import Settings
from ..redaction import redact_obj
from .katyusha import BridgeError, forbidden
from .studio_context import studio_tokens

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SEAL_RE = re.compile(r"^[0-9a-f]{64}$")
_FINAL_RE = re.compile(
    r"(?:^|/)submit(?:$|[/#?\s])|submission-hub/review/[^/]+/confirm", re.IGNORECASE
)

READ_OPS = frozenset(
    {
        "strategies",
        "runs",
        "run",
        "candidates",
        "evaluations",
        "terms",
        "lineage",
        "rounds",
        "evidence",
        "preflight",
    }
)
EDIT_OPS = frozenset({"create_run", "import_history", "stage_candidates", "feed", "quote"})
PROPOSAL_CONTROL_OPS = (
    "start",
    "pause",
    "resume",
    "stop",
    "switch_strategy",
    "reconcile",
    "verify",
    "catalog_refresh",
)
_CONTROL_PATHS = {
    "start": "start",
    "pause": "pause",
    "resume": "resume",
    "stop": "stop",
    "switch_strategy": "switch-strategy",
    "reconcile": "reconcile",
    "verify": "verify",
    "catalog_refresh": "catalog-refresh",
}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _check_id(value: str, label: str = "id") -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise BridgeError("invalid_arguments", f"Invalid {label}")
    return value


def _contains_secret(value: Any, tokens: set[str]) -> bool:
    if not tokens:
        return False
    if isinstance(value, dict):
        return any(_contains_secret(k, tokens) or _contains_secret(v, tokens) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains_secret(item, tokens) for item in value)
    if isinstance(value, str):
        return any(token in value for token in tokens)
    return False


def _contains_final_action(value: Any) -> bool:
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                return True
            if re.sub("[^a-z]", "", k.casefold()) in ("submit", "autosubmit", "checksubmission"):
                return True
            if _contains_final_action(v):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(_contains_final_action(item) for item in value)
    if isinstance(value, str):
        norm = re.sub("/+", "/", value.lower().replace("\\", "/"))
        return bool(_FINAL_RE.search(norm))
    return False


def _attestation_headers(
    secret: str,
    *,
    project: str,
    actor: str,
    method: str,
    full_path: str,
    body: dict[str, Any],
    review_ref: str | None = None,
    review_op: str | None = None,
    run_id: str | None = None,
) -> dict[str, str]:
    now_ms = int(time.time() * 1000)
    claims: dict[str, Any] = {
        "project": project,
        "actor": actor,
        "method": method,
        "path": full_path,
        "body_digest": _digest(body),
        "nonce": uuid4().hex,
        "expires_at": now_ms + 30_000,
    }
    if review_ref and review_op and run_id:
        claims["review_ref"] = review_ref
        claims["review_digest"] = _digest(
            [project, actor, review_op, run_id, body.get("expected_revision"), body]
        )
    raw = _canonical_json(claims)
    sig = hmac.new(secret.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    return {"X-ACE-Attestation": raw, "X-ACE-Signature": sig}


def validate_master_proposal(action: str, params: dict[str, Any]) -> dict[str, Any]:
    """Validate one of the eight closed human-reviewed Master Regular actions."""
    if not isinstance(action, str) or action not in _CONTROL_PATHS or not isinstance(params, dict):
        raise ValueError("Invalid master proposal action")
    if _contains_final_action(params) or forbidden(params):
        raise ValueError("zero_auto_submit")
    run_id = params.get("run_id")
    revision = params.get("expected_revision")
    if not isinstance(run_id, str) or not _ID_RE.fullmatch(run_id):
        raise ValueError("Invalid run_id")
    if type(revision) is not int or revision < 0:
        raise ValueError("Invalid expected_revision")

    cleaned: dict[str, Any] = {"run_id": run_id, "expected_revision": revision}
    keys = set(params)
    if action in ("start", "verify", "catalog_refresh"):
        if keys != {"run_id", "expected_revision", "quote_id", "seal"}:
            raise ValueError("Invalid quote proposal fields")
        qid, seal = params.get("quote_id"), params.get("seal")
        if not isinstance(qid, str) or not _ID_RE.fullmatch(qid):
            raise ValueError("Invalid quote_id")
        if not isinstance(seal, str) or not _SEAL_RE.fullmatch(seal):
            raise ValueError("Invalid seal")
        cleaned.update({"quote_id": qid, "seal": seal})
    elif action in ("pause", "stop"):
        if keys != {"run_id", "expected_revision"}:
            raise ValueError("Unexpected proposal fields")
    elif action == "resume":
        if keys not in (
            {"run_id", "expected_revision"},
            {"run_id", "expected_revision", "quote_id", "seal"},
        ):
            raise ValueError("Resume requires both quote_id and seal, or neither")
        if "quote_id" in params:
            qid, seal = params.get("quote_id"), params.get("seal")
            if not isinstance(qid, str) or not _ID_RE.fullmatch(qid):
                raise ValueError("Invalid quote_id")
            if not isinstance(seal, str) or not _SEAL_RE.fullmatch(seal):
                raise ValueError("Invalid seal")
            cleaned.update({"quote_id": qid, "seal": seal})
    elif action == "reconcile":
        if keys != {"run_id", "expected_revision", "receipt_id"}:
            raise ValueError("Invalid reconcile fields")
        rec_id = params.get("receipt_id")
        if not isinstance(rec_id, str) or not _ID_RE.fullmatch(rec_id):
            raise ValueError("Invalid receipt_id")
        cleaned["receipt_id"] = rec_id
    elif action == "switch_strategy":
        expected = {
            "run_id",
            "expected_revision",
            "strategy_id",
            "params",
            "seed",
            "term_ids",
            "reason",
        }
        if keys != expected:
            raise ValueError("Invalid switch_strategy fields")
        strategy_id = params.get("strategy_id")
        if strategy_id not in (
            "staged_batch",
            "evolution",
            "memetic",
            "forge",
            "closed_loop",
            "rescue_tuner",
            "transfer",
        ):
            raise ValueError("Invalid strategy_id")
        if not isinstance(params.get("params"), dict):
            raise ValueError("Invalid strategy params")
        seed = params.get("seed")
        if type(seed) is not int or seed < 0:
            raise ValueError("Invalid seed")
        term_ids = params.get("term_ids")
        if not isinstance(term_ids, list) or not all(
            isinstance(t, str) and _ID_RE.fullmatch(t) for t in term_ids
        ):
            raise ValueError("Invalid term_ids")
        reason = params.get("reason")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise ValueError("Invalid reason")
        cleaned.update(
            {
                "strategy_id": strategy_id,
                "params": params["params"],
                "seed": seed,
                "term_ids": list(term_ids),
                "reason": reason.strip(),
            }
        )
    return cleaned


class MasterRegularBridge:
    """Strictly allowlisted loopback client for /api/master-regular/*."""

    def __init__(self, settings: Settings, *, transport=None):
        self.settings = settings
        self.transport = transport

    def _tokens(self) -> set[str]:
        return studio_tokens(self.settings)

    def _redact(self, value: Any) -> Any:
        out = value
        for token in self._tokens():
            out = redact_obj(out, token)
        return out

    def _call(
        self,
        method: str,
        suffix: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        project_id: str | None = None,
        actor: str | None = None,
        review_ref: str | None = None,
        review_op: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        tokens = self._tokens()
        if _contains_final_action(suffix) or (body is not None and _contains_final_action(body)):
            raise BridgeError("ZERO_AUTO_SUBMIT", "Final submission actions are forbidden.")
        if (
            _contains_secret(suffix, tokens)
            or _contains_secret(params, tokens)
            or _contains_secret(body, tokens)
        ):
            raise BridgeError("secret_forbidden", "Private credentials are not accepted.")

        full_path = "/api/master-regular" + suffix
        url = self.settings.katyusha_url.rstrip("/") + full_path
        query = {k: v for k, v in (params or {}).items() if v is not None}
        payload = body if method == "POST" else None
        headers: dict[str, str] = {"Accept": "application/json"}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        if (
            self.settings.master_bridge_secret
            and project_id
            and actor
            and (review_op is None or review_ref)
        ):
            headers.update(
                _attestation_headers(
                    self.settings.master_bridge_secret,
                    project=project_id,
                    actor=actor,
                    method=method,
                    full_path=full_path,
                    body=payload or {},
                    review_ref=review_ref,
                    review_op=review_op,
                    run_id=run_id,
                )
            )
        try:
            with httpx.Client(timeout=20, trust_env=False, transport=self.transport) as client:
                resp = client.request(
                    method,
                    url,
                    params=query or None,
                    content=_canonical_json(payload).encode("utf-8") if payload is not None else None,
                    headers=headers,
                )
        except httpx.TimeoutException:
            raise BridgeError("studio_timeout", "Master Regular timed out.") from None
        except httpx.NetworkError:
            raise BridgeError("studio_offline", "Katyusha Master Regular is offline.") from None

        try:
            data = resp.json()
        except ValueError:
            data = {}

        if resp.is_success:
            if not isinstance(data, dict):
                raise BridgeError("bridge_contract", "Invalid Master Regular response.")
            return self._redact(data)

        err = data.get("error") if isinstance(data, dict) else None
        raw_code = (
            err.get("code")
            if isinstance(err, dict)
            else data.get("code")
            if isinstance(data, dict)
            else None
        )
        raw_msg = (
            err.get("message")
            if isinstance(err, dict)
            else data.get("error")
            if isinstance(data, dict) and isinstance(data.get("error"), str)
            else f"HTTP {resp.status_code}"
        )
        if str(raw_code).lower() == "zero_auto_submit":
            code = "ZERO_AUTO_SUBMIT"
        elif resp.status_code == 401 or raw_code in ("SESSION_REQUIRED", "WAITING_AUTH"):
            code = "WAITING_AUTH"
        elif isinstance(raw_code, str) and raw_code:
            code = raw_code
        else:
            code = f"http_{resp.status_code}"
        raise BridgeError(code, str(self._redact(raw_msg)))

    # ── 10 read-only bridge operations ──
    def strategies(self, *, project_id: str | None = None, actor: str | None = None) -> dict[str, Any]:
        return self._call("GET", "/strategies", project_id=project_id, actor=actor)

    def runs(
        self,
        *,
        state: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        return self._call(
            "GET",
            "/runs",
            params={"state": state, "limit": limit, "cursor": cursor},
            project_id=project_id,
            actor=actor,
        )

    def run(self, run_id: str, *, project_id: str | None = None, actor: str | None = None) -> dict[str, Any]:
        rid = _check_id(run_id, "run_id")
        return self._call("GET", f"/runs/{quote(rid, safe='')}", project_id=project_id, actor=actor)

    def _paged(
        self,
        run_id: str,
        suffix: str,
        params: dict[str, Any],
        *,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        rid = _check_id(run_id, "run_id")
        return self._call(
            "GET",
            f"/runs/{quote(rid, safe='')}/{suffix}",
            params=params,
            project_id=project_id,
            actor=actor,
        )

    def candidates(
        self,
        run_id: str,
        *,
        state: str | None = None,
        scope_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        return self._paged(
            run_id,
            "candidates",
            {"state": state, "scope_id": scope_id, "limit": limit, "cursor": cursor},
            project_id=project_id,
            actor=actor,
        )

    def evaluations(
        self,
        run_id: str,
        *,
        candidate_id: str | None = None,
        scope_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        return self._paged(
            run_id,
            "evaluations",
            {"candidate_id": candidate_id, "scope_id": scope_id, "limit": limit, "cursor": cursor},
            project_id=project_id,
            actor=actor,
        )

    def terms(
        self,
        run_id: str,
        *,
        candidate_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        return self._paged(
            run_id,
            "terms",
            {"candidate_id": candidate_id, "limit": limit, "cursor": cursor},
            project_id=project_id,
            actor=actor,
        )

    def lineage(
        self,
        run_id: str,
        *,
        candidate_id: str,
        limit: int | None = None,
        cursor: str | None = None,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        return self._paged(
            run_id,
            "lineage",
            {"candidate_id": _check_id(candidate_id, "candidate_id"), "limit": limit, "cursor": cursor},
            project_id=project_id,
            actor=actor,
        )

    def rounds(
        self,
        run_id: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        return self._paged(
            run_id,
            "rounds",
            {"limit": limit, "cursor": cursor},
            project_id=project_id,
            actor=actor,
        )

    def evidence(
        self,
        run_id: str,
        *,
        evaluation_id: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        return self._paged(
            run_id,
            "evidence",
            {"evaluation_id": evaluation_id, "limit": limit, "cursor": cursor},
            project_id=project_id,
            actor=actor,
        )

    def preflight(
        self,
        run_id: str,
        *,
        selection: dict[str, Any],
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        rid = _check_id(run_id, "run_id")
        return self._call(
            "POST",
            f"/runs/{quote(rid, safe='')}/preflight",
            body=selection,
            project_id=project_id,
            actor=actor,
        )

    # ── 5 local draft/edit operations ──
    def create_run(
        self,
        *,
        request_id: str,
        draft: dict[str, Any],
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        return self._call(
            "POST",
            "/runs",
            body={"request_id": _check_id(request_id, "request_id"), "draft": draft},
            project_id=project_id,
            actor=actor,
        )

    def import_history(
        self,
        run_id: str,
        *,
        request_id: str,
        expected_revision: int,
        sources: list[dict[str, Any]],
        dry_run: bool,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        rid = _check_id(run_id, "run_id")
        return self._call(
            "POST",
            f"/runs/{quote(rid, safe='')}/imports",
            body={
                "request_id": _check_id(request_id, "request_id"),
                "expected_revision": expected_revision,
                "sources": sources,
                "dry_run": dry_run,
            },
            project_id=project_id,
            actor=actor,
        )

    def stage_candidates(
        self,
        run_id: str,
        *,
        request_id: str,
        expected_revision: int,
        expressions: list[str],
        scope_ids: list[str],
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        rid = _check_id(run_id, "run_id")
        return self._call(
            "POST",
            f"/runs/{quote(rid, safe='')}/candidates",
            body={
                "request_id": _check_id(request_id, "request_id"),
                "expected_revision": expected_revision,
                "expressions": expressions,
                "scope_ids": scope_ids,
            },
            project_id=project_id,
            actor=actor,
        )

    def feed(
        self,
        run_id: str,
        *,
        request_id: str,
        expected_revision: int,
        scope_ids: list[str],
        dataset_ids: list[str],
        field_ids: list[str],
        preview: bool,
        spec: dict[str, Any] | None = None,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        rid = _check_id(run_id, "run_id")
        return self._call(
            "POST",
            f"/runs/{quote(rid, safe='')}/feed",
            body={
                "request_id": _check_id(request_id, "request_id"),
                "expected_revision": expected_revision,
                "scope_ids": scope_ids,
                "dataset_ids": dataset_ids,
                "field_ids": field_ids,
                "preview": preview,
                **({"spec": spec} if spec is not None else {}),
            },
            project_id=project_id,
            actor=actor,
        )

    def quote(
        self,
        run_id: str,
        *,
        request_id: str,
        expected_revision: int,
        selection: dict[str, Any],
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        rid = _check_id(run_id, "run_id")
        return self._call(
            "POST",
            f"/runs/{quote(rid, safe='')}/quotes",
            body={
                "request_id": _check_id(request_id, "request_id"),
                "expected_revision": expected_revision,
                "selection": selection,
            },
            project_id=project_id,
            actor=actor,
        )

    # ── Human-reviewed 8-action executor (NEVER invoked directly by MCP tools) ──
    def execute_control(
        self,
        action: str,
        params: dict[str, Any],
        *,
        request_id: str,
        review_ref: str,
        project_id: str | None = None,
        actor: str | None = None,
    ) -> dict[str, Any]:
        validated = validate_master_proposal(action, params)
        rid = validated["run_id"]
        op = _CONTROL_PATHS[action]
        body = {k: v for k, v in validated.items() if k != "run_id"}
        body["request_id"] = _check_id(request_id, "request_id")
        return self._call(
            "POST",
            f"/runs/{quote(rid, safe='')}/{op}",
            body=body,
            project_id=project_id,
            actor=actor,
            review_ref=_check_id(review_ref, "review_ref"),
            review_op=op,
            run_id=rid,
        )
