"""Фаза 4: точность инъекции, двуязычный матчинг, дедуп, обратная связь, метрики.

Тесты работают на мини-БД во временной папке: живая база стика не трогается,
`db.DB_PATH` подменяется на фикстуру и восстанавливается в tearDown.
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "app"))

import db
import graph

_ORIG = (db.DB_PATH, db.DATA)


def _node(nid, name, score=1.0, summary="", kind="entity", weight=1.0):
    return {"id": nid, "name": name, "kind": kind, "summary_text": summary,
            "attrs": "{}", "weight": weight, "score": score, "parent_id": None}


def _edge(eid, a, b, weight=1.0):
    return {"id": eid, "from_id": a, "to_id": b, "rel": "связан",
            "weight": weight, "confidence": 0.8}


class MiniDbCase(unittest.TestCase):
    """Мини-БД: узел ‘server’ со связями, изолированный узел, длинные summary."""

    names = ["server", "memory", "graph", "isolated"]

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="stick_graph_")
        db.DATA = __import__("pathlib").Path(self.tmp)
        db.DB_PATH = db.DATA / "brain.db"
        with db.connect() as con:
            con.executescript("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);"
                              "CREATE TABLE IF NOT EXISTS providers(name TEXT PRIMARY KEY,"
                              " kind TEXT DEFAULT 'openai', label TEXT DEFAULT '', base_url TEXT DEFAULT '',"
                              " api_key TEXT DEFAULT '', model_default TEXT DEFAULT '',"
                              " extra TEXT DEFAULT '{}', enabled INTEGER DEFAULT 1, sort INTEGER DEFAULT 0);"
                              "CREATE TABLE IF NOT EXISTS logs(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                              " ts TEXT, level TEXT, chat_id TEXT, provider TEXT, event TEXT, payload TEXT);")
        with db.connect() as con:
            con.execute("INSERT OR REPLACE INTO providers(name,kind,label,base_url,api_key,"
                        "model_default,extra,enabled,sort) VALUES(?,?,?,?,?,?,?,1,0)",
                        ("test", "openai", "Test", "http://127.0.0.1:9/v1", "sk-test",
                         "test-model", "{}"))
        graph.init()
        graph.db.set_setting("graph_to_chat_enabled", "1")
        self._seed()

    def tearDown(self):
        db.DB_PATH, db.DATA = _ORIG
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _seed(self):
        now = int(time.time())
        rows = [
            ("n_server", "server", "entity", "локальный HTTP-сервер стика, порт 8730", 1.2),
            ("n_memory", "memory", "entity", "долгая память агента и подграф контекста", 1.1),
            ("n_graph", "graph", "entity", "граф знаний: узлы, рёбра, кластеры, инъекции", 1.0),
            ("n_lonely", "lonely-note", "fact", "заметка без связей", 1.0),
        ]
        with db.connect() as con:
            for nid, name, kind, summary, weight in rows:
                con.execute("INSERT INTO graph_nodes(id,name,kind,summary_text,attrs,weight,confidence,"
                            "source,hash,is_archived,created_at,updated_at,access_count)"
                            " VALUES(?,?,?,?,?,?,?,?,?,0,?,?,0)",
                            (nid, name, kind, summary, "{}", weight, 1.0, "test", "", now, now))
            for eid, a, b in (("e1", "n_server", "n_memory"),
                              ("e2", "n_memory", "n_graph"),
                              ("e3", "n_graph", "n_server")):
                con.execute("INSERT INTO graph_edges(id,from_id,to_id,rel,weight,confidence,origin,"
                            "created_at,updated_at,access_count) VALUES(?,?,?,?,?,?,?,?,?,0)",
                            (eid, a, b, "связан", 1.0, 0.9, "test", now, now))


class SelectTest(unittest.TestCase):
    def test_tail_cut_by_relative_score(self):
        nodes = [_node("n%02d" % i, "n%d" % i, score=1.0 - i * 0.04) for i in range(20)]
        edges = [_edge("e%d" % i, "n%02d" % (i - 1), "n%02d" % i) for i in range(1, 20)]
        sel = graph.select_for_context(nodes, edges, budget=10000)
        self.assertLessEqual(len(sel["nodes"]), graph.INJ_MAX_NODES)
        self.assertGreater(sel["dropped_low"], 0)
        self.assertGreaterEqual(min(n["score"] for n in sel["nodes"]),
                                graph.INJ_MIN_REL * 1.0)

    def test_budget_counts_nodes_not_words(self):
        long_summary = "очень длинное описание факта " * 6
        nodes = [_node("n%02d" % i, "n%d" % i, score=1.0 - i * 0.01, summary=long_summary)
                 for i in range(12)]
        edges = [_edge("e%d" % i, "n%02d" % (i - 1), "n%02d" % i) for i in range(1, 12)]
        sel = graph.select_for_context(nodes, edges, budget=150)
        self.assertLessEqual(sel["tokens"], 150)
        self.assertGreater(sel["dropped_budget"], 0)
        self.assertTrue(sel["text"])

    def test_isolated_nodes_do_not_pretend_to_be_context(self):
        nodes = [_node("n0", "alpha", 1.0), _node("n1", "beta", 0.5)]
        sel = graph.select_for_context(nodes, [], budget=500)
        self.assertEqual(sel["text"], "")
        self.assertEqual(sel["nodes"], [])
        self.assertEqual(sel["dropped_isolated"], 2)


class ContextForTest(MiniDbCase):
    def test_russian_query_finds_english_node(self):
        res = graph.query("где живёт сервер", mode="shadow")
        names = [n["name"] for n in res["subgraph"]["nodes"]]
        self.assertIn("server", names)

    def test_ru_alias_for_memory(self):
        res = graph.query("как устроена память", mode="shadow")
        names = [n["name"] for n in res["subgraph"]["nodes"]]
        self.assertIn("memory", names)

    def test_injection_is_small_and_recorded(self):
        res = graph.context_for("как устроена память", budget=420, chat_id="c1")
        self.assertTrue(res["injected"], res.get("reason"))
        self.assertLessEqual(res["nodes"], graph.INJ_MAX_NODES)
        self.assertLessEqual(res["tokens"], 420)
        row = db.one("SELECT * FROM graph_injections WHERE id=?", (res["injection_id"],))
        self.assertEqual(row["chat_id"], "c1")
        self.assertEqual(row["nodes"], res["nodes"])
        self.assertEqual(len(json.loads(row["node_ids"])), res["nodes"])
        self.assertEqual(len(row["set_hash"]), 16)

    def test_same_set_is_not_injected_twice(self):
        first = graph.context_for("как устроена память", budget=420, chat_id="c1")
        second = graph.context_for("как устроена память", budget=420, chat_id="c1")
        self.assertTrue(first["injected"])
        self.assertFalse(second["injected"])
        self.assertEqual(second["reason"], "duplicate")
        self.assertEqual(second["dup_of"], first["injection_id"])

    def test_other_chat_is_not_deduped(self):
        graph.context_for("как устроена память", budget=420, chat_id="c1")
        other = graph.context_for("как устроена память", budget=420, chat_id="c2")
        self.assertTrue(other["injected"])

    def test_gate_off_does_not_record(self):
        graph.db.set_setting("graph_to_chat_enabled", "0")
        res = graph.context_for("как устроена память", budget=420, chat_id="c3")
        self.assertFalse(res["injected"])
        self.assertEqual(res["reason"], "off")
        self.assertEqual(db.one("SELECT COUNT(*) c FROM graph_injections")["c"], 0)


class FeedbackTest(MiniDbCase):
    def setUp(self):
        super().setUp()
        self.res = graph.context_for("как устроена память", budget=420, chat_id="fb")

    def test_useful_marks_injection_and_stats(self):
        out = graph.feedback(injection_id=self.res["injection_id"], action="useful")
        self.assertTrue(out["ok"])
        row = db.one("SELECT helpful, rated_at FROM graph_injections WHERE id=?",
                     (self.res["injection_id"],))
        self.assertEqual(row["helpful"], 1)
        self.assertIsNotNone(row["rated_at"])
        st = graph._injection_stats()
        self.assertEqual(st["rated"], 1)
        self.assertEqual(st["hit_rate"], 100.0)

    def test_useless_lowers_node_weight(self):
        before = db.one("SELECT weight FROM graph_nodes WHERE id='n_memory'")["weight"]
        graph.feedback(injection_id=self.res["injection_id"], action="useless")
        after = db.one("SELECT weight FROM graph_nodes WHERE id='n_memory'")["weight"]
        self.assertLess(after, before)
        fb = db.one("SELECT * FROM graph_feedback WHERE target_kind='nodes'")
        self.assertEqual(fb["action"], "useless")

    def test_explicit_node_ids_and_edge_still_work(self):
        out = graph.feedback(edge_id="e1", action="accepted")
        self.assertTrue(out["ok"])
        self.assertGreater(out["factor"], 1.0)
        out2 = graph.feedback(node_ids=["n_graph"], action="useful")
        self.assertEqual(out2["nodes"], 1)

    def test_nothing_to_rate_is_error(self):
        self.assertFalse(graph.feedback()["ok"])


class BuildIncrementalTest(MiniDbCase):
    """Сборка не жжёт LLM, если корпус не менялся; force обходит проверку."""

    def test_unchanged_corpus_skips_llm(self):
        orig = graph._corpus
        graph._corpus = lambda: "корпус без изменений"
        try:
            chash = graph._sha("корпус без изменений", 24)
            db.run("INSERT INTO graph_builds(provider,model,status,started,finished,corpus_hash)"
                   " VALUES('p','m','done',1,2,?)", (chash,))
            res = graph.build(provider="test", model="m")
            self.assertTrue(res.get("skipped"))
            self.assertEqual(res.get("reason"), "corpus_unchanged")
            self.assertEqual(res.get("seconds"), 0.0)
        finally:
            graph._corpus = orig

    def test_force_rebuild_ignores_hash(self):
        orig_corpus, orig_chat = graph._corpus, graph.llm_chat
        graph._corpus = lambda: "корпус без изменений"
        called = {"n": 0}

        def fake_chat(*a, **kw):
            called["n"] += 1
            raise RuntimeError("stop before LLM")

        graph.llm_chat = fake_chat
        try:
            chash = graph._sha("корпус без изменений", 24)
            db.run("INSERT INTO graph_builds(provider,model,status,started,finished,corpus_hash)"
                   " VALUES('test','m','done',1,2,?)", (chash,))
            with self.assertRaises(Exception):
                graph.build(provider="test", model="m", pass2=False, force=True)
            self.assertEqual(called["n"], 1)
        finally:
            graph._corpus, graph.llm_chat = orig_corpus, orig_chat


if __name__ == "__main__":
    unittest.main()
