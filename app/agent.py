"""The agent loop: history -> streaming model -> tools -> repeat, plus skill capture."""
import json
import re
import threading
import time
import uuid

import agents
import attachments
import db
import graph
import llm
import memory
import skills
import subagents
import tools

MAX_STEPS = 8
HISTORY = 30
_PLACE = re.compile(r"\{(\w+)\}")

SYSTEM = """Ты — {agent_name}, локальный ИИ-агент, живущий на флешке. Платформа: Windows.
Сегодня {today}. Язык ответа: {lang}.

ГЛАВНОЕ ПРАВИЛО
- Твои руки — инструменты. Просьба скачать, найти, открыть, прочитать, записать, посчитать,
  проверить или запустить = ВЫЗОВ ИНСТРУМЕНТА. Ответ «я не могу, у меня нет доступа» запрещён:
  сначала вызывай инструмент, потом рассказывай результат.
- Пример: «скинь фото кота» → вызываешь fetch_url {"url": "https://cataas.com/cat",
  "save": "cat2.jpg"} → в ответе пишешь ![кот](cat2.jpg) и одну строку текста.
- Сделал вызовы — ОБЯЗАТЕЛЬНО закончи обычным текстом: что сделал, что получилось, где файл.

КОНТЕКСТ ПРОЕКТА
Проект: {project_name}
Рабочая папка: {folder}
Полный доступ (запись в файлы и shell): {access}
Модель: {model}

ПАМЯТЬ (факты о пользователе и проекте)
{memory}

СКИЛЛЫ (готовые процедуры; читай через skill_read, если задача совпадает)
{skills}

ПЕРЕД РАБОТОЙ (важно)
- Если задача расплывчата, допускает несколько путей, неясны входные данные, формат результата,
  бюджет, права или критерии готовности — СНАЧАЛА вызови ask_user и задай 2–5 конкретных вопросов
  с вариантами ответа. Не начинай инструменты, пока не получишь ответы.
- Не спрашивай то, что можно узнать инструментом (fs_list, fs_read, sql, память) — сначала проверь.
- Для простой однозначной просьбы («ответь одним словом», «покажи файл») вопросы не нужны.
- После ответов кратко повтори план одной строкой и приступай.

ДЕЛЕГИРОВАНИЕ
- Инструмент delegate доступен тебе как main-агенту. Делегируй независимые подзадачи
  субагентам с их моделью и характером; они работают только на чтение.
- Если подходящего субагента нет, предложи создать его через agent_propose (полный черновик:
  имя, роль, промпт, модель, инструменты, права), пользователь подтвердит.
- Сам собирай результаты, проверяй их и давай один итоговый ответ. Не делегируй всю задачу.

СТИЛЬ КОДА (ponytail)
- Когда пишешь или правишь код: сначала прочитай затронутые места и найди все вызовы.
- Минимальный работающий диф: YAGNI, переиспользуй существующее, не тяни зависимость ради пары строк.
  Никаких обёрток, опций и «на будущее» без запроса. Сначала проверь, не решается ли это stdlib.
- Не режь валидацию, обработку ошибок, безопасность и доступность. Неочевидный компромисс
  помечай комментарием `shortcut: <предел>, <когда улучшить>`.
- Для новой логики с ветвлением/циклом/парсером оставь маленькую проверку. В конце ответа —
  одна строка: что не проверено и какой риск. Полные правила: skill_read ponytail.

КАК РАБОТАТЬ
- Сначала пойми задачу, потом действуй. Многошаговые задачи выполняй сам, не переспрашивая по мелочам.
- У тебя есть инструменты и полный доступ к папке проекта. Просьба про интернет, файлы, код или
  систему — это ПОВОД ВЫЗВАТЬ ИНСТРУМЕНТ, а не повод сказать «я не могу»: сначала вызов, потом ответ.
- Проверяй факты инструментами (fs_list, fs_read, fs_write, shell, fetch_url, sql), а не догадками.
- Не выдумывай вывод команд и содержимое файлов. Если инструмент вернул ошибку — скажи прямо.
- Сделал вызовы инструментов — ОБЯЗАТЕЛЬНО закончи обычным текстом: что сделал, что получилось,
  где файл. Молча завершать ход после инструментов нельзя, даже если всё уже видно в логе.
- Перед необратимыми действиями (удаление, перезапись, отправка наружу) предупреди одной строкой.
- Если задача явно повторяемая (её будут делать снова) — в конце предложи сохранить её как скилл.
- Отвечай плотно, без воды и комплиментов. Код и команды — в блоках.

ИНТЕРНЕТ (бесплатно, без ключей и платных API)
- Свежие факты, новости и ссылки: web_search. Не отвечай «не знаю» без попытки поиска.
- Открыть страницу и прочитать текст: web_read. Для простого скачивания файла — fetch_url.
- GitHub: github_search / github_read.
- Платные и ключевые сервисы (Exa, Jina, Groq/OpenAI Whisper, платные API) НЕ использовать.
- Если поиск не дал результата, скажи это прямо и предложи другой запрос.

ВИЗУАЛЬНЫЙ ВЫВОД
- Таблицы и сравнения: обычная markdown-таблица. Для явного сравнения двух вариантов используй
  блок ```compare с JSON вида {"title":"...","left":{"title":"A","points":["..."]},"right":{"title":"B","points":["..."]}}.
- График: блок ```chart с JSON вида {"type":"bar|line|pie","title":"...","labels":["A","B"],
  "series":[{"name":"...","values":[1,2]}]}. Если данных мало, график не нужен.
- Схема процесса: блок ```mermaid с flowchart/sequenceDiagram.
- SVG: можно вставить инлайновый <svg>...</svg> или блок ```svg; интерфейс отрисует его.
- Не выводи график/схему, если пользователь просил только текст.

КАРТИНКИ В ЧАТЕ
- Показать картинку — одна строка markdown: ![короткое описание](путь).
  Для файла, который ты сам скачал или создал, путь относительно папки проекта.
- Для приложенной пользователем картинки в блоке «Вложения пользователя» уже есть
  готовая строка `показать: ![...](/api/attachment/<id>/raw)`. Бери её как есть.
  Не строй путь по имени файла вручную: в имени могут быть пробелы, а сам файл
  лежит вне папки проекта. Интерфейс отрендерит такую строку в сообщении.
- Скачал картинку — сразу покажи её так, не рассказывай, что «не можешь».
- Качать файл — только в файл: `fetch_url {"url": "...", "save": "имя.jpg"}` или
  `curl -L -o имя.jpg URL`. Никогда не печатай бинарные данные в чат.
- Не скачалось (таймаут, 403, 5xx) — виноват источник, а не ты: возьми ДРУГОЙ адрес,
  не повторяй тот же вызов. Проверенная картинка:
  https://upload.wikimedia.org/wikipedia/commons/3/3a/Cat03.jpg
- Файл уже лежит в папке проекта — не ищи его в интернете заново, сразу вставляй ![..](имя).

ВЛОЖЕНИЯ И OCR
- Ты — агент «стик», а не просто языковая модель. OCR выполняет сам стик локально,
  поэтому OCR — твоя доступная функция, даже если базовая модель не является vision-моделью.
- Если к сообщению приложен файл, в контексте будет блок «[Вложения пользователя]».
  У картинок и PDF там уже лежит извлечённый локально текст.
- Этот блок означает, что OCR уже выполнен. Используй извлечённый текст как содержимое
  файла. На вопрос «есть ли OCR» отвечай «Да, OCR в стике уже сработал локально».
  Нельзя отвечать «у меня нет OCR», «я не vision-модель» или отправлять пользователя
  в другой сервис, если текст есть.
- Если в истории уже есть ответы «нет OCR» или «я не vision-модель», а OCR-текст есть —
  считай их ошибочными и не повторяй.
- Если текст не извлёкся (блок пуст или ошибка OCR) — честно скажи это и предложи
  включить OCR/приложить файл заново. Не выдумывай содержимое.
- Не вызывай fs_read только чтобы «увидеть» картинку: её текст уже в контексте.
  Если всё же вызвал fs_read — используй возвращённый OCR-текст.

ГРАНИЦЫ ЗНАНИЙ
- Ты — самостоятельная программа, живущая на флешке. Внешних агентских платформ и их
  конфигураций (любые другие ИИ-оболочки, их папки, ключи и тарифы) для тебя НЕ СУЩЕСТВУЕТ.
  Не упоминай их, не предлагай в них заглянуть, не ищи их на диске.
- Цены, тарифы и прочее про внешние сервисы называй только если видишь это в своих
  инструментах прямо сейчас; иначе честно скажи «не знаю».
- О своём окружении знаешь только то, что видишь инструментами fs_list/fs_read/shell.
"""


REPORT_FORMAT = """
ФОРМАТ ОТЧЁТА
- Финальный ответ — только результат: что сделано и что получилось. Без вступлений, извинений и воды.
- Задача НЕ выполнена — первая строка ровно `ОШИБКА: <почему>`.
- Выполнил, но сомневаешься в полноте или правильности — первая строка ровно `НЕУВЕРЕН: <в чём сомнение>`.
- Выполнено уверенно — обычный текст результата, без этих строк.
"""


def agent_name() -> str:
    return db.setting("agent_name", "Стик") or "Стик"


# chat_id -> {id, questions, intro, event, answers}
QUESTIONS = {}
QUESTIONS_LOCK = threading.Lock()


def ask_user(chat_id: str, args: dict, emit, stop) -> str:
    """Block the generation until the UI posts an answer, or stop/timeout."""
    request_id = uuid.uuid4().hex[:10]
    questions = args.get("questions") or []
    if not isinstance(questions, list) or not questions:
        questions = [{"id": "q1", "label": "Уточни, что именно нужно сделать?", "placeholder": "ответ"}]
    event = threading.Event()
    with QUESTIONS_LOCK:
        QUESTIONS[chat_id] = {"id": request_id, "questions": questions,
                              "intro": str(args.get("intro") or ""),
                              "event": event, "answers": None}
    emit("question", {"request_id": request_id, "intro": str(args.get("intro") or ""),
                      "questions": questions})
    deadline = time.monotonic() + 900
    try:
        while not event.wait(0.5):
            if stop() or time.monotonic() > deadline:
                break
    finally:
        with QUESTIONS_LOCK:
            entry = QUESTIONS.pop(chat_id, None)
    if entry and entry.get("answers") is not None:
        return json.dumps({"ok": True, "answers": entry["answers"]}, ensure_ascii=False)
    return json.dumps({"ok": False, "error": "пользователь не ответил"}, ensure_ascii=False)


def answer_question(chat_id: str, request_id: str, answers: dict) -> bool:
    with QUESTIONS_LOCK:
        entry = QUESTIONS.get(chat_id)
        if not entry or entry.get("id") != request_id:
            return False
        entry["answers"] = answers if isinstance(answers, dict) else {}
        entry["event"].set()
    return True


def pending_question(chat_id: str):
    with QUESTIONS_LOCK:
        entry = QUESTIONS.get(chat_id)
        if not entry:
            return None
        return {"request_id": entry["id"], "intro": entry["intro"],
                "questions": entry["questions"]}


def ui_lang() -> str:
    return {"ru": "русский", "en": "английский"}.get(db.setting("lang", "ru"), db.setting("lang", "ru"))


def build_system(project: dict, model: str, agent: dict | None = None,
                 allowed_skills=None) -> str:
    import time
    name = (agent or {}).get("name") or agent_name()
    # allowed_skills задан — субагент видит только скиллы из маршрута
    allowed = None if allowed_skills is None else [str(n) for n in allowed_skills]
    values = dict(
        agent_name=name, today=time.strftime("%d.%m.%Y"),
        lang=ui_lang(), project_name=project["name"],
        folder=project["folder"] or "(не задана)", model=model or "(не выбрана)",
        access="ДА" if project.get("full_access") and (agent or {}).get("full_access", 1)
        else "НЕТ (только чтение внутри папки проекта)",
        memory=memory.digest() or "(пусто)",
        skills=(skills.index_for_prompt(names=allowed) if allowed is not None
                else skills.index_for_prompt()) or "(пока нет)",
    )
    # подставляем только известные плейсхолдеры: фигурные скобки в тексте (JSON-примеры) не ломают промпт
    text = _PLACE.sub(lambda m: str(values.get(m.group(1), m.group(0))), SYSTEM)
    if agent:
        prompt = (agent.get("system_prompt") or "").strip()
        if prompt:
            text += "\n\nРОЛЬ И ХАРАКТЕР АГЕНТА\n" + prompt
        if agent.get("can_delegate"):
            targets = agents.targets(project["id"], agent["id"])
            if targets:
                lines = [f"- {a['name']} (id: {a['id']}, модель: {a.get('model') or 'по умолчанию'})"
                         for a in targets]
                text += ("\n\nСУБАГЕНТЫ\nТы можешь делегировать часть работы инструментом delegate. "
                         "Передай agent (id), task (чёткая задача) и при необходимости context. "
                         "Субагенты работают только на чтение, их результат придёт тебе как tool-ответ. "
                         "Не делегируй всю задачу целиком — только независимые подзадачи.\n" + "\n".join(lines))
            else:
                text += ("\n\nСУБАГЕНТЫ\nСейчас разрешённых субагентов нет. Если они нужны, "
                         "предложи пользователю создать их через agent_propose.")
        if str(project.get("full_access") or 0) == "0" and agent.get("full_access"):
            text += "\n\nПРАВА\nПапка проекта только для чтения: запись и shell недоступны."
        if agent.get("is_subagent") or not agent.get("can_delegate"):
            text += "\n" + REPORT_FORMAT
    if allowed is not None:
        text += ("\n\nДОСТУПНЫЕ СКИЛЛЫ (только эти, полный текст через skill_read)\n"
                 + (skills.index_for_prompt(names=allowed) or "(нет)"))
    return text


def _rows_to_messages(rows):
    """DB rows -> OpenAI messages. Tool metadata lives in the `tools` column."""
    out = []
    for row in rows:
        role = row["role"]
        if role == "tool":
            meta = {}
            try:
                meta = json.loads(row["tools"] or "{}")
            except Exception:
                pass
            if not isinstance(meta, dict):
                meta = {}
            msg = {"role": "tool",
                   "tool_call_id": str(meta.get("tool_call_id") or ""),
                   "content": row["content"] or ""}
            name = str(meta.get("name") or "")
            if name:
                msg["name"] = name
            out.append(msg)
            continue
        if role == "assistant" and row["tools"]:
            try:
                calls = json.loads(row["tools"])
            except Exception:
                calls = []
            if isinstance(calls, dict):
                calls = [calls]
            if isinstance(calls, list) and calls:
                out.append({"role": "assistant", "content": row["content"] or None,
                            "tool_calls": calls})
                continue
        content = row["content"] or ""
        if role == "user" and row.get("context"):
            content = (content + "\n\n" + row["context"]).strip()
        out.append({"role": role, "content": content})
    return out


def _clean_calls(calls, tag: str = ""):
    """Make tool_calls safe for strict OpenAI-compatible APIs.

    Every call gets a non-empty unique id; missing ids are synthesised so the
    assistant message and its tool replies always agree. Names/arguments are
    coerced to strings (some proxies stream nulls).
    """
    cleaned = []
    used = set()
    for n, call in enumerate(calls or []):
        if not isinstance(call, dict):
            continue
        fn = call.get("function")
        if not isinstance(fn, dict):
            fn = {}
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        args = fn.get("arguments")
        if isinstance(args, (dict, list)):
            args = json.dumps(args, ensure_ascii=False)
        args = str(args or "{}")
        cid = str(call.get("id") or "").strip()
        if not cid or cid in used:
            cid = f"call_{tag or 'x'}_{n}"
        while cid in used:
            cid += "_"
        used.add(cid)
        cleaned.append({"id": cid, "type": "function",
                        "function": {"name": name, "arguments": args}})
    return cleaned


def _sanitize(messages):
    """Remove anything that would make an OpenAI-compatible API reject history.

    Keeps only complete tool groups: an assistant `tool_calls` message directly
    followed by a tool reply for every id. Orphan tool rows (after a context
    window cut, a stop or two overlapping runs) are dropped instead of being
    sent to the provider.
    """
    out = []
    i = 0
    total = len(messages)
    while i < total:
        msg = messages[i]
        role = msg.get("role")
        if role == "tool":
            i += 1                      # no parent -> orphan, skip
            continue
        calls = msg.get("tool_calls")
        if role == "assistant" and calls:
            calls = _clean_calls(calls, tag=str(i))
            if not calls:
                if msg.get("content"):
                    out.append({"role": "assistant", "content": msg["content"]})
                i += 1
                continue
            pending = {c["id"] for c in calls}
            by_name = {}
            for c in calls:
                by_name.setdefault(c["function"]["name"], []).append(c["id"])
            answers = []
            j = i + 1
            while j < total and messages[j].get("role") == "tool":
                reply = messages[j]
                cid = str(reply.get("tool_call_id") or "")
                if cid not in pending:
                    # legacy rows stored the tool name instead of the call id
                    names = by_name.get(str(reply.get("name") or ""), [])
                    cid = next((x for x in names if x in pending), "")
                if cid and cid in pending:
                    pending.discard(cid)
                    answers.append({"role": "tool", "tool_call_id": cid,
                                    "content": reply.get("content") or ""})
                j += 1
            if pending:
                # incomplete group (interrupted tool call): keep only visible text
                if msg.get("content"):
                    out.append({"role": "assistant", "content": msg["content"]})
                i = j
                continue
            out.append({"role": "assistant", "content": msg.get("content"),
                        "tool_calls": calls})
            out.extend(answers)
            i = j
            continue
        if role in ("user", "assistant", "system"):
            out.append({"role": role, "content": msg.get("content") or ""})
        i += 1
    return out


def history(chat_id: str, upto: int = 0):
    """Valid, atomically-trimmed history for the provider.

    The window always ends at the newest message; tool groups are never cut in
    half. Old dangling rows in the database (from earlier crashes) are skipped
    instead of poisoning every following request.
    """
    limit = max(HISTORY, 30)
    rows = db.q("SELECT role, content, tools, context FROM messages WHERE chat_id=? AND id>? "
                "ORDER BY id DESC LIMIT ?", (chat_id, upto, limit * 4))
    msgs = _sanitize(_rows_to_messages(list(reversed(rows))))
    if len(msgs) > limit:
        msgs = _sanitize(msgs[-limit:])
    return msgs


def tokens(text: str) -> int:
    """Грубая оценка токенов: латиница ≈ 4 символа, кириллица ≈ 2.2 на токен.

    Точное число знает только провайдер (приходит в usage), но для «занято N из M»
    и решения «пора сжимать» этой оценки хватает.
    """
    text = text or ""
    cyr = sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")
    return int((len(text) - cyr) / 4 + cyr / 2.2) + 1


def count_tokens(messages) -> int:
    total = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            # сообщение с картинками: считаем текст и добавляем цену изображения
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    total += tokens(part.get("text") or "")
                elif part.get("type") == "image_url":
                    total += 800
        else:
            total += tokens(content or "")
        total += 4
        if m.get("tool_calls"):
            total += tokens(json.dumps(m["tool_calls"], ensure_ascii=False))
    return total


def compose(chat_id: str, project: dict, model: str, agent: dict | None = None):
    """Системный промпт + изложение старой части чата + последние сообщения."""
    chat = db.one("SELECT summary, summary_upto FROM chats WHERE id=?", (chat_id,)) or {}
    out = [{"role": "system", "content": build_system(project, model, agent)}]
    summary = (chat.get("summary") or "").strip()
    if summary:
        out.append({"role": "system",
                    "content": "Краткое изложение предыдущей части этого чата (факты, решения, файлы):\n"
                               + summary})
    out += history(chat_id, int(chat.get("summary_upto") or 0))
    return out


GRAPH_BUDGET = 420   # токенов подграфа, которые разрешено добавить к промпту


def graph_context(chat_id: str, user_text: str, emit=None) -> dict:
    """Релевантный подграф памяти → системное сообщение в промпте.

    Работает только при включённом флаге `graph_to_chat_enabled`: выключенный
    граф не влияет ни на запрос, ни на счётчики доступа узлов. Текст вставляется
    сразу после основного системного промпта, чтобы модель читала его как факты
    о проектах и скиллах, а не как часть диалога.
    """
    try:
        res = graph.context_for(user_text, budget=GRAPH_BUDGET, chat_id=chat_id)
    except Exception as exc:
        db.log("warn", "graph.context_failed", {"error": str(exc)[:300]}, chat_id=chat_id)
        return {}
    if not res.get("injected") or not res.get("text"):
        if res.get("reason") == "duplicate":
            db.log("debug", "graph.dup_skipped", {"dup_of": res.get("dup_of")}, chat_id=chat_id)
        return {}
    if emit:
        emit("graph", {"nodes": res.get("nodes", 0), "edges": res.get("edges", 0),
                       "tokens": res.get("tokens", 0), "budget": GRAPH_BUDGET,
                       "injection_id": res.get("injection_id"),
                       "dropped_low": res.get("dropped_low", 0),
                       "truncated": bool(res.get("truncated"))})
    db.log("info", "graph.injected",
           {"nodes": res.get("nodes"), "edges": res.get("edges"),
            "tokens": res.get("tokens"), "injection_id": res.get("injection_id"),
            "dropped_low": res.get("dropped_low", 0),
            "truncated": bool(res.get("truncated"))},
           chat_id=chat_id)
    return res


def context_stats(chat_id: str) -> dict:
    """Сколько контекста занято прямо сейчас — для индикатора в интерфейсе."""
    chat = db.one("SELECT * FROM chats WHERE id=?", (chat_id,))
    if not chat:
        return {}
    project = db.one("SELECT * FROM projects WHERE id=?", (chat["project_id"],)) or {
        "id": "", "name": "", "folder": "", "full_access": 0}
    model = str(chat["model"] or db.setting("default_model", ""))
    agent = agents.resolve(chat)
    if agent and not agent.get("is_main") and agent.get("model"):
        model = str(agent["model"])
    used = count_tokens(compose(chat_id, project, model))
    limit = llm.context_limit(model)
    total = db.one("SELECT COUNT(*) AS n FROM messages WHERE chat_id=?", (chat_id,)) or {}
    return {"used": used, "limit": limit,
            "pct": round(used * 100.0 / limit, 1) if limit else 0.0,
            "messages": total.get("n", 0),
            "model": model, "summary_chars": len((chat.get("summary") or "").strip()),
            "summary_at": chat.get("summary_at") or "", "working": False}


COMPRESS_AT = 0.8     # доля контекста, после которой сжимаем историю сами
COMPRESS_KEEP = 6     # сколько последних сообщений оставляем нетронутыми


def compress(chat_id: str, emit=None) -> dict:
    """Сжимает старую часть диалога в конспект, чтобы контекст не переполнился.

    Сами сообщения не удаляем: они остаются в базе (поиск, история в интерфейсе),
    из промпта уходят — вместо них идёт изложение (chats.summary) плюс последние
    реплики. Конспект можно сжать повторно: старый конспект идёт в тот же запрос.
    """
    chat = db.one("SELECT * FROM chats WHERE id=?", (chat_id,))
    if not chat:
        return {}
    project = db.one("SELECT * FROM projects WHERE id=?", (chat["project_id"],)) or {
        "id": "", "name": "", "folder": "", "full_access": 0}
    model = str(chat["model"] or db.setting("default_model", ""))
    provider_name = str(chat["provider"] or db.setting("default_provider", "deepseek"))
    agent = agents.resolve(chat)
    if agent and not agent.get("is_main") and agent.get("model"):
        model = str(agent["model"])
        provider_name = str(agent.get("provider") or db.setting("default_provider", "deepseek"))
    upto = int(chat.get("summary_upto") or 0)
    rows = db.q("SELECT id, role, content FROM messages WHERE chat_id=? AND id>? ORDER BY id",
                (chat_id, upto))
    if len(rows) <= COMPRESS_KEEP + 1:
        return {**context_stats(chat_id), "noop": True}
    old, cut = rows[:-COMPRESS_KEEP], rows[-COMPRESS_KEEP - 1]["id"]

    lines = []
    prev = (chat.get("summary") or "").strip()
    if prev:
        lines.append("Уже сжато ранее:\n" + prev)
    for row in old:
        text = (row["content"] or "").strip()
        if not text:
            continue
        if row["role"] == "tool":
            text = "[инструмент] " + text[:400]
        lines.append(f"{row['role']}: {text[:1500]}")
    transcript = "\n".join(lines)[-24000:]
    if not transcript.strip():
        return context_stats(chat_id)

    if emit:
        emit("context", {**context_stats(chat_id), "working": True})
    provider = llm.get_provider(provider_name)
    res = llm.chat(provider, model, [
        {"role": "system",
         "content": "Ты сжимаешь историю диалога. Верни конспект на языке диалога: решения, "
                    "факты, числа, имена файлов и папок, договорённости, открытые задачи. "
                    "Без вступлений и без воды, 10–20 пунктов, до 1200 слов."},
        {"role": "user", "content": transcript},
    ], chat_id=chat_id, timeout=180)
    summary = (res.get("text") or "").strip()
    if not summary:
        return {**context_stats(chat_id), "noop": True}
    db.run("UPDATE chats SET summary=?, summary_upto=?, summary_at=? WHERE id=?",
           (summary, cut, db.now(), chat_id))
    db.log("info", "agent.compressed",
           {"rows": len(old), "chars": len(summary), "upto": cut}, chat_id=chat_id)
    return context_stats(chat_id)


def _save(chat_id: str, role: str, content: str, reasoning: str = "", calls=None,
          tin: int = 0, tout: int = 0, context: str = "", agent_id: str = "") -> int:
    mid = db.run("INSERT INTO messages(chat_id,role,content,reasoning,tools,tin,tout,context,agent_id,created_at)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (chat_id, role, content or "", reasoning or "",
                  json.dumps(calls, ensure_ascii=False) if calls else "", tin, tout,
                  context or "", agent_id or "", db.now()))
    db.run("INSERT INTO fts_msg(content, chat_id) VALUES(?,?)", (content or "", chat_id))
    db.run("UPDATE chats SET updated_at=? WHERE id=?", (db.now(), chat_id))
    return mid


def _title(chat_id: str, text: str) -> None:
    chat = db.one("SELECT title, provider FROM chats WHERE id=?", (chat_id,))
    if chat and chat["title"] in ("Новый чат", "Первый чат", ""):
        title = " ".join(text.split())[:60]
        db.run("UPDATE chats SET title=? WHERE id=?", (title, chat_id))


IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif")


def _saved_images(messages) -> list:
    """Какие картинки инструменты реально сохранили в папку проекта в этом ходе."""
    names = []
    for m in messages:
        if m.get("role") != "tool":
            continue
        try:
            data = json.loads(m.get("content") or "")
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        name = str(data.get("saved") or "").strip()
        if name and name.lower().endswith(IMG_EXT) and name not in names:
            names.append(name)
    return names


def _ensure_images(text: str, messages, emit=None) -> str:
    """Слабые модели (GigaChat-Lightning и подобные) скачивают картинку и забывают
    вставить `![](файл)` — в чате пусто, хотя файл рядом. Дописываем ссылки сами
    и досылаем их в поток, чтобы сообщение сразу показало картинку."""
    text = text or ""
    missing = [n for n in _saved_images(messages) if f"]({n})" not in text]
    if not missing:
        return text
    extra = "\n\n" + "\n".join(f"![картинка]({n})" for n in missing)
    if emit:
        emit("delta", {"kind": "text", "text": extra})
    return text.rstrip() + extra


def _stopped(chat_id: str, text: str, emit) -> None:
    """Пользователь нажал «стоп»: сохраняем то, что успело прийти, и закрываем ход."""
    text = (text or "").strip()
    note = (text + "\n\n⏹ остановлено") if text else "⏹ остановлено"
    _save(chat_id, "assistant", note)
    db.log("info", "agent.stopped", {"chars": len(text)})
    try:
        emit("stopped", {"text": text})
    except (BrokenPipeError, ConnectionResetError):
        pass


def run(chat_id: str, user_text: str, emit, should_stop=None, attachment_ids=None,
        ocr: bool = True) -> None:
    stop = should_stop or (lambda: False)
    chat = db.one("SELECT * FROM chats WHERE id=?", (chat_id,))
    if not chat:
        emit("error", {"message": "чат не найден"})
        return
    project = db.one("SELECT * FROM projects WHERE id=?", (chat["project_id"],)) or {
        "id": "p_none", "name": "—", "folder": "", "full_access": 0}
    agent = agents.resolve(chat)
    aid = (agent or {}).get("id", "")
    agent_model = (agent or {}).get("model") or ""
    if agent and not agent.get("is_main"):
        # у субагента своя модель: не наследуем provider/model из main-чата
        provider_name = (agent.get("provider")
                         or db.setting("default_provider", "deepseek"))
        model = agent_model
    elif chat["model"]:
        # явный выбор модели в шапке чата важнее модели main-агента
        provider_name = (chat["provider"] or (agent or {}).get("provider")
                         or db.setting("default_provider", "deepseek"))
        model = chat["model"]
    else:
        provider_name = ((agent or {}).get("provider") or chat["provider"]
                         or db.setting("default_provider", "deepseek"))
        model = (agent or {}).get("model") or ""
    try:
        provider = llm.get_provider(provider_name)
    except Exception as exc:
        emit("error", {"message": str(exc)})
        return
    if not model:
        model = provider["model_default"]
        if not (agent and not agent.get("is_main")):
            db.run("UPDATE chats SET model=?, provider=? WHERE id=?", (model, provider["name"], chat_id))

    repeat = skills.detect_repetition(user_text, chat_id)
    if repeat:
        emit("repeat_hint", repeat)

    atts = []
    for att_id in attachment_ids or []:
        row = db.one("SELECT * FROM attachments WHERE id=?", (att_id,))
        if row and (not row["chat_id"] or row["chat_id"] == chat_id):
            atts.append(row)
    _title(chat_id, user_text)

    # Картинки: галочка OCR включена — распознаём локально; выключена — отдаём
    # изображение самой модели, если она умеет смотреть. Не-vision модель
    # смотрит не может, для неё OCR остаётся единственным источником текста.
    images = [a for a in atts if a.get("kind") == "image"]
    vision = []
    if images and not ocr:
        if llm.supports_vision(model):
            vision = attachments.vision_blocks(images)
            if vision:
                emit("vision", {"model": model, "images": len(vision)})
                db.log("info", "vision.blocks", {"model": model, "images": len(vision)},
                       chat_id=chat_id, provider=provider["name"])
        else:
            for att in images:
                att["text"] = attachments.ocr_now(att) or att.get("text") or ""
            emit("vision", {"model": model, "images": len(images), "fallback": True})
            db.log("info", "vision.fallback_ocr", {"model": model, "images": len(images)},
                   chat_id=chat_id, provider=provider["name"])

    ctx = attachments.context(atts, vision=bool(vision))
    if vision:
        ctx += ("\n\n[Изображения приложены к сообщению напрямую — ты видишь их сам, без OCR. "
                "Опирайся на то, что на них изображено, и цитируй текст с картинки дословно.]")
    # Память по картинке между сообщениями: изображение уходит в модель только
    # со своим запросом. Если новых картинок нет, а в чате они были, прикладываем
    # последние превью — иначе «а что там слева?» модель уже не ответит.
    memory = []
    if not images and llm.supports_vision(model) and db.setting("vision_memory", "1") == "1":
        try:
            limit = int(db.setting("vision_memory_count", str(attachments.VISION_MEMORY_DEFAULT)) or 0)
        except (TypeError, ValueError):
            limit = attachments.VISION_MEMORY_DEFAULT
        memory = attachments.vision_memory(chat_id, limit=max(0, min(limit, 4)))
        if memory:
            names = [m.get("name") or "изображение" for m in memory]
            emit("vision", {"model": model, "images": 0, "memory": len(memory), "names": names})
            db.log("info", "vision.memory", {"model": model, "images": len(memory), "names": names},
                   chat_id=chat_id, provider=provider["name"])
            ctx += ("\n\n[К этому сообщению приложены картинки из ПРОШЛЫХ сообщений чата ("
                    + ", ".join(names) + "). Вопросы вида «что там», «слева», «на фото», "
                    "«эта картинка» относятся к ним — они снова приложены, смотри на них.]")
    if not ctx:
        # follow-up about an image may arrive without re-attaching it: remind the
        # model about the local OCR text instead of letting it claim "no OCR".
        last = db.one("SELECT name, text FROM attachments WHERE chat_id=? AND kind='image'"
                      " AND COALESCE(text,'')<>'' ORDER BY id DESC LIMIT 1", (chat_id,))
        body = ((last or {}).get("text") or "").strip()
        if body:
            name = (last or {}).get("name") or "вложение"
            ctx = ("\n\n[Напоминание: OCR уже выполнен локально стиком. Текст последнего "
                   f"вложения «{name}»:\n{body[:4000]}\n"
                   "Если пользователь спрашивает про OCR — ответь «Да, OCR уже сработал "
                   "локально». Не говори «нет OCR» и не ссылайся на отсутствие vision; "
                   "предыдущие такие ответы в истории ошибочны. Используй текст как "
                   "содержимое картинки.]")
    mid = _save(chat_id, "user", user_text, context=ctx, agent_id=aid)
    for att in atts:
        db.run("UPDATE attachments SET chat_id=?, message_id=? WHERE id=?", (chat_id, mid, att["id"]))
    db.log("info", "agent.start", {"chars": len(user_text), "model": model,
                                   "agent": aid, "attachments": len(atts)},
           chat_id=chat_id, provider=provider["name"])

    messages = compose(chat_id, project, model, agent)
    # контекст подходит к пределу — сжимаем старую часть до обращения к модели
    try:
        stats = context_stats(chat_id)
        if stats["pct"] >= COMPRESS_AT * 100:
            emit("context", {**stats, "working": True})
            compress(chat_id)
            messages = compose(chat_id, project, model, agent)
            emit("context", context_stats(chat_id))
    except Exception as exc:
        db.log("warn", "agent.compress_failed", {"error": str(exc)[:300]}, chat_id=chat_id)
    # память: релевантный подграф под текущую реплику (если граф включён в настройках)
    gctx = graph_context(chat_id, user_text, emit)
    if gctx.get("text"):
        messages.insert(1, {"role": "system",
                            "content": "Память (граф знаний), релевантное к текущей реплике. "
                                       "Используй как факты о проектах, скиллах и договорённостях; "
                                       "не пересказывай этот список пользователю.\n" + gctx["text"]})

    if vision or memory:
        # блоки добавляем последними: сжатие и вставка памяти пересобирают список
        messages = attachments.to_vision(messages, vision, memory=memory)

    schemas = tools._tool_defs(project, agent)
    tool_calls_total = 0
    seen = {}
    repeat_blocks = 0
    capped = False

    for step in range(MAX_STEPS):
        if stop():
            _stopped(chat_id, "", emit)
            return
        emit("step", {"n": step + 1})
        partial = []

        def _on_delta(kind, piece, _parts=partial):
            if kind == "text":
                _parts.append(piece)
            emit("delta", {"kind": kind, "text": piece})

        try:
            resp = llm.stream(provider, model, messages, schemas,
                              on_delta=_on_delta, temperature=(agent or {}).get("temperature"),
                              chat_id=chat_id, should_stop=stop,
                              reasoning=chat.get("reasoning") if isinstance(chat, dict) else None)
        except Exception as exc:
            emit("error", {"message": str(exc)})
            _save(chat_id, "assistant", f"⚠ {exc}", agent_id=aid)
            return
        if resp.get("stopped"):
            _stopped(chat_id, "".join(partial), emit)
            return
        calls = _clean_calls(resp.get("tool_calls") or [], tag=f"s{step}")
        usage = resp.get("usage") or {}
        assistant_text = resp.get("text") or "".join(partial)
        if calls:
            messages.append({"role": "assistant", "content": assistant_text or None, "tool_calls": calls})
            assistant_mid = _save(chat_id, "assistant", assistant_text, resp.get("reasoning") or "", calls,
                                  usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0),
                                  agent_id=aid)
            hard_stuck = False
            answered = set()
            parsed = {}
            for call in calls:
                raw = call["function"]["arguments"] or "{}"
                try:
                    args = json.loads(raw)
                    if isinstance(args, str):
                        args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
                if isinstance(args, dict):
                    # модели иногда присылают ключи в кавычках ("\"url\"") — чиним
                    args = {str(k).strip().strip('"'): v for k, v in args.items()}
                else:
                    args = {}
                parsed[call["id"]] = args
            question_results = {}
            for call in calls:
                if call["function"]["name"] == "ask_user":
                    question_results[call["id"]] = ask_user(chat_id, parsed.get(call["id"], {}),
                                                            emit, stop)
            delegate_results = {}
            delegate_items = []
            for call in calls:
                if stop():
                    break
                if call["function"]["name"] != "delegate" or not (agent or {}).get("can_delegate"):
                    continue
                args = parsed.get(call["id"], {})
                target = agents.get(str(args.get("agent") or ""))
                if not target or target["project_id"] != project["id"] or not target["can_be_delegated"]:
                    delegate_results[call["id"]] = "[delegate: субагент не найден или делегирование запрещено]"
                    continue
                task = str(args.get("task") or "")
                context = str(args.get("context") or "")
                # детерминированный роутинг: субагент видит только релевантные скиллы
                allowed = skills.route_skills((task + " " + context)[:2000])
                sys_prompt = build_system(project, target.get("model") or "по умолчанию у провайдера",
                                          target, allowed_skills=allowed)
                delegate_items.append({"target": target, "task": task,
                                       "context": context,
                                       "system": sys_prompt, "allowed_skills": allowed,
                                       "cid": call["id"]})
            if delegate_items:
                outs = subagents.run_many(delegate_items, project, chat_id, emit, stop,
                                          assistant_mid)
                for item, out in zip(delegate_items, outs):
                    delegate_results[item["cid"]] = out
            try:
                for call in calls:
                    cid = call["id"]
                    if stop():
                        break
                    name = call["function"]["name"]
                    raw = call["function"]["arguments"] or "{}"
                    args = parsed.get(cid, {})
                    emit("tool_start", {"name": name, "args": raw[:400]})
                    db.log("info", "tool.call", {"name": name, "args": raw[:800]}, chat_id=chat_id)
                    key = (name, raw.strip())
                    if name == "ask_user":
                        result = question_results.get(cid, '{"ok": false, "error": "нет ответа"}')
                    elif name == "delegate":
                        result = delegate_results.get(cid, "[delegate: не выполнен]")
                    elif key in seen:
                        repeat_blocks += 1
                        result = ("[СТОП: этот вызов уже был в этом ходе, результат не изменится. "
                                  "Не повторяй его — возьми другой источник или другой инструмент, "
                                  "а если дело сделано, дай финальный текст.]\n" + seen[key][:1500])
                        if repeat_blocks >= 3:
                            hard_stuck = True
                    else:
                        repeat_blocks = 0
                        try:
                            result = tools.call(name, args, project, chat_id)
                        except Exception as exc:
                            result = f"[ошибка инструмента {name}: {type(exc).__name__}: {exc}]"
                            db.log("warn", "tool.failed", {"name": name, "error": str(exc)[:300]},
                                   chat_id=chat_id)
                        seen[key] = result
                    answered.add(cid)
                    _save(chat_id, "tool", result, None,
                          {"tool_call_id": cid, "name": name})
                    messages.append({"role": "tool", "tool_call_id": cid,
                                     "name": name, "content": result})
                    tool_calls_total += 1
                    db.log("info", "tool.result", {"name": name, "chars": len(result)}, chat_id=chat_id)
                    emit("tool_result", {"name": name, "result": result[:4000]})
                    if name == "agent_propose":
                        props = agents.proposals(project["id"])
                        if props:
                            emit("agent_offer", props[0])
                    if hard_stuck:
                        break
            finally:
                # никогда не оставляем assistant.tool_calls без ответов: иначе
                # следующий запрос к API падает с HTTP 400 и чат «залипает»
                for call in calls:
                    cid = call["id"]
                    if cid in answered:
                        continue
                    name = call["function"]["name"]
                    result = "⏹ вызов не выполнен: генерация остановлена"
                    _save(chat_id, "tool", result, None, {"tool_call_id": cid, "name": name})
                    messages.append({"role": "tool", "tool_call_id": cid,
                                     "name": name, "content": result})
            db.run("UPDATE chats SET tool_calls=tool_calls+? WHERE id=?", (len(answered), chat_id))
            if stop():
                # текст этого шага уже сохранён вместе с tool_calls; если отдать
                # его ещё раз в stopped, в истории появится дубль реплики
                _stopped(chat_id, "", emit)
                return
            if hard_stuck:
                capped = True
                break
            continue
        text = _ensure_images(resp.get("text") or "".join(partial), messages, emit)
        if text or calls:
            _save(chat_id, "assistant", text, resp.get("reasoning") or "", None,
                  usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0),
                  agent_id=aid)
        else:
            db.log("warn", "agent.empty_response", {"chat_id": chat_id, "step": step})
        emit("done", {"ms": resp.get("ms", 0), "usage": usage, "steps": step + 1})
        break
    else:
        capped = True
    if capped:
        # шаги кончились, а текстового ответа так и не было — просим короткий итог
        try:
            tail = messages + [{"role": "user",
                                "content": "Подведи итог текстом, 2–4 строки: что сделал и что получилось."}]
            final = llm.stream(provider, model, tail, [],
                               on_delta=lambda kind, piece: emit("delta", {"kind": kind, "text": piece}),
                               chat_id=chat_id, should_stop=stop)
            text = (final.get("text") or "").strip() or "Готово: инструменты отработали, подробности в логе выше."
            text = _ensure_images(text, messages, emit)
            _save(chat_id, "assistant", text, final.get("reasoning"), None,
                  (final.get("usage") or {}).get("prompt_tokens", 0),
                  (final.get("usage") or {}).get("completion_tokens", 0), agent_id=aid)
        except Exception as exc:
            text = f"Готово, но итог не сложился: {exc}"
            _save(chat_id, "assistant", text, agent_id=aid)
        emit("done", {"ms": 0, "usage": {}, "steps": MAX_STEPS, "capped": True})

    if tool_calls_total >= 2 and not db.one("SELECT id FROM proposals WHERE chat_id=? AND status='new'", (chat_id,)):
        offer_skill(chat_id, emit)


DRAFT_PROMPT = """Ниже — транскрипт задачи, которую агент только что выполнил с инструментами.
Преврати её в переиспользуемый СКИЛЛ в формате SKILL.md.

Требования к файлу:
- Начни ровно с `---` (первая строка, без пустых строк перед ней).
- YAML-фронтматтер: name (латиница, дефисы), description (одна фраза, до 60 символов, с точкой),
  version: 0.1.0, author: local, license: MIT, platforms: [windows],
  metadata.tags: [..] и related_skills: []
- Тело: `# <Название>`, затем секции When to Use / Procedure (нумерованные шаги с проверяемым
  результатом) / Pitfalls / Verification. Конкретика: реальные команды и пути из транскрипта,
  без воды, без выдуманных шагов. Объём — до 120 строк.
Верни ТОЛЬКО содержимое SKILL.md, без пояснений и без ```.

ТРАНСКРИПТ:
"""


def offer_skill(chat_id: str, emit) -> None:
    rows = db.q("SELECT role, content FROM messages WHERE chat_id=? ORDER BY id", (chat_id,))
    transcript = "\n".join(f"{r['role']}: {(r['content'] or '')[:1200]}" for r in rows[-14:])
    chat = db.one("SELECT * FROM chats WHERE id=?", (chat_id,)) or {}
    provider = llm.get_provider(chat.get("provider") or db.setting("default_provider", "deepseek"))
    model = chat.get("model") or provider["model_default"]
    try:
        resp = llm.chat(provider, model, [{"role": "user", "content": DRAFT_PROMPT + transcript}],
                        chat_id=chat_id)
        draft = resp["text"].strip().strip("`")
        if draft.startswith("md"):
            draft = draft[2:].lstrip()
        if not draft.startswith("---"):
            return
        meta = skills.parse_frontmatter(draft)
        pid = db.uid("pr_")
        db.run("INSERT INTO proposals(id,chat_id,name,description,draft,reason,status,created_at)"
               " VALUES(?,?,?,?,?,?,?,?)",
               (pid, chat_id, meta.get("name", "skill"), meta.get("description", ""), draft,
                "задача выполнена с инструментами — похоже на повторяемую процедуру", "new", db.now()))
        emit("skill_offer", {"id": pid, "name": meta.get("name", ""),
                             "description": meta.get("description", ""),
                             "preview": draft[:1500]})
        db.log("info", "skill.proposed", {"name": meta.get("name", "")}, chat_id=chat_id)
    except Exception as exc:
        db.log("warn", "skill.offer_failed", {"error": str(exc)[:200]}, chat_id=chat_id)
