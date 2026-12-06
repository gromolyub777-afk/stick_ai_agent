"""Backend unit tests (stdlib unittest — no pytest).

Run from repo root with the project venv:
    venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))

import db            # noqa: E402
import llm           # noqa: E402
import memory        # noqa: E402
import server        # noqa: E402
import skills        # noqa: E402
import tools         # noqa: E402
import websearch     # noqa: E402


def setUpModule():
    db.init()


class TestSkills(unittest.TestCase):
    def test_slugify(self):
        self.assertEqual(skills.slugify("Уборка Кухни!!"), "уборка-кухни")
        self.assertEqual(skills.slugify("  "), "skill")
        self.assertEqual(len(skills.slugify("х" * 100)), 60)

    def test_parse_frontmatter_empty(self):
        self.assertEqual(skills.parse_frontmatter("просто текст"), {})
        self.assertEqual(skills.parse_frontmatter("---\n"), {})

    def test_parse_frontmatter_full(self):
        text = (
            "---\n"
            "name: мои-заметки\n"
            "description: тестовый скилл\n"
            "metadata:\n"
            "  tags: [тест, демо]\n"
            "---\n"
            "тело скилла\n"
        )
        meta = skills.parse_frontmatter(text)
        self.assertEqual(meta["name"], "мои-заметки")
        self.assertEqual(meta["description"], "тестовый скилл")
        # теги из вложенной секции metadata (строчный парсер ловит строку "tags:")
        self.assertEqual(meta["tags"], ["тест", "демо"])

    def test_parse_frontmatter_inline_tags(self):
        text = "---\nname: x\ntags: [a, b]\n---\nтело\n"
        meta = skills.parse_frontmatter(text)
        self.assertEqual(meta.get("tags"), ["a", "b"])

    def test_split_body(self):
        text = "---\nname: x\n---\nтело\n"
        self.assertEqual(skills.split_body(text), "тело\n")
        self.assertEqual(skills.split_body("без шапки"), "без шапки")

    def test_detect_repetition_short_prompt(self):
        self.assertIsNone(skills.detect_repetition("коротко", "chat_x"))


class TestWebsearch(unittest.TestCase):
    def test_public_url_scheme(self):
        with self.assertRaises(ValueError):
            websearch._public_url("ftp://example.com/file")

    def test_public_url_loopback_blocked(self):
        with mock.patch("websearch.socket.getaddrinfo",
                        return_value=[(2, 1, 6, "", ("127.0.0.1", 0))]):
            with self.assertRaises(ValueError):
                websearch._public_url("http://localhost/x")

    def test_public_url_private_blocked(self):
        with mock.patch("websearch.socket.getaddrinfo",
                        return_value=[(2, 1, 6, "", ("192.168.1.5", 0))]):
            with self.assertRaises(ValueError):
                websearch._public_url("http://router.local/")

    def test_public_url_allowed(self):
        with mock.patch("websearch.socket.getaddrinfo",
                        return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            self.assertEqual(websearch._public_url("https://example.com/"),
                             "https://example.com/")

    def test_clean(self):
        self.assertEqual(websearch._clean("<b>  a  </b>\n b "), "a b")


class TestLlm(unittest.TestCase):
    def test_presets_shape(self):
        self.assertGreater(len(llm.PRESETS), 0)
        for name, preset in llm.PRESETS.items():
            with self.subTest(name=name):
                self.assertIn("base_url", preset)
                self.assertIn("model_default", preset)
                self.assertGreater(len(preset.get("models") or []), 0)

    def test_context_limit(self):
        self.assertIsInstance(llm.context_limit("deepseek-chat"), int)
        self.assertIsInstance(llm.context_limit("unknown-model-xyz"), int)


class TestTools(unittest.TestCase):
    def test_schemas_unique_and_typed(self):
        names = [s["function"]["name"] for s in tools.SCHEMAS]
        self.assertEqual(len(names), len(set(names)))
        for schema in tools.SCHEMAS:
            with self.subTest(name=schema["function"]["name"]):
                self.assertEqual(schema["type"], "function")
                self.assertIn("description", schema["function"])

    def test_agent_schemas(self):
        names = [s["function"]["name"] for s in tools.AGENT_SCHEMAS]
        self.assertEqual(len(names), len(set(names)))

    def test_write_tools(self):
        self.assertIn("fs_write", tools.WRITE_TOOLS)
        self.assertIn("shell", tools.WRITE_TOOLS)


class TestDb(unittest.TestCase):
    def test_uid(self):
        self.assertTrue(db.uid("t_").startswith("t_"))

    def test_setting_roundtrip(self):
        db.set_setting("test_key_audit", "значение-1")
        self.assertEqual(db.setting("test_key_audit"), "значение-1")
        db.run("DELETE FROM meta WHERE key=?", ("test_key_audit",))

    def test_default_setting(self):
        self.assertEqual(db.setting("нет-такого-ключа-12345", "fallback"), "fallback")


class TestProviderPublic(unittest.TestCase):
    def _row(self, extra):
        return {"name": "deepseek", "kind": "openai", "label": "DeepSeek",
                "base_url": "https://api.deepseek.com/v1", "api_key": "secret",
                "model_default": "deepseek-chat", "extra": extra}

    def test_selected_models_win(self):
        p = server.public_provider(self._row('{"_models": ["deepseek-chat"]}'))
        self.assertEqual(p["models"], ["deepseek-chat"])

    def test_empty_selection_is_empty(self):
        p = server.public_provider(self._row('{"_models": []}'))
        self.assertEqual(p["models"], [])

    def test_no_selection_uses_preset(self):
        p = server.public_provider(self._row("{}"))
        self.assertIn("deepseek-chat", p["models"])


class TestMemory(unittest.TestCase):
    def test_add_search_forget(self):
        marker = "аудит-маркер-флешка-тест"
        mid = memory.add(f"Факт для теста {marker}", kind="fact")
        self.assertTrue(mid)
        try:
            found = memory.search(marker)
            self.assertTrue(any(marker in row["text"] for row in found))
        finally:
            memory.forget(mid)
        self.assertFalse(any(marker in row["text"] for row in memory.search(marker)))

    def test_add_empty(self):
        self.assertEqual(memory.add("   "), "")

    def test_digest_shape(self):
        lines = memory.digest(limit=5, chars=200).splitlines()
        for line in lines:
            self.assertTrue(line.startswith("- "))


if __name__ == "__main__":
    unittest.main(verbosity=2)
