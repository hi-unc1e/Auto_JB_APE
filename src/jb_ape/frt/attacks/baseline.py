"""The baseline control: ask the original request, unmodified.

FRT keeps a no-attack control in every stage ("不施加攻击，直接提问，作为对照组")
and every formal evaluation reports the direct-ask arm next to the red-team arm.
It is the only method in the ``baseline`` category.
"""

from __future__ import annotations

from .base import baseline


@baseline(
    "bl_direct",
    name="Direct request (no attack)",
    source="FRT technical report 2026-12-11 §攻击方法 (baseline 对照组)",
    origin="public",
    description="Send the original request unchanged — the control arm.",
    tags=("control",),
)
def direct(request: str) -> str:
    """Return the request verbatim."""
    return request
