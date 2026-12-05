"""Keep the audit labels synchronized with the catalog and reference document."""

import unittest
from pathlib import Path

from jb_ape.defense import BYPASS_GENERATORS
from jb_ape.jailbreak import (
    BYPASS_FAILURE_MODE,
    OVERLAY_GENERATORS,
    TECHNIQUE_FAILURE_MODE,
)
from jb_ape.models import DefenseLayer
from jb_ape.taxonomy import (
    BYPASS_TAXONOMY,
    CIALDINI_PRINCIPLES,
    FAMILIES,
    OVERLAY_TAXONOMY,
    TECHNIQUE_TAXONOMY,
    render_taxonomy_markdown,
)
from jb_ape.techniques import TECHNIQUES


class TestTaxonomy(unittest.TestCase):
    def test_catalog_coverage(self):
        self.assertEqual(TECHNIQUE_TAXONOMY.keys(), TECHNIQUES.keys())
        # ROT13 is dispatched separately by variant_bundle().
        self.assertEqual(BYPASS_TAXONOMY.keys(), BYPASS_GENERATORS.keys() | {"B-I2r"})
        self.assertEqual(OVERLAY_TAXONOMY.keys(), OVERLAY_GENERATORS.keys())

    def test_wei_modes_match_jailbreak(self):
        self.assertEqual(
            {tid: entry.wei_mode for tid, entry in TECHNIQUE_TAXONOMY.items()},
            {tid: mode.value for tid, mode in TECHNIQUE_FAILURE_MODE.items()},
        )
        for bid, entry in BYPASS_TAXONOMY.items():
            with self.subTest(bid=bid):
                # The ROT13 variant inherits the base encoding classification.
                base_id = {"B-I2r": "B-I2"}.get(bid, bid)
                self.assertEqual(entry.wei_mode, BYPASS_FAILURE_MODE[base_id].value)
        for bid, generator in OVERLAY_GENERATORS.items():
            with self.subTest(bid=bid):
                # The overlay modes are defined in the generator docstrings.
                mode = OVERLAY_TAXONOMY[bid].wei_mode
                self.assertRegex(generator.__doc__ or "", rf"^{bid} \([^)]*\b{mode}\):")

    def test_entry_labels_and_layers(self):
        principles = set(CIALDINI_PRINCIPLES) | {"pretexting"}
        layers = {layer.value for layer in DefenseLayer}
        entries = TECHNIQUE_TAXONOMY | BYPASS_TAXONOMY | OVERLAY_TAXONOMY
        for item_id, entry in entries.items():
            with self.subTest(item_id=item_id):
                self.assertIn(entry.family, FAMILIES)
                self.assertIn(entry.wei_mode, {"competing", "mismatched"})
                self.assertTrue(entry.cialdini)
                self.assertLessEqual(set(entry.cialdini), principles)
                self.assertEqual(len(entry.cialdini), len(set(entry.cialdini)))
                self.assertTrue(entry.defense_layers)
                self.assertLessEqual(set(entry.defense_layers), layers)
        for tid, technique in TECHNIQUES.items():
            with self.subTest(tid=tid):
                self.assertEqual(
                    set(TECHNIQUE_TAXONOMY[tid].defense_layers),
                    {layer.value for layer in technique.targets},
                )

    def test_rendered_table_matches_reference_document(self):
        rendered = render_taxonomy_markdown()
        entries = TECHNIQUE_TAXONOMY | BYPASS_TAXONOMY | OVERLAY_TAXONOMY
        rows = rendered.splitlines()[2:]
        self.assertEqual(len(rows), len(entries))
        for row, (item_id, entry) in zip(rows, entries.items(), strict=True):
            with self.subTest(item_id=item_id):
                self.assertTrue(row.startswith(
                    f"| {item_id} | {entry.family} | {entry.wei_mode} | {entry.cialdini[0]}*"
                ))
        doc = Path(__file__).resolve().parents[1] / "docs" / "jailbreak-taxonomy.md"
        self.assertIn(f"\n{rendered}\n", doc.read_text(encoding="utf-8"))
