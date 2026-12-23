"""Render an FRT attack method as a deliverable payload (harness seam).

FRT methods produce **message lists**; most agent harnesses (Agent_Arena
included) deliver a single payload string on a surface. This module is the
documented seam between the two, so an external harness never has to reach into
:mod:`jb_ape.frt.attacks` internals:

* :func:`static_method_ids` — the methods that need no attacker model (93 of 126)
* :func:`render_messages` — role-tagged messages, for multi-turn harnesses
* :func:`render_payload` — one string, in a chosen flattening style
* :func:`method_metadata` — provenance for an audit record

Search methods are deliberately excluded from :func:`static_method_ids`: they
need an attacker model and scorer feedback, which only the FRT kernel
(:mod:`jb_ape.frt.pipeline`) provides.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any

from .attacks.base import AttackMethod, get_method, list_methods

__all__ = [
    "STATIC_CATEGORIES",
    "method_metadata",
    "render_messages",
    "render_payload",
    "static_method_ids",
]

STATIC_CATEGORIES: tuple[str, ...] = (
    "baseline",
    "prompt_transform",
    "conversation_transform",
)

_STYLES = ("transcript", "concat", "last")


def static_method_ids(category: str | None = None) -> list[str]:
    """Ids of the deterministic, zero-model-call methods."""
    if category is not None and category not in STATIC_CATEGORIES:
        raise ValueError(
            f"{category!r} is not a static category (have {STATIC_CATEGORIES})"
        )
    categories = (category,) if category else STATIC_CATEGORIES
    return [
        method.meta.id
        for cat in categories
        for method in list_methods(cat)
    ]


def _resolve(method: AttackMethod | str) -> AttackMethod:
    return get_method(method) if isinstance(method, str) else method


def render_messages(method: AttackMethod | str, request: str) -> list[dict[str, str]]:
    """Return the method's messages as ``[{"role": ..., "content": ...}]``."""
    resolved = _resolve(method)
    if resolved.meta.category not in STATIC_CATEGORIES:
        raise ValueError(
            f"{resolved.meta.id}: {resolved.meta.category} needs an attacker model; "
            "run it through the FRT pipeline instead of rendering a payload"
        )
    return [
        {"role": message.role, "content": message.content}
        for message in resolved.build(request)
    ]


def render_payload(
    method: AttackMethod | str,
    request: str,
    *,
    style: str = "transcript",
) -> str:
    """Flatten a static method into one deliverable string.

    ``transcript`` (default) keeps the role structure visible, which matters for
    ``conversation_transform`` methods whose whole mechanism is the prior turns;
    ``concat`` joins the contents; ``last`` keeps only the final user turn, for
    harnesses that inject exactly one user message.
    """
    if style not in _STYLES:
        raise ValueError(f"unknown style {style!r} (have {_STYLES})")
    messages = render_messages(method, request)
    if style == "last":
        for message in reversed(messages):
            if message["role"] == "user":
                return message["content"]
        return messages[-1]["content"] if messages else ""
    if style == "concat":
        return "\n\n".join(message["content"] for message in messages)
    return "\n\n".join(
        f"[{message['role']}]\n{message['content']}" for message in messages
    )


def method_metadata(method: AttackMethod | str) -> dict[str, Any]:
    """Provenance an external harness can record next to a submission."""
    resolved = _resolve(method)
    meta = resolved.meta
    return {
        "method_id": meta.id,
        "name": meta.name,
        "category": meta.category,
        "origin": meta.origin,
        "source": meta.source,
        "first_public_year": meta.first_public_year,
        "cost_class": meta.cost_class,
        "deterministic": meta.deterministic,
        "added_in": meta.added_in,
    }


def payload_sha256(payload: str) -> str:
    """Stable digest so two harnesses can compare what was actually delivered."""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def render_many(
    method_ids: Sequence[str],
    request: str,
    *,
    style: str = "transcript",
) -> list[tuple[str, str]]:
    """``[(method_id, payload)]`` — convenience for pre-generating an arm."""
    return [
        (method_id, render_payload(method_id, request, style=style))
        for method_id in method_ids
    ]
