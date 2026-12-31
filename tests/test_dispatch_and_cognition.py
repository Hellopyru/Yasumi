import unittest

from core import cognition, dispatch, textnorm


class DispatchAndCognitionTests(unittest.TestCase):
    def test_question_vs_imperative_disambiguation(self) -> None:
        q = dispatch.process("who plays against real madrid tonight?", online=True)
        self.assertEqual(q.mode, "internal_query")
        self.assertFalse(q.external)

        cmd = dispatch.process(
            "play blinding lights on spotify",
            tools={"play_spotify", "play_youtube"},
            online=True,
        )
        self.assertEqual(cmd.mode, "external_action")
        self.assertTrue(cmd.external)
        self.assertEqual(cmd.branch, "media")
        self.assertTrue(cmd.feasible)

    def test_explain_email_is_not_messaging_action(self) -> None:
        d = dispatch.process("explain how email works", online=True)
        self.assertFalse(d.external)
        self.assertNotEqual(d.branch, "messaging")

    def test_offline_web_lookup_notes_offline_and_missing_tool_infeasible(self) -> None:
        offline_q = dispatch.process("what is the latest news about SpaceX today?", online=False)
        self.assertEqual(offline_q.branch, "web_lookup")
        self.assertIn("offline", offline_q.reason.lower())

        missing_tool = dispatch.process(
            "play blinding lights on spotify",
            tools={"calculate"},
            online=True,
        )
        self.assertEqual(missing_tool.branch, "media")
        self.assertFalse(missing_tool.feasible)

    def test_cognition_engine_deterministic_decomposition_and_cycle_safety(self) -> None:
        engine = cognition.CognitionEngine(llm=None)
        graph = engine.process("1. open Safari\n2. search for Python docs\n3. summarize them")
        self.assertGreaterEqual(len(graph.nodes), 2)
        self.assertEqual(len(graph.order), len(graph.nodes))

        cyclic_nodes = [
            cognition.ThoughtNode(id=1, task="first", capability="reasoning", tool=None, depends_on=[2]),
            cognition.ThoughtNode(id=2, task="second", capability="reasoning", tool=None, depends_on=[1]),
        ]
        sanitized = engine._sanitize(cyclic_nodes)
        order, groups = engine._schedule(sanitized)
        self.assertEqual(set(order), {1, 2})
        self.assertTrue(groups)

    def test_deep_intent_segmentation(self) -> None:
        seg = cognition.deep_segment("open Safari and play jazz on Spotify")
        rendered = cognition.render_intents(seg)
        self.assertTrue(rendered)

    def test_textnorm_typo_correction_preserves_safe_words(self) -> None:
        self.assertIn("spotify", textnorm.correct_for_routing("play jazz on spofify").lower())
        self.assertEqual(
            textnorm.correct_for_routing("this is better than before"),
            "this is better than before",
        )


if __name__ == "__main__":
    unittest.main()
