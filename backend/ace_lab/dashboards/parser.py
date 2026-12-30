"""Resolve dashboard blocks independently so a bad source cannot hide siblings."""

import json
from pathlib import Path

from ..config import ensure_safe_subpath, load_toml
from ..db.repository import Row
from ..redaction import redact_text
from .watches import WatchService


class DashboardService:
    def __init__(self, watches: WatchService):
        self.watches = watches
        self.workspace = watches.workspace

    def list_dashboards(self, project_id: str) -> list[Row]:
        root = self.workspace.root(project_id)
        folder = ensure_safe_subpath(root, ".ace-lab/config/dashboards")
        files = sorted(folder.glob("*.toml"))
        if not files:
            folder = ensure_safe_subpath(root, "config/dashboards")
            files = sorted(folder.glob("*.toml"))
        dashboards = []
        for path in files:
            try:
                spec = load_toml(ensure_safe_subpath(folder, path.name))
                blocks = spec.get("blocks", [])
                if not isinstance(blocks, list):
                    raise TypeError("Expected [[blocks]] entries")
                resolved = [self._block(project_id, root, block) for block in blocks]
                dashboards.append({**spec, "slug": path.stem, "blocks": resolved})
            except (OSError, TypeError, ValueError) as exc:
                dashboards.append({"slug": path.stem, "error": redact_text(str(exc)), "blocks": []})
        return dashboards

    def _block(self, project_id: str, root: Path, block: Row) -> Row:
        if not isinstance(block, dict):
            return {"error": "Expected a block table"}
        try:
            kind, width = block.get("kind"), block.get("width")
            if type(width) is not int or not 1 <= width <= 12:
                raise ValueError("Block width must be an integer from 1 to 12")
            if kind in ("figure", "bars", "table"):
                watch, part = block.get("watch"), block.get("part")
                if not isinstance(watch, str) or not isinstance(part, str):
                    raise ValueError("Expected watch and part")
                run = self.watches.latest_ok_state(project_id, watch)
                if run is None:
                    raise ValueError(f"No successful run for watch {watch}")
                cards = json.loads(run["payload_json"]).get("cards")
                if not isinstance(cards, dict) or part not in cards:
                    raise ValueError(f"Missing card {part} for watch {watch}")
                return {**block, "data": cards[part]}
            if kind == "note":
                if not isinstance(block.get("note"), str):
                    raise ValueError("Expected a note slug")
                return {**block, "data": self.workspace.read_note(project_id, block["note"])}
            if kind == "embed":
                if not isinstance(block.get("path"), str):
                    raise ValueError("Expected an embed path")
                ensure_safe_subpath(root, block["path"])
            elif kind != "suggest":
                raise ValueError("Unknown dashboard block kind")
            return block
        except (OSError, ValueError) as exc:
            return {
                "id": block.get("id"),
                "kind": block.get("kind"),
                "error": redact_text(str(exc)),
            }
