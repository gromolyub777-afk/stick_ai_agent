"""Тесты автозапуска gpt2giga-прокси (proc.maybe_autostart / ensure_started).

Без реальных процессов и сети: порт, креды и Popen мокаются.
"""
import os
import sys
import unittest
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import db  # noqa: E402
import proc  # noqa: E402


class AutostartTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["STICK_ROOT"] = self.tmp.name
        db.DATA = Path(self.tmp.name) / "data"
        db.DATA.mkdir(parents=True, exist_ok=True)
        db.DB_PATH = db.DATA / "brain.db"
        db.init()
        proc.GIGA_DIR = Path(self.tmp.name) / "runtime" / "gpt2giga"
        proc.GIGA_DIR.mkdir(parents=True, exist_ok=True)
        proc.LOG = db.DATA / "logs" / "gpt2giga.log"

    def tearDown(self):
        os.environ.pop("STICK_ROOT", None)
        proc.GIGA_DIR = ROOT / "runtime" / "gpt2giga"
        proc.LOG = ROOT / "data" / "logs" / "gpt2giga.log"
        db.DATA = ROOT / "data"
        db.DB_PATH = db.DATA / "brain.db"
        self.tmp.cleanup()

    def test_autostart_off_by_setting(self):
        db.set_setting("auto_proxy", "0")
        with mock.patch.object(proc, "ensure_started") as ensure:
            result = proc.maybe_autostart()
        ensure.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertIn("выключен", result["error"])

    def test_autostart_on_calls_ensure(self):
        db.set_setting("auto_proxy", "1")
        with mock.patch.object(proc, "ensure_started", return_value={"ok": True, "note": "уже"}) as ensure:
            result = proc.maybe_autostart()
        ensure.assert_called_once()
        self.assertTrue(result["ok"])

    def test_autostart_defaults_to_on(self):
        # настройки нет → дефолт "1" → ensure_started вызывается
        with mock.patch.object(proc, "ensure_started", return_value={"ok": False, "error": "x"}) as ensure:
            proc.maybe_autostart()
        ensure.assert_called_once()

    def test_ensure_started_without_credentials_does_not_spawn(self):
        with mock.patch.object(proc, "port_open", return_value=False), \
             mock.patch.object(proc, "credentials", return_value=""), \
             mock.patch.object(proc, "start") as start:
            result = proc.ensure_started()
        start.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertIn("GIGACHAT_CREDENTIALS", result["error"])

    def test_ensure_started_port_busy_is_ok(self):
        with mock.patch.object(proc, "port_open", return_value=True), \
             mock.patch.object(proc, "status", return_value={"running": True}), \
             mock.patch.object(proc, "start") as start:
            result = proc.ensure_started()
        start.assert_not_called()
        self.assertTrue(result["ok"])

    def test_ensure_started_with_credentials_starts(self):
        with mock.patch.object(proc, "port_open", return_value=False), \
             mock.patch.object(proc, "credentials", return_value="secret"), \
             mock.patch.object(proc, "start", return_value={"ok": True}) as start:
            result = proc.ensure_started()
        start.assert_called_once_with(wait=60)
        self.assertTrue(result["ok"])


if __name__ == "__main__":
    unittest.main()
