"""Тесты Telegram-плагина, фаза 1: доступ по заявкам, меню, модели, ошибки.

Сеть не нужна: Bot API не вызывается (кроме проверки пустого токена), api.chat
подменяется фейком. Тестовые tg_id — 9000000xx, после каждого теста удаляются.
    venv\\Scripts\\python.exe -m unittest tests.test_telegram_plugin -v
"""
import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# тот же профиль, что у сервера: STICK_DATA уводит базу и lock в отдельный каталог
DATA = Path(os.environ.get("STICK_DATA") or (ROOT / "data"))
APP = ROOT / "app"
sys.path.insert(0, str(APP))

import db        # noqa: E402
import plugins   # noqa: E402

PLUGIN_DIR = ROOT / "plugins" / "telegram-plugin"
PORT = 8903
BASE = f"http://127.0.0.1:{PORT}"

ADMIN = 900000001
USER = 900000101
OTHER = 900000102


def load_plugin():
    """Свежая копия модуля: сбрасывает _api, _LAST_PROMPT и прочее между тестами."""
    spec = importlib.util.spec_from_file_location("stick_telegram_under_test",
                                                  PLUGIN_DIR / "telegram.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeAPI:
    """Минимальный api из on_load: config + chat, без сети."""

    def __init__(self, config=None, answer="ответ агента"):
        self.name = "telegram-plugin"
        self.config = dict(config or {})
        self.calls = []
        self.answer = answer

    def chat(self, text, *, model=None, provider=None):
        self.calls.append({"text": text, "model": model, "provider": provider})
        return self.answer


def reply_texts(out):
    return [r.get("text") or "" for r in out.get("replies") or []]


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


class TelegramCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init()

    def setUp(self):
        self.mod = load_plugin()
        db.run("DELETE FROM tg_users WHERE tg_id>=900000000")
        self.addCleanup(db.run, "DELETE FROM tg_users WHERE tg_id>=900000000")

    def user(self, tg_id=USER):
        return db.one("SELECT * FROM tg_users WHERE tg_id=?", (tg_id,))


class TestTelegramCommands(TelegramCase):
    def test_parse_command(self):
        mod = self.mod
        self.assertEqual(mod.parse_command("/id"), ("id", []))
        self.assertEqual(mod.parse_command("/model"), ("model", []))
        self.assertEqual(mod.parse_command("/model 5 gpt-4o"), ("model", ["5", "gpt-4o"]))
        self.assertEqual(mod.parse_command("/id@stick_bot"), ("id", []))
        self.assertEqual(mod.parse_command(""), (None, []))
        self.assertEqual(mod.parse_command("привет"), (None, []))
        self.assertEqual(mod.parse_command("/"), (None, []))

    def test_start_shows_menu_and_creates_pending(self):
        self.mod._api = FakeAPI({})  # открытый режим
        out = self.mod.handle_message(USER, USER, "/start", "Вася", "vasya", 11)
        self.assertIn("Привет, Вася", reply_texts(out)[0])
        keyboard = out["replies"][0]["keyboard"]["inline_keyboard"]
        self.assertEqual([b["text"] for b in keyboard[0]],
                         ["⚙️ Модель", "🆕 Новый диалог", "❓ Справка"])
        self.assertEqual(self.user()["status"], "pending")
        self.assertEqual(self.user()["username"], "vasya")

    def test_help_and_id(self):
        self.mod._api = FakeAPI({})
        out = self.mod.handle_message(USER, USER, "/help")
        self.assertIn("/id", reply_texts(out)[0])
        out = self.mod.handle_message(USER, USER, "/id")
        self.assertIn(str(USER), reply_texts(out)[0])

    def test_unknown_command_does_not_reach_agent(self):
        fake = FakeAPI({})
        self.mod._api = fake
        out = self.mod.handle_message(USER, USER, "/users")
        self.assertIn("Неизвестная команда", reply_texts(out)[0])
        self.assertIsNone(out["chat"])
        self.assertEqual(fake.calls, [])

    def test_plain_message_is_scheduled_for_agent(self):
        self.mod._api = FakeAPI({})
        out = self.mod.handle_message(USER, USER, "привет", "Вася", "vasya", 42)
        self.assertEqual(out["chat"]["text"], "привет")
        self.assertEqual(out["chat"]["reply_to"], 42)
        # первый контакт в открытом режиме — знакомство с меню
        self.assertEqual(len(out["replies"]), 1)
        self.assertIn("Привет, Вася", out["replies"][0]["text"])
        self.assertIsNotNone(out["replies"][0]["keyboard"])
        # второй раз меню уже не навязываем
        out = self.mod.handle_message(USER, USER, "ещё вопрос", "Вася", "vasya", 43)
        self.assertEqual(out["replies"], [])
        self.assertEqual(out["chat"]["text"], "ещё вопрос")


class TestTelegramAccess(TelegramCase):
    def test_open_mode_without_allowed_admin_or_whitelist(self):
        self.mod._api = FakeAPI({})
        self.assertEqual(self.mod.access_state(USER), "open")
        out = self.mod.handle_message(USER, USER, "/start")
        self.assertEqual(len(out["replies"]), 1)  # никаких карточек админу
        self.assertEqual(self.user()["status"], "pending")

    def test_closed_mode_request_card_to_admin(self):
        self.mod._api = FakeAPI({"admin_tg_id": str(ADMIN)})
        self.assertEqual(self.mod.access_state(USER), "new")
        out = self.mod.handle_message(USER, USER, "привет", "Вася Пупкин", "vasya", 7)
        self.assertEqual(reply_texts(out)[0],
                         "Заявка отправлена, ждём подтверждения администратора.")
        cards = [r for r in out["replies"] if r.get("card_of")]
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card["chat_id"], ADMIN)
        self.assertIn("🔔 Запрос на доступ: Вася Пупкин (@vasya), ID: 900000101",
                      card["text"])
        buttons = card["keyboard"]["inline_keyboard"][0]
        self.assertEqual([b["callback_data"] for b in buttons],
                         [f"a:{USER}", f"d:{USER}"])
        self.assertEqual(self.user()["status"], "pending")

    def test_pending_user_gets_wait_message(self):
        self.mod._api = FakeAPI({"admin_tg_id": str(ADMIN)})
        self.mod.handle_message(USER, USER, "раз", "Вася", "vasya")
        out = self.mod.handle_message(USER, USER, "два", "Вася", "vasya")
        self.assertEqual(
            reply_texts(out)[0],
            "Ваша заявка уже на рассмотрении, ожидайте решения администратора.")
        self.assertIsNone(out["chat"])

    def test_admin_approves_user(self):
        self.mod._api = FakeAPI({"admin_tg_id": str(ADMIN)})
        self.mod.handle_message(USER, USER, "привет", "Вася", "vasya", 5)
        out = self.mod.handle_callback(ADMIN, ADMIN, 99, f"a:{USER}", "Админ", "admin")
        self.assertEqual(out["answer"]["text"], "Доступ разрешён")
        self.assertEqual(self.user()["status"], "allowed")
        edit = out["replies"][0]
        self.assertTrue(edit["edit"])
        self.assertEqual(edit["text"], "✅ Доступ для @vasya (900000101) разрешён")
        notice = out["replies"][1]
        self.assertEqual(notice["chat_id"], USER)
        self.assertIn("Доступ открыт", notice["text"])
        self.assertIsNotNone(notice["keyboard"])
        # теперь юзер может общаться с агентом
        out = self.mod.handle_message(USER, USER, "привет")
        self.assertEqual(out["chat"]["text"], "привет")

    def test_admin_declines_user(self):
        self.mod._api = FakeAPI({"admin_tg_id": str(ADMIN)})
        self.mod.handle_message(USER, USER, "привет", "Вася", "vasya", 5)
        out = self.mod.handle_callback(ADMIN, ADMIN, 99, f"d:{USER}", "Админ", "admin")
        self.assertEqual(out["answer"]["text"], "Заявка отклонена")
        self.assertEqual(self.user()["status"], "blocked")
        self.assertIn("⛔ Заявка @vasya (900000101) отклонена", out["replies"][0]["text"])
        out = self.mod.handle_message(USER, USER, "привет")
        self.assertEqual(reply_texts(out)[0], "⛔ Доступ запрещён.")

    def test_non_admin_cannot_decide(self):
        self.mod._api = FakeAPI({"admin_tg_id": str(ADMIN)})
        self.mod.handle_message(USER, USER, "привет", "Вася", "vasya")
        out = self.mod.handle_callback(OTHER, OTHER, 1, f"a:{USER}", "Чужой", "other")
        self.assertEqual(out["answer"]["text"], "Только администратор")
        self.assertEqual(self.user()["status"], "pending")

    def test_allowed_user_is_not_admin_when_admin_configured(self):
        self.mod._api = FakeAPI({"admin_tg_id": str(ADMIN)})
        db.run("INSERT INTO tg_users(tg_id,username,full_name,status,created_at,last_seen)"
               " VALUES(?,?,?,?,?,?)",
               (OTHER, "other", "Чужой", "allowed", db.now(), db.now()))
        self.mod.handle_message(USER, USER, "привет", "Вася", "vasya")
        out = self.mod.handle_callback(OTHER, OTHER, 1, f"a:{USER}", "Чужой", "other")
        self.assertEqual(out["answer"]["text"], "Только администратор")
        self.assertFalse(self.mod._can_admin(OTHER))
        self.assertEqual(self.user()["status"], "pending")

    def test_allowed_user_bootstraps_as_admin_without_admin_id(self):
        self.mod._api = FakeAPI({})
        db.run("INSERT INTO tg_users(tg_id,username,full_name,status,created_at,last_seen)"
               " VALUES(?,?,?,?,?,?)",
               (OTHER, "other", "Чужой", "allowed", db.now(), db.now()))
        self.mod.handle_message(USER, USER, "привет", "Вася", "vasya")
        self.assertTrue(self.mod._can_admin(OTHER))
        out = self.mod.handle_callback(OTHER, OTHER, 1, f"a:{USER}", "Чужой", "other")
        self.assertEqual(out["answer"]["text"], "Доступ разрешён")
        self.assertEqual(self.user()["status"], "allowed")

    def test_whitelist_user_becomes_allowed(self):
        self.mod._api = FakeAPI({"allowed_tg_ids": str(USER)})
        self.assertEqual(self.mod.access_state(USER), "allowed")
        self.mod.handle_message(USER, USER, "привет", "Вася", "vasya")
        self.assertEqual(self.user()["status"], "allowed")

    def test_blocked_user_cannot_open_menu(self):
        db.run("INSERT INTO tg_users(tg_id,username,full_name,status,created_at,last_seen)"
               " VALUES(?,?,?,?,?,?)", (USER, "vasya", "Вася", "blocked", db.now(), db.now()))
        self.mod._api = FakeAPI({"admin_tg_id": str(ADMIN)})
        out = self.mod.handle_callback(USER, USER, 1, "menu:model")
        self.assertEqual(out["answer"]["text"], "Доступ ещё не подтверждён")
        self.assertEqual(out["replies"], [])


class TestTelegramModels(TelegramCase):
    def setUp(self):
        super().setUp()
        self.mod._api = FakeAPI({})  # открытый режим
        self.mod._provider_models = lambda cfg=None: [("p1", "m1"), ("p2", "m2")]

    def test_model_menu_marks_default(self):
        self.mod.handle_message(USER, USER, "/start", "Вася", "vasya")
        out = self.mod.handle_message(USER, USER, "/model")
        text = reply_texts(out)[0]
        self.assertIn("модель стика (по умолчанию)", text)
        buttons = [b["text"] for row in out["replies"][0]["keyboard"]["inline_keyboard"]
                   for b in row]
        self.assertIn("✓ Модель стика", buttons)
        self.assertIn("m1", buttons)
        self.assertIn("m2", buttons)

    def test_choose_model_updates_db_and_keyboard(self):
        self.mod.handle_message(USER, USER, "/start", "Вася", "vasya")
        self.mod.handle_message(USER, USER, "/model")
        out = self.mod.handle_callback(USER, USER, 77, "m:2")
        self.assertEqual(out["answer"]["text"], "Модель: m2")
        self.assertEqual(self.user()["selected_model"], "m2")
        edited = out["replies"][0]
        self.assertTrue(edited["edit"])
        self.assertEqual(edited["message_id"], 77)
        labels = [b["text"] for row in edited["keyboard"]["inline_keyboard"] for b in row]
        self.assertIn("✓ m2", labels)
        self.assertNotIn("✓ Модель стика", labels)

    def test_back_to_server_default(self):
        self.mod.handle_message(USER, USER, "/start", "Вася", "vasya")
        self.mod.handle_message(USER, USER, "/model")
        self.mod.handle_callback(USER, USER, 77, "m:1")
        self.assertEqual(self.user()["selected_model"], "m1")
        self.mod.handle_callback(USER, USER, 78, "m:0")
        self.assertEqual(self.user()["selected_model"], "")

    def test_allowed_models_filters_menu(self):
        db.run("UPDATE tg_users SET allowed_models='m2' WHERE tg_id=?", (USER,))
        # строки ещё нет — создаём /start, потом ставим фильтр
        self.mod.handle_message(USER, USER, "/start", "Вася", "vasya")
        db.run("UPDATE tg_users SET allowed_models='m2' WHERE tg_id=?", (USER,))
        out = self.mod.handle_message(USER, USER, "/model")
        labels = [b["text"] for row in out["replies"][0]["keyboard"]["inline_keyboard"]
                  for b in row]
        self.assertIn("m2", labels)
        self.assertNotIn("m1", labels)

    def test_selection_returns_provider(self):
        db.run("INSERT INTO tg_users(tg_id,status,selected_model,created_at,last_seen)"
               " VALUES(?,?,?,?,?)", (USER, "allowed", "m2", db.now(), db.now()))
        model, provider = self.mod._selection(USER, {})
        self.assertEqual((model, provider), ("m2", "p2"))

    def test_selection_ignores_disallowed_and_unknown_models(self):
        db.run("INSERT INTO tg_users(tg_id,status,selected_model,allowed_models,"
               "created_at,last_seen) VALUES(?,?,?,?,?,?)",
               (USER, "allowed", "m2", "m1", db.now(), db.now()))
        self.assertEqual(self.mod._selection(USER, {}), (None, None))
        db.run("UPDATE tg_users SET allowed_models='', selected_model='нет-такой'"
               " WHERE tg_id=?", (USER,))
        self.assertEqual(self.mod._selection(USER, {}), (None, None))
        db.run("DELETE FROM tg_users WHERE tg_id=?", (USER,))
        self.assertEqual(self.mod._selection(USER, {"default_model": "нет-такой"}),
                         (None, None))

    def test_new_dialog_button_is_stub(self):
        self.mod.handle_message(USER, USER, "/start", "Вася", "vasya")
        out = self.mod.handle_callback(USER, USER, 5, "menu:new")
        self.assertIn("История диалогов появится", out["answer"]["text"])
        self.assertTrue(out["answer"]["alert"])
        self.assertEqual(out["replies"], [])

    def test_menu_help_and_back_edit_message(self):
        self.mod.handle_message(USER, USER, "/start", "Вася", "vasya")
        out = self.mod.handle_callback(USER, USER, 5, "menu:help")
        self.assertTrue(out["replies"][0]["edit"])
        self.assertIn("/model", out["replies"][0]["text"])
        out = self.mod.handle_callback(USER, USER, 5, "menu:back")
        self.assertIn("Привет, Вася", out["replies"][0]["text"])


class TestTelegramErrors(TelegramCase):
    def test_human_error_classification(self):
        mod = self.mod
        self.assertEqual(mod._human_error("[ошибка: HTTP 401: Unauthorized]"), mod.ERR_AUTH)
        self.assertEqual(mod._human_error("ошибка агента: HTTP 403 Forbidden"), mod.ERR_AUTH)
        self.assertEqual(mod._human_error("[ошибка: 429 Too Many Requests]"), mod.ERR_RATE)
        self.assertEqual(mod._human_error("[ошибка: timed out]"), mod.ERR_TIMEOUT)
        self.assertEqual(mod._human_error("ошибка агента: TimeoutError: read timeout"),
                         mod.ERR_TIMEOUT)
        self.assertEqual(mod._human_error("ошибка: [Errno 11001] getaddrinfo failed"),
                         mod.ERR_NET)
        self.assertEqual(mod._human_error(""), mod.ERR_EMPTY)
        self.assertEqual(mod._human_error("агент не вернул текста"), mod.ERR_EMPTY)
        self.assertEqual(mod._human_error("[ошибка: HTTP 400: bad request]"), mod.ERR_OTHER)
        self.assertEqual(mod._human_error("обычный ответ про ошибки в коде"), "")

    def test_retry_uses_last_prompt(self):
        self.mod._api = FakeAPI({})
        self.mod.handle_message(USER, USER, "/start", "Вася", "vasya")
        self.mod._LAST_PROMPT[USER] = "последний вопрос"
        out = self.mod.handle_callback(USER, USER, 5, "r")
        self.assertEqual(out["chat"]["text"], "последний вопрос")
        self.mod._LAST_PROMPT.pop(USER, None)
        out = self.mod.handle_callback(USER, USER, 5, "r")
        self.assertTrue(out["answer"]["alert"])
        self.assertIsNone(out["chat"])

    def test_check_token_route(self):
        self.mod._api = FakeAPI({"token": ""})
        status, body = self.mod.check_token({"body": {"value": ""}})
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])

        self.mod._get_me = lambda token: {"username": "stick_bot", "first_name": "Стик"}
        status, body = self.mod.check_token({"body": {"value": "123:abc"}})
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "username": "stick_bot", "name": "Стик"})

        def boom(token):
            raise RuntimeError("HTTP 401: Unauthorized")
        self.mod._get_me = boom
        status, body = self.mod.check_token({"body": {"value": "bad"}})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertIn("неверный", body["error"])

    def test_settings_schema_secret_and_check(self):
        schema = self.mod.settings_schema()
        keys = [f["key"] for f in schema]
        self.assertEqual(keys, ["token", "admin_tg_id", "allowed_tg_ids", "default_model"])
        self.assertEqual(schema[0]["type"], "secret")
        self.assertEqual(schema[0]["check"]["path"], "/check-token")

    def test_token_required_for_transport(self):
        self.mod._api = FakeAPI({"token": ""})
        with self.assertRaises(self.mod.TelegramError):
            self.mod._call("", "getMe", {}, 1)

    def test_schema_columns_exist(self):
        cols = {row["name"] for row in db.q("PRAGMA table_info(tg_users)")}
        self.assertTrue({"tg_id", "username", "full_name", "status", "selected_model",
                         "allowed_models", "active_chat_id", "created_at",
                         "last_seen"} <= cols)


class TestTelegramGeneration(TelegramCase):
    def test_generation_sends_answer(self):
        async def scenario():
            self.mod._api = FakeAPI({}, answer="готовый ответ")
            sent = []

            async def fake_send(chat_id, text, keyboard=None, reply_to=None,
                                edit_message_id=None):
                sent.append({"chat_id": chat_id, "text": text, "keyboard": keyboard})

            async def fake_typing(chat_id):
                return None

            self.mod._send = fake_send
            self.mod._typing = fake_typing
            await self.mod._generate(USER, USER, "привет")
            return sent

        sent = asyncio.run(scenario())
        self.assertEqual(sent, [{"chat_id": USER, "text": "готовый ответ",
                                 "keyboard": None}])

    def test_generation_maps_rate_limit_and_attaches_retry(self):
        async def scenario():
            self.mod._api = FakeAPI({}, answer="[ошибка: HTTP 429: Too Many Requests]")
            sent = []

            async def fake_send(chat_id, text, keyboard=None, reply_to=None,
                                edit_message_id=None):
                sent.append({"text": text, "keyboard": keyboard})

            async def fake_typing(chat_id):
                return None

            self.mod._send = fake_send
            self.mod._typing = fake_typing
            await self.mod._generate(USER, USER, "привет")
            return sent

        sent = asyncio.run(scenario())
        self.assertEqual(sent[0]["text"], self.mod.ERR_RATE)
        self.assertEqual(sent[0]["keyboard"]["inline_keyboard"][0][0]["callback_data"], "r")


class TestPluginApiChat(unittest.TestCase):
    def test_chat_without_services_returns_error_text(self):
        api = plugins.PluginAPI("telegram-plugin", PLUGIN_DIR, {})
        reply = api.chat("привет")
        self.assertIsInstance(reply, str)
        self.assertIn("агент недоступен", reply)

    def test_chat_with_services_passes_model_and_provider(self):
        seen = {}

        def fake_chat(text, model=None, provider=None):
            seen.update({"text": text, "model": model, "provider": provider})
            return "ok"

        api = plugins.PluginAPI("telegram-plugin", PLUGIN_DIR, {}, {"chat": fake_chat})
        self.assertEqual(api.chat("привет", model="m1", provider="p1"), "ok")
        self.assertEqual(seen, {"text": "привет", "model": "m1", "provider": "p1"})


class TestTelegramHttp(unittest.TestCase):
    proc = None
    LOG = ROOT / "tests" / "telegram-server.log"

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

    @classmethod
    def tearDownClass(cls):
        if cls.proc and cls.proc.poll() is None:
            _req("POST", "/api/shutdown")
            try:
                cls.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                cls.proc.kill()

    def test_01_listed_and_enabled(self):
        status, _, raw = _req("GET", "/api/plugins")
        self.assertEqual(status, 200)
        row = next((r for r in json.loads(raw) if r["name"] == "telegram-plugin"), None)
        self.assertIsNotNone(row)
        self.assertTrue(row["enabled"])
        self.assertEqual(row["error"], "")

    def test_02_config_schema(self):
        status, _, raw = _req("GET", "/api/plugins/telegram-plugin/config")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        keys = {f["key"] for f in data["schema"]}
        self.assertEqual(keys, {"token", "admin_tg_id", "allowed_tg_ids", "default_model"})
        self.assertEqual(set(data["config"]), keys)
        token = next(f for f in data["schema"] if f["key"] == "token")
        self.assertEqual(token["type"], "secret")
        self.assertEqual(token["check"]["path"], "/check-token")
        self.assertEqual(token["check"]["label"], "Проверить")

    def test_03_config_roundtrip(self):
        _, _, raw = _req("GET", "/api/plugins/telegram-plugin/config")
        original = json.loads(raw)["config"]
        try:
            status, _, raw = _req("POST", "/api/plugins/telegram-plugin/config",
                                  body={"config": {"allowed_tg_ids": "1,2",
                                                   "default_model": "unit-model"}})
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw)["ok"])
            _, _, raw = _req("GET", "/api/plugins/telegram-plugin/config")
            config = json.loads(raw)["config"]
            self.assertEqual(config["allowed_tg_ids"], "1,2")
            self.assertEqual(config["default_model"], "unit-model")
        finally:
            _req("POST", "/api/plugins/telegram-plugin/config", body={"config": original})

    def test_04_check_token_empty(self):
        _, _, raw = _req("GET", "/api/plugins/telegram-plugin/config")
        original = json.loads(raw)["config"]
        try:
            _req("POST", "/api/plugins/telegram-plugin/config", body={"config": {"token": ""}})
            status, _, raw = _req("POST", "/api/plugin/telegram-plugin/check-token",
                                  body={"value": ""})
            self.assertEqual(status, 400)
            self.assertFalse(json.loads(raw)["ok"])
        finally:
            _req("POST", "/api/plugins/telegram-plugin/config", body={"config": original})

    def test_zz_shutdown(self):
        status, _, _ = _req("POST", "/api/shutdown")
        self.assertEqual(status, 200)
        self.proc.wait(timeout=15)
        self.assertIsNotNone(self.proc.returncode)
        self.assertFalse((DATA / "stick.lock").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
