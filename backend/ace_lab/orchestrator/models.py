"""Discover adapter models without starting a conversation on a project thread."""

import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from time import monotonic
from typing import get_args

import httpx

from ..config import Settings
from ..db.repository import LabRepository, utc_now
from ..redaction import redact_obj
from .acp_client import ACPClient
from .direct_api_acp import credentials
from .routing import Effort, RoutingService

_TIERS = "|".join(get_args(Effort))
_SUFFIX = re.compile(rf"(?<=.)(?:\[({_TIERS})\]|-({_TIERS}))$")


def normalize_model(model_id: str, name=None, description=None) -> dict:
    model_id = model_id.strip()
    match = _SUFFIX.search(model_id)
    return {
        "id": model_id,
        "name": name.strip() if isinstance(name, str) and name.strip() else model_id,
        "family": model_id[: match.start()] if match else model_id,
        "effort": (match[1] or match[2]) if match else None,
        "description": description if isinstance(description, str) else None,
    }


def _entries(items) -> list[dict]:
    models = {}
    for item in items or []:
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict):
            continue
        mid = item.get("modelId") or item.get("id") or item.get("value") or item.get("name")
        if isinstance(mid, str) and 1 <= len(mid.strip()) <= 160:
            models[mid.strip()] = normalize_model(mid, item.get("name"), item.get("description"))
    return list(models.values())


class ModelCatalogService:
    def __init__(self, routing: RoutingService, repo: LabRepository, settings: Settings):
        self.routing = routing
        self.repo = repo
        self.settings = settings

    def list_all(self, refresh=False) -> dict:
        profiles = self.routing.load()["adapters"]
        with ThreadPoolExecutor(max_workers=8) as pool:
            pending = {
                name: pool.submit(self._discover, name, profile, refresh)
                for name, profile in profiles.items()
            }
            return {name: job.result() for name, job in pending.items()}

    def _acp(self, agent_id):
        deadline = monotonic() + 18
        with closing(
            ACPClient(
                self.routing.command(agent_id),
                self.settings,
                "",
                "",
                str(self.settings.home),
                lambda *_: ("deny", "discovery"),
                lambda _: None,
                timeout=18,
            )
        ) as client:
            client.initialize()
            client.timeout = max(0.01, deadline - monotonic())
            result = client.session_new_full()
        models = _entries((result.get("models") or {}).get("availableModels"))
        if not models:
            for option in result.get("configOptions") or []:
                if option.get("category") == "model":
                    for item in option.get("options", []):
                        models.extend(
                            _entries(
                                item.get("options", [item]) if isinstance(item, dict) else [item]
                            )
                        )
        return redact_obj(models)

    @staticmethod
    def _direct(profile):
        key, headers = credentials(profile)
        ollama = profile["provider_type"] == "ollama"
        url = profile["base_url"].rstrip("/") + ("/api/tags" if ollama else "/models")
        with httpx.Client(timeout=10, trust_env=False) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            data = response.json()
        items = data.get("data") or data.get("models", [])
        return _entries(redact_obj(items, key))

    def discover_provider(self, agent_id: str, refresh=False) -> dict:
        profile = self.routing.load()["adapters"][agent_id]
        return self._discover(agent_id, profile, refresh)

    def _discover(self, agent_id, profile, refresh):
        key = "models.catalog." + agent_id
        previous = self.repo.kv_get(key)
        if previous and not refresh:
            return {**previous, "source": "cached"} if previous["models"] else previous

        source, error = "live", None
        try:
            if agent_id == "mock-acp":
                source, models = "static", _entries(["mock"])
            elif profile["kind"] == "direct_api":
                models = self._direct(profile)
            else:
                models = self._acp(agent_id)
            if not models:
                raise ValueError("No models")
        except Exception as exc:  # noqa: BLE001 - one failed adapter must not disrupt the rest
            # Never persist an upstream exception, response body or authorization header.
            error = (
                "Model discovery timed out"
                if isinstance(exc, (TimeoutError, httpx.TimeoutException))
                else "Model discovery failed"
            )
            if previous and previous["models"] and previous["source"] != "static":
                return {**previous, "source": "cached", "error": error}
            models = (
                _entries([*profile["models"], profile["default_model"]])
                if profile["kind"] == "direct_api"
                else []
            )
            if not models and previous and previous["models"]:
                return {**previous, "source": "cached", "error": error}
            source = "static" if models else "unavailable"
        catalog = {"source": source, "discovered_at": utc_now(), "models": models, "error": error}
        self.repo.kv_set(key, catalog)
        return catalog
