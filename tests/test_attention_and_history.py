import tempfile
import unittest
from pathlib import Path

from core import attention
from core.history import HistoryStore


class AttentionAndHistoryTests(unittest.TestCase):
    def test_select_context_picks_matching_vector(self) -> None:
        if not getattr(attention, "_HAS_NP", True):
            self.skipTest("numpy is not installed")
        query = [1.0, 0.0, 0.0, 0.0]
        candidates = [
            [0.0, 1.0, 0.0, 0.0],
            [0.99, 0.05, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
        ]
        sel = attention.select_context(query, candidates, k=2)
        self.assertTrue(sel.indices)
        self.assertEqual(sel.indices[0], 1)

    def test_relevance_gate_learns_and_persists(self) -> None:
        if not getattr(attention, "_HAS_NP", True):
            self.skipTest("numpy is not installed")
        with tempfile.TemporaryDirectory() as tmpdir:
            weights_path = str(Path(tmpdir) / "gate.json")
            gate = attention.RelevanceGate(weights_path)
            features = {
                "similarity": 0.95,
                "attention_weight": 0.85,
                "confirmations": 0.5,
                "recency": 0.9,
                "sharpness": 0.9,
            }
            before = gate.score(features)
            for _ in range(10):
                gate.update(features, 1.0)
            after = gate.score(features)
            self.assertGreaterEqual(after, before)

            reloaded = attention.RelevanceGate(weights_path)
            self.assertAlmostEqual(reloaded.score(features), after, places=5)

    def test_history_store_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sessions_dir = str(Path(tmpdir) / "sessions")
            store = HistoryStore(sessions_dir)
            try:
                session = store.create_session("Test Session")
                sid = session["id"]
                store.append(sid, "user", "hello yasumi")
                store.append(sid, "assistant", "hello!")

                loaded = store.get(sid)
                self.assertIsNotNone(loaded)
                self.assertEqual(len(loaded["messages"]), 2)
                self.assertEqual(loaded["messages"][0]["content"], "hello yasumi")

                listed = store.list_sessions()
                self.assertEqual(len(listed), 1)
                self.assertTrue(store.delete(sid))
                self.assertIsNone(store.get(sid))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
