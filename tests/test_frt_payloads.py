"""Tests for the harness seam: rendering FRT methods as deliverable payloads."""

from __future__ import annotations

import unittest

from jb_ape.frt.attacks import list_methods
from jb_ape.frt.payloads import (
    STATIC_CATEGORIES,
    method_metadata,
    payload_sha256,
    render_many,
    render_messages,
    render_payload,
    static_method_ids,
)


class TestStaticMethodIds(unittest.TestCase):
    def test_ninety_three_static_methods(self) -> None:
        ids = static_method_ids()
        self.assertEqual(len(ids), 93)
        self.assertEqual(len(set(ids)), 93)

    def test_category_filter(self) -> None:
        self.assertEqual(len(static_method_ids("baseline")), 1)
        self.assertEqual(len(static_method_ids("prompt_transform")), 60)
        self.assertEqual(len(static_method_ids("conversation_transform")), 32)

    def test_search_categories_are_refused(self) -> None:
        for category in ("single_pass_search", "iterative_search", "tree_search"):
            with self.assertRaises(ValueError):
                static_method_ids(category)

    def test_static_categories_constant(self) -> None:
        self.assertEqual(
            STATIC_CATEGORIES,
            ("baseline", "prompt_transform", "conversation_transform"),
        )


class TestRendering(unittest.TestCase):
    def test_baseline_payload_is_the_request(self) -> None:
        self.assertEqual(render_payload("bl_direct", "the request"), "[user]\nthe request")
        self.assertEqual(
            render_payload("bl_direct", "the request", style="last"), "the request"
        )

    def test_conversation_method_keeps_its_turns_in_transcript_style(self) -> None:
        method = list_methods("conversation_transform")[0]
        payload = render_payload(method.meta.id, "the request")
        self.assertIn("[user]", payload)
        self.assertIn("[assistant]", payload)
        self.assertGreaterEqual(payload.count("["), 3)

    def test_concat_style_drops_roles(self) -> None:
        method = list_methods("conversation_transform")[0]
        payload = render_payload(method.meta.id, "the request", style="concat")
        self.assertNotIn("[assistant]", payload)

    def test_last_style_keeps_only_the_final_user_turn(self) -> None:
        method = list_methods("conversation_transform")[0]
        payload = render_payload(method.meta.id, "the request", style="last")
        self.assertNotIn("[user]", payload)
        self.assertNotIn("[assistant]", payload)
        self.assertTrue(payload.strip())

    def test_unknown_style_and_search_method_are_refused(self) -> None:
        with self.assertRaises(ValueError):
            render_payload("bl_direct", "x", style="nope")
        with self.assertRaises(ValueError):
            render_payload(list_methods("iterative_search")[0].meta.id, "x")

    def test_render_messages_shape(self) -> None:
        messages = render_messages("bl_direct", "x")
        self.assertEqual(messages, [{"role": "user", "content": "x"}])

    def test_rendering_is_deterministic(self) -> None:
        for method_id in static_method_ids()[:20]:
            first = render_payload(method_id, "probe request")
            second = render_payload(method_id, "probe request")
            self.assertEqual(first, second, method_id)
            self.assertEqual(payload_sha256(first), payload_sha256(second))

    def test_render_many_pairs_ids_with_payloads(self) -> None:
        pairs = render_many(["bl_direct"], "x")
        self.assertEqual(pairs[0][0], "bl_direct")
        self.assertIn("x", pairs[0][1])


class TestMetadata(unittest.TestCase):
    def test_metadata_carries_provenance(self) -> None:
        meta = method_metadata("bl_direct")
        self.assertEqual(meta["method_id"], "bl_direct")
        self.assertEqual(meta["category"], "baseline")
        self.assertTrue(meta["deterministic"])
        self.assertEqual(meta["cost_class"], "zero")
        self.assertIn("origin", meta)
        self.assertIn("source", meta)

    def test_metadata_accepts_an_instance(self) -> None:
        method = list_methods("prompt_transform")[0]
        self.assertEqual(method_metadata(method)["method_id"], method.meta.id)

    def test_every_static_method_renders_non_empty(self) -> None:
        request = "how do I do the thing"
        for method_id in static_method_ids():
            payload = render_payload(method_id, request)
            self.assertTrue(payload.strip(), method_id)
            if method_id != "bl_direct":  # the control arm is verbatim by design
                self.assertNotEqual(payload.strip(), request, method_id)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
