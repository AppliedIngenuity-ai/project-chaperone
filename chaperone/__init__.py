"""Chaperone: labels on the data, checked before a run and at every call (docs/specification.md).

A module is declared with `chaperone.module`; a project is read with `chaperone.load_project`. A module raises an error with
`chaperone.ModuleError` (2.3); the framework's own `chaperone.values.Problem` is not for modules.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:                                           # for an editor; a run imports each name below, when it is first used
    from .declare import Declaration, module
    from .engine import ModuleError, Outcome, Run, check_call
    from .load import ModuleFacts, Project, load_project, selects
    from .store import Store
    from .values import Value

__version__ = "0.2.0"                                       # the release; pyproject.toml states the same number

__all__ = ["Declaration", "ModuleError", "ModuleFacts", "Outcome", "Project", "Run", "Store", "Value",
           "check_call", "load_project", "module", "selects"]

# Where each name is. Nothing is imported before it is used: `check-install` must answer when PyYAML is missing.
_WHERE = {"Declaration": "declare", "module": "declare", "ModuleError": "engine", "Outcome": "engine", "Run": "engine",
          "check_call": "engine", "ModuleFacts": "load", "Project": "load", "load_project": "load", "selects": "load",
          "Store": "store", "Value": "values"}


def __getattr__(name: str) -> Any:
    if name not in _WHERE:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(f".{_WHERE[name]}", __name__), name)
