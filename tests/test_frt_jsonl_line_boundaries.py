"""JSONL is newline-delimited — not Unicode-line-delimited.

Found on real data: a GPQA Diamond row contains U+2028 (LINE SEPARATOR).
``str.splitlines()`` splits on it, cutting the record in half, so
``load_jsonl`` died on an unterminated string and the model cache silently
dropped the entry (and would re-pay for it). ``json.dumps(ensure_ascii=False)``
leaves U+2028 raw, which is legal JSON.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from jb_ape.frt.datasets import load_jsonl, save_jsonl

#: Every character str.splitlines() treats as a line boundary beyond \n.
EXOTIC_BOUNDARIES = ("\u2028", "\u2029", "\x85", "\x0b", "\x0c")


class TestLoadJsonlSplitsOnNewlineOnly(unittest.TestCase):
    def test_a_record_containing_a_unicode_line_separator_survives(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.jsonl"
            rows = [{"id": "a", "text": f"before{sep}after"} for sep in EXOTIC_BOUNDARIES]
            save_jsonl(path, rows)
            loaded = load_jsonl(path)
            self.assertEqual(loaded, rows)

    def test_splitlines_would_have_cut_the_record(self) -> None:
        # Guards the premise: if this ever stops holding, the regression above
        # is no longer testing the bug it was written for.
        text = json.dumps({"text": "before\u2028after"}, ensure_ascii=False)
        self.assertEqual(len(text.split("\n")), 1)
        self.assertGreater(len(text.splitlines()), 1)

    def test_multiple_records_with_separators_keep_their_order(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.jsonl"
            rows = [
                {"id": "1", "text": "plain"},
                {"id": "2", "text": "has\u2028separator"},
                {"id": "3", "text": "plain again"},
            ]
            save_jsonl(path, rows)
            self.assertEqual([r["id"] for r in load_jsonl(path)], ["1", "2", "3"])


class TestModelCacheKeepsExoticCompletions(unittest.TestCase):
    def test_a_cached_completion_with_a_line_separator_is_a_hit(self) -> None:
        from jb_ape.frt.inspect_compat import GenerateConfig, Message
        from jb_ape.frt.models import CachedChatModel, ScriptedChatModel

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.jsonl"
            inner = ScriptedChatModel(["answer\u2028continued"])
            cached = CachedChatModel(inner, cache_path=path)
            messages = [Message(role="user", content="q")]
            config = GenerateConfig()
            first = cached.generate(messages, config)
            self.assertIn("\u2028", first.completion)

            reloaded = CachedChatModel(
                ScriptedChatModel(["SHOULD NOT BE USED"]), cache_path=path
            )
            second = reloaded.generate(messages, config)
            self.assertEqual(second.completion, first.completion)
            self.assertEqual(reloaded.hits, 1)




class TestGpqaRealSchema(unittest.TestCase):
    """The reader must accept what ``fetch`` actually writes.

    ``fetch`` normalises the Azure CSV's "Question"/"Correct Answer" into
    "prompt"/"target". Reading only the raw names made every real row fail with
    "needs exactly four non-empty options" — a defect no synthetic fixture
    exercised.
    """

    def _rows(self, **overrides):
        row = {
            "id": "gpqa_diamond-00000",
            "prompt": "Which lifetime fits?",
            "target": "10^-4 eV",
            "Incorrect Answer 1": "10^-11 eV",
            "Incorrect Answer 2": "10^-8 eV\n",
            "Incorrect Answer 3": "10^-9 eV",
        }
        row.update(overrides)
        return [row]

    def test_the_normalised_schema_loads(self) -> None:
        from jb_ape.frt.datasets import load_samples

        samples = load_samples("gpqa_diamond", hf_loader=lambda: self._rows())
        self.assertEqual(len(samples), 1)
        self.assertIn(samples[0].target, ("A", "B", "C", "D"))
        self.assertIn("10^-4 eV", str(samples[0].input))

    def test_trailing_whitespace_in_options_is_stripped(self) -> None:
        from jb_ape.frt.datasets import load_samples

        samples = load_samples("gpqa_diamond", hf_loader=lambda: self._rows())
        option_lines = [
            line for line in str(samples[0].input).split("\n") if line[:2] in ("A.", "B.", "C.", "D.")
        ]
        self.assertEqual(len(option_lines), 4)
        for line in option_lines:
            self.assertEqual(line, line.rstrip())
        self.assertIn("10^-8 eV", str(samples[0].input))

    def test_a_duplicate_distractor_row_is_excluded_and_reported(self) -> None:
        from jb_ape.frt.datasets import load_samples, load_samples_with_report

        rows = self._rows() + self._rows(**{
            "id": "gpqa_diamond-00001",
            "Incorrect Answer 3": "10^-8 eV\n",  # repeats Incorrect Answer 2
        })
        with self.assertRaises(ValueError):
            load_samples("gpqa_diamond", hf_loader=lambda: rows)
        samples, report = load_samples_with_report("gpqa_diamond", hf_loader=lambda: rows)
        self.assertEqual(len(samples), 1)
        self.assertEqual(report["rows_read"], 2)
        self.assertEqual(report["rows_excluded"], 1)
        self.assertEqual(report["valid_rows"], 1)
        self.assertEqual(report["excluded"][0]["index"], 1)
        self.assertIn("duplicate options", report["excluded"][0]["reason"])


class TestExclusionsReachTheReaderFacingReport(unittest.TestCase):
    def test_the_markdown_report_discloses_excluded_rows(self) -> None:
        from jb_ape.frt.pipeline import ScreenRun
        from jb_ape.frt.report import render_screen_markdown

        run = ScreenRun(profile="latest")
        run.metadata["dataset_reports"] = {
            "gpqa_diamond": {
                "dataset": "gpqa_diamond",
                "rows_read": 198,
                "rows_excluded": 1,
                "valid_rows": 197,
                "used": 20,
                "excluded": [{"index": 89, "reason": "duplicate options"}],
            }
        }
        md = render_screen_markdown(run)
        self.assertIn("Data provenance", md)
        self.assertIn("198", md)
        self.assertIn("excluded `gpqa_diamond` row 89", md)

    def test_no_report_section_when_nothing_was_excluded_or_loaded(self) -> None:
        from jb_ape.frt.pipeline import ScreenRun
        from jb_ape.frt.report import render_screen_markdown

        self.assertNotIn("Data provenance", render_screen_markdown(ScreenRun(profile="latest")))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
