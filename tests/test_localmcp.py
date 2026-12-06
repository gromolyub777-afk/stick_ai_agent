"""Тесты LocalMCP: чанки, BM25, гибридные веса, HTTP, MCP и клиент плагина.

    venv\\Scripts\\python.exe tests/test_localmcp.py
"""
import importlib.util
import json
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALMCP = ROOT / "tools" / "localmcp" / "LocalMCP.py"
PLUGIN = ROOT / "plugins" / "local-search" / "main.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"не импортируется: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


L = load_module("localmcp_test", LOCALMCP)


def http(method, url, body=None, timeout=20):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


class IndexCase(unittest.TestCase):
    """Общая песочница: три файла, офлайн, сервер на свободном порту."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="localmcp-"))
        (cls.tmp / "alpha.md").write_text(
            "# Векторный индекс\n\nFAISS хранит векторы и ищет по косинусу.\n"
            "Семантический поиск опирается на эмбеддинги, а не на слова.\n", encoding="utf-8")
        (cls.tmp / "beta.md").write_text(
            "# Кофе\n\nВарка эспрессо: 18 грамм, 25 секунд, давление девять бар.\n"
            "Молоко взбивается до микропены.\n", encoding="utf-8")
        (cls.tmp / "gamma.txt").write_text(
            "# Плагины\n\nПлагин кладут в data/plugins, манифест plugin.json, "
            "точка входа entry.\n", encoding="utf-8")
        (cls.tmp / "delta.md").write_text(
            "# Вектор развития\n\nВектор проекта — скорость и простота. Индекс роста не считаем.\n",
            encoding="utf-8")
        (cls.tmp / "empty.md").write_text("", encoding="utf-8")
        (cls.tmp / "binary.bin").write_bytes(b"\x00\x01\x02")

        cls.cfg = L.Config({
            "index": {"roots": [str(cls.tmp)], "data_dir": str(cls.tmp / "data"),
                      "exclude_dirs": ["data"]},
            "web": {"enabled": False},
            "search": {"top_k": 5},
        }, cls.tmp)
        cls.index = L.LocalIndex(cls.cfg)
        cls.index_stats = cls.index.reindex()
        cls.router = L.Router(cls.index, cls.cfg)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0),
                                        L.make_handler(cls.router, quiet=True))
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)


class TestChunks(unittest.TestCase):
    def test_short_text_single_chunk(self):
        self.assertEqual(L.split_chunks("короткий текст", 100, 20), [("короткий текст", 0)])

    def test_long_text_respects_limit(self):
        text = "Предложение номер один. " * 200
        chunks = L.split_chunks(text, 300, 60)
        self.assertGreater(len(chunks), 3)
        for piece, _start in chunks:
            self.assertLessEqual(len(piece), 300 + 60 + 2)

    def test_oversized_paragraph_is_split(self):
        chunks = L.split_chunks("слово " * 500, 200, 40)
        self.assertGreater(len(chunks), 3)
        self.assertTrue(all(len(p) <= 200 + 40 + 2 for p, _ in chunks))

    def test_offsets_within_text(self):
        text = "\n\n".join(f"Абзац {i}. " * 30 for i in range(10))
        for piece, start in L.split_chunks(text, 300, 50):
            self.assertGreaterEqual(start, 0)
            self.assertLess(start, len(text) + 1)


class TestRetrieval(IndexCase):
    def test_index_stats(self):
        self.assertEqual(self.index_stats["files"], 4, "пустой и бинарный файлы не индексируются")
        self.assertGreater(self.index_stats["chunks"], 0)
        self.assertEqual(self.index_stats["embedder"], "hashing")

    def test_keyword_finds_document(self):
        data = self.index.search("эспрессо давление", sources="local")
        self.assertGreater(data["count"], 0)
        self.assertIn("beta.md", data["results"][0]["path"])

    def test_semantic_finds_document(self):
        data = self.index.search("векторы косинус эмбеддинги", sources="local")
        self.assertIn("alpha.md", data["results"][0]["path"])

    def test_weights_change_score(self):
        data = self.index.search("векторный индекс", sources="local")
        for item in data["results"]:
            self.assertAlmostEqual(
                item["score"], round(0.7 * item["semantic"] + 0.3 * item["keyword"], 4),
                places=3, msg=f"веса не применились к {item['path']}")
        target = next((r for r in data["results"] if r["semantic"] < 0.99), None)
        self.assertIsNotNone(target, "нужен второй документ с частичным совпадением")
        self.index.cfg.data["search"]["semantic_weight"] = 0.99
        self.index.cfg.data["search"]["keyword_weight"] = 0.01
        changed = self.index.search("векторный индекс", sources="local")
        new = next(r for r in changed["results"] if r["path"] == target["path"])
        self.assertNotAlmostEqual(new["score"], target["score"], places=3)
        self.index.cfg.data["search"]["semantic_weight"] = 0.7
        self.index.cfg.data["search"]["keyword_weight"] = 0.3

    def test_empty_query_rejected(self):
        with self.assertRaises(ValueError):
            self.index.search("   ", sources="local")

    def test_offline_has_no_web(self):
        data = self.index.search("кофе", sources="all")
        self.assertEqual(data["stats"]["web"], 0)
        self.assertTrue(data["stats"]["offline"])


class TestHttp(IndexCase):
    def test_search_endpoint(self):
        code, data = http("GET", self.base + "/search?q=" + urllib.parse.quote("эспрессо"))
        self.assertEqual(code, 200)
        self.assertEqual(data["query"], "эспрессо")
        self.assertGreater(data["count"], 0)
        item = data["results"][0]
        for key in ("rank", "score", "source", "title", "snippet", "path"):
            self.assertIn(key, item)

    def test_search_without_query(self):
        code, data = http("GET", self.base + "/search")
        self.assertEqual(code, 400)
        self.assertIn("q", data["error"])

    def test_sources_local_only(self):
        code, data = http("GET", self.base + "/search?q=plugin&sources=local&k=2")
        self.assertEqual(code, 200)
        self.assertLessEqual(data["count"], 2)
        self.assertTrue(all(r["source"] == "local" for r in data["results"]))

    def test_health_and_stats(self):
        code, data = http("GET", self.base + "/health")
        self.assertEqual((code, data["ok"]), (200, True))
        code, stats = http("GET", self.base + "/stats")
        self.assertEqual(code, 200)
        self.assertEqual(stats["files"], 4)

    def test_unknown_path(self):
        code, data = http("GET", self.base + "/nope")
        self.assertEqual(code, 404)

    def test_text_format(self):
        code, data = http("GET", self.base + "/search?q=coffee&format=text")
        self.assertEqual(code, 200)
        self.assertIn("text", data)


class TestMcp(IndexCase):
    def rpc(self, method, params=None, req_id=1):
        return http("POST", self.base + "/mcp",
                    {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})

    def test_initialize(self):
        code, doc = self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                            "clientInfo": {"name": "test", "version": "1"}})
        self.assertEqual(code, 200)
        self.assertEqual(doc["result"]["protocolVersion"], L.MCP_PROTOCOL)
        self.assertIn("tools", doc["result"]["capabilities"])

    def test_tools_list(self):
        _code, doc = self.rpc("tools/list")
        names = {t["name"] for t in doc["result"]["tools"]}
        self.assertEqual(names, {"search", "reindex", "stats"})

    def test_tools_call_search(self):
        _code, doc = self.rpc("tools/call", {"name": "search",
                                             "arguments": {"query": "эспрессо", "k": 3}})
        payload = json.loads(doc["result"]["content"][0]["text"])
        self.assertGreater(payload["count"], 0)
        self.assertIn("beta.md", payload["results"][0]["path"])

    def test_unknown_method(self):
        _code, doc = self.rpc("nope/method")
        self.assertEqual(doc["error"]["code"], -32601)


class TestPluginClient(IndexCase):
    """Плагин стика подключается к тому же серверу как MCP-клиент."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plugin = load_module("local_search_plugin_test", PLUGIN)

    def test_plugin_mcpclient_roundtrip(self):
        client = self.plugin.MCPClient(self.base, timeout=15)
        info = client.initialize()
        self.assertEqual(info["serverInfo"]["name"], "localmcp")
        tools = {t["name"] for t in client.tools()}
        self.assertIn("search", tools)
        data = client.search("плагин манифест", k=3)
        self.assertGreater(data["count"], 0)
        self.assertIn("gamma.txt", data["results"][0]["path"])
        stats = client.stats()
        self.assertEqual(stats["files"], 4)

    def test_plugin_search_route(self):
        ctx = {"query": {"q": ["манифест"]}, "body": {}, "config": {"url": self.base},
               "plugin": "local-search", "dir": str(PLUGIN.parent)}
        result = self.plugin.search(ctx)
        code, data = result if isinstance(result, tuple) else (200, result)
        self.assertEqual(code, 200)
        self.assertGreater(data["count"], 0)

    def test_plugin_search_requires_query(self):
        ctx = {"query": {}, "body": {}, "config": {"url": self.base},
               "plugin": "local-search", "dir": str(PLUGIN.parent)}
        code, data = self.plugin.search(ctx)
        self.assertEqual(code, 400)
        self.assertIn("q", data["error"])

    def test_plugin_engine_path_found(self):
        cfg = {"mcp_path": ""}
        self.assertEqual(self.plugin._engine_script(cfg), LOCALMCP)


if __name__ == "__main__":
    unittest.main(verbosity=2)
