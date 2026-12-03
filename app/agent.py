"""The agent loop: history -> streaming model -> tools -> repeat, plus skill capture."""
import json
import re

import db
import llm
import memory
import skills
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

КАРТИНКИ В ЧАТЕ
- Показать картинку — одна строка markdown: ![короткое описание](имя_файла.jpg),
  путь относительно папки проекта. Интерфейс отрендерит её в сообщении.
- Скачал картинку — сразу покажи её так, не рассказывай, что «не можешь».
- Качать файл — только в файл: `fetch_url {"url": "...", "save": "имя.jpg"}` или
  `curl -L -o имя.jpg URL`. Никогда не печатай бинарные данные в чат.
- Не скачалось (таймаут, 403, 5xx) — виноват источник, а не ты: возьми ДРУГОЙ адрес,
  не повторяй тот же вызов. Проверенная картинка:
  https://upload.wikimedia.org/wikipedia/commons/3/3a/Cat03.jpg
- Файл уже лежит в папке проекта — не ищи его в интернете заново, сразу вставляй ![..](имя).

ГРАНИЦЫ ЗНАНИЙ
- Ты — самостоятельная программа, живущая на флешке. Внешних агентских платформ и их
  конфигураций (любые другие ИИ-оболочки, их папки, ключи и тарифы) для тебя НЕ СУЩЕСТВУЕТ.
  Не упоминай их, не предлагай в них заглянуть, не ищи их на диске.
- Цены, тарифы и прочее про внешние сервисы называй только если видишь это в своих
  инструментах прямо сейчас; иначе честно скажи «не знаю».
- О своём окружении знаешь только то, что видишь инструментами fs_list/fs_read/shell.
"""


def agent_name() -> str:
    return db.setting("agent_name", "Стик") or "Стик"


def ui_lang() -> str:
    return {"ru": "русский", "en": "английский"}.get(db.setting("lang", "ru"), db.setting("lang", "ru"))


def build_system(project: dict, model: str) -> str:
    import time
    values = dict(
        agent_name=agent_name(), today=time.strftime("%d.%m.%Y"),
        lang=ui_lang(), project_name=project["name"],
        folder=project["folder"] or "(не задана)", model=model or "(не выбрана)",
        access="ДА" if project.get("full_access") else "НЕТ (только чтение внутри папки проекта)",
        memory=memory.digest() or "(пусто)",
        skills=skills.index_for_prompt() or "(пока нет)",
    )
    # подставляем только известные плейсхолдеры: фигурные скобки в тексте (JSON-примеры) не ломают промпт
    return _PLACE.sub(lambda m: str(values.get(m.group(1), m.group(0))), SYSTEM)


def history(chat_id: str, upto: int = 0):
    rows = db.q("SELECT role, content, tools FROM messages WHERE chat_id=? AND id>? ORDER BY id DESC LIMIT ?",
                (chat_id, upto, HISTORY))
    out = []
    for row in reversed(rows):
        if row["role"] == "tool":
            meta = {}
            try:
                meta = json.loads(row["tools"] or "{}")
            except Exception:
                pass
            out.append({"role": "tool", "tool_call_id": meta.get("tool_call_id") or "call",
                        "content": row["content"] or ""})
            continue
        if row["role"] == "assistant" and row["tools"]:
            try:
                calls = json.loads(row["tools"])
            except Exception:
                calls = []
            if calls:
                out.append({"role": "assistant", "content": row["content"] or None,
                            "tool_calls": calls})
                continue
        out.append({"role": row["role"], "content": row["content"] or ""})

    # drop dangling tool_calls (interrupted run / older rows) so the API never sees them
    i = 0
    while i < len(out):
        msg = out[i]
        if msg.get("tool_calls"):
            ids = {c.get("id") for c in msg["tool_calls"]}
            j, have = i + 1, set()
            while j < len(out) and out[j]["role"] == "tool":
                have.add(out[j].get("tool_call_id"))
                j += 1
            if not ids <= have:
                msg.pop("tool_calls", None)
                if not msg.get("content"):
                    out.pop(i)
                    continue
        i += 1
    return out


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
        total += tokens(m.get("content") or "") + 4
        if m.get("tool_calls"):
            total += tokens(json.dumps(m["tool_calls"], ensure_ascii=False))
    return total


def compose(chat_id: str, project: dict, model: str):
    """Системный промпт + изложение старой части чата + последние сообщения."""
    chat = db.one("SELECT summary, summary_upto FROM chats WHERE id=?", (chat_id,)) or {}
    out = [{"role": "system", "content": build_system(project, model)}]
    summary = (chat.get("summary") or "").strip()
    if summary:
        out.append({"role": "system",
                    "content": "Краткое изложение предыдущей части этого чата (факты, решения, файлы):\n"
                               + summary})
    out += history(chat_id, int(chat.get("summary_upto") or 0))
    return out


def context_stats(chat_id: str) -> dict:
    """Сколько контекста занято прямо сейчас — для индикатора в интерфейсе."""
    chat = db.one("SELECT * FROM chats WHERE id=?", (chat_id,))
    if not chat:
        return {}
    project = db.one("SELECT * FROM projects WHERE id=?", (chat["project_id"],)) or {
        "id": "", "name": "", "folder": "", "full_access": 0}
    model = str(chat["model"] or db.setting("default_model", ""))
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
          tin: int = 0, tout: int = 0) -> int:
    mid = db.run("INSERT INTO messages(chat_id,role,content,reasoning,tools,tin,tout,created_at)"
                 " VALUES(?,?,?,?,?,?,?,?)",
                 (chat_id, role, content or "", reasoning or "",
                  json.dumps(calls, ensure_ascii=False) if calls else "", tin, tout, db.now()))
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


def run(chat_id: str, user_text: str, emit, should_stop=None) -> None:
    stop = should_stop or (lambda: False)
    chat = db.one("SELECT * FROM chats WHERE id=?", (chat_id,))
    if not chat:
        emit("error", {"message": "чат не найден"})
        return
    project = db.one("SELECT * FROM projects WHERE id=?", (chat["project_id"],)) or {
        "id": "p_none", "name": "—", "folder": "", "full_access": 0}
    provider_name = chat["provider"] or db.setting("default_provider", "deepseek")
    model = chat["model"] or ""
    try:
        provider = llm.get_provider(provider_name)
    except Exception as exc:
        emit("error", {"message": str(exc)})
        return
    if not model:
        model = provider["model_default"]
        db.run("UPDATE chats SET model=?, provider=? WHERE id=?", (model, provider["name"], chat_id))

    repeat = skills.detect_repetition(user_text, chat_id)
    if repeat:
        emit("repeat_hint", repeat)

    _title(chat_id, user_text)
    _save(chat_id, "user", user_text)
    db.log("info", "agent.start", {"chars": len(user_text), "model": model},
           chat_id=chat_id, provider=provider["name"])

    messages = compose(chat_id, project, model)
    # контекст подходит к пределу — сжимаем старую часть до обращения к модели
    try:
        stats = context_stats(chat_id)
        if stats["pct"] >= COMPRESS_AT * 100:
            emit("context", {**stats, "working": True})
            compress(chat_id)
            messages = compose(chat_id, project, model)
            emit("context", context_stats(chat_id))
    except Exception as exc:
        db.log("warn", "agent.compress_failed", {"error": str(exc)[:300]}, chat_id=chat_id)
    schemas = tools._tool_defs(project)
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
                              on_delta=_on_delta,
                              chat_id=chat_id, should_stop=stop)
        except Exception as exc:
            emit("error", {"message": str(exc)})
            _save(chat_id, "assistant", f"⚠ {exc}")
            return
        if resp.get("stopped"):
            _stopped(chat_id, "".join(partial), emit)
            return
        calls = resp["tool_calls"]
        usage = resp.get("usage") or {}
        if calls:
            messages.append({"role": "assistant", "content": resp["text"] or None, "tool_calls": calls})
            _save(chat_id, "assistant", resp["text"], resp["reasoning"], calls,
                  usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
            hard_stuck = False
            for call in calls:
                if stop():
                    _stopped(chat_id, "".join(partial), emit)
                    return
                name = call["function"]["name"]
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
                emit("tool_start", {"name": name, "args": raw[:400]})
                db.log("info", "tool.call", {"name": name, "args": raw[:800]}, chat_id=chat_id)
                key = (name, raw.strip())
                if key in seen:
                    repeat_blocks += 1
                    result = ("[СТОП: этот вызов уже был в этом ходе, результат не изменится. "
                              "Не повторяй его — возьми другой источник или другой инструмент, "
                              "а если дело сделано, дай финальный текст.]\n" + seen[key][:1500])
                    if repeat_blocks >= 3:
                        hard_stuck = True
                else:
                    repeat_blocks = 0
                    result = tools.call(name, args, project, chat_id)
                    seen[key] = result
                _save(chat_id, "tool", result, None,
                      {"tool_call_id": call.get("id") or name, "name": name})
                tool_calls_total += 1
                db.log("info", "tool.result", {"name": name, "chars": len(result)}, chat_id=chat_id)
                emit("tool_result", {"name": name, "result": result[:4000]})
                messages.append({"role": "tool", "tool_call_id": call.get("id") or name,
                                 "name": name, "content": result})
            db.run("UPDATE chats SET tool_calls=tool_calls+? WHERE id=?", (len(calls), chat_id))
            if hard_stuck:
                capped = True
                break
            continue
        text = _ensure_images(resp["text"], messages, emit)
        _save(chat_id, "assistant", text, resp["reasoning"], None,
              usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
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
                  (final.get("usage") or {}).get("completion_tokens", 0))
        except Exception as exc:
            text = f"Готово, но итог не сложился: {exc}"
            _save(chat_id, "assistant", text)
        emit("done", {"ms": 0, "usage": {}, "steps": MAX_STEPS, "capped": True})

    if tool_calls_total >= 2 and not db.one("SELECT id FROM proposals WHERE chat_id=? AND status='new'", (chat_id,)):
        offer_skill(chat_id, emit)


DRAFT_PROMPT = """Ниже — транскрипт задачи, которую агент только что выполнил с инструментами.
Преврати её в переиспользуемый СКИЛЛ в формате Hermes SKILL.md.

Требования к файлу:
- Начни ровно с `---` (первая строка, без пустых строк перед ней).
- YAML-фронтматтер: name (латиница, дефисы), description (одна фраза, до 60 символов, с точкой),
  version: 0.1.0, author: local, license: MIT, platforms: [windows],
  metadata.hermes.tags: [..] и related_skills: []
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
