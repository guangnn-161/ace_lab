"""The scoped ACE Lab catalog and its audited HTTP and stdio dispatcher."""

import asyncio
import hashlib
import json
import os
import sqlite3
from time import monotonic

from jsonschema import Draft202012Validator
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, TextContent, Tool

from ..bridge import webview
from ..bridge.katyusha import PROPOSAL_ACTIONS, BridgeError
from ..config import Settings
from ..db.repository import Row, new_id
from ..governance.auto_approve import submission_scope
from ..governance.gates import FORBIDDEN, GATES, contains_key
from ..redaction import redact_obj

WEBVIEW_GUIDANCE = (
    "Use embedded WebView ONLY for BRAIN Community/forum, official "
    "announcements/rules/documentation, current official Themes/competitions unavailable through "
    "local APIs, or human sign-in/Persona verification. NEVER use WebView to search alphas, inspect "
    "alpha details/metrics/PnL/checks, discover catalog fields, or run simulations — use local Alpha"
    " DB, Studio, Master Regular, and Master Super MCP tools instead."
)
_TEXT = {"type": "string", "minLength": 1}
_OBJECT = {"type": "object"}
_LIST = {"type": "array", "items": _OBJECT}
_DELAY = {"type": "integer", "minimum": 0, "maximum": 5}
_LIMIT = {"type": "integer", "minimum": 1}
_EXPR = {**_TEXT, "maxLength": 4000}
_HYPOTHESIS = {"type": "string", "maxLength": 1000}
_PROPOSALS = {
    "propose_bridge_action": "bridge_proposal",
    "propose_note": "note",
    "propose_memory": "memory",
    "propose_watch": "watch",
    "dashboard_draft": "dashboard",
}
_SCOPE = {"project_id", "thread_id", "access"}
_ID = {**_TEXT, "pattern": "^[A-Za-z0-9_-]{1,128}$"}
_SEAL = {**_TEXT, "pattern": "^[0-9a-f]{64}$"}
_REV = {"type": "integer", "minimum": 0}
_STR_LIST = {"type": "array", "items": _ID, "uniqueItems": True}
_HUB_TRACK = {"type": "string", "enum": ["REGULAR", "POWER_POOL", "ATOM"]}
_HUB_PROPOSALS = {
    "hub_propose_stage": "classify_and_stage",
    "hub_propose_review": "create_review_preview",
    "hub_propose_dispatch": "dispatch_review_batch",
}
_MASTER_LIMIT = {"type": "integer", "minimum": 1, "maximum": 100}
_STRATEGIES = [
    "staged_batch",
    "evolution",
    "memetic",
    "forge",
    "closed_loop",
    "rescue_tuner",
    "transfer",
]
_MASTER_PROPOSALS = {
    "master_propose_start": "start",
    "master_propose_pause": "pause",
    "master_propose_resume": "resume",
    "master_propose_stop": "stop",
    "master_propose_switch_strategy": "switch_strategy",
    "master_propose_reconcile": "reconcile",
    "master_propose_verify": "verify",
    "master_propose_catalog_refresh": "catalog_refresh",
}
_SUPER_STRATEGIES = [
    "staged_grid",
    "adaptive_tpe_map",
    "selection_sweep",
    "combo_evolution",
    "source_sensitivity",
]
_SUPER_PROPOSALS = {
    "super_propose_start": "start",
    "super_propose_pause": "pause",
    "super_propose_resume": "resume",
    "super_propose_stop": "stop",
    "super_propose_switch_strategy": "switch_strategy",
    "super_propose_reconcile": "reconcile",
    "super_propose_preview_selections": "preview_selections",
}


def _tool(description, fields="", *, kind="read", **schemas):
    names = fields.split()
    properties = {key.rstrip("?"): schemas.get(key.rstrip("?"), _TEXT) for key in names}
    return kind, {
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": [key for key in names if not key.endswith("?")],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": kind in {"read", "bridge"}},
    }


_CATALOG = {
    "studio_context": _tool("Read the project's Studio settings and drafts."),
    "studio_datasets": _tool(
        "Search local Studio datasets.",
        "region? delay? universe? category? search? limit?",
        kind="bridge",
        delay=_DELAY,
        limit=_LIMIT,
    ),
    "studio_fields": _tool(
        "Search local Studio fields by dataset and type.",
        "dataset_id? region? delay? universe? field_type? search? limit?",
        kind="bridge",
        delay=_DELAY,
        limit=_LIMIT,
    ),
    "studio_validate_expr": _tool(
        "Validate one FastExpr offline.",
        "expression region? delay? universe?",
        kind="bridge",
        expression=_EXPR,
        delay=_DELAY,
    ),
    "studio_results": _tool(
        "Filter recent local simulation results.",
        "region? status? min_sharpe? limit?",
        kind="bridge",
        min_sharpe={"type": "number"},
        limit=_LIMIT,
    ),
    "alpha_leaderboard": _tool(
        "Rank passing alphas for human review. Defaults to REGULAR and h_margin_turn.",
        "track? preset? region? delay? readiness? dedupe_clusters? include_conflicts? limit?",
        kind="bridge",
        track={**_TEXT, "enum": ["POWER_POOL", "REGULAR", "ATOM", "SUPER"]},
        preset={**_TEXT, "enum": ["h_margin_turn", "power_pool", "balanced", "submit_ready"]},
        delay=_DELAY,
        readiness={**_TEXT, "enum": ["READY", "NEEDS_CORR", "CONFLICT"]},
        dedupe_clusters={"type": "boolean"},
        include_conflicts={"type": "boolean"},
        limit={**_LIMIT, "maximum": 500},
    ),
    "alpha_dossier": _tool(
        "Read one alpha's H-Score breakdown, compact submission_tests, yearly stats and "
        "cached PnL diagnostics without raw points (0 BRAIN calls).",
        "alpha_id",
        kind="bridge",
        alpha_id={**_TEXT, "pattern": "^[A-Za-z0-9_-]{1,64}$"},
    ),
    "local_pnl_corr": _tool(
        "Compute a date-aligned pairwise daily PnL correlation matrix and maximal uncorrelated "
        "sets from Katyusha SQLite only. Flags legacy caches without dates (0 BRAIN calls).",
        "alpha_ids threshold?",
        kind="bridge",
        alpha_ids={"type": "array", "items": _TEXT, "minItems": 2, "maxItems": 60},
        threshold={"type": "number", "exclusiveMinimum": 0, "maximum": 1, "default": 0.7},
    ),
    "studio_triage": _tool(
        "List controller runs and optionally inspect one run's triage.",
        "run_id?",
        kind="bridge",
        run_id={**_TEXT, "pattern": "^[a-zA-Z0-9_-]{1,128}$"},
    ),
    "studio_stage_expressions": _tool(
        "Append or replace project drafts without running simulations.",
        "expressions hypothesis? replace?",
        kind="edit",
        expressions={
            "type": "array",
            "minItems": 1,
            "maxItems": 50,
            "items": {
                "oneOf": [
                    _EXPR,
                    {
                        "type": "object",
                        "properties": {"expression": _EXPR, "hypothesis": _HYPOTHESIS},
                        "required": ["expression"],
                        "additionalProperties": False,
                    },
                ]
            },
        },
        hypothesis=_HYPOTHESIS,
        replace={"type": "boolean"},
    ),
    "webview_list": _tool("List embedded tabs and current desktop Agent Control mode. " + WEBVIEW_GUIDANCE),
    "webview_inspect": _tool(
        "Inspect visible text and elements. " + WEBVIEW_GUIDANCE,
        "tab_id? max_text_chars?",
        max_text_chars={"type": "integer"},
    ),
    "webview_screenshot": _tool("Capture the embedded tab. " + WEBVIEW_GUIDANCE, "tab_id?"),
    "webview_open": _tool(
        "Open a URL in the desktop. " + WEBVIEW_GUIDANCE, "url activate?", kind="execute", activate={"type": "boolean"}
    ),
    "webview_act": _tool(
        "Interact with a tab when desktop Agent Control permits it. " + WEBVIEW_GUIDANCE,
        "action tab_id? ref? selector? value? key? delta_y? timeout_ms?",
        kind="execute",
        action={"enum": list(webview.ACTIONS)},
        ref={"type": "string", "pattern": "^e[1-9][0-9]*$"},
        selector={**_TEXT, "maxLength": 256},
        value={"type": "string"},
        delta_y={"type": "integer"},
        timeout_ms={"type": "integer"},
    ),
    "get_project": _tool("Read project metadata, folder counts, watches and dashboards."),
    "list_notes": _tool(
        "List note slugs and titles.", "limit?", limit={"type": "integer", "minimum": 0}
    ),
    "read_note": _tool("Read a Markdown note by slug.", "slug"),
    "propose_note": _tool(
        "Queue a Markdown note for approval.", "title slug body idempotency_key", kind="propose"
    ),
    "propose_memory": _tool(
        "Queue a lesson for approval.", "title lesson rationale idempotency_key", kind="propose"
    ),
    "propose_watch": _tool(
        "Queue a watch using a relative Python path under scripts/.",
        "watch_id title script schedule idempotency_key",
        kind="propose",
        schedule={"enum": ["manual", "hourly", "daily", "after-close"]},
    ),
    "dashboard_draft": _tool(
        "Validate and queue dashboard blocks.",
        "slug title blocks idempotency_key",
        kind="propose",
        blocks=_LIST,
    ),
    "list_skills": _tool("List all enabled skills for this project.", kind="read"),
    "playbook": _tool("Load an extension playbook.", "name"),
    "skill": _tool("Load SKILL.md or a Markdown reference.", "name component?"),
    "split": _tool(
        "Run bounded workers and an optional verifier.",
        "mode parts verifier_agent_id?",
        kind="split",
        mode={"enum": ["parallel", "sequential"]},
        parts={
            **_LIST,
            "minItems": 1,
            "maxItems": 8,
            "items": {
                "type": "object",
                "required": ["title", "brief"],
                "properties": {"title": _TEXT, "brief": _TEXT, "agent_id": _TEXT},
                "additionalProperties": False,
            },
        },
    ),
    "run_gate": _tool(
        "Evaluate a fixed research gate.",
        "research_item_id gate_name payload?",
        gate_name={"enum": list(GATES)},
        payload=_OBJECT,
    ),
    "ui_view": _tool("Read the latest project view."),
    "ui_cmd": _tool(
        "Queue a UI command for the project.",
        "action target payload?",
        kind="propose",
        payload=_OBJECT,
    ),
    "katyusha_overview": _tool("Read passive Studio and BRAIN status.", kind="bridge"),
    "propose_bridge_action": _tool(
        "Queue an action for human review without dispatch.",
        "title action region params idempotency_key",
        kind="propose",
        action={"type": "string", "enum": list(PROPOSAL_ACTIONS)},
        params=_OBJECT,
    ),
    "katyusha_query": _tool(
        "Query a read-only local Katyusha tool.",
        "tool region params?",
        kind="bridge",
        params=_OBJECT,
    ),
    "hub_overview": _tool(
        "Read local staging, classifications, pyramids and reviews (0 BRAIN calls).",
        "region?", kind="bridge",
    ),
    "hub_propose_stage": _tool(
        "Propose governed classification and staging. Live classification is the default.",
        "alpha_id track region title idempotency_key idea_rationale? priority_order? live_classify?",
        kind="propose",
        alpha_id=_ID,
        track=_HUB_TRACK,
        priority_order=_REV,
        live_classify={"type": "boolean"},
    ),
    "hub_propose_review": _tool(
        "Propose a preview for staged IDs in one region. daily_cap can only lower the operator cap.",
        "region selected_alpha_ids title idempotency_key daily_cap?",
        kind="propose",
        selected_alpha_ids={**_STR_LIST, "minItems": 1},
        daily_cap=_REV,
    ),
    "hub_propose_dispatch": _tool(
        "Propose sealed Hub dispatch. Human approval by default. Bot Auto-Submit requires fresh official PASS checks and daily quota.",
        "batch_id batch_hash pool_hash alpha_ids track title idempotency_key rationale?",
        kind="propose",
        batch_id=_ID,
        batch_hash=_ID,
        pool_hash=_ID,
        alpha_ids={**_STR_LIST, "minItems": 1},
        track=_HUB_TRACK,
    ),
    "master_strategies": _tool(
        "List Master Regular strategies and parameter schemas.", kind="bridge"
    ),
    "master_runs": _tool(
        "List Master Regular runs for the current workspace.",
        "state? limit? cursor?",
        kind="bridge",
        limit=_MASTER_LIMIT,
    ),
    "master_run": _tool(
        "Read one Master Regular run detail and receipt summary.",
        "run_id",
        kind="bridge",
        run_id=_ID,
    ),
    "master_candidates": _tool(
        "Page Master Regular run candidates and membership state.",
        "run_id state? scope_id? limit? cursor?",
        kind="bridge",
        run_id=_ID,
        scope_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "master_evaluations": _tool(
        "Page scoped Master Regular evaluations.",
        "run_id candidate_id? scope_id? limit? cursor?",
        kind="bridge",
        run_id=_ID,
        candidate_id=_ID,
        scope_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "master_terms": _tool(
        "Page Master Regular training terms and rejection reasons.",
        "run_id candidate_id? limit? cursor?",
        kind="bridge",
        run_id=_ID,
        candidate_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "master_lineage": _tool(
        "Page directed Master Regular lineage edges for a candidate.",
        "run_id candidate_id limit? cursor?",
        kind="bridge",
        run_id=_ID,
        candidate_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "master_rounds": _tool(
        "Page Master Regular rounds and strategy transitions.",
        "run_id limit? cursor?",
        kind="bridge",
        run_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "master_evidence": _tool(
        "Page Master Regular track evidence and AC10 lock reasons.",
        "run_id evaluation_id? limit? cursor?",
        kind="bridge",
        run_id=_ID,
        evaluation_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "master_preflight": _tool(
        "Preview Master Regular preflight locally with zero external requests.",
        "run_id selection",
        kind="bridge",
        run_id=_ID,
        selection=_OBJECT,
    ),
    "master_create_run": _tool(
        "Create a local Master Regular draft run without spending quota.",
        "request_id draft",
        kind="edit",
        request_id=_ID,
        draft=_OBJECT,
    ),
    "master_import_history": _tool(
        "Preview or import historical records into a Master Regular run.",
        "run_id request_id expected_revision sources dry_run",
        kind="edit",
        run_id=_ID,
        request_id=_ID,
        expected_revision=_REV,
        sources={**_LIST, "minItems": 1, "maxItems": 100},
        dry_run={"type": "boolean"},
    ),
    "master_stage_candidates": _tool(
        "Stage candidate expressions into a Master Regular run locally.",
        "run_id request_id expected_revision expressions scope_ids",
        kind="edit",
        run_id=_ID,
        request_id=_ID,
        expected_revision=_REV,
        expressions={
            "type": "array",
            "minItems": 1,
            "maxItems": 50,
            "items": {**_TEXT, "maxLength": 30000},
        },
        scope_ids={**_STR_LIST, "minItems": 1, "maxItems": 8},
    ),
    "master_feed": _tool(
        "Preview or stage up to 200 typed formulas locally. Supply only spec constraints "
        "such as strategy, count, max_ops and field_novelty. Empty ID lists enable discovery.",
        "run_id request_id expected_revision scope_ids dataset_ids field_ids preview spec?",
        kind="edit",
        run_id=_ID,
        request_id=_ID,
        expected_revision=_REV,
        scope_ids=_STR_LIST,
        dataset_ids=_STR_LIST,
        field_ids=_STR_LIST,
        preview={"type": "boolean"},
        spec=_OBJECT,
    ),
    "master_quote": _tool(
        "Create a sealed Master Regular quote without approving execution.",
        "run_id request_id expected_revision selection",
        kind="edit",
        run_id=_ID,
        request_id=_ID,
        expected_revision=_REV,
        selection=_OBJECT,
    ),
    "master_propose_start": _tool(
        "Queue a human-reviewed proposal to start one quoted round.",
        "run_id expected_revision title idempotency_key quote_id seal",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        quote_id=_ID,
        seal=_SEAL,
    ),
    "master_propose_pause": _tool(
        "Queue a human-reviewed proposal to pause an active run.",
        "run_id expected_revision title idempotency_key",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
    ),
    "master_propose_resume": _tool(
        "Queue a human-reviewed proposal to resume or start a quoted round.",
        "run_id expected_revision title idempotency_key quote_id? seal?",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        quote_id=_ID,
        seal=_SEAL,
    ),
    "master_propose_stop": _tool(
        "Queue a human-reviewed proposal to stop new work and retain receipts.",
        "run_id expected_revision title idempotency_key",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
    ),
    "master_propose_switch_strategy": _tool(
        "Queue a human-reviewed proposal to switch Master strategy at a boundary.",
        "run_id expected_revision title idempotency_key strategy_id params seed term_ids reason",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        strategy_id={"enum": _STRATEGIES},
        params=_OBJECT,
        seed=_REV,
        term_ids=_STR_LIST,
        reason={**_TEXT, "maxLength": 500},
    ),
    "master_propose_reconcile": _tool(
        "Queue a human-reviewed proposal to reconcile one receipt by reads only.",
        "run_id expected_revision title idempotency_key receipt_id",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        receipt_id=_ID,
    ),
    "master_propose_verify": _tool(
        "Queue a human-reviewed proposal to run one quoted VERIFY round.",
        "run_id expected_revision title idempotency_key quote_id seal",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        quote_id=_ID,
        seal=_SEAL,
    ),
    "master_propose_catalog_refresh": _tool(
        "Queue a human-reviewed proposal to run one capped CATALOG refresh.",
        "run_id expected_revision title idempotency_key quote_id seal",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        quote_id=_ID,
        seal=_SEAL,
    ),
    "lab_overview": _tool(
        "Read unified project, BRAIN session, skills sync, approvals, Regular and SuperAlpha fleet overview (0 BRAIN calls).",
        kind="bridge",
    ),
    "super_vocab": _tool(
        "Read SuperAlpha SELECTION attributes, COMBO ops, STAT_MEMBERS, and concurrency/component limits.",
        kind="bridge",
    ),
    "super_strategies": _tool(
        "List Master SuperAlphas strategies and parameter schemas.", kind="bridge"
    ),
    "super_runs": _tool(
        "List Master SuperAlphas runs for the current workspace.",
        "state? limit? cursor?",
        kind="bridge",
        limit=_MASTER_LIMIT,
    ),
    "super_run": _tool(
        "Read one Master SuperAlphas run detail, budgets, scopes, and receipts.",
        "run_id",
        kind="bridge",
        run_id=_ID,
    ),
    "super_components": _tool(
        "Page staged SELECTION or COMBO components for a SuperAlpha run.",
        "run_id component_kind? limit? cursor?",
        kind="bridge",
        run_id=_ID,
        component_kind={"enum": ["SELECTION", "COMBO"]},
        limit=_MASTER_LIMIT,
    ),
    "super_pairs": _tool(
        "Page staged (selection, combo, scope) pairs for a SuperAlpha run.",
        "run_id state? scope_id? limit? cursor?",
        kind="bridge",
        run_id=_ID,
        scope_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "super_evaluations": _tool(
        "Page SuperAlpha pair evaluations and metrics.",
        "run_id pair_id? scope_id? limit? cursor?",
        kind="bridge",
        run_id=_ID,
        pair_id=_ID,
        scope_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "super_map": _tool(
        "Read the 8x8 MAP-Elites grid (Selection complexity x Combo ops) for a SuperAlpha run.",
        "run_id",
        kind="bridge",
        run_id=_ID,
    ),
    "super_rounds": _tool(
        "Page Master SuperAlphas rounds and immutable strategy transitions.",
        "run_id limit? cursor?",
        kind="bridge",
        run_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "super_manifests": _tool(
        "Page local 0-spend constituent source manifests and concentration diffs.",
        "run_id limit? cursor?",
        kind="bridge",
        run_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "super_evidence": _tool(
        "Read human-only SuperAlpha submission readiness evidence pack.",
        "run_id limit? cursor?",
        kind="bridge",
        run_id=_ID,
        limit=_MASTER_LIMIT,
    ),
    "super_create_run": _tool(
        "Create a local Master SuperAlphas draft run (0 BRAIN spend).",
        "request_id draft",
        kind="edit",
        request_id=_ID,
        draft=_OBJECT,
    ),
    "super_validate": _tool(
        "Validate SELECTION and COMBO expressions offline against hard SuperAlpha rules.",
        "selections? combos? own_only?",
        kind="edit",
        selections={"type": "array", "items": {"type": "string"}},
        combos={"type": "array", "items": {"type": "string"}},
        own_only={"type": "boolean"},
    ),
    "super_expand_templates": _tool(
        "Expand selection templates with variables/paired axes offline.",
        "templates variables paired? max_expressions?",
        kind="edit",
        templates={"type": "array", "items": _TEXT, "minItems": 1},
        variables=_OBJECT,
        paired={"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        max_expressions={"type": "integer", "minimum": 1, "maximum": 500},
    ),
    "super_stage": _tool(
        "Stage validated SELECTION/COMBO components and auto-pair locally.",
        "run_id request_id expected_revision scope_ids selections? combos? own_only? auto_pair?",
        kind="edit",
        run_id=_ID,
        request_id=_ID,
        expected_revision=_REV,
        scope_ids={**_STR_LIST, "minItems": 1, "maxItems": 8},
        selections={"type": "array", "items": {"type": "string"}},
        combos={"type": "array", "items": {"type": "string"}},
        own_only={"type": "boolean"},
        auto_pair={"type": "boolean"},
    ),
    "super_import_history": _tool(
        "Import historical SuperAlpha SimResults and adaptive trials locally for cache reuse.",
        "run_id request_id expected_revision dry_run? limit?",
        kind="edit",
        run_id=_ID,
        request_id=_ID,
        expected_revision=_REV,
        dry_run={"type": "boolean"},
        limit={"type": "integer", "minimum": 1, "maximum": 1000},
    ),
    "super_source_manifest": _tool(
        "Record a 0-BRAIN-spend constituent manifest for local concentration sensitivity.",
        "run_id request_id expected_revision study_key as_of selection combo scope_id members excluded?",
        kind="edit",
        run_id=_ID,
        request_id=_ID,
        expected_revision=_REV,
        study_key=_ID,
        selection=_TEXT,
        combo=_TEXT,
        scope_id=_ID,
        members={**_LIST, "minItems": 10},
        excluded={"type": "array", "items": _ID},
    ),
    "super_quote": _tool(
        "Seal a SuperAlpha quote (ROUND, SELECTION_PREVIEW, or SOURCE_SENSITIVITY).",
        "run_id request_id expected_revision selection",
        kind="edit",
        run_id=_ID,
        request_id=_ID,
        expected_revision=_REV,
        selection=_OBJECT,
    ),
    "super_propose_start": _tool(
        "Queue a human-reviewed proposal to start one quoted single-sim SuperAlpha round (conc <= 3).",
        "run_id expected_revision title idempotency_key quote_id seal",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        quote_id=_ID,
        seal=_SEAL,
    ),
    "super_propose_pause": _tool(
        "Queue a human-reviewed proposal to drain and pause a SuperAlpha run.",
        "run_id expected_revision title idempotency_key",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
    ),
    "super_propose_resume": _tool(
        "Queue a human-reviewed proposal to resume a SuperAlpha run.",
        "run_id expected_revision title idempotency_key quote_id? seal?",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        quote_id=_ID,
        seal=_SEAL,
    ),
    "super_propose_stop": _tool(
        "Queue a human-reviewed proposal to stop new SuperAlpha dispatches.",
        "run_id expected_revision title idempotency_key",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
    ),
    "super_propose_switch_strategy": _tool(
        "Queue a human-reviewed proposal to hot-swap SuperAlpha strategy at a round boundary.",
        "run_id expected_revision title idempotency_key strategy_id params seed reason",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        strategy_id={"enum": _SUPER_STRATEGIES},
        params=_OBJECT,
        seed=_REV,
        reason={**_TEXT, "maxLength": 500},
    ),
    "super_propose_reconcile": _tool(
        "Queue a human-reviewed proposal to reconcile one SuperAlpha receipt by reads only.",
        "run_id expected_revision title idempotency_key receipt_id",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        receipt_id=_ID,
    ),
    "super_propose_preview_selections": _tool(
        "Queue a human-reviewed proposal to check live BRAIN component counts (>= 10 usable).",
        "run_id expected_revision title idempotency_key quote_id seal",
        kind="propose",
        run_id=_ID,
        expected_revision=_REV,
        title={**_TEXT, "maxLength": 500},
        idempotency_key=_ID,
        quote_id=_ID,
        seal=_SEAL,
    ),
}
_TOOLS = {"ace_lab_" + key: spec for key, spec in _CATALOG.items()}


def tool_kind(name: str) -> str | None:
    return _TOOLS[name][0] if name in _TOOLS else None


def list_tool_descriptors() -> list[dict]:
    return [{"name": name, **spec} for name, (_, spec) in _TOOLS.items()]


def _proposal_result(state, row: Row, duplicate: bool) -> Row:
    result = {"pending_write_id": row["id"], "status": row["status"], "deduplicated": duplicate}
    if not duplicate and row["status"] == "approved":
        result["auto_approved"] = True
        if (receipt := state.pending.receipt(row)) is not None:
            result["receipt"] = receipt
    return result


def _invoke(state, thread: Row, tool: str, args: Row) -> Row:
    pid, tid = thread["project_id"], thread["id"]
    workspace, repo = state.workspace, state.repo
    if tool == "studio_context":
        return {"context": state.studio.get_context(pid)}
    if tool == "studio_stage_expressions":
        return state.studio.stage_expressions(pid, **args)
    if tool.startswith("studio_"):
        return {
            "studio_datasets": state.studio.list_datasets,
            "studio_fields": state.studio.list_fields,
            "studio_validate_expr": state.studio.validate_expr,
            "studio_results": state.studio.list_results,
            "studio_triage": state.studio.triage,
        }[tool](**args)
    # WEBVIEW_GUIDANCE limits routing to Community, official notices/docs, unavailable
    # Themes/competitions and human auth. Route alpha, catalog and simulation work locally.
    if tool.startswith("webview_"):
        op = tool.removeprefix("webview_")
        if state.webview.available:
            return webview.invoke(state.webview, op, args)
        if url := os.getenv("ACE_LAB_URL"):
            return webview.relay(url, pid, tid, op, args)
        raise webview.unavailable()
    if tool == "get_project":
        project = workspace.get_project_summary(pid)
        counts = project.pop("directories")
        return {
            "project": project,
            "counts": counts,
            "watches": state.watches.load_watches(pid),
            "dashboards": state.dashboards.list_dashboards(pid),
        }
    if tool == "list_notes":
        notes = workspace.list_notes(pid, **args)
        for note in notes:
            content = workspace.read_note(pid, note["slug"])
            note["title"] = content.partition("\n")[0].lstrip("# ").strip() or note["slug"]
        return {"notes": notes}
    if tool == "read_note":
        return {"slug": args["slug"], "content": workspace.read_note(pid, args["slug"])}
    if tool in _PROPOSALS:
        payload = {k: v for k, v in args.items() if k not in {"idempotency_key", "title"}}
        row, duplicate = state.pending.propose(
            pid,
            "agent:" + thread["agent_id"],
            _PROPOSALS[tool],
            args["title"],
            payload,
            args["idempotency_key"],
            tid,
        )
        result = _proposal_result(state, row, duplicate)
        if tool == "dashboard_draft" and row["kind"] == "dashboard":
            draft = json.loads(row["payload_json"])
            key = f"dash.draft.{pid}.{draft['slug']}"
            if row["status"] == "pending" and not duplicate:
                repo.kv_set(key, {"title": row["title"], **draft})
            result["draft_key"] = key
        return result
    if tool == "list_skills":
        fields = (
            "id", "name", "category", "description", "version", "recommended_personas", "references"
        )
        return {
            "skills": [
                {key: skill[key] for key in fields}
                for skill in state.skills.get_project_skills(pid)["skills"]
                if skill["enabled"]
            ]
        }
    if tool == "playbook":
        return {"name": args["name"], "content": state.skills.load_playbook(**args)}
    if tool == "skill":
        return {
            "name": args["name"],
            "component": args.get("component", "SKILL.md"),
            "content": state.skills.load_skill(**args),
        }
    if tool == "split":
        run = state.splits.execute_split(tid, **args)
        return {
            "split_run_id": run["id"],
            "state": run["state"],
            "children": [p["child_thread_id"] for p in json.loads(run["parts_json"])],
        }
    if tool == "run_gate":
        item = repo.get("research_items", args["research_item_id"])
        if not item or item["project_id"] != pid:
            raise KeyError("research_item")
        run = state.gates.run_gate(**args)
        return {
            "gate_run_id": run["id"],
            "passed": bool(run["passed"]),
            "checks": json.loads(run["checks_json"]),
            "summary": run["summary"],
        }
    if tool == "ui_view":
        return {"view": repo.kv_get("ui.view." + pid)}
    if tool == "ui_cmd":
        result = {"command_id": new_id(), "status": "queued"}
        command = {**result, **args}
        repo.kv_set("ui.cmd." + pid, command)
        state.events.publish_sync("ui.cmd", command, project_id=pid, thread_id=tid)
        return result
    if tool == "alpha_leaderboard":
        return state.studio.alpha_rankings(**args)
    if tool == "alpha_dossier":
        return state.studio.alpha_dossier(**args)
    if tool == "local_pnl_corr":
        return state.studio.local_pnl_corr(**args)
    if tool == "lab_overview":
        from ..api.routes.overview import build_project_overview

        return build_project_overview(state, pid)
    if tool == "hub_overview":
        return state.submission_hub.overview(**args)
    if tool in _MASTER_PROPOSALS or tool in _HUB_PROPOSALS:
        hub = tool in _HUB_PROPOSALS
        action = (_HUB_PROPOSALS if hub else _MASTER_PROPOSALS)[tool]
        params = {k: v for k, v in args.items() if k not in {"idempotency_key", "title"}}
        row, duplicate = state.pending.propose(
            pid,
            "agent:" + thread["agent_id"],
            "submission_proposal" if hub else "master_proposal",
            args["title"],
            {"action": action, "params": params},
            args["idempotency_key"],
            tid,
        )
        return _proposal_result(state, row, duplicate)
    if tool.startswith("master_"):
        actor = "agent:" + thread["agent_id"]
        op = tool.removeprefix("master_")
        return getattr(state.master_regular, op)(**args, project_id=pid, actor=actor)
    if tool in _SUPER_PROPOSALS:
        action = _SUPER_PROPOSALS[tool]
        params = {k: v for k, v in args.items() if k not in {"idempotency_key", "title"}}
        row, duplicate = state.pending.propose(
            pid,
            "agent:" + thread["agent_id"],
            "super_proposal",
            args["title"],
            {"action": action, "params": params},
            args["idempotency_key"],
            tid,
        )
        return _proposal_result(state, row, duplicate)
    if tool.startswith("super_"):
        actor = "agent:" + thread["agent_id"]
        op = tool.removeprefix("super_")
        if op == "components" and "component_kind" in args:
            args = {k: v for k, v in args.items() if k != "component_kind"} | {
                "kind": args["component_kind"]
            }
        return getattr(state.master_super, op)(**args, project_id=pid, actor=actor)
    if tool == "katyusha_overview":
        return state.bridge.overview()
    if tool == "katyusha_query":
        return state.bridge.query(**args)
    raise ValueError("unknown_tool")


def _error(code: str) -> Row:
    return {"isError": True, "error": {"code": code, "message": code.replace("_", " ")}}


def _stdio_state():
    from ..api.app import build_services

    return build_services(Settings.from_env(), relay=True)


def dispatch_tool(
    name: str,
    arguments: Row,
    *,
    state=None,
    project_id: str | None = None,
    thread_id: str | None = None,
) -> Row:
    start = monotonic()
    tid = thread_id if thread_id is not None else os.getenv("ACE_LAB_THREAD_ID")
    pid = project_id if project_id is not None else os.getenv("ACE_LAB_PROJECT_ID")
    if not tid or ((state is None or thread_id is None) and not os.getenv("ACE_LAB_HOME")):
        return _error("access_denied")
    if state is None:
        state = _stdio_state()
    thread = state.repo.get("agent_threads", tid)
    if not thread:
        return _error("access_denied")
    token = state.settings.katyusha_token
    kind, spec = _TOOLS.get(name, ("execute", None))
    reason = None
    if pid != thread["project_id"] or contains_key(arguments, _SCOPE):
        reason = "scope_override"
    elif spec is None:
        reason = "zero_auto_submit" if name.startswith("ace_lab_hub_") else "unknown_tool"
    elif not isinstance(arguments, dict):
        reason = "invalid_arguments"
    decision, source = state.permissions.check(tid, name, kind, arguments, deny_reason=reason)
    tool = name.removeprefix("ace_lab_")
    safe_args = redact_obj(arguments, token)
    try:
        if decision == "deny":
            code = "access_denied"
            if source in ("unknown_tool", "invalid_arguments"):
                code = source
            elif tool == "katyusha_query" and source == "zero_auto_submit":
                code = "bridge_forbidden"
            elif source == "zero_auto_submit" and (
                tool in {"alpha_leaderboard", "alpha_dossier", "local_pnl_corr"}
                or tool.startswith(("webview_", "studio_", "master_", "super_", "hub_"))
            ):
                code = source
            result = _error(code)
        elif tool == "run_gate" and contains_key(arguments, FORBIDDEN):
            result = _error("gate_override_forbidden")
        elif not Draft202012Validator(spec["inputSchema"]).is_valid(arguments):
            result = _error("invalid_arguments")
        elif safe_args != arguments and tool in {"alpha_dossier", "local_pnl_corr"}:
            result = {**_error("secret_forbidden"), "brain_calls": 0}
        elif safe_args != arguments and (
            tool in _PROPOSALS or tool in _MASTER_PROPOSALS or tool in _SUPER_PROPOSALS
            or tool in _HUB_PROPOSALS
        ):
            result = _error("secret_forbidden")
        else:
            with submission_scope(state.auto_approve, pid):
                result = redact_obj(_invoke(state, thread, tool, safe_args), token)
    except BridgeError as exc:
        result = _error(exc.code)
    except PermissionError:
        result = _error("access_denied")
    except (KeyError, FileNotFoundError):
        result = _error("not_found")
    except (ValueError, TypeError, sqlite3.IntegrityError) as exc:
        result = _error(
            str(exc)
            if str(exc) in {"split_limit_exceeded", "secret_forbidden"}
            else "invalid_arguments"
        )
    except Exception:  # noqa: BLE001 - audit unexpected service failures without private details
        # Never forward raw adapter, filesystem or HTTP exceptions to an agent.
        result = _error("internal_error")
    code = result.get("error", {}).get("code")
    canonical = json.dumps(safe_args, sort_keys=True, separators=(",", ":"))
    outcome = (
        "denied" if decision == "deny" or code == "access_denied" else "error" if code else "ok"
    )
    state.repo.record_tool_call(
        tid,
        "lab",
        redact_obj(name, token).replace("\0", "")[:120] or "unknown",
        outcome,
        int((monotonic() - start) * 1000),
        hashlib.sha256(canonical.encode()).hexdigest(),
        len(json.dumps(result).encode()),
        error_code=code,
    )
    return result


async def serve_stdio() -> None:
    server = Server("ace-lab")
    state = _stdio_state()

    @server.list_tools()
    async def list_tools():
        return [Tool(**descriptor) for descriptor in list_tool_descriptors()]

    # Validate inside dispatch so malformed and denied requests are audited, too.
    @server.call_tool(validate_input=False)
    async def call(name: str, arguments: dict):
        result = await asyncio.to_thread(dispatch_tool, name, arguments, state=state)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result))],
            structuredContent=result,
            isError=result.get("isError", False),
        )

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())
