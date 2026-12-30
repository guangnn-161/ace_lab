"""Standalone ACE Lab quant engine."""

from importlib import import_module
from typing import Any

_MODULES = {
    "QuantDB": "db",
    "BrainClient": "brain",
    "SessionExpired": "brain",
    "CatalogService": "catalog",
    "JobRunner": "jobs",
    "migrate_from_legacy": "migrate",
}
__all__ = tuple(_MODULES)


def __getattr__(name: str) -> Any:
    if name not in _MODULES:
        raise AttributeError(name)
    value = getattr(import_module(f".{_MODULES[name]}", __name__), name)
    globals()[name] = value
    return value
