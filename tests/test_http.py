"""HTTP smoke: поднимает сервер без браузера, гоняет endpoint'ы, тушит через /api/shutdown.

    venv\\Scripts\\python.exe tests/test_http.py
"""
import json
import os
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# тот же профиль, что у сервера: STICK_DATA уводит базу и lock в отдельный каталог
DATA = Path(os.environ.get("STICK_DATA") or (ROOT / "data"))
PORT = 8899
BASE = f"http://127.0.0.1:{PORT}"


def _req(method, path, body=None, headers=None, timeout=15):
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(BASE + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return 0, {}, b""


class TestHttpSmoke(unittest.TestCase):
    proc = None
    LOG = ROOT / "tests" / "http-server.log"

    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, STICK_NO_BROWSER="1", STICK_PORT=str(PORT))
        fh = open(cls.LOG, "wb")
        cls.proc = subprocess.Popen(
            [sys.executable, "main.py"], cwd=str(ROOT), env=env,
            stdout=fh, stderr=subprocess.STDOUT)
        for _ in range(60):
            status, _, _ = _req("GET", "/api/ping")
            if status == 200:
                break
            time.sleep(0.5)
        else:
            fh.close()
            raise RuntimeError("сервер не поднялся за 30 с:\n" + cls.LOG.read_text(
                encoding="utf-8", errors="replace")[-2000:])
        fh.close()

    @classmethod
    def tearDownClass(cls):
        if cls.proc and cls.proc.poll() is None:
            _req("POST", "/api/shutdown")
            try:
                cls.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                cls.proc.kill()

    def test_ping(self):
        status, _, raw = _req("GET", "/api/ping")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw).get("ok"), True)

    def test_bootstrap(self):
        status, _, raw = _req("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertIn("version", data)
        self.assertIn("projects", data)
        self.assertIn("providers", data)
        self.assertIn("settings", data)

    def test_guard_rejects_foreign_host(self):
        status, _, _ = _req("GET", "/", headers={"Host": "evil.example.com"})
        self.assertEqual(status, 403)

    def test_static_bridge(self):
        status, hdrs, raw = _req("GET", "/static/agora-bridge.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", hdrs.get("Content-Type", ""))
        self.assertGreater(len(raw), 20_000)

    def test_static_brain(self):
        status, hdrs, raw = _req("GET", "/static/brain.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", hdrs.get("Content-Type", ""))

    def test_static_index(self):
        status, _, raw = _req("GET", "/")
        self.assertEqual(status, 200)
        text = raw.decode("utf-8")
        # оболочка agora: сцена 1920×1080 и подключение живого моста
        self.assertIn('class="viewport"', text)
        self.assertIn("/static/agora-bridge.js", text)
        self.assertIn("/static/brain.js", text)

    def test_i18n_ru(self):
        status, _, raw = _req("GET", "/api/i18n/ru")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertIn("send", data)

    def test_memory_roundtrip(self):
        status, _, raw = _req("POST", "/api/memory",
                              body={"text": "маркер-http-тест-12345", "kind": "fact"})
        self.assertEqual(status, 200)
        mid = json.loads(raw).get("id")
        self.assertTrue(mid)
        status, _, raw = _req("GET", "/api/memory?q=" + urllib.parse.quote("маркер-http-тест-12345"))
        self.assertEqual(status, 200)
        rows = json.loads(raw)
        self.assertTrue(any("маркер-http-тест-12345" in (r.get("text") or "") for r in rows))
        status, _, _ = _req("DELETE", f"/api/memory/{mid}")
        self.assertEqual(status, 200)

    def test_skills_endpoint(self):
        status, _, raw = _req("GET", "/api/skills")
        self.assertEqual(status, 200)
        self.assertIsInstance(json.loads(raw), list)

    def test_unknown_route_404(self):
        status, _, _ = _req("GET", "/api/no-such-route")
        self.assertEqual(status, 404)

    def test_zz_shutdown(self):
        status, _, _ = _req("POST", "/api/shutdown")
        self.assertEqual(status, 200)
        self.proc.wait(timeout=15)
        self.assertIsNotNone(self.proc.returncode)
        # os._exit в shutdown-обработчике не должен оставлять устаревший лок
        self.assertFalse((DATA / "stick.lock").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
