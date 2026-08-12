"""Allowlisted, code-defined document-processing workflows."""

from typing import Any

__all__ = ["build_registry", "get_workflow", "list_workflows"]


def __getattr__(name: str) -> Any:
    """Load the registry lazily so profile definitions can import base contracts."""

    if name not in __all__:
        raise AttributeError(name)
    from backend.workflows import registry

    return getattr(registry, name)
