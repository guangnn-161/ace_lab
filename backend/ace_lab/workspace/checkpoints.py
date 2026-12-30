"""Git plumbing for independent snapshots, isolated from the user's Git index."""

import os
import subprocess
from pathlib import Path
from threading import RLock

from ..config import Settings, ensure_safe_subpath
from ..db.repository import LabRepository, Row, new_id

_EXCLUDE = """.ace-lab/state/
.ace-lab/cache/
__pycache__/
*.pyc
*.db*
.env*
node_modules/
"""


class CheckpointManager:
    def __init__(self, settings: Settings, repo: LabRepository):
        self.directory = settings.home / "data/checkpoints"
        self.repo = repo
        self._lock = RLock()

    def initialize(self, project_id: str) -> Path:
        bare = ensure_safe_subpath(self.directory, f"{project_id}.git")
        if not (bare / "HEAD").exists():
            bare.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "init", "--bare", "--object-format=sha1", "--template=", str(bare)],
                stdin=subprocess.DEVNULL,
                check=True,
                capture_output=True,
                env=self._env(bare),
            )
            (bare / "info").mkdir(exist_ok=True)
            (bare / "info/exclude").write_text(_EXCLUDE, encoding="utf-8")
        return bare

    @staticmethod
    def _env(bare: Path) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_INDEX_FILE=str(bare / "ace-lab.index"),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        return env

    def _git(self, bare: Path, root: Path, *args: str) -> str:
        result = subprocess.run(
            [
                "git",
                f"--git-dir={bare}",
                f"--work-tree={root}",
                "-c",
                "user.name=ACE Lab",
                "-c",
                "user.email=ace-lab@local",
                "-c",
                "core.autocrlf=false",
                *args,
            ],
            cwd=root,
            # A checkpoint launched by an MCP split must never inherit the RPC pipe.
            stdin=subprocess.DEVNULL,
            env=self._env(bare),
            check=True,
            capture_output=True,
        )
        return result.stdout.decode("utf-8").rstrip("\n")

    def create_snapshot(
        self,
        project_id: str,
        workspace_path: Path | str,
        phase: str = "manual",
        thread_id: str | None = None,
        message_id: int | None = None,
    ) -> Row:
        root = Path(workspace_path).resolve()
        project = self.repo.get("projects", project_id)
        if not project or root != Path(project["workspace_path"]):
            raise ValueError("Workspace does not match project")
        if phase not in {"before", "after", "manual", "pre_rollback"}:
            raise ValueError("Unknown snapshot phase")
        with self._lock:
            bare = self.initialize(project_id)
            snapshot_id = new_id()
            ref = f"refs/ace-lab/{snapshot_id}"
            self._git(bare, root, "add", "-A", "--", ".")
            tree = self._git(bare, root, "write-tree")
            # commit-tree accepts empty and unchanged trees without moving HEAD.
            sha = self._git(bare, root, "commit-tree", tree, "-m", f"{phase} {snapshot_id}")
            self._git(bare, root, "update-ref", ref, sha)
            return self.repo.create_snapshot(
                project_id, phase, ref, sha, thread_id, message_id, snapshot_id=snapshot_id
            )

    def rollback(self, project_id: str, workspace_path: Path | str, snapshot_id: str) -> Row:
        target = self.repo.get("workspace_snapshots", snapshot_id)
        if not target or target["project_id"] != project_id:
            raise KeyError(snapshot_id)
        root = Path(workspace_path).resolve()
        with self._lock:
            safety = self.create_snapshot(project_id, root, "pre_rollback")
            bare = self.initialize(project_id)
            sha = target["commit_sha"]
            changes = self._git(
                bare, root, "diff", "--name-only", "--no-renames", "-z", safety["commit_sha"], sha
            )
            # The safety index includes new files, so Git can also remove target-absent paths.
            self._git(bare, root, "read-tree", "--reset", "-u", sha)
            return {
                "restored_snapshot_id": snapshot_id,
                "safety_snapshot_id": safety["id"],
                "changed_files": changes.rstrip("\0").split("\0") if changes else [],
            }
