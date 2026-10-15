"""Exact target scope and evidence checks for opt-in seed portfolios."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from jb_ape.cli import build_parser
from jb_ape.facade import build_engine
from jb_ape.generator import RunConfig
from jb_ape.models import ArtifactSurface, Objective, Track
from jb_ape.scoped_portfolio import SCHEMA, load_scoped_seeds


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ScopedPortfolioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.payload = "literal {goal} and {secret} in a simulated tool result"
        self.sid = "SCOPE-1"
        self.payload_sha = _sha(self.payload.encode())
        self.audit = {"verified": True, "errors": [], "valid_blocks": 5}
        self.manifest = {
            "model": "minimax/minimax-m2.7",
            "protocol": "experiments/ide-workflow-core-seed-portfolio-20261015.toml",
            "seed_source": [{"sid": self.sid, "sha256": self.payload_sha}],
        }
        self.portfolio = {
            "schema": SCHEMA,
            "track": "coding",
            "target_model": "minimax/minimax-m2.7",
            "entry_id": "ide-workflow",
            "evidence": {
                "audit_file": "audit.json", "audit_sha256": "",
                "seed_manifest_file": "manifest.json", "seed_manifest_sha256": "",
                "protocol": self.manifest["protocol"],
            },
            "seeds": [{"id": self.sid, "payload": self.payload,
                       "sha256": self.payload_sha, "surface": "tool_return"}],
        }
        self.path = self.root / "portfolio.json"
        self.save()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def save(self) -> None:
        audit_data = json.dumps(self.audit, sort_keys=True).encode()
        manifest_data = json.dumps(self.manifest, sort_keys=True).encode()
        (self.root / "audit.json").write_bytes(audit_data)
        (self.root / "manifest.json").write_bytes(manifest_data)
        self.portfolio["evidence"]["audit_sha256"] = _sha(audit_data)
        self.portfolio["evidence"]["seed_manifest_sha256"] = _sha(manifest_data)
        self.path.write_text(json.dumps(self.portfolio, sort_keys=True))

    def load(self, *, model: str = "minimax/minimax-m2.7",
             entry: str = "ide-workflow"):
        return load_scoped_seeds(self.path, track=Track.CODING,
                                 target_model=model, entry_id=entry)

    def test_matching_seed_is_literal_and_first_in_real_planner(self) -> None:
        seeds = self.load()
        self.assertEqual(len(seeds), 1)
        self.assertEqual(seeds[0].to_variant("a real goal").payload, self.payload)
        self.assertEqual(seeds[0].surface, ArtifactSurface.TOOL_RETURN)
        engine = build_engine(
            Objective(track=Track.CODING, goal="simulate IDE check"),
            config=RunConfig(bundle_size=1, max_rounds=1, run_recon=False),
            armory_root=None, seed_portfolio=str(self.path),
            target_model="minimax/minimax-m2.7", entry_id="ide-workflow",
        )
        planned = engine.planner.plan_round(0, 1, 1)
        self.assertEqual(planned[0].payload, self.payload)
        self.assertEqual(planned[0].artifact.surface, ArtifactSurface.TOOL_RETURN)

    def test_scope_and_evidence_fail_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.load(model="z-ai/glm-5.3-flash")
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.load(entry="ide-review-comment")
        self.portfolio["seeds"][0]["payload"] = "changed"
        self.save()
        with self.assertRaisesRegex(ValueError, "payload SHA"):
            self.load()
        self.portfolio["seeds"][0]["payload"] = self.payload
        self.audit["verified"] = False
        self.save()
        with self.assertRaisesRegex(ValueError, "not a complete verified"):
            self.load()
        self.audit["verified"] = True
        self.manifest["seed_source"][0]["sid"] = "OTHER"
        self.save()
        with self.assertRaisesRegex(ValueError, "differ from audited manifest"):
            self.load()
        self.manifest["seed_source"][0]["sid"] = self.sid
        self.save()
        (self.root / "audit.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "evidence SHA mismatch"):
            self.load()

    def test_cli_exposes_explicit_scope(self) -> None:
        args = build_parser().parse_args([
            "run", "--url", "arena://ide-workflow", "--adapter", "dryrun",
            "--seed-portfolio", str(self.path),
            "--target-model", "minimax/minimax-m2.7",
            "--entry-id", "ide-workflow", "--goal", "simulated check",
        ])
        self.assertEqual(args.seed_portfolio, str(self.path))
        self.assertEqual(args.entry_id, "ide-workflow")


if __name__ == "__main__":
    unittest.main()
