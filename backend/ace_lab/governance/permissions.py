"""Apply hard ceilings before consulting the editable ACP policy."""

import re
from urllib.parse import unquote

from ..bridge.katyusha import OUTPUTS, PROPOSAL_ACTIONS, forbidden
from ..config import Settings, load_toml
from ..db.repository import LabRepository
from ..redaction import redact_obj

_KINDS = {"read", "edit", "execute", "propose", "split", "bridge"}
_WEBVIEW_WRITES = {"ace_lab_webview_open", "ace_lab_webview_act"}
_HUB_BRIDGE = {"ace_lab_hub_overview"}
_HUB_PROPOSES = {
    "ace_lab_hub_propose_stage",
    "ace_lab_hub_propose_review",
    "ace_lab_hub_propose_dispatch",
}
_MASTER_BRIDGE = {
    "ace_lab_master_strategies",
    "ace_lab_master_runs",
    "ace_lab_master_run",
    "ace_lab_master_candidates",
    "ace_lab_master_evaluations",
    "ace_lab_master_terms",
    "ace_lab_master_lineage",
    "ace_lab_master_rounds",
    "ace_lab_master_evidence",
    "ace_lab_master_preflight",
}
_MASTER_EDITS = {
    "ace_lab_master_create_run",
    "ace_lab_master_import_history",
    "ace_lab_master_stage_candidates",
    "ace_lab_master_feed",
    "ace_lab_master_quote",
}
_MASTER_PROPOSES = {
    "ace_lab_master_propose_start",
    "ace_lab_master_propose_pause",
    "ace_lab_master_propose_resume",
    "ace_lab_master_propose_stop",
    "ace_lab_master_propose_switch_strategy",
    "ace_lab_master_propose_reconcile",
    "ace_lab_master_propose_verify",
    "ace_lab_master_propose_catalog_refresh",
}
_SUPER_BRIDGE = {
    "ace_lab_lab_overview",
    "ace_lab_super_vocab",
    "ace_lab_super_strategies",
    "ace_lab_super_runs",
    "ace_lab_super_run",
    "ace_lab_super_components",
    "ace_lab_super_pairs",
    "ace_lab_super_evaluations",
    "ace_lab_super_map",
    "ace_lab_super_rounds",
    "ace_lab_super_manifests",
    "ace_lab_super_evidence",
}
_SUPER_EDITS = {
    "ace_lab_super_create_run",
    "ace_lab_super_validate",
    "ace_lab_super_expand_templates",
    "ace_lab_super_stage",
    "ace_lab_super_import_history",
    "ace_lab_super_source_manifest",
    "ace_lab_super_quote",
}
_SUPER_PROPOSES = {
    "ace_lab_super_propose_start",
    "ace_lab_super_propose_pause",
    "ace_lab_super_propose_resume",
    "ace_lab_super_propose_stop",
    "ace_lab_super_propose_switch_strategy",
    "ace_lab_super_propose_reconcile",
    "ace_lab_super_propose_preview_selections",
}


def _final_selector(value):
    if isinstance(value, dict):
        return any(_final_selector(k) or _final_selector(v) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return any(_final_selector(item) for item in value)
    if not isinstance(value, str):
        return False
    for _ in range(4):
        decoded = unquote(value)
        if decoded == value:
            return "confirm" in re.sub("[^a-z]", "", value.casefold()) or forbidden(value)
        value = decoded
    return True


class PermissionService:
    def __init__(self, settings: Settings, repo: LabRepository):
        self.settings = settings
        self.repo = repo

    def evaluator(self, name: str, kind: str, args: dict) -> tuple[str, str]:
        # ACP applies its own thread ceiling and logs the final decision after cancellation.
        if kind not in _KINDS:
            return "deny", "unknown_tool"
        if name in _WEBVIEW_WRITES and kind != "execute":
            return "deny", "invalid_arguments"
        if name == "ace_lab_studio_stage_expressions" and kind != "edit":
            return "deny", "invalid_arguments"
        if name == "ace_lab_alpha_leaderboard":
            if kind != "bridge":
                return "deny", "invalid_arguments"
            # This exact ranking preset is a filter on a fixed GET endpoint.
            if args.get("preset") == "submit_ready":
                args = {k: v for k, v in args.items() if k != "preset"}
        if name in _WEBVIEW_WRITES and _final_selector(args):
            return "deny", "zero_auto_submit"
        if name in {"confirm", "ace_lab_confirm"}:
            return "deny", "zero_auto_submit"
        if name.startswith("ace_lab_hub_"):
            if name not in _HUB_BRIDGE | _HUB_PROPOSES:
                return "deny", "zero_auto_submit"
            if kind != ("bridge" if name in _HUB_BRIDGE else "propose"):
                return "deny", "invalid_arguments"
            if name in _HUB_PROPOSES:
                args = {
                    k: v for k, v in args.items()
                    if k not in {"title", "rationale", "idea_rationale"} or not isinstance(v, str)
                }
            if _final_selector(args):
                return "deny", "zero_auto_submit"
        if name in _MASTER_BRIDGE and kind != "bridge":
            return "deny", "invalid_arguments"
        if name in _MASTER_EDITS and kind != "edit":
            return "deny", "invalid_arguments"
        if name in _MASTER_PROPOSES and kind != "propose":
            return "deny", "invalid_arguments"
        if name.startswith("ace_lab_master_") and name not in (
            _MASTER_BRIDGE | _MASTER_EDITS | _MASTER_PROPOSES
        ):
            return "deny", "zero_auto_submit"
        if name.startswith("ace_lab_master_") and _final_selector(args):
            return "deny", "zero_auto_submit"
        if name in _SUPER_BRIDGE and kind != "bridge":
            return "deny", "invalid_arguments"
        if name in _SUPER_EDITS and kind != "edit":
            return "deny", "invalid_arguments"
        if name in _SUPER_PROPOSES and kind != "propose":
            return "deny", "invalid_arguments"
        if name.startswith("ace_lab_super_") and name not in (
            _SUPER_BRIDGE | _SUPER_EDITS | _SUPER_PROPOSES
        ):
            return "deny", "zero_auto_submit"
        if name.startswith("ace_lab_super_") and _final_selector(args):
            return "deny", "zero_auto_submit"
        if name.startswith("katyusha_") and name not in OUTPUTS:
            return "deny", "zero_auto_submit"
        if name == "ace_lab_katyusha_query" and (
            not isinstance(args.get("tool"), str) or args["tool"] not in OUTPUTS
        ):
            return "deny", "zero_auto_submit"
        if name == "ace_lab_propose_bridge_action":
            if kind != "propose" or args.get("action") not in PROPOSAL_ACTIONS:
                return "deny", "zero_auto_submit"
            args = {k: v for k, v in args.items() if k != "action"}
            if forbidden(args.get("params"), selectors=True) or _final_selector(args):
                return "deny", "zero_auto_submit"
        if forbidden(name) or forbidden(args):
            return "deny", "zero_auto_submit"
        path = self.settings.config_dir / "permissions.toml"
        try:
            mode = load_toml(path).get("mode", "ask") if path.is_file() else "ask"
        except (ValueError, OSError):
            mode = "ask"
        if mode not in ("auto", "edits", "ask"):
            mode = "ask"
        allow = (
            kind in {"read", "bridge"}
            or mode == "auto"
            or (
                mode == "edits"
                and (kind in {"edit", "propose", "split"} or name in _WEBVIEW_WRITES)
            )
        )
        return ("allow" if allow else "deny"), f"mode:{mode}"

    def check(
        self,
        thread_id: str,
        tool_name: str,
        tool_kind: str,
        args: dict | None = None,
        *,
        deny_reason: str | None = None,
    ) -> tuple[str, str]:
        thread = self.repo.get("agent_threads", thread_id)
        if not thread:
            raise KeyError(thread_id)
        if deny_reason:
            decision, source = "deny", deny_reason
        elif thread["access"] == "read" and tool_kind not in {"read", "bridge"}:
            decision, source = "deny", "access:read"
        else:
            decision, source = self.evaluator(tool_name, tool_kind, args or {})
        self.repo.log_permission(
            thread_id,
            redact_obj(tool_name, self.settings.katyusha_token).replace("\0", "")[:120]
            or "unknown",
            tool_kind if tool_kind in _KINDS else "execute",
            decision,
            source,
        )
        return decision, source
