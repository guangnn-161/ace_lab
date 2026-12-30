"""Project layout and guarded Markdown note access."""

import json
import re
from pathlib import Path

from ..config import Settings, ensure_safe_subpath
from ..db.repository import LabRepository, Row, new_id
from .checkpoints import CheckpointManager

_LAYOUT = (
    "notes",
    "scripts",
    "work",
    "config/dashboards",
    ".ace-lab/config/dashboards",
    ".ace-lab/state",
)
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,119}")
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", re.IGNORECASE)


class WorkspaceManager:
    def __init__(
        self, settings: Settings, repo: LabRepository, checkpoints: CheckpointManager | None = None
    ):
        self.settings = settings
        self.repo = repo
        self.checkpoints = checkpoints or CheckpointManager(settings, repo)

    def create_project(
        self, name: str, research_type: str = "general", workspace_path: Path | str | None = None
    ) -> Row:
        name = name.strip()
        if not 1 <= len(name) <= 120 or "\0" in name:
            raise ValueError("Invalid project name")
        if research_type not in {"alpha", "market", "workflow", "general"}:
            raise ValueError("Unknown research type")
        pid = new_id()
        if workspace_path is None:
            slug = re.sub("[^a-z0-9]+", "-", name.lower())[:60].strip("-") or "project"
            workspace_path = self.settings.home / "projects" / f"{slug}-{pid[:8]}"
        if not Path(workspace_path).is_absolute():
            raise ValueError("Expected an absolute workspace path")
        root = Path(workspace_path).resolve()
        if (
            len(str(root)) > 500
            or self.settings.home.is_relative_to(root)
            or root.is_relative_to(self.settings.home / "data")
            or root.is_relative_to(self.settings.home / "exports")
            or any(part.casefold() == ".git" for part in root.parts)
        ):
            raise ValueError("Invalid workspace path")
        metadata = ensure_safe_subpath(root, ".ace-lab/project.json")
        if metadata != root / ".ace-lab/project.json":
            raise ValueError("Project metadata cannot be redirected")
        if metadata.exists() or self.repo.list_rows("projects", workspace_path=str(root)):
            raise ValueError("Workspace already registered")
        for directory in _LAYOUT:
            path = ensure_safe_subpath(root, directory)
            if path != root / directory:
                raise ValueError("Workspace directories cannot be redirected")
            path.mkdir(parents=True, exist_ok=True)
        self.checkpoints.initialize(pid)
        with metadata.open("x", encoding="utf-8") as stream:
            json.dump(
                {"id": pid, "name": name, "research_type": research_type, "schema_version": 1},
                stream,
                ensure_ascii=False,
                indent=2,
            )
        return self.repo.create_project(name, root, research_type, project_id=pid)

    def list_projects(self) -> list[Row]:
        return self.repo.list_projects()

    def get_project(self, project_id: str) -> Row:
        project = self.repo.get("projects", project_id)
        if not project:
            raise KeyError(project_id)
        return project

    def root(self, project_id: str) -> Path:
        return Path(self.get_project(project_id)["workspace_path"])

    def get_project_summary(self, project_id: str) -> Row:
        project = self.get_project(project_id)
        counts = {}
        for name in ("notes", "scripts", "work", "config"):
            directory = ensure_safe_subpath(project["workspace_path"], name)
            counts[name] = sum(p.is_file() for p in directory.rglob("*"))
        return {**project, "directories": counts}

    @staticmethod
    def _note_path(root: Path, slug: str) -> Path:
        if not _SLUG.fullmatch(slug) or _DEVICE.fullmatch(slug):
            raise ValueError("Invalid note slug")
        path = ensure_safe_subpath(root, f"notes/{slug}.md")
        if path != root / "notes" / f"{slug}.md":
            raise ValueError("Note path cannot be redirected")
        return path

    def list_notes(self, project_id: str, limit: int = 200) -> list[Row]:
        root = self.root(project_id)
        result = []
        for path in sorted(ensure_safe_subpath(root, "notes").glob("*.md")):
            if len(result) >= limit:
                break
            if path.is_file() and not path.is_symlink() and _SLUG.fullmatch(path.stem):
                result.append({"slug": path.stem, "path": f"notes/{path.name}"})
        return result

    def read_note(self, project_id: str, slug: str) -> str:
        return self._note_path(self.root(project_id), slug).read_text(encoding="utf-8")

    def write_note(self, project_id: str, slug: str, content: str) -> Path:
        path = self._note_path(self.root(project_id), slug)
        path.parent.mkdir(exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path
