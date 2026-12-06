"""Тесты обновления из github: версии, отбор файлов, распаковка архива."""
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import update


def make_tar(entries):
    """Собрать релизный .tar.gz из {путь: содержимое}."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in entries.items():
            raw = data.encode("utf-8") if isinstance(data, str) else data
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def release_json(tag="v1.2.0", body="что нового"):
    return json.dumps({"tag_name": tag, "name": "Стик " + tag, "body": body,
                       "published_at": "2026-12-07T10:00:00Z",
                       "html_url": "https://github.com/x/y/releases/tag/" + tag,
                       "assets": []}).encode("utf-8")


class VersionTest(unittest.TestCase):
    def test_newer(self):
        self.assertTrue(update.newer("v1.1.0", "1.0.0"))
        self.assertTrue(update.newer("1.0.10", "1.0.9"))
        self.assertTrue(update.newer("2", "1.9.9"))
        self.assertFalse(update.newer("1.0.0", "1.0.0"))
        self.assertFalse(update.newer("v1.0.0", "1.1.0"))

    def test_parts_tolerate_noise(self):
        self.assertEqual(update._parts("v1.2.3"), (1, 2, 3))
        self.assertEqual(update._parts("release-4"), (4,))
        self.assertEqual(update._parts(""), (0,))


class PathsTest(unittest.TestCase):
    def test_strips_repo_folder(self):
        self.assertEqual(update._relative("stick_ai_agent-1.2.0/app/agent.py"),
                         Path("app/agent.py"))

    def test_skips_user_data(self):
        for name in ("stick_ai_agent-1.2.0/data/brain.db",
                     "stick_ai_agent-1.2.0/.env", "stick_ai_agent-1.2.0/venv/py.exe",
                     "stick_ai_agent-1.2.0/tests/_gate/brain.db",
                     "stick_ai_agent-1.2.0/tools/localmcp/data/index.json",
                     "stick_ai_agent-1.2.0/app/__pycache__/x.pyc",
                     "stick_ai_agent-1.2.0/../../evil.py"):
            self.assertIsNone(update._relative(name), name)

    def test_keeps_code_and_docs(self):
        self.assertEqual(update._relative("stick_ai_agent-1.2.0/docs/update.md"),
                         Path("docs/update.md"))
        self.assertEqual(update._relative("stick_ai_agent-1.2.0/tools/localmcp/LocalMCP.py"),
                         Path("tools/localmcp/LocalMCP.py"))


class CheckTest(unittest.TestCase):
    def setUp(self):
        update._CACHE["rel"], update._CACHE["t"] = None, 0.0

    def test_check_reports_update(self):
        with mock.patch.object(update, "_request", return_value=release_json()):
            res = update.check()
        self.assertTrue(res["has_update"])
        self.assertEqual(res["latest"], "1.2.0")
        self.assertEqual(res["tag"], "v1.2.0")
        self.assertIn("что нового", res["notes"])

    def test_check_same_version(self):
        with mock.patch.object(update, "_request", return_value=release_json("v0.9.0")):
            res = update.check()
        self.assertFalse(res["has_update"])

    def test_falls_back_to_redirect_on_rate_limit(self):
        # анонимный API даёт 60 запросов/час — тогда тег берём из редиректа
        rel = {"tag_name": "v1.3.0", "name": "v1.3.0", "body": "",
               "html_url": "https://github.com/x/y/releases/tag/v1.3.0"}
        with mock.patch.object(update, "_request", side_effect=update.UpdateError("лимит")), \
             mock.patch.object(update, "_latest_via_redirect", return_value=rel):
            res = update.check()
        self.assertEqual(res["tag"], "v1.3.0")
        self.assertTrue(res["has_update"])

    def test_network_error_is_readable(self):
        # если недоступны и API, и редирект — ошибка должна дойти до человека
        with mock.patch.object(update, "_request", side_effect=update.UpdateError("нет связи с github")), \
             mock.patch.object(update, "_latest_via_redirect", side_effect=update.UpdateError("нет связи с github")):
            with self.assertRaises(update.UpdateError):
                update.check()


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "app").mkdir()
        (self.root / "app" / "version.py").write_text('VERSION = "1.0.0"', encoding="utf-8")
        (self.root / "data").mkdir()
        (self.root / "data" / "brain.db").write_bytes(b"old-db")
        (self.root / ".env").write_text("KEY=secret", encoding="utf-8")
        self.patches = [
            mock.patch.object(update, "ROOT", self.root),
            mock.patch.object(update, "STATE", self.root / "data" / "last_update.json"),
            mock.patch.object(update, "VERSION", "1.0.0"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _archive(self):
        return make_tar({
            "stick_ai_agent-1.2.0/app/version.py": 'VERSION = "1.2.0"',
            "stick_ai_agent-1.2.0/app/new_module.py": "# новый модуль",
            "stick_ai_agent-1.2.0/docs/update.md": "# как обновляться",
            "stick_ai_agent-1.2.0/data/brain.db": b"bad-db-from-release",
            "stick_ai_agent-1.2.0/.env": "KEY=leak",
            "stick_ai_agent-1.2.0/venv/python.exe": b"MZ",
        })

    def test_apply_replaces_code_and_keeps_user_data(self):
        with mock.patch.object(update, "_request", return_value=self._archive()):
            res = update.apply("v1.2.0")
        self.assertTrue(res["updated"])
        self.assertEqual(res["to"], "1.2.0")
        self.assertIn("app/version.py", res["files"])
        self.assertIn("app/new_module.py", res["files"])
        self.assertEqual((self.root / "app" / "version.py").read_text(encoding="utf-8"),
                         'VERSION = "1.2.0"')
        self.assertEqual((self.root / "data" / "brain.db").read_bytes(), b"old-db")
        self.assertEqual((self.root / ".env").read_text(encoding="utf-8"), "KEY=secret")
        self.assertFalse((self.root / "venv" / "python.exe").exists())
        self.assertTrue((self.root / "data" / "last_update.json").is_file())

    def test_same_version_does_not_download(self):
        bogus = mock.Mock(side_effect=AssertionError("скачивание не нужно"))
        with mock.patch.object(update, "_request", bogus):
            res = update.apply("v1.0.0")
        self.assertFalse(res["updated"])
        self.assertIn("та же версия", res["reason"])
        bogus.assert_not_called()

    def test_unchanged_files_are_not_rewritten(self):
        (self.root / "app" / "stay.py").write_text("same", encoding="utf-8")
        before = (self.root / "app" / "stay.py").stat().st_mtime_ns
        archive = make_tar({"stick_ai_agent-1.2.0/app/stay.py": "same"})
        with mock.patch.object(update, "_request", return_value=archive):
            res = update.apply("v1.2.0")
        self.assertNotIn("app/stay.py", res["files"])
        self.assertEqual((self.root / "app" / "stay.py").stat().st_mtime_ns, before)

    def test_crlf_only_difference_is_not_rewritten(self):
        (self.root / "app" / "win.py").write_bytes(b"line one\r\nline two\r\n")
        archive = make_tar({"stick_ai_agent-1.2.0/app/win.py": "line one\nline two\n"})
        with mock.patch.object(update, "_request", return_value=archive):
            res = update.apply("v1.2.0")
        self.assertNotIn("app/win.py", res["files"])
        self.assertEqual((self.root / "app" / "win.py").read_bytes(),
                         b"line one\r\nline two\r\n")

    def test_status_is_local(self):
        res = update.status()
        self.assertEqual(res["current"], "1.0.0")
        self.assertIn("stick_ai_agent", res["repo"])


if __name__ == "__main__":
    unittest.main()
