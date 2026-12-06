"""Тесты системы плагинов: discovery, роуты, enable/disable, config.

    venv\\Scripts\\python.exe -m unittest discover -s tests
"""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import db        # noqa: E402
import plugins   # noqa: E402

PORT = 8902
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


def make_plugin(root, name, code="", manifest=None, raw_manifest=None):
    folder = Path(root) / name
    folder.mkdir(parents=True, exist_ok=True)
    if raw_manifest is not None:
        (folder / "plugin.json").write_text(raw_manifest, encoding="utf-8")
    else:
        body = {"name": name, "version": "0.1.0", "api_version": 1,
                "entry": "main.py", "description": "тестовый плагин", "author": "тест"}
        body.update(manifest or {})
        (folder / "plugin.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    (folder / "main.py").write_text(code, encoding="utf-8")
    return folder


HELLO_CODE = '''
def routes():
    def hello(ctx):
        return {"ok": True, "greeting": ctx["config"].get("greeting", "")}
    return [("GET", "/hello", hello)]


def settings_schema():
    return [{"key": "greeting", "type": "text", "label": "Приветствие", "default": "привет"}]
'''


def drop_row(name):
    db.run("DELETE FROM plugins WHERE name=?", (name,))


class TestPluginDiscovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()

    def test_finds_repo_hello_plugin(self):
        pm = plugins.PluginManager(roots=[ROOT / "plugins"])
        try:
            pm.scan()
            plugin = pm.plugins.get("hello-plugin")
            self.assertIsNotNone(plugin)
            self.assertEqual(plugin.manifest["version"], "1.0.0")
            self.assertEqual(plugin.manifest["api_version"], 1)
            self.assertTrue(plugin.error == "")
            self.assertTrue(plugin.enabled)
            status, payload = pm.dispatch("GET", "/api/plugin/hello-plugin/hello")
            self.assertEqual(status, 200)
            self.assertIn("message", payload)
            listing = pm.listing()
            row = next(r for r in listing if r["name"] == "hello-plugin")
            self.assertEqual(set(row), {"name", "version", "description",
                                        "enabled", "error", "dir"})
            self.assertIn("hello-plugin", row["dir"])
        finally:
            pm.unload_all()

    def test_bad_manifest_disables_only_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "unit_bad", raw_manifest="{ это не json")
            make_plugin(tmp, "unit_good", HELLO_CODE)
            self.addCleanup(drop_row, "unit_bad")
            self.addCleanup(drop_row, "unit_good")
            pm = plugins.PluginManager(roots=[tmp])
            try:
                pm.scan()
                bad = pm.plugins["unit_bad"]
                good = pm.plugins["unit_good"]
                self.assertFalse(bad.enabled)
                self.assertTrue(bad.error)
                self.assertTrue(good.enabled, good.error)
                status, _ = pm.dispatch("GET", "/api/plugin/unit_good/hello")
                self.assertEqual(status, 200)
                self.assertIsNone(pm.dispatch("GET", "/api/plugin/unit_bad/hello"))
                # сервер жив: список строится, второй плагин отвечает
                self.assertEqual(len(pm.listing()), 2)
            finally:
                pm.unload_all()

    def test_broken_module_disables_plugin(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "unit_boom", "raise RuntimeError('boom')")
            self.addCleanup(drop_row, "unit_boom")
            pm = plugins.PluginManager(roots=[tmp])
            try:
                pm.scan()
                plugin = pm.plugins["unit_boom"]
                self.assertFalse(plugin.enabled)
                self.assertIn("boom", plugin.error)
                self.assertEqual(pm.listing()[0]["error"], plugin.error)
            finally:
                pm.unload_all()

    def test_route_outside_prefix_rejected(self):
        code = '''
def routes():
    return [("GET", "/api/other/evil", lambda ctx: {"x": 1})]
'''
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "unit_escape", code)
            self.addCleanup(drop_row, "unit_escape")
            pm = plugins.PluginManager(roots=[tmp])
            try:
                pm.scan()
                plugin = pm.plugins["unit_escape"]
                self.assertFalse(plugin.enabled)
                self.assertIn("маршрут", plugin.error)
            finally:
                pm.unload_all()

    def test_data_root_overrides_repo_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            user = Path(tmp) / "user"
            make_plugin(repo, "unit_override", HELLO_CODE,
                        manifest={"description": "из репозитория"})
            make_plugin(user, "unit_override", HELLO_CODE,
                        manifest={"description": "пользовательский"})
            self.addCleanup(drop_row, "unit_override")
            pm = plugins.PluginManager(roots=[repo, user])
            try:
                pm.scan()
                self.assertEqual(pm.plugins["unit_override"].manifest["description"],
                                 "пользовательский")
            finally:
                pm.unload_all()


class TestPluginRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()

    def _manager(self, name="unit_rt", code=HELLO_CODE):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        make_plugin(tmp.name, name, code)
        self.addCleanup(drop_row, name)
        pm = plugins.PluginManager(roots=[tmp.name])
        self.addCleanup(pm.unload_all)
        pm.scan()
        return pm, name

    def test_disable_removes_routes_enable_restores(self):
        pm, name = self._manager()
        self.assertEqual(pm.dispatch("GET", f"/api/plugin/{name}/hello")[0], 200)
        self.assertTrue(pm.disable(name)["ok"])
        self.assertIsNone(pm.dispatch("GET", f"/api/plugin/{name}/hello"))
        self.assertFalse(pm.listing()[0]["enabled"])
        self.assertTrue(pm.enable(name)["ok"])
        self.assertEqual(pm.dispatch("GET", f"/api/plugin/{name}/hello")[0], 200)
        self.assertTrue(pm.listing()[0]["enabled"])

    def test_config_roundtrip_and_defaults(self):
        pm, name = self._manager()
        before = pm.get_config(name)
        self.assertEqual(before["config"]["greeting"], "привет")
        self.assertEqual(before["schema"][0]["type"], "text")
        self.assertTrue(pm.set_config(name, {"greeting": "новое"})["ok"])
        after = pm.get_config(name)
        self.assertEqual(after["config"]["greeting"], "новое")
        status, payload = pm.dispatch("GET", f"/api/plugin/{name}/hello")
        self.assertEqual((status, payload["greeting"]), (200, "новое"))

    def test_config_rejects_non_object(self):
        pm, name = self._manager()
        res = pm.set_config(name, ["не", "объект"])
        self.assertFalse(res["ok"])
        self.assertTrue(res["error"])

    def test_user_message_hook_and_errors_do_not_escape(self):
        code = '''
SEEN = []


def on_user_message(text, ctx):
    SEEN.append((text, ctx.get("chat_id")))
    raise RuntimeError("хук не должен ронять чат")
'''
        pm, name = self._manager(name="unit_hook", code=code)
        pm.user_message("привет", {"chat_id": "c_1"})  # не бросает
        self.assertEqual(pm.plugins[name].module.SEEN, [("привет", "c_1")])

    def test_on_load_and_on_unload(self):
        code = '''
LOADED = None
UNLOADED = False


def on_load(api):
    global LOADED
    LOADED = api.name


def on_unload():
    global UNLOADED
    UNLOADED = True
'''
        pm, name = self._manager(name="unit_life", code=code)
        module = pm.plugins[name].module
        self.assertEqual(module.LOADED, name)
        self.assertTrue(pm.disable(name)["ok"])
        self.assertTrue(module.UNLOADED)
        self.assertIsNone(pm.plugins[name].module)

    def test_traversal_paths_not_dispatched(self):
        pm, name = self._manager(name="unit_trav")
        self.assertIsNone(pm.dispatch("GET", f"/api/plugin/{name}/../hello"))
        self.assertIsNone(pm.dispatch("GET", "/api/plugin/../hello"))
        self.assertIsNone(pm.dispatch("GET", f"/api/plugin/{name}/%2e%2e/x"))
        self.assertIsNone(pm.dispatch("GET", "/api/plugin/hello-plugin\\..\\x"))


class TestPluginsHttp(unittest.TestCase):
    proc = None
    LOG = ROOT / "tests" / "plugins-server.log"
    GREETING = "Привет из плагина!"

    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, STICK_NO_BROWSER="1", STICK_PORT=str(PORT))
        fh = open(cls.LOG, "wb")
        cls.proc = subprocess.Popen(
            [sys.executable, "main.py"], cwd=str(ROOT), env=env,
            stdout=fh, stderr=subprocess.STDOUT)
        try:
            for _ in range(60):
                status, _, _ = _req("GET", "/api/ping")
                if status == 200:
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError("сервер не поднялся за 30 с:\n" + cls.LOG.read_text(
                    encoding="utf-8", errors="replace")[-2000:])
        finally:
            fh.close()
        # состояние из прошлых запусков не должно влиять на тест
        _req("POST", "/api/plugins/hello-plugin/enable", body={})
        _req("POST", "/api/plugins/hello-plugin/config", body={"config": {"greeting": cls.GREETING}})

    @classmethod
    def tearDownClass(cls):
        if cls.proc and cls.proc.poll() is None:
            _req("POST", "/api/shutdown")
            try:
                cls.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                cls.proc.kill()

    def test_01_list(self):
        status, _, raw = _req("GET", "/api/plugins")
        self.assertEqual(status, 200)
        rows = json.loads(raw)
        self.assertIsInstance(rows, list)
        row = next((r for r in rows if r["name"] == "hello-plugin"), None)
        self.assertIsNotNone(row)
        self.assertEqual(row["version"], "1.0.0")
        self.assertTrue(row["enabled"])
        self.assertEqual(row["error"], "")
        self.assertIn("hello-plugin", row["dir"])

    def test_02_plugin_route(self):
        status, _, raw = _req("GET", "/api/plugin/hello-plugin/hello")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw).get("message"), self.GREETING)
        # GET-роут не должен отвечать на POST
        status, _, _ = _req("POST", "/api/plugin/hello-plugin/hello", body={})
        self.assertEqual(status, 404)

    def test_03_config_roundtrip(self):
        custom = "Привет, HTTP!"
        try:
            status, _, raw = _req("POST", "/api/plugins/hello-plugin/config",
                                  body={"config": {"greeting": custom}})
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw).get("ok"))
            status, _, raw = _req("GET", "/api/plugins/hello-plugin/config")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["config"]["greeting"], custom)
            status, _, raw = _req("GET", "/api/plugin/hello-plugin/hello")
            self.assertEqual(json.loads(raw)["message"], custom)
        finally:
            _req("POST", "/api/plugins/hello-plugin/config",
                 body={"config": {"greeting": self.GREETING}})

    def test_03b_keepalive_body_is_not_reused(self):
        # один Handler живёт всё keep-alive соединение: тело второго запроса
        # не должно оказаться первым (иначе config молча не меняется)
        conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
        try:
            def post(path, body):
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                conn.request("POST", path, body=raw,
                             headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                data = json.loads(resp.read().decode("utf-8"))
                return resp.status, data
            status, first = post("/api/plugins/hello-plugin/config",
                                 {"config": {"greeting": "первое"}})
            self.assertEqual(status, 200)
            self.assertEqual(first["config"]["greeting"], "первое")
            status, second = post("/api/plugins/hello-plugin/config",
                                  {"config": {"greeting": "второе"}})
            self.assertEqual(status, 200)
            self.assertEqual(second["config"]["greeting"], "второе")
            conn.request("GET", "/api/plugins/hello-plugin/config")
            resp = conn.getresponse()
            self.assertEqual(json.loads(resp.read().decode("utf-8"))["config"]["greeting"],
                             "второе")
        finally:
            conn.close()
            _req("POST", "/api/plugins/hello-plugin/config",
                 body={"config": {"greeting": self.GREETING}})

    def test_04_disable_enable_runtime(self):
        _req("POST", "/api/plugins/hello-plugin/enable", body={})
        status, _, raw = _req("POST", "/api/plugins/hello-plugin/disable", body={})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["ok"])
        status, _, _ = _req("GET", "/api/plugin/hello-plugin/hello")
        self.assertEqual(status, 404)
        rows = json.loads(_req("GET", "/api/plugins")[2])
        self.assertFalse(next(r for r in rows if r["name"] == "hello-plugin")["enabled"])
        status, _, raw = _req("POST", "/api/plugins/hello-plugin/enable", body={})
        self.assertTrue(json.loads(raw)["ok"])
        status, _, _ = _req("GET", "/api/plugin/hello-plugin/hello")
        self.assertEqual(status, 200)

    def test_05_unknown_routes_404(self):
        self.assertEqual(_req("GET", "/api/plugin/no-such-plugin/x")[0], 404)
        self.assertEqual(_req("GET", "/api/plugin/hello-plugin/nope")[0], 404)
        self.assertEqual(_req("GET", "/api/plugins/no-such-plugin/config")[0], 404)
        self.assertEqual(_req("POST", "/api/plugins/no-such-plugin/enable", body={})[0], 400)

    def test_zz_shutdown(self):
        status, _, _ = _req("POST", "/api/shutdown")
        self.assertEqual(status, 200)
        self.proc.wait(timeout=15)
        self.assertIsNotNone(self.proc.returncode)


if __name__ == "__main__":
    unittest.main(verbosity=2)
