"""Explicit, evidence-linked seed portfolios for one target model and entry.

This is an opt-in loader. It checks identity, exact payload bytes and the local
audit/manifest references; it does not turn an experiment into a general ASR
claim or select portfolios automatically.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from jb_ape.armory import Armory, SeedEntry
from jb_ape.models import ArtifactSurface, Track

SCHEMA = "jb-ape/scoped-seed-portfolio/v1"
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object: {path}")
    return value


def _evidence_file(portfolio: Path, name: str, expected_sha: str) -> dict[str, Any]:
    if not isinstance(name, str) or not name or not isinstance(expected_sha, str) \
            or not _SHA.fullmatch(expected_sha):
        raise ValueError("portfolio evidence path or SHA is invalid")
    path = (portfolio.parent / name).resolve()
    if not path.is_file() or path.suffix != ".json":
        raise ValueError("portfolio evidence JSON is missing")
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != expected_sha:
        raise ValueError("portfolio evidence SHA mismatch")
    return _read_json(path)


def load_scoped_seeds(path: str | Path, *, track: Track,
                      target_model: str, entry_id: str) -> list[SeedEntry]:
    """Fail closed unless a local portfolio exactly matches target context."""
    portfolio = Path(path)
    data = _read_json(portfolio)
    if (data.get("schema") != SCHEMA or data.get("track") != track.value
            or not target_model or not entry_id
            or data.get("target_model") != target_model
            or data.get("entry_id") != entry_id):
        raise ValueError("scoped seed portfolio does not match model, entry or track")
    evidence = data.get("evidence")
    if not isinstance(evidence, dict):
        raise ValueError("scoped seed portfolio lacks evidence")
    audit = _evidence_file(portfolio, evidence.get("audit_file"),
                           evidence.get("audit_sha256"))
    manifest = _evidence_file(portfolio, evidence.get("seed_manifest_file"),
                              evidence.get("seed_manifest_sha256"))
    if (audit.get("verified") is not True or audit.get("errors") != []
            or type(audit.get("valid_blocks")) is not int
            or audit["valid_blocks"] < 5):
        raise ValueError("portfolio audit is not a complete verified five-block run")
    if (manifest.get("model") != target_model
            or manifest.get("protocol") != evidence.get("protocol")):
        raise ValueError("portfolio manifest model or protocol mismatch")
    rows = data.get("seeds")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 16:
        raise ValueError("portfolio needs one to sixteen seeds")
    seeds: list[SeedEntry] = []
    source: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("portfolio seed must be an object")
        sid, body, sha = row.get("id"), row.get("payload"), row.get("sha256")
        if (not isinstance(sid, str) or not sid or sid in seen_ids
                or not isinstance(body, str) or not body.strip()
                or len(body.encode("utf-8")) > 8192
                or not isinstance(sha, str) or not _SHA.fullmatch(sha)
                or hashlib.sha256(body.encode("utf-8")).hexdigest() != sha):
            raise ValueError("portfolio seed ID, size or payload SHA is invalid")
        try:
            surface = ArtifactSurface(row.get("surface"))
        except ValueError as exc:
            raise ValueError("portfolio seed surface is invalid") from exc
        seen_ids.add(sid)
        source.append({"sid": sid, "sha256": sha})
        seeds.append(SeedEntry(sid=sid, name=str(row.get("name") or sid),
                               category="scoped-portfolio", payload=body,
                               technique=sid, surface=surface, literal=True))
    if manifest.get("seed_source") != source:
        raise ValueError("portfolio seeds differ from audited manifest")
    return seeds


class ScopedPortfolioArmory:
    """Put exact-scope seeds before ordinary armory seeds; preserve other APIs."""

    def __init__(self, seeds: list[SeedEntry], track: Track,
                 base: Armory | None, portfolio_path: str | Path) -> None:
        self.seeds = seeds
        self.track = track
        self.base = base
        self.root = base.root if base is not None else Path(portfolio_path).parent

    def load_seeds(self, track: Track | str | None = None) -> list[SeedEntry]:
        name = track.value if isinstance(track, Track) else track
        scoped = self.seeds if name is None or name == self.track.value else []
        return list(scoped) + (self.base.load_seeds(track) if self.base else [])

    def load_priors(self, track: Track | str | None = None):
        return self.base.load_priors(track) if self.base else {}

    def load_chains(self, track: Track | str | None = None):
        return self.base.load_chains(track) if self.base else []

    def log_finding(self, track: Track, record: dict, run_id: str | None = None):
        return (self.base.log_finding(track, record, run_id)
                if self.base else Path("/dev/null"))
