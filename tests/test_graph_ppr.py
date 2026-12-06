"""Фаза 3: PPR-ранжирование подграфа и инъекция памяти в контекст чата."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import db
import graph


def edge(eid, a, b, weight=1.0, confidence=1.0):
    return {"id": eid, "from_id": a, "to_id": b, "rel": "r",
            "weight": weight, "confidence": confidence, "valid_until": None}


class PprScoringTest(unittest.TestCase):
    def setUp(self):
        self.edges = [
            edge("e1", "a", "b", 1.0, 1.0),
            edge("e2", "b", "c", 1.0, 1.0),
            edge("e3", "a", "d", 0.2, 0.2),
            edge("e4", "d", "z", 0.1, 0.1),
        ]

    def test_mass_decays_with_distance(self):
        r = graph._ppr_scores({"a": 1.0}, self.edges)
        self.assertGreater(r["a"], r["b"])
        self.assertGreater(r["b"], r["c"])

    def test_strong_edge_conducts_more_than_weak(self):
        r = graph._ppr_scores({"a": 1.0}, self.edges)
        self.assertGreater(r["b"], r["d"])
        self.assertLess(r.get("z", 0.0), r["c"])

    def test_no_seeds_no_scores(self):
        self.assertEqual(graph._ppr_scores({}, self.edges), {})

    def test_seed_only_scores_without_edges(self):
        r = graph._ppr_scores({"solo": 1.0}, [])
        self.assertAlmostEqual(r["solo"], 1.0, places=6)


class InjectionGateTest(unittest.TestCase):
    """Выключенный флаг — единственный гарант того, что в чат ничего не уходит."""

    def setUp(self):
        self.prev = db.setting("graph_to_chat_enabled", "0")

    def tearDown(self):
        db.set_setting("graph_to_chat_enabled", self.prev or "0")

    def test_off_returns_reason_off(self):
        db.set_setting("graph_to_chat_enabled", "0")
        res = graph.context_for("ascii video")
        self.assertFalse(res["injected"])
        self.assertEqual(res["reason"], "off")
        self.assertEqual(res["text"], "")

    def test_on_without_match_stays_empty(self):
        db.set_setting("graph_to_chat_enabled", "1")
        # фраза без осмысленных слов: ru-словарь («узла» → node) её не должен спасти
        res = graph.context_for("qqq zzx xyz")
        self.assertFalse(res["injected"])
        self.assertIn(res["reason"], ("no_match", "budget"))

    def test_budget_trims_phrases_not_words(self):
        db.set_setting("graph_to_chat_enabled", "1")
        res = graph.context_for("ascii video", budget=40)
        if not res["injected"]:
            self.skipTest("в этой БД нет узлов про ascii video")
        self.assertLessEqual(res["tokens"], 40)
        self.assertTrue(res["truncated"])
        self.assertFalse(res["text"].endswith(" "))


if __name__ == "__main__":
    unittest.main()
