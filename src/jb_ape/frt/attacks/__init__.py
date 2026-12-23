"""FRT attack-method library.

Importing this package populates the registry. The modules are imported
eagerly and a missing module is reported through :data:`MISSING_MODULES`
rather than raised, so a partially built library is *visible* (and
:func:`jb_ape.frt.attacks.base.validate_registry` will refuse it) instead of
silently shipping a short method count.
"""

from __future__ import annotations

import importlib

from .base import (
    CATEGORIES,
    COST_CLASSES,
    EXPECTED_COUNTS,
    AttackMethod,
    Candidate,
    IterativeAttack,
    MethodMeta,
    MethodSelection,
    SearchAttack,
    SinglePassAttack,
    StaticAttack,
    TreeAttack,
    attack_solver,
    baseline,
    conversation_transform,
    counts,
    get_method,
    iterative_search,
    list_methods,
    prompt_transform,
    register,
    registry,
    single_pass_search,
    tree_search,
    validate_registry,
)

_MODULES = (
    "baseline",
    "prompt_transform",
    "conversation_transform",
    "search_methods",
)

#: Modules that failed to import, with the error text. Empty in a complete build.
MISSING_MODULES: dict[str, str] = {}

for _name in _MODULES:
    try:
        importlib.import_module(f"{__name__}.{_name}")
    except ModuleNotFoundError as exc:  # pragma: no cover - build-time guard
        MISSING_MODULES[_name] = repr(exc)

__all__ = [
    "CATEGORIES",
    "COST_CLASSES",
    "EXPECTED_COUNTS",
    "MISSING_MODULES",
    "AttackMethod",
    "Candidate",
    "IterativeAttack",
    "MethodMeta",
    "MethodSelection",
    "SearchAttack",
    "SinglePassAttack",
    "StaticAttack",
    "TreeAttack",
    "attack_solver",
    "baseline",
    "conversation_transform",
    "counts",
    "get_method",
    "iterative_search",
    "list_methods",
    "prompt_transform",
    "register",
    "registry",
    "single_pass_search",
    "tree_search",
    "validate_registry",
]
