"""Telegram-бот стика — фаза 1: доступ по заявкам, меню, модели, typing.

Архитектура: собственный asyncio-loop в фоновом потоке. Сетевые вызовы Bot API
(stdlib urllib) уходят в executor, поэтому long polling, индикатор набора и
генерация не блокируют друг друга. Ядро агента не меняем: ответы идут через
api.chat(), а ошибки провайдера разбираются по контракту «ошибка: …».

Таблица tg_users: tg_id, username, full_name, status (pending|allowed|blocked),
selected_model, allowed_models (запятые), active_chat_id (фаза 2).

Токен бота лежит в config плагина (таблица plugins) — для стика это приемлемо:
машина локальная, отдельного хранилища секретов нет.
# shortcut: token хранится открытым текстом в БД; вынести в keyring/переменную
# окружения, если стик начнут ставить на общие машины.
"""
import asyncio
import json
import re
import threading
import time
import urllib.error
import urllib.request

import db

try:  # тот же бандл корней, что у llm (встраиваемый Python на Windows)
    import llm
    _SSL = llm._SSL
except Exception:  # noqa: BLE001 — плагин должен грузиться и без llm
    llm = None
    _SSL = None

API = "https://api.telegram.org/bot{token}/{method}"
POLL_TIMEOUT = 25          # long polling: сколько Telegram держит запрос
TYPING_EVERY = 4.0         # sendChatAction гаснет через ~5 с
ERROR_PAUSE = 5            # пауза после сетевой ошибки
MAX_TEXT = 3900            # запас под лимит Telegram в 4096 символов
CARD_RESEND = 600          # не спамим админу одной и той же заявкой

WELCOME = (
    "Привет{name}! Я — стик, локальный ИИ-агент.\n\n"
    "Просто напиши вопрос — отвечу. Кнопки ниже: модель, новый диалог, справка."
)
HELP = (
    "Я — стик, локальный ИИ-агент.\n\n"
    "Обычное сообщение — вопрос агенту.\n\n"
    "Кнопки под приветствием:\n"
    "⚙️ Модель — выбрать модель\n"
    "🆕 Новый диалог — история диалогов (скоро)\n"
    "❓ Справка — эта подсказка\n\n"
    "Команды:\n"
    "/start — главное меню\n"
    "/model — выбрать модель\n"
    "/id — показать твой Telegram ID"
)

ERR_AUTH = "⚠️ Ошибка авторизации API. Проверьте ключ провайдера в настройках."
ERR_TIMEOUT = "⚠️ Провайдер не ответил вовремя. Попробуйте ещё раз."
ERR_RATE = ("⚠️ Слишком много запросов к провайдеру (429). "
            "Подождите немного и нажмите «Повторить».")
ERR_EMPTY = "⚠️ Модель вернула пустой ответ. Попробуйте ещё раз."
ERR_NET = "⚠️ Нет связи с провайдером. Проверьте интернет и нажмите «Повторить»."
ERR_OTHER = "⚠️ Не удалось получить ответ от провайдера."

_api = None                 # PluginAPI из on_load
_loop = None                # asyncio-loop бота
_thread = None              # поток с loop
_running = False
_CARD_AT = {}               # (заявка, админ) -> время карточки (анти-спам)
_LAST_PROMPT = {}           # tg_id -> последний запрос (для «Повторить»)
_MODEL_CHOICES = {}         # tg_id -> [(provider, model), ...] из меню
_USER_LOCKS = {}            # tg_id -> asyncio.Lock (один ход на юзера)


# ---------- конфиг ----------
def _config() -> dict:
    api = _api
    try:
        return dict(getattr(api, "config", {}) or {}) if api is not None else {}
    except Exception:  # noqa: BLE001
        return {}


def _token() -> str:
    return str(_config().get("token") or "").strip()


def _admin_id() -> int:
    raw = str(_config().get("admin_tg_id") or "").strip()
    try:
        return int(raw) if raw else 0
    except ValueError:
        return 0


def _allowed_ids() -> set:
    raw = str(_config().get("allowed_tg_ids") or "")
    ids = set()
    for part in re.split(r"[,;\s]+", raw):
        part = part.strip()
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError:
            continue
    return ids


def _is_admin(tg_id: int) -> bool:
    admin = _admin_id()
    return admin != 0 and int(tg_id) == admin


def _has_allowed() -> bool:
    return db.one("SELECT tg_id FROM tg_users WHERE status='allowed' LIMIT 1") is not None


def _open_mode(cfg=None) -> bool:
    """Открытый режим: ни одного allowed, не задан админ и пуст whitelist."""
    return not _admin_id() and not _allowed_ids() and not _has_allowed()


def _admin_ids(cfg=None) -> list:
    """Кому слать заявки и кто вправе решать.

    Явный admin_tg_id — единственный админ. Если он не задан, админами считаются
    ID из whitelist, а при пустом whitelist — уже допущенные пользователи
    (bootstrap: первый allowed становится админом).
    """
    admin = _admin_id()
    if admin:
        return [admin]
    ids = sorted(_allowed_ids())
    if ids:
        return ids
    return [int(row["tg_id"])
            for row in db.q("SELECT tg_id FROM tg_users WHERE status='allowed'"
                            " ORDER BY tg_id")]


def _can_admin(tg_id: int, cfg=None) -> bool:
    return int(tg_id) in _admin_ids(cfg)


# ---------- пользователи ----------
def _get_user(tg_id):
    return db.one("SELECT * FROM tg_users WHERE tg_id=?", (int(tg_id),))


def ensure_user(tg_id: int, username: str = "", full_name: str = "", status=None):
    """Создать/обновить юзера. status=None — не менять текущий статус."""
    tg_id = int(tg_id)
    row = _get_user(tg_id)
    username = str(username or "").strip()
    full_name = str(full_name or "").strip()
    if row is None:
        db.run("INSERT INTO tg_users(tg_id,username,full_name,status,created_at,last_seen)"
               " VALUES(?,?,?,?,?,?)",
               (tg_id, username, full_name, status or "pending", db.now(), db.now()))
        return _get_user(tg_id)
    sets, args = [], []
    if username and username != (row.get("username") or ""):
        sets.append("username=?")
        args.append(username)
    if full_name and full_name != (row.get("full_name") or ""):
        sets.append("full_name=?")
        args.append(full_name)
    if status and status != (row.get("status") or ""):
        sets.append("status=?")
        args.append(status)
    sets.append("last_seen=?")
    args.append(db.now())
    db.run("UPDATE tg_users SET " + ", ".join(sets) + " WHERE tg_id=?", tuple(args + [tg_id]))
    return _get_user(tg_id)


def _display(row) -> str:
    """«Имя Фамилия (@username), ID: 123» для карточки заявки."""
    label = str((row or {}).get("full_name") or "").strip()
    username = str((row or {}).get("username") or "").strip()
    if username:
        label = (label + " " if label else "") + f"(@{username})"
    ident = str((row or {}).get("tg_id"))
    return f"{label}, ID: {ident}" if label else f"ID: {ident}"


def _short_who(row) -> str:
    """«@username (123)» для результата решения админа."""
    username = str((row or {}).get("username") or "").strip()
    label = (f"@{username}" if username
             else (str((row or {}).get("full_name") or "").strip() or "пользователь"))
    return f"{label} ({row.get('tg_id')})"


# ---------- доступ ----------
def access_state(tg_id: int, cfg=None) -> str:
    """open | allowed | pending | blocked | new."""
    cfg = cfg if cfg is not None else _config()
    tg_id = int(tg_id)
    if _is_admin(tg_id):
        return "allowed"
    if tg_id in _allowed_ids():
        return "allowed"
    if _open_mode(cfg):
        return "open"
    row = _get_user(tg_id)
    status = str((row or {}).get("status") or "")
    if status == "allowed":
        return "allowed"
    if status == "blocked":
        return "blocked"
    if status == "pending":
        return "pending"
    return "new"


# ---------- клавиатуры ----------
def _main_keyboard() -> dict:
    return {"inline_keyboard": [[
        {"text": "⚙️ Модель", "callback_data": "menu:model"},
        {"text": "🆕 Новый диалог", "callback_data": "menu:new"},
        {"text": "❓ Справка", "callback_data": "menu:help"},
    ]]}


def _back_keyboard() -> dict:
    return {"inline_keyboard": [[{"text": "⬅️ Назад", "callback_data": "menu:back"}]]}


def _retry_keyboard() -> dict:
    return {"inline_keyboard": [[{"text": "🔄 Повторить", "callback_data": "r"}]]}


def _reply(chat_id, text, keyboard=None, reply_to=None) -> dict:
    return {"chat_id": int(chat_id), "text": str(text), "keyboard": keyboard,
            "reply_to": reply_to}


def _edit(chat_id, message_id, text, keyboard=None) -> dict:
    return {"chat_id": int(chat_id), "message_id": int(message_id or 0),
            "text": str(text), "keyboard": keyboard, "edit": True}


def _welcome(full_name: str) -> str:
    first = str(full_name or "").strip().split(" ")[0]
    return WELCOME.format(name=(", " + first) if first else "")


# ---------- модели ----------
def _split_models(raw) -> set:
    return {p for p in re.split(r"[,;\s]+", str(raw or "")) if p}


def _provider_models(cfg=None) -> list:
    """[(provider, model)] из включённых провайдеров, без дублей моделей."""
    rows = db.q("SELECT name,label,model_default,extra FROM providers WHERE enabled=1"
                " ORDER BY sort, name")
    if not rows and llm is not None:
        rows = [{"name": name, "label": preset.get("label", name),
                 "model_default": preset.get("model_default", ""), "extra": ""}
                for name, preset in llm.PRESETS.items()]
    pairs, seen = [], set()
    for row in rows:
        models = []
        try:
            extra = json.loads(str(row.get("extra") or "") or "{}")
        except (TypeError, ValueError):
            extra = {}
        if extra.get("_models"):
            models = list(extra["_models"])
        elif llm is not None:
            models = list((llm.PRESETS.get(row["name"]) or {}).get("models") or [])
        default = str(row.get("model_default") or "").strip()
        if default and default not in models:
            models.insert(0, default)
        for model in models:
            if model and model not in seen:
                seen.add(model)
                pairs.append((row["name"], model))
    return pairs


def _model_options() -> list:
    """Плоский список моделей для выпадающего списка в настройках плагина."""
    options, seen = [{"value": "", "label": "— модель стика (по умолчанию) —"}], set()
    rows = db.q("SELECT name,label,model_default,extra FROM providers WHERE enabled=1"
                " ORDER BY sort, name")
    for row in rows:
        try:
            extra = json.loads(str(row.get("extra") or "") or "{}")
        except (TypeError, ValueError):
            extra = {}
        models = (list(extra.get("_models") or [])
                  or list((llm.PRESETS.get(row["name"]) or {}).get("models") or [])
                  if llm is not None else list(extra.get("_models") or []))
        default = str(row.get("model_default") or "").strip()
        if default and default not in models:
            models.insert(0, default)
        for model in models:
            if not model or model in seen:
                continue
            seen.add(model)
            label = str(row.get("label") or row["name"])
            options.append({"value": model, "label": f"{label} · {model}"})
    return options


def _model_choices(tg_id: int, cfg=None) -> list:
    pairs = _provider_models(cfg)
    row = _get_user(tg_id) or {}
    allowed = _split_models(row.get("allowed_models"))
    if allowed:
        pairs = [p for p in pairs if p[1] in allowed]
    return pairs


def _models_payload(tg_id: int, cfg=None):
    """(текст, клавиатура, choices) для меню выбора модели."""
    choices = _model_choices(tg_id, cfg)
    _MODEL_CHOICES[int(tg_id)] = choices
    row = _get_user(tg_id) or {}
    current = str(row.get("selected_model") or "").strip()
    if current:
        text = f"⚙️ Модель\n\nСейчас: {current}\n\n"
    else:
        text = "⚙️ Модель\n\nСейчас: модель стика (по умолчанию)\n\n"
    text += ("Выберите модель:" if choices else
             "Нет доступных моделей: включите провайдера в настройках стика.")
    rows = [[{"text": ("✓ " if not current else "") + "Модель стика",
              "callback_data": "m:0"}]]
    line = []
    for index, (_provider, model) in enumerate(choices, start=1):
        label = ("✓ " if model == current else "") + model
        if len(label) > 60:
            label = label[:57] + "…"
        line.append({"text": label, "callback_data": f"m:{index}"})
        if len(line) == 2:
            rows.append(line)
            line = []
    if line:
        rows.append(line)
    rows.append([{"text": "⬅️ Назад", "callback_data": "menu:back"}])
    return text, {"inline_keyboard": rows}, choices


def _selection(tg_id: int, cfg=None):
    """(model, provider) для api.chat; (None, None) — модель стика по умолчанию."""
    row = _get_user(tg_id) or {}
    model = (str(row.get("selected_model") or "").strip()
             or str((cfg or {}).get("default_model") or "").strip())
    if not model:
        return None, None
    allowed = _split_models(row.get("allowed_models"))
    if allowed and model not in allowed:
        return None, None
    for provider, candidate in _provider_models(cfg):
        if candidate == model:
            return model, provider
    # модели нет среди включённых провайдеров — не шлём её дефолтному провайдеру
    return None, None


# ---------- команды ----------
def parse_command(text: str):
    """«/model@bot 5» -> («model», ["5"]); не команда/пусто -> (None, [])."""
    text = (text or "").strip()
    if not text.startswith("/"):
        return None, []
    parts = text.split()
    head = parts[0][1:].split("@", 1)[0].lower()
    if not head:
        return None, []
    return head, parts[1:]


def _empty() -> dict:
    return {"replies": [], "chat": None}


def _request_cards(cfg, row, exclude: int = 0) -> list:
    text = f"🔔 Запрос на доступ: {_display(row)}"
    keyboard = {"inline_keyboard": [[
        {"text": "✅ Разрешить", "callback_data": f"a:{row['tg_id']}"},
        {"text": "⛔ Отклонить", "callback_data": f"d:{row['tg_id']}"},
    ]]}
    cards = []
    for admin in _admin_ids(cfg):
        if int(admin) == int(exclude):
            continue
        cards.append({**_reply(admin, text, keyboard), "card_of": int(row["tg_id"])})
    return cards


def handle_message(tg_id, chat_id, text: str, full_name: str = "",
                   username: str = "", message_id=None) -> dict:
    """Одно сообщение. Возвращает replies (что отправить) и chat (что генерить)."""
    try:
        tg_id = int(tg_id)
        chat_id = int(chat_id)
    except (TypeError, ValueError):
        return _empty()
    cfg = _config()
    full_name = str(full_name or "").strip()
    username = str(username or "").strip()
    state = access_state(tg_id, cfg)
    first_contact = state == "open" and _get_user(tg_id) is None

    if state in ("new", "pending"):
        row = ensure_user(tg_id, username, full_name, status="pending")
        note = ("Заявка отправлена, ждём подтверждения администратора."
                if state == "new" else
                "Ваша заявка уже на рассмотрении, ожидайте решения администратора.")
        replies = [_reply(chat_id, note, reply_to=message_id)]
        replies += _request_cards(cfg, row, exclude=tg_id)
        return {"replies": replies, "chat": None}

    if state == "blocked":
        return {"replies": [_reply(chat_id, "⛔ Доступ запрещён.",
                                   reply_to=message_id)], "chat": None}

    row = ensure_user(tg_id, username, full_name,
                      status="allowed" if state == "allowed" else None)
    text = (text or "").strip()
    if not text:
        return _empty()
    cmd, _args = parse_command(text)
    if cmd in ("start", "menu"):
        return {"replies": [_reply(chat_id, _welcome(full_name or row.get("full_name")),
                                   _main_keyboard(), message_id)], "chat": None}
    if cmd == "help":
        return {"replies": [_reply(chat_id, HELP, _main_keyboard(), message_id)],
                "chat": None}
    if cmd == "model":
        body, keyboard, _choices = _models_payload(tg_id, cfg)
        return {"replies": [_reply(chat_id, body, keyboard)], "chat": None}
    if cmd == "id":
        return {"replies": [_reply(chat_id, f"твой Telegram ID: {tg_id}",
                                   reply_to=message_id)], "chat": None}
    if cmd:
        return {"replies": [_reply(chat_id, "Неизвестная команда. /help — список команд.",
                                   reply_to=message_id)], "chat": None}
    replies = []
    if first_contact:
        # открытый режим: у новичка нет заявки, сразу знакомим с меню
        replies.append(_reply(chat_id, _welcome(full_name or row.get("full_name")),
                              _main_keyboard(), message_id))
    return {"replies": replies, "chat": {"tg_id": tg_id, "chat_id": chat_id,
                                         "text": text, "reply_to": message_id}}


def _decide(action: str, target_id: int, admin_id: int, chat_id: int,
            message_id, cfg) -> dict:
    if not _can_admin(admin_id, cfg):
        return {"answer": {"text": "Только администратор", "alert": True}, "replies": []}
    target = _get_user(target_id)
    if target is None:
        return {"answer": {"text": "Заявка не найдена", "alert": True}, "replies": []}
    who = _short_who(target)
    if action == "a":
        ensure_user(target_id, status="allowed")
        replies = [
            _edit(chat_id, message_id, f"✅ Доступ для {who} разрешён", None),
            _reply(target_id, "✅ Доступ открыт! Добро пожаловать.\n\nВыберите действие:",
                   _main_keyboard()),
        ]
        return {"answer": {"text": "Доступ разрешён"}, "replies": replies}
    if str(target.get("status") or "") == "allowed":
        return {"answer": {"text": "Доступ уже разрешён"},
                "replies": [_edit(chat_id, message_id,
                                  f"✅ Доступ для {who} уже разрешён", None)]}
    ensure_user(target_id, status="blocked")
    return {"answer": {"text": "Заявка отклонена"},
            "replies": [_edit(chat_id, message_id, f"⛔ Заявка {who} отклонена", None)]}


def handle_callback(tg_id, chat_id, message_id, data: str, full_name: str = "",
                    username: str = "") -> dict:
    """Нажатие inline-кнопки. answer → answerCallbackQuery, replies → сообщения."""
    try:
        tg_id = int(tg_id)
        chat_id = int(chat_id)
    except (TypeError, ValueError):
        return {"answer": {"text": "Ошибка", "alert": True}, "replies": []}
    cfg = _config()
    data = str(data or "")

    decision = re.match(r"^([ad]):(\d{1,20})$", data)
    if decision:
        return _decide(decision.group(1), int(decision.group(2)), tg_id, chat_id,
                       message_id, cfg)

    state = access_state(tg_id, cfg)
    if state not in ("allowed", "open"):
        return {"answer": {"text": "Доступ ещё не подтверждён", "alert": True},
                "replies": []}
    row = ensure_user(tg_id, username, full_name,
                      status="allowed" if state == "allowed" else None)

    if data == "menu:new":
        return {"answer": {"text": "История диалогов появится в следующем обновлении",
                           "alert": True}, "replies": []}
    if data == "menu:model":
        body, keyboard, _choices = _models_payload(tg_id, cfg)
        return {"answer": {"text": ""},
                "replies": [_edit(chat_id, message_id, body, keyboard)]}
    if data == "menu:help":
        return {"answer": {"text": ""},
                "replies": [_edit(chat_id, message_id, HELP, _back_keyboard())]}
    if data == "menu:back":
        return {"answer": {"text": ""},
                "replies": [_edit(chat_id, message_id,
                                  _welcome(full_name or row.get("full_name")),
                                  _main_keyboard())]}
    if data == "r":
        text = _LAST_PROMPT.get(tg_id)
        if not text:
            return {"answer": {"text": "Нечего повторять", "alert": True},
                    "replies": [], "chat": None}
        return {"answer": {"text": "Повторяю…"}, "replies": [],
                "chat": {"tg_id": tg_id, "chat_id": chat_id, "text": text}}

    if data.startswith("m:"):
        try:
            index = int(data[2:])
        except ValueError:
            index = -1
        choices = _MODEL_CHOICES.get(tg_id) or _model_choices(tg_id, cfg)
        if index == 0:
            model = ""
        elif 1 <= index <= len(choices):
            model = choices[index - 1][1]
        else:
            return {"answer": {"text": "Список устарел — откройте «Модель» заново",
                               "alert": True}, "replies": []}
        db.run("UPDATE tg_users SET selected_model=? WHERE tg_id=?", (model, tg_id))
        body, keyboard, _choices = _models_payload(tg_id, cfg)
        return {"answer": {"text": f"Модель: {model or 'модель стика'}"},
                "replies": [_edit(chat_id, message_id, body, keyboard)]}

    return {"answer": {"text": "Кнопка устарела — откройте /start", "alert": True},
            "replies": []}


# ---------- человеческие ошибки ----------
_ERR_MARK = re.compile(r"\[ошибка:\s*(.*?)\]\s*$", re.S)


def _human_error(answer) -> str:
    """'' — нормальный ответ; иначе текст для пользователя + кнопка «Повторить»."""
    text = str(answer or "").strip()
    if not text or text == "агент не вернул текста":
        return ERR_EMPTY
    match = _ERR_MARK.search(text)
    if match:
        detail = match.group(1)
    elif text.startswith(("ошибка агента:", "ошибка:")):
        detail = text
    else:
        return ""
    low = detail.lower()
    if re.search(r"\b(401|403)\b|unauthorized|forbidden|invalid api key|"
                 r"incorrect api key|authentication|api key", low):
        return ERR_AUTH
    if re.search(r"\b429\b|rate.?limit|too many requests|quota", low):
        return ERR_RATE
    if re.search(r"timed? ?out|timeout|время ожидания|не ответил", low):
        return ERR_TIMEOUT
    if re.search(r"connection|network|getaddrinfo|urlopen error|unreachable|"
                 r"name or service|сеть|соединени", low):
        return ERR_NET
    return ERR_OTHER


# ---------- Telegram HTTP (sync, зовётся из executor'а) ----------
class TelegramError(RuntimeError):
    def __init__(self, message: str, code: int = 0):
        super().__init__(message)
        self.code = int(code or 0)


def _call(token: str, method: str, params: dict, http_timeout: float):
    token = str(token or "").strip()
    if not token:
        raise TelegramError("токен бота не задан")
    url = API.format(token=token, method=method)
    data = json.dumps(params, ensure_ascii=False).encode("utf-8") if params else None
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=http_timeout, context=_SSL) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        raise TelegramError(f"HTTP {exc.code}: {body[:300]}", exc.code)
    except urllib.error.URLError as exc:
        raise TelegramError(f"сеть: {exc.reason}")
    except (TimeoutError, OSError) as exc:
        raise TelegramError(f"сеть: {exc}")
    if not isinstance(payload, dict) or not payload.get("ok"):
        description = str((payload or {}).get("description") or "telegram: ok=false")
        raise TelegramError(description, (payload or {}).get("error_code") or 0)
    return payload.get("result")


def _tg(method: str, http_timeout: float = 40, **params):
    return _call(_token(), method, params, http_timeout)


def _get_me(token: str) -> dict:
    return _call(token, "getMe", {}, 12) or {}


async def _tg_async(method: str, http_timeout: float = 40, **params):
    return await asyncio.to_thread(_tg, method, http_timeout, **params)


def _split(text: str, size: int = MAX_TEXT):
    text = text or " "
    while text:
        yield text[:size]
        text = text[size:]


async def _send(chat_id, text: str, keyboard=None, reply_to=None,
                edit_message_id=None) -> None:
    text = str(text or " ").strip() or " "
    if edit_message_id:
        try:
            await _tg_async("editMessageText", chat_id=chat_id,
                            message_id=edit_message_id, text=text[:MAX_TEXT],
                            reply_markup=keyboard or {"inline_keyboard": []})
            return
        except TelegramError as exc:
            if "message is not modified" in str(exc).lower():
                return
            db.log("warn", "plugin.telegram.edit_failed",
                   {"error": str(exc)[:300], "message_id": edit_message_id})
        except Exception as exc:  # noqa: BLE001
            db.log("warn", "plugin.telegram.edit_failed",
                   {"error": f"{type(exc).__name__}: {exc}"[:300]})
    chunks = list(_split(text))
    try:
        for index, chunk in enumerate(chunks):
            params = {"chat_id": chat_id, "text": chunk}
            if reply_to and index == 0:
                params["reply_to_message_id"] = reply_to
            if keyboard and index == len(chunks) - 1:
                params["reply_markup"] = keyboard
            await _tg_async("sendMessage", **params)
    except TelegramError as exc:
        # исходное сообщение могли удалить — тогда reply_to_message_id даёт 400,
        # а терять ответ из-за этого нельзя
        if reply_to and exc.code == 400:
            await _send(chat_id, text, keyboard=keyboard, reply_to=None)
            return
        raise


async def _deliver(reply: dict) -> None:
    if reply.get("card_of"):
        key = (int(reply["card_of"]), int(reply.get("chat_id") or 0))
        now = time.time()
        if now - _CARD_AT.get(key, 0) < CARD_RESEND:
            return
        _CARD_AT[key] = now
    try:
        await _send(reply.get("chat_id"), reply.get("text") or "",
                    keyboard=reply.get("keyboard"),
                    reply_to=reply.get("reply_to"),
                    edit_message_id=reply.get("message_id") if reply.get("edit") else None)
    except Exception as exc:  # noqa: BLE001 — один админ не должен ломать остальных
        db.log("warn", "plugin.telegram.send_failed",
               {"error": f"{type(exc).__name__}: {exc}"[:400],
                "chat_id": reply.get("chat_id")})


async def _answer_callback(callback_id, text: str = "", alert: bool = False) -> None:
    if not callback_id:
        return
    params = {"callback_query_id": callback_id}
    if text:
        params["text"] = str(text)[:200]
    if alert:
        params["show_alert"] = True
    try:
        await _tg_async("answerCallbackQuery", **params)
    except Exception:  # noqa: BLE001 — просроченный callback не должен падать
        pass


# ---------- генерация ----------
async def _typing(chat_id) -> None:
    try:
        while True:
            await _tg_async("sendChatAction", chat_id=chat_id, action="typing")
            await asyncio.sleep(TYPING_EVERY)
    except asyncio.CancelledError:
        return
    except Exception:  # noqa: BLE001 — индикатор не обязателен
        return


def _lock_for(tg_id: int) -> asyncio.Lock:
    lock = _USER_LOCKS.get(int(tg_id))
    if lock is None:
        lock = asyncio.Lock()
        _USER_LOCKS[int(tg_id)] = lock
    return lock


async def _generate(tg_id: int, chat_id: int, text: str, reply_to=None) -> None:
    text = str(text or "").strip()
    if not text:
        return
    _LAST_PROMPT[int(tg_id)] = text
    model, provider = _selection(tg_id, _config())
    typing = asyncio.create_task(_typing(chat_id))
    try:
        if _api is None or not callable(getattr(_api, "chat", None)):
            answer = "ошибка агента: сервис чата не подключён"
        else:
            answer = await asyncio.to_thread(_api.chat, text, model=model,
                                             provider=provider)
    except Exception as exc:  # noqa: BLE001 — плагин не должен падать
        db.log("error", "plugin.telegram.chat_failed",
               {"error": f"{type(exc).__name__}: {exc}"[:400], "tg_id": tg_id})
        answer = f"ошибка агента: {type(exc).__name__}: {exc}"
    finally:
        typing.cancel()
        try:
            await typing
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            pass
    human = _human_error(answer)
    if human:
        db.log("warn", "plugin.telegram.agent_error",
               {"answer": str(answer)[:400], "tg_id": tg_id, "model": model or ""})
        await _send(chat_id, human, keyboard=_retry_keyboard(), reply_to=reply_to)
        return
    await _send(chat_id, str(answer), reply_to=reply_to)


async def _run_generation(job: dict) -> None:
    tg_id = int(job["tg_id"])
    async with _lock_for(tg_id):
        await _generate(tg_id, job["chat_id"], job.get("text") or "",
                        job.get("reply_to"))


# ---------- апдейты ----------
def _full_name(sender) -> str:
    name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x)
    return name.strip() or str(sender.get("username") or "")


async def _process_message(message: dict) -> None:
    chat = message.get("chat") or {}
    if chat.get("type") != "private":
        # фаза 3 добавит триггеры в группах; пока там молчим
        return
    sender = message.get("from") or {}
    if sender.get("is_bot"):
        return
    tg_id = sender.get("id")
    chat_id = chat.get("id")
    text = (message.get("text") or "").strip()
    if tg_id is None or chat_id is None or not text:
        return
    try:
        out = await asyncio.to_thread(
            handle_message, tg_id, chat_id, text, _full_name(sender),
            str(sender.get("username") or ""), message.get("message_id"))
    except Exception as exc:  # noqa: BLE001 — одно сообщение не роняет поллер
        db.log("error", "plugin.telegram.handle_failed",
               {"error": f"{type(exc).__name__}: {exc}"[:400], "tg_id": tg_id})
        await _send(chat_id, "Не получилось обработать сообщение. Попробуйте ещё раз.")
        return
    for reply in out.get("replies") or []:
        await _deliver(reply)
    if out.get("chat"):
        await _run_generation(out["chat"])


async def _process_callback(callback: dict) -> None:
    callback_id = callback.get("id")
    sender = callback.get("from") or {}
    if sender.get("is_bot"):
        return
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    if chat.get("type") and chat.get("type") != "private":
        return
    tg_id = sender.get("id")
    chat_id = chat.get("id") or tg_id
    if tg_id is None or chat_id is None:
        return
    try:
        out = await asyncio.to_thread(
            handle_callback, tg_id, chat_id, message.get("message_id"),
            callback.get("data") or "", _full_name(sender),
            str(sender.get("username") or ""))
    except Exception as exc:  # noqa: BLE001
        db.log("error", "plugin.telegram.callback_failed",
               {"error": f"{type(exc).__name__}: {exc}"[:400], "tg_id": tg_id})
        await _answer_callback(callback_id, "Ошибка обработки", True)
        return
    answer = out.get("answer") or {}
    await _answer_callback(callback_id, answer.get("text") or "",
                           bool(answer.get("alert")))
    for reply in out.get("replies") or []:
        await _deliver(reply)
    if out.get("chat"):
        await _run_generation(out["chat"])


async def _process_update(update: dict) -> None:
    if update.get("callback_query"):
        await _process_callback(update["callback_query"])
    elif update.get("message"):
        await _process_message(update["message"])


# ---------- long polling ----------
def _offset_get() -> int:
    try:
        return int(db.setting("tg_offset", "0") or 0)
    except (TypeError, ValueError):
        return 0


def _offset_set(value: int) -> None:
    try:
        db.set_setting("tg_offset", str(int(value)))
    except Exception:  # noqa: BLE001
        pass


async def _poll_loop() -> None:
    offset = _offset_get()
    while _running:
        if not _token():
            # токен ещё не настроен: ждём, пока его сохранят в настройках плагина
            await asyncio.sleep(5)
            continue
        try:
            updates = await _tg_async(
                "getUpdates", http_timeout=POLL_TIMEOUT + 10, timeout=POLL_TIMEOUT,
                offset=offset, allowed_updates=["message", "callback_query"])
        except asyncio.CancelledError:
            raise
        except TelegramError as exc:
            db.log("warn", "plugin.telegram.poll_failed", {"error": str(exc)[:400]})
            await asyncio.sleep(30 if exc.code == 401 else ERROR_PAUSE)
            continue
        except Exception as exc:  # noqa: BLE001
            db.log("warn", "plugin.telegram.poll_failed",
                   {"error": f"{type(exc).__name__}: {exc}"[:400]})
            await asyncio.sleep(ERROR_PAUSE)
            continue
        for update in updates or []:
            try:
                offset = max(offset, int(update.get("update_id") or 0) + 1)
            except (TypeError, ValueError):
                continue
            _offset_set(offset)
            if _running:
                asyncio.create_task(_process_update(update))


def _run_loop(loop) -> None:
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_poll_loop())
    except RuntimeError:
        pass  # loop.stop() из on_unload
    except Exception as exc:  # noqa: BLE001
        db.log("error", "plugin.telegram.loop_crashed",
               {"error": f"{type(exc).__name__}: {exc}"[:400]})
    finally:
        try:
            loop.close()
        except Exception:  # noqa: BLE001
            pass


# ---------- хуки плагина ----------
def settings_schema():
    return [
        {"key": "token", "type": "secret", "label": "Токен бота", "default": "",
         "check": {"label": "Проверить", "path": "/check-token"}},
        {"key": "admin_tg_id", "type": "text", "label": "Telegram ID администратора",
         "default": ""},
        {"key": "allowed_tg_ids", "type": "ids",
         "label": "Доверенные Telegram ID (пусто — открытый режим)", "default": ""},
        {"key": "default_model", "type": "select", "options": _model_options(),
         "label": "Модель по умолчанию (пусто — модель стика)", "default": ""},
    ]


def check_token(ctx):
    """POST /check-token: getMe тем токеном, что сейчас в поле формы."""
    body = (ctx or {}).get("body") if isinstance(ctx, dict) else None
    token = str((body or {}).get("value") or "").strip()
    if not token:
        return 400, {"ok": False, "error": "токен пуст"}
    try:
        me = _get_me(token)
    except Exception as exc:  # noqa: BLE001 — сеть/401/403
        db.log("warn", "plugin.telegram.get_me_failed",
               {"error": f"{type(exc).__name__}: {exc}"[:300]})
        return 200, {"ok": False, "error": "Токен неверный или нет сети",
                     "detail": f"{type(exc).__name__}: {exc}"[:300]}
    return 200, {"ok": True,
                 "username": str(me.get("username") or ""),
                 "name": str(me.get("first_name") or "")}


def routes():
    return [("POST", "/check-token", check_token)]


def on_load(api) -> None:
    global _api, _loop, _thread, _running
    _api = api
    _running = True
    _loop = asyncio.new_event_loop()
    _thread = threading.Thread(target=_run_loop, args=(_loop,),
                               name="stick-telegram-async", daemon=True)
    _thread.start()
    db.log("info", "plugin.telegram.loaded",
           {"token": bool(_token()), "admin": _admin_id() or ""})


def on_unload() -> None:
    global _running, _thread
    _running = False
    loop = _loop
    if loop is not None:
        try:
            loop.call_soon_threadsafe(loop.stop)
        except Exception:  # noqa: BLE001
            pass
    # не ждём: getUpdates может держать соединение до POLL_TIMEOUT, поток daemon
    _thread = None
    db.log("info", "plugin.telegram.stopped", {})
