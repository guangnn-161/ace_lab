"""Portable project handoff with structured redaction before serialization."""

import json
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from ..db.repository import Row
from ..redaction import is_secret_filename, redact_obj, redact_text
from .manager import WorkspaceManager


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)


def _handoff(data: Row, notes: list[str]) -> str:
    project = data["project"]
    lines = [
        f"# {project['name']}",
        "",
        f"Project ID: {project['id']}",
        f"Research type: {project['research_type']}",
        f"Created: {project['created_at']}",
        f"Threads: {len(data['agent_threads'])}",
        "",
        "## Notes",
        *[f"- {note}" for note in notes],
        "",
        "## Research items and gates",
    ]
    for item in data["research_items"]:
        lines.append(f"- {item['title']} ({item['status']}, {item['verdict'] or 'unverified'})")
    for gate in data["gate_runs"]:
        lines.append(
            f"- {gate['gate_name']} ({'pass' if gate['passed'] else 'fail'}) — {gate['summary']}"
        )
    lines.extend(["", "## Watch statuses"])
    latest = {row["watch_id"]: row for row in data["watch_run_states"]}
    for wid, run in latest.items():
        lines.append(f"- {wid} — {run['status']} at {run['ran_at']}")
    lines.extend(
        ["", "## Next steps", "Review open research items and re-run failed gates and watches."]
    )
    return "\n".join(lines) + "\n"


class ProjectExporter:
    def __init__(self, workspace: WorkspaceManager):
        self.workspace = workspace
        self.repo = workspace.repo

    def _data(self, project: Row) -> Row:
        data = {"project": project}
        for table in (
            "workspace_snapshots",
            "agent_threads",
            "pending_writes",
            "research_items",
            "gate_runs",
            "watch_run_states",
        ):
            data[table] = self.repo.list_rows(table, project_id=project["id"])
        for table in (
            "thread_messages",
            "split_runs",
            "tool_calls",
            "turn_tokens",
            "permission_log",
        ):
            column = "parent_thread_id" if table == "split_runs" else "thread_id"
            data[table] = [
                row
                for thread in data["agent_threads"]
                for row in self.repo.list_rows(table, **{column: thread["id"]})
            ]
        data["write_undo"] = [
            undo
            for write in data["pending_writes"]
            if (undo := self.repo.get_write_undo(write["id"]))
        ]
        pid = project["id"]
        keys = {f"ui.{kind}.{pid}" for kind in ("view", "cmd", "ack")}
        keys.update(f"thread.split_grant.{thread['id']}" for thread in data["agent_threads"])
        keys.update(self.repo.kv_list_prefix(f"dash.draft.{pid}."))
        data["kv"] = [row for key in sorted(keys) if (row := self.repo.get("kv", key))]
        # SQLite stores nested objects as strings. Decode before masking sensitive keys.
        for rows in data.values():
            if isinstance(rows, list):
                for row in rows:
                    for key, value in row.items():
                        if key.endswith("_json") and value is not None:
                            row[key] = json.loads(value)
        return data

    def export_project(self, project_id: str) -> Row:
        project = self.workspace.get_project(project_id)
        root = Path(project["workspace_path"])
        directory = self.workspace.settings.home / "exports"
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        destination = directory / f"{project_id}-{stamp}.zip"
        excluded = []
        count = 0
        data = self._data(project)
        with ZipFile(destination, "x", ZIP_DEFLATED) as archive:

            def write(name: str, value: object, *, structured: bool = False) -> None:
                nonlocal count
                if structured:
                    original, cleaned = _json(value), _json(redact_obj(value))
                else:
                    original, cleaned = value, redact_text(value)
                count += max(0, cleaned.count("[REDACTED]") - original.count("[REDACTED]"))
                archive.writestr(name, cleaned)

            write("lab-data.json", data, structured=True)
            notes = []
            for path in self._files(root):
                name = path.relative_to(root).as_posix()
                if (
                    is_secret_filename(name)
                    or any(is_secret_filename(p) for p in Path(name).parents)
                    or name != redact_text(name)
                    or path.resolve() != path
                    or not path.is_file()
                ):
                    excluded.append(redact_text(name))
                    continue
                raw = path.read_bytes()
                if path.suffix.lower() == ".json":
                    try:
                        write(name, json.loads(raw), structured=True)
                    except ValueError:
                        excluded.append(name)
                        continue
                else:
                    try:
                        text = raw.decode("utf-8") if b"\0" not in raw else None
                    except UnicodeDecodeError:
                        text = None
                    if text is None:
                        # Include binary assets only if a scan also finds no UTF-16/32 credentials.
                        scan = raw.decode("latin-1").replace("\0", "")
                        if redact_text(scan) != scan:
                            excluded.append(name)
                        else:
                            archive.writestr(name, raw)
                        continue
                    write(name, text)
                if name.startswith("notes/") and name.endswith(".md"):
                    notes.append(name)
            write("HANDOFF.md", _handoff(data, sorted(notes)))
        return {
            "archive_path": str(destination),
            "excluded_files": excluded,
            "scrubbed_patterns_count": count,
        }

    @staticmethod
    def _files(root: Path):
        for name in (
            "notes",
            "scripts",
            "work",
            "config",
            ".ace-lab/config",
            ".ace-lab/project.json",
        ):
            path = root / name
            if path.resolve() != path or not path.is_dir():
                if path.exists():
                    yield path
                continue
            for folder, dirs, files in path.walk():
                dirs[:] = [
                    d
                    for d in dirs
                    if d not in (".git", "__pycache__", "node_modules")
                    and not (folder / d).is_junction()
                ]
                for filename in files:
                    yield folder / filename
