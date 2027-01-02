"""Validate proposals and serialize file changes with their SQLite transitions."""

import hashlib
import json
import logging
import re
import tomllib
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from ..api.events import EventHub
from ..bridge.katyusha import (
    PROPOSAL_ACTIONS,
    BridgeError,
    KatyushaBridge,
    forbidden,
    valid_region,
    validate_action,
)
from ..bridge.master_regular import MasterRegularBridge, validate_master_proposal
from ..bridge.master_super import MasterSuperBridge, validate_master_super_proposal
from ..bridge.submission_hub import SubmissionHubBridge, validate_submission_proposal
from ..config import ensure_safe_subpath
from ..dashboards.watches import WatchService, _validate
from ..db.repository import Row
from ..redaction import redact_obj
from ..workspace.manager import WorkspaceManager
from .auto_approve import AutoApproveService, submission_scope

_RECEIPT_KINDS = {"bridge_proposal", "master_proposal", "super_proposal", "submission_proposal"}
_KINDS = {"note", "memory", "watch", "dashboard"} | _RECEIPT_KINDS
_MEMORY = "profile/memory/lessons.md"


def _text(data: Row, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid {key}")
    return value


def _toml(value) -> str:
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml, value)) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml(k)} = {_toml(v)}" for k, v in value.items()) + " }"
    if value is None:
        raise ValueError("Null is not a TOML value")
    return json.dumps(value, ensure_ascii=False, allow_nan=False).replace("\x7f", "\\u007f")


def _table(name: str, fields: Row) -> str:
    return f"\n[[{name}]]\n" + "".join(f"{_toml(k)} = {_toml(v)}\n" for k, v in fields.items())


def _path(root: Path, target: str) -> Path:
    path = ensure_safe_subpath(root, target)
    if path != root / target or (
        path.exists() and (not path.is_file() or path.stat().st_nlink != 1)
    ):
        raise ValueError("Unsafe write target")
    return path


def _read(path: Path) -> str | None:
    return path.read_bytes().decode("utf-8") if path.exists() else None


def _write(path: Path, content: str | None) -> None:
    if content is None:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))


def _hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _proposal(data: Row) -> Row:
    if not isinstance(data, dict) or forbidden(data.get("region")):
        raise ValueError("Invalid bridge proposal")
    action = data.get("action", "stage_draft")
    if action not in PROPOSAL_ACTIONS:
        raise ValueError("Invalid bridge selector")
    if action == "stage_draft":
        params = data.get("params", {})
        extra = {k: v for k, v in data.items() if k not in ("action", "params", "region")}
        if (
            ("action" in data and extra)
            or forbidden(extra, selectors=True)
            or not isinstance(params, dict)
            or forbidden(params, selectors=True)
            or ("region" in data and not valid_region(data["region"]))
        ):
            raise ValueError("Invalid local draft")
        if extra:
            if extra.keys() & params.keys():
                raise ValueError("Conflicting draft fields")
            return {
                "action": action,
                "params": {**extra, **params},
                **({"region": data["region"]} if "region" in data else {}),
            }
        return {**data, "action": action, "params": params}
    if data.keys() != {"action", "region", "params"}:
        raise ValueError("Invalid bridge proposal fields")
    validate_action(action, data["region"], data["params"])
    return data


def _target(pending_id: str, kind: str = "bridge_proposal") -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", pending_id):
        raise ValueError("Invalid pending id")
    if kind not in _RECEIPT_KINDS:
        raise ValueError("Invalid receipt kind")
    folder = kind + "s"
    return f".ace-lab/state/{folder}/{pending_id}.json"


def _master_proposal(data: Row) -> Row:
    if not isinstance(data, dict) or set(data) != {"action", "params"}:
        raise ValueError("Invalid master proposal fields")
    action = data["action"]
    params = validate_master_proposal(action, data["params"])
    return {"action": action, "params": params}


def _super_proposal(data: Row) -> Row:
    if not isinstance(data, dict) or set(data) != {"action", "params"}:
        raise ValueError("Invalid super proposal fields")
    action = data["action"]
    params = validate_master_super_proposal(action, data["params"])
    return {"action": action, "params": params}


class PendingWriteService:
    def __init__(
        self,
        workspace: WorkspaceManager,
        events: EventHub | None = None,
        bridge: KatyushaBridge | None = None,
        master_regular: MasterRegularBridge | None = None,
        master_super: MasterSuperBridge | None = None,
        submission_hub: SubmissionHubBridge | None = None,
        on_resolved: Callable[[Row, Row | None], None] | None = None,
        auto_approve: AutoApproveService | None = None,
    ):
        self.bridge = bridge
        self.master_regular = master_regular
        self.master_super = master_super
        self.submission_hub = submission_hub
        self.workspace = workspace
        self.repo = workspace.repo
        self.events = events
        self.on_resolved = on_resolved
        self.auto_approve = auto_approve

    def _notify_resolved(self, row: Row, receipt: Row | None) -> None:
        if self.on_resolved is not None:
            try:
                self.on_resolved(row, receipt)
            except Exception:  # noqa: BLE001 - the write has already committed
                logging.getLogger(__name__).warning("Resolution callback failed for %s", row["id"])

    def _publish(self, event: str, row: Row):
        if self.events:
            self.events.publish_sync(
                event, row, project_id=row["project_id"], thread_id=row["thread_id"]
            )

    def _safe(self, value):
        if redact_obj(value, self.workspace.settings.katyusha_token) != value:
            raise ValueError("secret_forbidden")

    def _dashboard(self, root: Path, title: str, data: Row) -> str:
        self.workspace._note_path(root, _text(data, "slug"))
        blocks = data.get("blocks")
        if not isinstance(blocks, list) or not blocks:
            raise ValueError("Expected dashboard blocks")
        content = f"title = {_toml(title)}\n"
        for block in blocks:
            if (
                not isinstance(block, dict)
                or type(block.get("width")) is not int
                or not 1 <= block["width"] <= 12
            ):
                raise ValueError("Invalid dashboard block width")
            kind = block.get("kind")
            if kind in ("figure", "bars", "table"):
                _text(block, "watch")
                _text(block, "part")
            elif kind == "note":
                self.workspace._note_path(root, _text(block, "note"))
            elif kind == "embed":
                ensure_safe_subpath(root, _text(block, "path"))
            elif kind != "suggest":
                raise ValueError("Invalid dashboard block kind")
            content += _table("blocks", block)
        tomllib.loads(content)
        return content

    def _watch(self, root: Path, title: str, data: Row) -> Row:
        script = _text(data, "script").replace("\\", "/")
        if not re.fullmatch(r"scripts/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.py", script):
            raise ValueError("Invalid watch script path")
        _path(root, script)
        if "script_content" in data:
            _text(data, "script_content")
        return _validate(
            root,
            {
                "id": _text(data, "watch_id"),
                "title": title,
                "script": script,
                "schedule": data.get("schedule", "manual"),
                "paused": data.get("paused", False),
                "timeout_seconds": data.get("timeout_seconds", 30),
            },
        )

    def propose(
        self,
        project_id: str,
        author: str,
        kind: str,
        title: str,
        payload: Row,
        idempotency_key: str,
        thread_id: str | None = None,
    ) -> tuple[Row, bool]:
        if kind not in _KINDS or not isinstance(payload, dict):
            raise ValueError("Invalid proposal")
        self._safe([author, title, payload, idempotency_key])
        root = self.workspace.root(project_id)
        if kind == "dashboard":
            self._dashboard(root, title, payload)
        elif kind == "note":
            self.workspace._note_path(root, _text(payload, "slug"))
            _text(payload, "body")
        elif kind == "memory":
            _text(payload, "lesson")
        elif kind == "watch":
            self._watch(root, title, payload)
        elif kind == "bridge_proposal":
            payload = _proposal(payload)
        elif kind == "master_proposal":
            payload = _master_proposal(payload)
        elif kind == "super_proposal":
            payload = _super_proposal(payload)
        elif kind == "submission_proposal":
            payload = validate_submission_proposal(payload)
        row, duplicate = self.repo.create_pending_write(
            project_id, author, kind, title, payload, idempotency_key, thread_id
        )
        if not duplicate:
            self._publish("pending.created", row)
            if self.auto_approve is not None:
                outcome = self.auto_approve.maybe_approve(self, row)
                if outcome.get("approved") and outcome.get("row"):
                    row = outcome["row"]
        return row, duplicate

    def _plan(self, root: Path, row: Row, *, actor: str = "human") -> dict[str, str]:
        data = json.loads(row["payload_json"])
        kind = row["kind"]
        if kind == "note":
            path = self.workspace._note_path(root, _text(data, "slug"))
            return {path.relative_to(root).as_posix(): _text(data, "body")}
        if kind == "memory":
            previous = _read(_path(root, _MEMORY)) or ""
            line = " ".join(_text(data, "lesson").splitlines())
            if data.get("rationale"):
                line += " — " + " ".join(_text(data, "rationale").splitlines())
            separator = "\n" if previous and not previous.endswith("\n") else ""
            return {_MEMORY: f"{previous}{separator}- {line}\n"}
        if kind == "watch":
            watch = self._watch(root, row["title"], data)
            watches = WatchService(self.workspace).load_watches(row["project_id"])
            if any(w["id"] == watch["id"] for w in watches):
                raise ValueError("Duplicate watch id")
            target = ".ace-lab/config/watches.toml"
            previous = _read(_path(root, target))
            if previous is None:
                previous = _read(_path(root, "config/watches.toml")) or ""
            config = previous + _table("watch", watch)
            tomllib.loads(config)
            files = {target: config}
            if "script_content" in data:
                files[watch["script"]] = data["script_content"]
            return files
        if kind == "dashboard":
            content = self._dashboard(root, row["title"], data)
            return {f".ace-lab/config/dashboards/{data['slug']}.toml": content}
        if kind == "bridge_proposal":
            data = _proposal(data)
            self._safe(data)
            target = _target(row["id"])
            if _path(root, target).exists():
                raise ValueError("Proposal artifact already exists")
            action = data["action"]
            if action == "stage_draft":
                receipt = {"status": "staged", "payload": data, "pending_id": row["id"]}
            else:
                if self.bridge is None:
                    raise BridgeError("bridge_offline", "Katyusha bridge unavailable")
                request_id = str(uuid5(NAMESPACE_URL, f"ace-lab-pending:{row['id']}"))
                response = self.bridge.execute_approved_action(
                    action, data["region"], data["params"], request_id
                )
                receipt = {
                    "status": "dispatched",
                    "action": action,
                    "region": data["region"],
                    "request_id": request_id,
                    "response": response,
                    "pending_id": row["id"],
                }
            return {target: json.dumps(receipt, allow_nan=False)}
        if kind == "master_proposal":
            data = _master_proposal(data)
            self._safe(data)
            target = _target(row["id"], kind="master_proposal")
            if _path(root, target).exists():
                raise ValueError("Proposal artifact already exists")
            if self.master_regular is None:
                raise BridgeError("studio_offline", "Master Regular bridge unavailable")
            request_id = f"pw_{row['id']}"
            review_ref = f"rv_{row['id']}"
            response = self.master_regular.execute_control(
                data["action"],
                data["params"],
                request_id=request_id,
                review_ref=review_ref,
                project_id=row["project_id"],
                actor=row["author"],
            )
            receipt = {
                "status": "dispatched",
                "kind": "master_proposal",
                "action": data["action"],
                "request_id": request_id,
                "review_ref": review_ref,
                "response": response,
                "pending_id": row["id"],
            }
            return {target: json.dumps(receipt, allow_nan=False)}
        if kind == "super_proposal":
            data = _super_proposal(data)
            self._safe(data)
            target = _target(row["id"], kind="super_proposal")
            if _path(root, target).exists():
                raise ValueError("Proposal artifact already exists")
            if self.master_super is None:
                raise BridgeError("studio_offline", "Master SuperAlphas bridge unavailable")
            request_id = f"pw_{row['id']}"
            review_ref = f"rv_{row['id']}"
            response = self.master_super.execute_control(
                data["action"],
                data["params"],
                request_id=request_id,
                review_ref=review_ref,
                project_id=row["project_id"],
                actor=row["author"],
            )
            receipt = {
                "status": "dispatched",
                "kind": "super_proposal",
                "action": data["action"],
                "request_id": request_id,
                "review_ref": review_ref,
                "response": response,
                "pending_id": row["id"],
            }
            return {target: json.dumps(receipt, allow_nan=False)}
        if kind == "submission_proposal":
            data = validate_submission_proposal(data)
            self._safe(data)
            target = _target(row["id"], kind)
            if _path(root, target).exists():
                raise ValueError("Proposal artifact already exists")
            hub = self.submission_hub
            if hub is None:
                raise BridgeError("studio_offline", "Submission Hub unavailable")
            action, params = data["action"], data["params"]
            request_id = f"{actor}_pw_{row['id']}"
            if action == "classify_and_stage":
                response = hub.classify_and_stage(**params)
            elif action == "create_review_preview":
                response = hub.create_review_preview(**params)
            elif action == "dispatch_review_batch":
                response = hub.dispatch_review_batch(
                    params["batch_id"], params["batch_hash"], params["pool_hash"],
                    confirmation_id=request_id,
                )
            else:
                raise ValueError("Invalid submission action")
            receipt = {
                "status": "dispatched",
                "kind": kind,
                "action": action,
                "actor": actor,
                "thread_id": row.get("thread_id"),
                "request_id": request_id,
                "response": response,
                "pending_id": row["id"],
            }
            return {target: json.dumps(receipt, allow_nan=False)}
        raise ValueError("Invalid proposal kind")

    def receipt(self, row: Row) -> Row | None:
        if row["kind"] not in _RECEIPT_KINDS or row["status"] not in ("approved", "undone"):
            return None
        try:
            target = _target(row["id"], kind=row["kind"])
            if row["result_ref"] != target:
                return None
            path = _path(self.workspace.root(row["project_id"]), target)
            content = _read(path)
            if content is None:
                return None
            receipt = json.loads(content)
            if not isinstance(receipt, dict) or receipt.get("pending_id") != row["id"]:
                return None
            # Authenticate the original receipt against the committed undo record.
            # Undo changes only its local status, retaining the original hash.
            original = "dispatched" if "request_id" in receipt else "staged"
            if receipt.get("status") != ("undone" if row["status"] == "undone" else original):
                return None
            undo = self.repo.get_write_undo(row["id"])
            (change,) = json.loads(undo["changes_json"])
            if row["status"] == "undone":
                content = json.dumps({**receipt, "status": original})
            if change["target"] != target or change["new_content_hash"] != _hash(content):
                return None
            return redact_obj(receipt, self.workspace.settings.katyusha_token)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            return None

    def _release_dispatch(self, pending_id: str) -> None:
        with self.repo.connection(write=True) as db:
            db.execute("UPDATE pending_writes SET result_ref=NULL WHERE id=? AND status='pending' "
                       "AND result_ref='dispatching'", (pending_id,))

    def _transition(self, pending_id: str, status: str, *, reserve: Callable | None = None) -> Row:
        # Compensate every file if a later write or the database commit fails.
        with ExitStack() as rollback:
            with self.repo.connection(write=True) as db:
                row = self.repo.get("pending_writes", pending_id)
                if not row:
                    raise KeyError(pending_id)
                undoing = status == "undone"
                if row["status"] != ("approved" if undoing else "pending"):
                    raise ValueError("invalid_pending_status")
                if not undoing and row["result_ref"] == "dispatching":
                    raise ValueError("invalid_pending_status")
                # Check policy and reserve usage before releasing the project write lock.
                if reserve is not None and not reserve(db, row):
                    return row
                root = (
                    self.workspace.settings.home
                    if row["kind"] == "memory"
                    else self.workspace.root(row["project_id"])
                )
                if undoing:
                    undo = self.repo.get_write_undo(pending_id)
                    changes = json.loads(undo["changes_json"])
                    files = {
                        c["target"]: c["previous_content"] if c["existed"] else None
                        for c in changes
                    }
                elif row["kind"] == "submission_proposal":
                    dispatch = json.loads(row["payload_json"])["action"] == "dispatch_review_batch"
                    actor = "human"
                    if reserve is not None:
                        actor = "bot_auto_submit" if dispatch else "auto_approve"
                    if dispatch:
                        # Claim across processes, but let operators change policy during BRAIN I/O.
                        db.execute("UPDATE pending_writes SET result_ref='dispatching' WHERE id=?", (pending_id,))
                        db.commit()
                        rollback.callback(self._release_dispatch, pending_id)
                    with submission_scope(self.auto_approve, row["project_id"], actor=actor, row=row):
                        files = self._plan(root, row, actor=actor)
                    if dispatch:
                        db.execute("BEGIN IMMEDIATE")
                    changes = []
                else:
                    files = self._plan(root, row)
                    changes = []
                planned = {}
                for index, (target, content) in enumerate(files.items()):
                    path = _path(root, target)
                    current = _read(path)
                    if (
                        not undoing
                        and row["kind"] in _RECEIPT_KINDS
                        and current is not None
                    ):
                        raise ValueError("write_conflict")
                    if undoing:
                        if current is None or _hash(current) != changes[index]["new_content_hash"]:
                            raise ValueError("write_conflict")
                        if row["kind"] in _RECEIPT_KINDS:
                            content = json.dumps({**json.loads(current), "status": "undone"})
                    else:
                        self._safe([current, content])
                        changes.append(
                            {
                                "target": target,
                                "existed": current is not None,
                                "previous_content": current,
                                "new_content_hash": _hash(content),
                            }
                        )
                    planned[path] = current, content
                resolved = self.repo.resolve_pending_write(
                    pending_id, status, changes=changes, result_ref=next(iter(files)), connection=db
                )
                for path, (current, content) in planned.items():
                    rollback.callback(_write, path, current)
                    _write(path, content)
            rollback.pop_all()
        self._publish("pending.resolved", resolved)
        if status == "approved":
            self._notify_resolved(resolved, self.receipt(resolved))
        return resolved

    def approve(self, pending_id: str, *, reserve: Callable | None = None) -> Row:
        return self._transition(pending_id, "approved", reserve=reserve)

    def reject(self, pending_id: str) -> Row:
        with self.repo.connection(write=True) as db:
            pending = self.repo.get("pending_writes", pending_id)
            if pending and (pending["status"] != "pending" or pending["result_ref"] == "dispatching"):
                raise ValueError("invalid_pending_status")
            row = self.repo.resolve_pending_write(pending_id, "rejected", connection=db)
        self._publish("pending.resolved", row)
        self._notify_resolved(row, None)
        return row

    def undo(self, pending_id: str) -> Row:
        return self._transition(pending_id, "undone")
