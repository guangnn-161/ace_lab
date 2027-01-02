"""Persona metadata and immutable read-only ceilings."""

import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..config import Settings, ensure_safe_subpath


def frontmatter(path: Path, delimiter: str) -> tuple[str, str]:
    lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    if not lines or lines[0].strip() != delimiter:
        raise ValueError("Missing frontmatter")
    for i, line in enumerate(lines[1:], 1):
        if line.strip() == delimiter:
            return "".join(lines[1:i]), "".join(lines[i + 1 :])
    raise ValueError("Unclosed frontmatter")


class PersonaProfile(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    id: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=240)
    access: Literal["read", "read_write"] = "read_write"


class PersonaService:
    def __init__(self, settings: Settings):
        self.directory = settings.config_dir / "personas"

    def _read(self, persona_id: str) -> tuple[PersonaProfile, str]:
        path = ensure_safe_subpath(self.directory, f"{persona_id}.md")
        if path.stem != persona_id or path.parent != self.directory.resolve():
            raise ValueError("Invalid persona path")
        if not path.is_file():
            return PersonaProfile(
                id="default", name="Default", description="No additional role instructions.",
                access="read" if persona_id == "critic" else "read_write",
            ), ""
        header, body = frontmatter(path, "+++")
        profile = PersonaProfile.model_validate({**tomllib.loads(header), "id": persona_id})
        if persona_id == "critic":
            profile.access = "read"
        return profile, body

    def list_personas(self) -> list[dict]:
        return [self._read(p.stem)[0].model_dump() for p in sorted(self.directory.glob("*.md"))]

    def instructions(self, persona_id: str | None) -> str:
        return self._read(persona_id)[1] if persona_id is not None else ""

    def clamp_access(self, persona_id: str | None, requested_access: str = "read_write") -> str:
        if requested_access not in ("read", "read_write"):
            raise ValueError("Invalid access")
        if persona_id is not None and self._read(persona_id)[0].access == "read":
            return "read"
        return requested_access
