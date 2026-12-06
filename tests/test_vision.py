"""Изображения в чате: какая модель смотрит сама, а какой нужен OCR.

    PYTHONPATH=app python -m unittest tests.test_vision -v
"""
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))

import agent           # noqa: E402
import attachments     # noqa: E402
import llm             # noqa: E402


def _png(side: int = 32) -> bytes:
    """Маленький PNG без внешних файлов: 1×1 в base64 и растянутый Pillow."""
    raw = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    try:
        from io import BytesIO
        from PIL import Image
    except Exception:
        return raw
    with Image.open(BytesIO(raw)) as im:
        im = im.convert("RGB").resize((side, side))
        buf = BytesIO()
        im.save(buf, format="PNG")
        return buf.getvalue()


class VisionModelsTest(unittest.TestCase):
    def test_vision_models(self):
        for model in ("gpt-4o", "gpt-4o-mini", "gpt-4.1-mini", "o3", "o4-mini",
                      "anthropic/claude-3.5-sonnet", "google/gemini-2.0-flash",
                      "qwen-vl-max", "GigaChat-2-Max", "GigaChat/GigaChat-4-708B-A41"):
            self.assertTrue(llm.supports_vision(model), model)

    def test_text_models(self):
        for model in ("deepseek-chat", "deepseek-reasoner", "deepseek-flash",
                      "qwen-max", "gpt-3.5-turbo", "o3-mini", "GigaChat-3-Ultra", ""):
            self.assertFalse(llm.supports_vision(model), model)


class VisionBlocksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.img = self.dir / "shot.png"
        self.img.write_bytes(_png(64))
        self.txt = self.dir / "note.txt"
        self.txt.write_text("привет", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _att(self, path, kind="image"):
        return {"id": "a1", "name": path.name, "kind": kind,
                "mime": "image/png", "path": str(path), "text": ""}

    def test_block_is_png_data_url(self):
        with mock.patch.object(attachments.db, "log"):
            blocks = attachments.vision_blocks([self._att(self.img)])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["type"], "image_url")
        url = blocks[0]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"), url[:40])
        self.assertGreater(len(base64.b64decode(url.split(",", 1)[1])), 50)

    def test_non_images_are_skipped(self):
        with mock.patch.object(attachments.db, "log"):
            blocks = attachments.vision_blocks([self._att(self.txt, "text"),
                                                self._att(self.img)])
        self.assertEqual(len(blocks), 1)

    def test_broken_file_does_not_raise(self):
        ghost = self.dir / "ghost.png"
        with mock.patch.object(attachments.db, "log"):
            blocks = attachments.vision_blocks([self._att(ghost)])
        self.assertEqual(blocks, [])


class ToVisionTest(unittest.TestCase):
    def test_attaches_to_last_user_message(self):
        messages = [{"role": "system", "content": "ядро"},
                    {"role": "user", "content": "старое"},
                    {"role": "assistant", "content": "ответ"},
                    {"role": "user", "content": "что на фото?"}]
        blocks = [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]
        out = attachments.to_vision(messages, blocks)
        self.assertEqual(len(out), 4)
        parts = out[3]["content"]
        self.assertEqual(parts[0], {"type": "text", "text": "что на фото?"})
        self.assertEqual(parts[1], blocks[0])
        self.assertEqual(out[1]["content"], "старое")     # прошлое не тронуто
        self.assertEqual(messages[3]["content"], "что на фото?")  # вход не мутирован

    def test_memory_goes_first_with_caption(self):
        messages = [{"role": "user", "content": "а что там слева?"}]
        block = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
        out = attachments.to_vision(messages, [], memory=[{"id": "a9", "name": "схема.png",
                                                          "block": block}])
        parts = out[0]["content"]
        self.assertEqual(parts[0]["text"], "а что там слева?")
        self.assertIn("предыдущего сообщения", parts[1]["text"])
        self.assertIn("схема.png", parts[1]["text"])
        self.assertEqual(parts[2], block)

    def test_no_blocks_is_noop(self):
        messages = [{"role": "user", "content": "текст"}]
        self.assertIs(attachments.to_vision(messages, []), messages)


class CountTokensTest(unittest.TestCase):
    def test_counts_text_and_image(self):
        plain = agent.count_tokens([{"role": "user", "content": "привет"}])
        with_image = agent.count_tokens([{"role": "user", "content": [
            {"type": "text", "text": "привет"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}])
        self.assertGreater(with_image, plain)
        self.assertGreaterEqual(with_image - plain, 800)


class ContextHintTest(unittest.TestCase):
    def test_vision_hint_instead_of_missing_ocr(self):
        att = {"id": "a1", "name": "shot.png", "kind": "image",
               "size": 10, "path": "C:/x/shot.png", "text": ""}
        default = attachments.context([att])
        vision = attachments.context([att], vision=True)
        self.assertIn("OCR-текст не извлечён", default)
        self.assertIn("передано модели напрямую", vision)
        self.assertNotIn("OCR-текст не извлечён", vision)


class PreviewMemoryTest(unittest.TestCase):
    """Превью картинки на диске и память по ней между сообщениями."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self._orig = (attachments.db.DATA, attachments.db.DB_PATH)
        attachments.db.DATA = self.dir
        attachments.db.DB_PATH = self.dir / "brain.db"
        attachments.db.init()
        self.img = self.dir / "shot.png"
        self.img.write_bytes(_png(300))

    def tearDown(self):
        attachments.db.DATA, attachments.db.DB_PATH = self._orig
        self.tmp.cleanup()

    def _row(self, aid):
        return dict(attachments.db.one("SELECT * FROM attachments WHERE id=?", (aid,)))

    def test_store_saves_preview_file(self):
        res = attachments.store("", "c1", str(self.img))
        self.assertTrue(res["ok"], res)
        row = self._row(res["id"])
        self.assertTrue(row["preview"], "превью не записалось в базу")
        p = Path(row["preview"])
        self.assertTrue(p.is_file())
        self.assertTrue(p.name.startswith(res["id"]))
        self.assertLessEqual(p.stat().st_size, attachments.PREVIEW_MAX_BYTES)

    def test_preview_is_reused_not_recompressed(self):
        aid = attachments.store("", "c1", str(self.img))["id"]
        row = self._row(aid)
        with mock.patch.object(attachments, "_compress_image",
                               side_effect=AssertionError("пересжатие исходника")):
            raw, mime = attachments.preview_bytes(dict(row))
        self.assertGreater(len(raw), 100)
        self.assertIn(mime, ("image/png", "image/jpeg"))

    def test_vision_blocks_use_saved_preview(self):
        aid = attachments.store("", "c1", str(self.img))["id"]
        row = self._row(aid)
        blocks = attachments.vision_blocks([row])
        self.assertEqual(len(blocks), 1)
        url = blocks[0]["image_url"]["url"]
        self.assertEqual(base64.b64decode(url.split(",", 1)[1]),
                         Path(row["preview"]).read_bytes())

    def test_memory_returns_last_images_newest_first(self):
        ids = [attachments.store("", "c1", str(self.img))["id"] for _ in range(3)]
        mem = attachments.vision_memory("c1", limit=2)
        self.assertEqual([m["id"] for m in mem], [ids[2], ids[1]])
        self.assertTrue(mem[0]["block"]["image_url"]["url"].startswith("data:image/"))
        self.assertEqual(len(attachments.vision_memory("c1", exclude={ids[2]}, limit=2)), 2)
        self.assertEqual(attachments.vision_memory("unknown"), [])
        self.assertEqual(attachments.vision_memory("c1", limit=0), [])

    def test_memory_skips_missing_preview_files(self):
        aid = attachments.store("", "c1", str(self.img))["id"]
        Path(self._row(aid)["preview"]).unlink()   # файл превью пропал
        self.assertEqual(attachments.vision_memory("c1"), [])

    def test_forget_removes_preview_files(self):
        aid = attachments.store("", "c1", str(self.img))["id"]
        path = Path(self._row(aid)["preview"])
        self.assertEqual(attachments.forget(chat_id="c1"), 1)
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
