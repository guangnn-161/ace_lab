"""Validated local adapter assignments and atomic TOML updates."""

import json
import os
import shutil
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from ..config import Settings, load_toml, validate_http_url

type Task = Literal["chat", "analysis", "hypothesis", "review", "journal"]
type Role = Literal["solo", "lead", "worker", "verifier"]
Agent = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
ModelId = Annotated[Text, StringConstraints(max_length=160, pattern=r"^[^\x00]+$")]
Effort = Literal["low", "medium", "high", "xhigh", "max", "ultra", "persistent"]


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class _TaskRoute(_Config):
    agent: Agent
    model: ModelId = "default"
    effort: Annotated[Text, StringConstraints(max_length=32)] = "medium"


class _Orchestration(_Config):
    roles: dict[Role, Agent]


class _Adapter(_Config):
    kind: Literal["acp", "direct_api"] = "acp"
    label: Annotated[Text, StringConstraints(max_length=80)] | None = None
    provider_type: Literal["openai_compat", "anthropic", "gemini", "ollama"] | None = None
    command: Text | None = None
    args: list[str] = []
    base_url: str | None = None
    api_key_env: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")] | None = None
    default_model: ModelId | None = None
    models: list[ModelId] = []

    @model_validator(mode="after")
    def validate_profile(self):
        if self.kind == "acp" and not self.command:
            raise ValueError("Expected an ACP command")
        if self.kind == "direct_api" and not self.provider_type:
            raise ValueError("Expected a provider type")
        if any("\0" in arg for arg in [self.command or "", *self.args]):
            raise ValueError("Invalid command or argument")
        if self.base_url is not None:
            validate_http_url(self.base_url)
        if self.api_key_env in {"ACE_LAB_WEBVIEW_RPC_TOKEN", "ACE_LAB_KATYUSHA_TOKEN"}:
            raise ValueError("Reserved credential")
        return self


class _Routing(_Config):
    tasks: dict[Task, _TaskRoute]
    orchestration: _Orchestration
    adapters: dict[Agent, _Adapter]


def _merge(current: dict, patch: dict) -> dict:
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(current.get(key), dict):
            _merge(current[key], value)
        else:
            current[key] = value
    return current


def _validate(data: dict) -> dict:
    config = _Routing.model_validate(data)
    if not config.tasks or not config.orchestration.roles:
        raise ValueError("Expected task and role assignments")
    agents = {r.agent for r in config.tasks.values()} | set(config.orchestration.roles.values())
    if not agents <= config.adapters.keys():
        raise ValueError("Routing references an unknown adapter")
    return config.model_dump()


def _toml(config: dict) -> str:
    # All keys are validated bare keys. Values are strings or arrays of strings.
    tables = {f"tasks.{key}": value for key, value in config["tasks"].items()}
    tables["orchestration.roles"] = config["orchestration"]["roles"]
    tables.update({f"adapters.{key}": value for key, value in config["adapters"].items()})
    lines = []
    for table, fields in tables.items():
        lines.append(f"[{table}]")
        for key, value in fields.items():
            if value is None:
                continue
            encoded = json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
            lines.append(f"{key} = {encoded}")
        lines.append("")
    return "\n".join(lines)


def _resolve_executable(command: str) -> str:
    executable = os.path.expandvars(command.replace("{python}", sys.executable))
    if Path(executable).is_file():
        return executable
    if found := shutil.which(executable):
        return found
    if executable == "agy" and os.name == "nt" and (local := os.environ.get("LOCALAPPDATA")):
        candidate = Path(local) / "agy" / "bin" / "agy.exe"
        if candidate.is_file():
            return str(candidate)
    return executable


class RoutingService:
    def __init__(self, settings: Settings):
        self.path = settings.config_dir / "routing.toml"
        self._lock = Lock()

    def load(self) -> dict:
        return _validate(load_toml(self.path))

    def resolve_agent(self, task_type: str | None = None, role: str = "solo") -> str:
        config = self.load()
        try:
            if task_type is not None:
                return config["tasks"][task_type]["agent"]
            return config["orchestration"]["roles"][role]
        except KeyError as exc:
            raise ValueError("Unknown task or role") from exc

    def command(self, agent_id: str) -> list[str]:
        adapter = self.load()["adapters"].get(agent_id)
        if not adapter:
            raise ValueError("Unknown adapter")
        if adapter["kind"] == "direct_api":
            return [
                sys.executable,
                "-m",
                "ace_lab.orchestrator.direct_api_acp",
                "--config-dir",
                str(self.path.parent),
                "--provider",
                agent_id,
            ]
        executable = _resolve_executable(adapter["command"])
        return [
            executable,
            *(arg.replace("{python}", sys.executable) for arg in adapter["args"]),
        ]

    def probe_adapters(self) -> dict:
        result = {}
        for name, adapter in self.load()["adapters"].items():
            result[name] = self._probe(name, adapter)
        return result

    @staticmethod
    def _probe(name: str, adapter: dict) -> dict:
        env_set = bool(adapter["api_key_env"] and os.getenv(adapter["api_key_env"]))
        reason = None
        if adapter["kind"] == "direct_api":
            if not adapter["base_url"]:
                reason = "Missing base URL"
            elif adapter["provider_type"] != "ollama" and not env_set:
                reason = "API key not configured"
        else:
            command = _resolve_executable(adapter["command"])
            if name != "mock-acp" and not shutil.which(command) and not Path(command).is_file():
                reason = "Command not found"
        return {
            **{k: v for k, v in adapter.items() if k not in {"command", "args"}},
            "label": adapter["label"] or name,
            "env_set": env_set,
            "available": reason is None,
            "reason": reason,
        }

    def list_providers(self) -> list[dict]:
        return [{"id": name, **info} for name, info in self.probe_adapters().items()]

    def add_provider(self, provider_id: str, spec: dict) -> dict:
        with self._lock:
            config = self.load()
            if provider_id in config["adapters"]:
                raise ValueError("provider_exists")
            config["adapters"][provider_id] = spec
            saved = self._save(config)
            return {"id": provider_id, **self._probe(provider_id, saved["adapters"][provider_id])}

    def remove_provider(self, provider_id: str) -> None:
        with self._lock:
            config = self.load()
            if provider_id in config["orchestration"]["roles"].values() or any(
                task["agent"] == provider_id for task in config["tasks"].values()
            ):
                raise ValueError("provider_in_use")
            del config["adapters"][provider_id]
            self._save(config)

    def update_routing(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise TypeError("Expected a routing object")
        with self._lock:
            return self._save(_merge(self.load() if self.path.exists() else {}, payload))

    def _save(self, config: dict) -> dict:
        updated = _validate(config)
        with NamedTemporaryFile("w", dir=self.path.parent, encoding="utf-8", delete=False) as tmp:
            tmp.write(_toml(updated))
        Path(tmp.name).replace(self.path)
        return updated
