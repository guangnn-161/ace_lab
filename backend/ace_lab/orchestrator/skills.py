"""Progressive disclosure and project activation for file-backed extensions."""

import json
import os
import re
import tomllib
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..config import ensure_safe_subpath
from ..redaction import redact_text
from ..workspace.manager import WorkspaceManager
from .personas import frontmatter

_MARKER = "<!-- Managed by ACE Lab -->"
_ID = r"^[a-z0-9-]{1,64}$"
_SELECTION = "enabled_extensions"
_CONFIG = Path(".ace-lab/project.toml")
PROMPT_INDEX_MAX_CHARS = 4000
MASTER_REGULAR_DISPATCH = (
    "Never hand-write FastExpr for Master Regular. Only orchestrate formula constraints with "
    "`ace_lab_master_feed(..., spec={\"strategy\":\"auto\",\"count\":60,\"max_ops\":6})`. "
    "Use empty dataset_ids and field_ids for local discovery unless pinned. "
    "For Master Regular, stay within the approved budget and prefer staging multiples of 10 "
    "across scopes with matching settings. Let ACE Lab pack full 10-alpha multi-sim requests "
    "and dispatch them in parallel with adaptive backoff. Only use a smaller probe or override "
    "`batch_size` or `concurrency` when the user explicitly requests it."
)


class SkillSyncFailed(Exception):
    """The project selection committed, but its managed copies need a retry."""


class SkillExtension(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, strict=True)
    id: str = Field(pattern=_ID)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=400)
    playbook_path: str = Field(default="playbook.md", min_length=1)
    category: Literal[
        "research",
        "alpha-design",
        "data",
        "simulation",
        "search",
        "governance",
        "workbench",
        "orchestration",
        "journal",
    ] = "research"
    version: str = Field(default="1.0.0", pattern=r"^\d+\.\d+\.\d+$")
    tags: list[str] = Field(default_factory=list, max_length=12)
    recommended_personas: list[
        Literal[
            "analyst",
            "app-developer",
            "critic",
            "quant-developer",
            "scribe",
        ]
    ] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, tags):
        if len(tags) != len(set(tags)) or any(not tag or len(tag) > 40 for tag in tags):
            raise ValueError("Invalid skill tags")
        return tags


def _exact(root: Path, relative: Path) -> Path:
    path = ensure_safe_subpath(root, relative)
    if path != root / relative or path.is_symlink() or path.is_junction():
        raise ValueError("Redirected skill path")
    for directory in relative.parents:
        parent = root / directory
        if parent.is_symlink() or parent.is_junction() or (parent.exists() and not parent.is_dir()):
            raise ValueError("Invalid skill destination")
    if path.exists() and not path.is_file():
        raise ValueError("Expected a regular file")
    return path


def _parse(text: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError("Invalid project configuration") from exc


def _array_comments(raw: str) -> list[str]:
    """A comment in a selection can follow an opening bracket, a comma or a complete ID."""
    comments = []
    if raw.startswith("["):
        for match in re.finditer(r"(?=(#[^\r\n]*))", raw):
            try:
                tomllib.loads("v = " + raw[: match.start()] + "]")
            except tomllib.TOMLDecodeError:
                continue  # A hash in a quoted ID.
            comments.append(match[1])
    return comments


def _edit_selection(text: str, ids: list[str]) -> str:
    """Use TOML parsing to distinguish real root assignments from quoted or nested text."""
    original = _parse(text)
    value = json.dumps(ids)
    newline = "\r\n" if "\r\n" in text else "\n"
    if _SELECTION not in original:
        edited = f"{_SELECTION} = {value}{newline}{text}"
    else:
        assignment = r"""(?m)^[ \t]*(?:enabled_extensions|"[^"\n]*"|'[^'\n]*')[ \t]*=[ \t]*"""
        for match in re.finditer(assignment, text):
            try:
                before = tomllib.loads(text[: match.start()])
                prefix = tomllib.loads(text[: match.end()] + "[]")
            except tomllib.TOMLDecodeError:
                continue  # Inside a multiline value or comment.
            if prefix.get(_SELECTION) == [] and _SELECTION not in before:
                break
        else:
            raise ValueError("Cannot locate root selection")
        start = match.end()
        # The first complete TOML value ends before its trailing comment or line break.
        for boundary in re.compile(r"#|\r?\n|\Z").finditer(text, start):
            raw = text[start : boundary.start()].rstrip(" \t")
            try:
                tomllib.loads("v = " + raw)
            except tomllib.TOMLDecodeError:
                continue
            comments = _array_comments(raw)
            if comments:
                lines = ["[", *("  " + c for c in comments)]
                if ids:
                    lines.append("  " + value[1:-1])
                value = newline.join([*lines, "]"])
            edited = text[:start] + value + text[start + len(raw) :]
            break
        else:
            raise ValueError("Cannot edit selection")
    if _parse(edited) != original | {_SELECTION: ids}:
        raise ValueError("Cannot preserve project configuration")
    return edited


class SkillService:
    def __init__(self, workspace: WorkspaceManager):
        self.workspace = workspace
        self.directory = workspace.settings.config_dir / "extensions"
        self._locks = {}

    def _path(self, skill_id: str, component: str) -> Path:
        if not re.fullmatch(_ID, skill_id) or not component.endswith(".md") or "\\" in component:
            raise ValueError("Invalid skill component")
        if any(part in ("", ".", "..") for part in component.split("/")):
            raise ValueError("Invalid skill component")
        folder = ensure_safe_subpath(self.directory, skill_id)
        if (
            folder != self.directory.resolve() / skill_id
            or self.directory.is_symlink()
            or self.directory.is_junction()
        ):
            raise ValueError("Redirected skill directory")
        path = ensure_safe_subpath(folder, component)
        if path.suffix != ".md" or path != folder / component:
            raise ValueError("Invalid skill component")
        if not path.is_file():
            raise FileNotFoundError("Missing skill component")
        return path

    def _manifest(self, skill_id: str) -> dict:
        header, _ = frontmatter(self._path(skill_id, "SKILL.md"), "---")
        try:
            data = yaml.safe_load(header)
        except yaml.YAMLError as exc:
            raise ValueError("Invalid skill frontmatter") from exc
        if not isinstance(data, dict) or not data:
            raise ValueError("Expected skill metadata")
        skill = SkillExtension.model_validate({**data, "id": skill_id})
        self._path(skill.id, skill.playbook_path)
        for ref in skill.references:
            if "/" in ref and not ref.startswith("references/"):
                raise ValueError("Invalid reference")
            if not self._read(skill.id, ref).strip():
                raise ValueError("Empty reference")
        return skill.model_dump()

    def _ids(self):
        return sorted(file.parent.name for file in self.directory.glob("*/SKILL.md"))

    def list_skills(self) -> list[dict]:
        try:
            return [self._manifest(key) for key in self._ids()]
        except FileNotFoundError as exc:
            raise ValueError("Missing skill component") from exc

    def _lookup(self, skill_id: str) -> dict:
        if not re.fullmatch(_ID, skill_id):
            raise ValueError("Invalid skill ID")
        if skill_id not in self._ids():
            raise KeyError("Unknown skill")
        return self._manifest(skill_id)

    def _find(self, name: str) -> dict:
        catalog = self.list_skills()
        for skill in catalog:
            if name == skill["id"]:
                return skill
        for skill in catalog:
            if name == skill["name"]:
                return skill
        raise ValueError("Unknown skill")

    def _read(self, skill_id: str, component: str) -> str:
        try:
            return self._path(skill_id, component).read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Invalid skill encoding") from exc

    def load_component(self, skill_id: str, component: str) -> str:
        skill = self._lookup(skill_id)
        if component not in ("SKILL.md", skill["playbook_path"], *skill["references"]):
            raise ValueError("Invalid skill component")
        return self._read(skill_id, component)

    def load_playbook(self, name: str) -> str:
        skill = self._find(name)
        return self.load_component(skill["id"], skill["playbook_path"])

    def load_skill(self, name: str, component: str | None = None) -> str:
        return self.load_component(
            self._find(name)["id"], "SKILL.md" if component is None else component
        )

    def get_skill_detail(self, skill_id: str) -> dict:
        skill = self._lookup(skill_id)
        refs = []
        for path in skill["references"]:
            body = self._read(skill_id, path)
            heading = re.search(r"(?m)^#[ \t]+(\S[^\r\n]*)", body)
            title = heading[1].strip() if heading else ""
            refs.append(
                {"path": path, "title": title or Path(path).stem, "bytes": len(body.encode())}
            )
        return {
            **skill,
            "skill_md": self._read(skill_id, "SKILL.md"),
            "playbook_md": self._read(skill_id, skill["playbook_path"]),
            "references": refs,
        }

    @staticmethod
    def _validate(ids, catalog):
        known = {s["id"] for s in catalog}
        if (
            not isinstance(ids, list)
            or any(not isinstance(k, str) or k not in known for k in ids)
            or len(ids) != len(set(ids))
        ):
            raise ValueError("Invalid selection")

    def get_project_skills(self, project_id: str) -> dict:
        root = self.workspace.root(project_id)
        config = _exact(root, _CONFIG)
        options = _parse(config.read_bytes().decode()) if config.exists() else {}
        catalog = self.list_skills()
        enabled = options.get(_SELECTION, [s["id"] for s in catalog])
        self._validate(enabled, catalog)
        return {
            _SELECTION: enabled,
            "skills": [s | {"enabled": s["id"] in enabled} for s in catalog],
        }

    def prompt_skill_index(self, project_id: str, persona_id: str | None = None) -> str:
        skills = self.get_project_skills(project_id)["skills"]
        heading = "Project skills"
        guide = (
            "Use ace_lab_list_skills() for all enabled skills. Load ace_lab_playbook(name) "
            "or ace_lab_skill(name, component) on demand."
        )
        if any(s["enabled"] and s["id"] == "wqb-master-regular" for s in skills):
            guide += "\n" + MASTER_REGULAR_DISPATCH
        lines = []
        for skill in sorted(
            skills, key=lambda s: (persona_id not in s["recommended_personas"], s["id"])
        ):
            if not skill["enabled"]:
                continue
            star = " ★" if persona_id in skill["recommended_personas"] else ""
            refs = ", ".join(skill["references"]) or "none"
            line = f"- `{skill['id']}` ({skill['category']}{star}): {skill['description']} — refs: {refs}"
            lines.append(
                redact_text(" ".join(line.split()), self.workspace.settings.katyusha_token)
            )
        if not lines:
            lines.append("No skills are enabled.")
        full = "\n".join([heading, *lines, guide])
        if len(full) <= PROMPT_INDEX_MAX_CHARS:
            return full
        notice = "Some skills omitted. See ace_lab_list_skills() for the full list."
        remaining = PROMPT_INDEX_MAX_CHARS - len(f"{heading}\n{notice}\n{guide}")
        kept = []
        for line in lines:
            if len(line) + 1 <= remaining:
                kept.append(line)
                remaining -= len(line) + 1
        return "\n".join([heading, *kept, notice, guide])

    def set_project_skills(self, project_id: str, enabled_ids: list[str]) -> list[str]:
        root = self.workspace.root(project_id)
        with self._locks.setdefault(project_id, RLock()):
            self._validate(enabled_ids, self.list_skills())
            config = _exact(root, _CONFIG)
            text = config.read_bytes().decode() if config.exists() else ""
            edited = _edit_selection(text, enabled_ids)
            config.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=config.parent, delete_on_close=False) as temp:
                temp.write(edited.encode())
                temp.close()
                os.replace(temp.name, _exact(root, _CONFIG))
            try:
                return self.sync_project_skills(project_id)
            except Exception as exc:
                raise SkillSyncFailed from exc

    def skill_sync_status(self, project_id: str) -> dict:
        """Read-only inspection of enabled skills vs managed disk stubs."""
        root = self.workspace.root(project_id)
        project = self.get_project_skills(project_id)
        catalog = project["skills"]
        enabled = [s["id"] for s in catalog if s["enabled"]]
        synced = 0
        for key in enabled:
            present = True
            for tree in (".agents", ".claude"):
                relative = Path(tree, "skills", key, "SKILL.md")
                target = root / relative
                if not target.is_file():
                    present = False
                    break
            if present:
                synced += 1
        return {
            "total_catalog": len(catalog),
            "enabled_count": len(enabled),
            "synced_disk_count": synced,
            "sync_drift": synced < len(enabled),
        }

    def ensure_project_skills_synced(self, project_id: str) -> bool:
        """Sync managed stubs only when disk drift is detected; returns True if synced."""
        try:
            status = self.skill_sync_status(project_id)
            if status["sync_drift"]:
                self.sync_project_skills(project_id)
                return True
        except (ValueError, OSError):
            return False
        return False

    def sync_project_skills(self, project_id: str) -> list[str]:
        root = self.workspace.root(project_id)
        with self._locks.setdefault(project_id, RLock()):
            project = self.get_project_skills(project_id)
            changes = []
            for skill in project["skills"]:
                key = skill["id"]
                stub = (
                    f"---\nname: {json.dumps(skill['name'], ensure_ascii=False)}\n"
                    f"description: {json.dumps(skill['description'], ensure_ascii=False)}\n---\n"
                    f"{_MARKER}\nLoad `{key}` via `ace_lab_playbook` on demand. "
                    "Respect the thread's access ceiling.\n"
                )
                for tree in (".agents", ".claude"):
                    relative = Path(tree, "skills", key, "SKILL.md")
                    active = _exact(root, relative)
                    disabled = _exact(root, relative.with_suffix(".md.disabled"))
                    if active.exists() and _MARKER.encode() not in active.read_bytes():
                        continue
                    owned = disabled.exists() and _MARKER.encode() in disabled.read_bytes()
                    if skill["enabled"]:
                        if (active.exists() and active.stat().st_nlink > 1) or (
                            owned and disabled.stat().st_nlink > 1
                        ):
                            raise ValueError("Linked skill destination")
                        changes.append((active, disabled, stub, owned))
                    elif active.exists():
                        if disabled.exists() and not owned:
                            raise ValueError("Cannot overwrite an independent skill")
                        changes.append((active, disabled, None, False))

            for active, disabled, stub, restore in changes:
                if stub is None:
                    active.replace(disabled)
                    continue
                active.parent.mkdir(parents=True, exist_ok=True)
                if restore:
                    disabled.replace(active)
                if not active.exists() or active.read_bytes() != stub.encode():
                    active.write_bytes(stub.encode())
            return project[_SELECTION]
