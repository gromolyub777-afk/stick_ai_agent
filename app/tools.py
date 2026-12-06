"""Agent tools: filesystem, shell, http, sql, memory, skills."""
import json
import os
import re
import ssl
import subprocess
import urllib.request
from pathlib import Path

import agents
import db
import deny
import llm
import memory
import skills
import websearch

MAX_OUT = 20000
MAX_BYTES = 25 * 1024 * 1024
IS_WIN = os.name == "nt"

SCHEMAS = [
    {"type": "function", "function": {
        "name": "fs_list", "description": "Список файлов и папок по пути внутри папки проекта.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "default": "."}}}},
    },
    {"type": "function", "function": {
        "name": "fs_read", "description": "Прочитать текстовый файл (первые 20k символов). Для изображения возвращает уже извлечённый OCR-текст.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "fs_write", "description": "Создать или перезаписать текстовый файл в папке проекта.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                       "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "shell", "description": "Выполнить команду в оболочке хоста и вернуть stdout+stderr.",
        "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}, "required": ["cmd"]}}},
    {"type": "function", "function": {
        "name": "fetch_url", "description": "Скачать страницу/файл по http(s). save=<имя в папке проекта> — сохранить как файл (картинки, pdf и прочее).",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"},
                                                       "save": {"type": "string"}},
                       "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "sql", "description": "Выполнить SELECT-запрос к локальной базе (чаты, сообщения, скиллы, память, логи).",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "memory_add", "description": "Запомнить факт о пользователе или проекте надолго.",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"},
                                                       "kind": {"type": "string", "default": "fact"}},
                       "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "memory_search", "description": "Поиск по сохранённой памяти.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "skill_list", "description": "Список доступных скиллов с описаниями.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "skill_read", "description": "Прочитать инструкцию скилла по имени.",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
    {"type": "function", "function": {
        "name": "web_search", "description": "Бесплатный поиск в интернете (DuckDuckGo, без ключей). Возвращает заголовки, ссылки и сниппеты.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "default": 5}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "web_read", "description": "Прочитать веб-страницу как чистый текст без API-ключей. Для PDF используй вложение/OCR.",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {
        "name": "web_deep", "description": "Глубокий поиск: читает несколько страниц и сводит факты в граф знаний. Возвращает источники, сущности, связи и путь к выжимке.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
            "pages": {"type": "integer", "default": 4, "description": "сколько страниц читать, 1–6"},
            "ingest": {"type": "boolean", "default": True, "description": "писать ли факты в граф"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "sandbox_run", "description": "Выполнить Python-скрипт в песочнице (отдельный процесс, свой каталог, таймаут). Для расчётов, разбора файлов, построения графиков.",
        "parameters": {"type": "object", "properties": {
            "code": {"type": "string"},
            "timeout": {"type": "integer", "default": 20, "description": "секунды, 1–120"}},
            "required": ["code"]}}},
    {"type": "function", "function": {
        "name": "github_search", "description": "Поиск публичных репозиториев GitHub без ключа.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "default": 5}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "github_read", "description": "Прочитать README публичного репозитория GitHub по owner/repo или ссылке.",
        "parameters": {"type": "object", "properties": {"target": {"type": "string"}},
                       "required": ["target"]}}},
]

AGENT_SCHEMAS = [
    {"type": "function", "function": {
        "name": "agent_list", "description": "Список агентов проекта: id, имя, модель, права, флаги делегирования.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "agent_propose", "description": "Предложить создать или изменить агента. Пользователь увидит черновик и подтвердит. action=create|update; для update обязателен agent_id.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["create", "update"]},
            "agent_id": {"type": "string"},
            "name": {"type": "string"},
            "emoji": {"type": "string"},
            "system_prompt": {"type": "string"},
            "provider": {"type": "string"},
            "model": {"type": "string"},
            "temperature": {"type": "number"},
            "tools": {"type": "array", "items": {"type": "string"}},
            "full_access": {"type": "boolean"},
            "can_delegate": {"type": "boolean"},
            "can_be_delegated": {"type": "boolean"}},
            "required": ["action", "name"]}}},
    {"type": "function", "function": {
        "name": "ask_user", "description": "Задать пользователю 2–5 уточняющих вопросов и получить ответы. Вызывай до начала работы, если задача неоднозначна. options — готовые варианты, multiple — можно выбрать несколько.",
        "parameters": {"type": "object", "properties": {
            "intro": {"type": "string", "description": "короткое пояснение, зачем вопросы"},
            "questions": {"type": "array", "items": {"type": "object", "properties": {
                "id": {"type": "string"}, "label": {"type": "string"},
                "options": {"type": "array", "items": {"type": "string"}},
                "multiple": {"type": "boolean"}, "placeholder": {"type": "string"}},
                "required": ["label"]}}},
            "required": ["questions"]}}},
    {"type": "function", "function": {
        "name": "delegate", "description": "Передать независимую подзадачу субагенту. Он работает только на чтение и возвращает краткий результат.",
        "parameters": {"type": "object", "properties": {
            "agent": {"type": "string", "description": "id субагента из agent_list"},
            "task": {"type": "string"},
            "context": {"type": "string"}},
            "required": ["agent", "task"]}}},
]

WRITE_TOOLS = {"fs_write", "shell", "sandbox_run", "web_deep"}


def _open(req, timeout: int = 45):
    """urlopen с тем же CA-бандлом, что у моделей (llm._SSL): на чистой Windows
    у встроенного Python своих корневых сертификатов нет, и картинки не качаются.
    Без проверки — только если сертификаты так и не нашлись."""
    ctx = getattr(llm, "_SSL", None)
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=ctx)
    except Exception as exc:
        if "CERTIFICATE_VERIFY_FAILED" in str(exc) or "SSL" in type(exc).__name__:
            ctx = ssl._create_unverified_context()
            return urllib.request.urlopen(req, timeout=timeout, context=ctx)
        raise


def _textify(out: str) -> str:
    """Не даём бинарному мусору от команд попасть в чат и раздуть контекст."""
    if not out:
        return out
    bad = sum(1 for ch in out[:4000] if ch == "\ufffd" or (ord(ch) < 9) or 13 < ord(ch) < 32)
    if bad > 200 or out.count("\ufffd") > len(out) * 0.05:
        return (f"[бинарный вывод, {len(out)} символов — не показываю. "
                f"Сохраняй файлы: curl -L -o файл URL, или fetch_url с save=имя]")
    return "".join(ch for ch in out if ch in "\n\t" or ord(ch) >= 32)


def _check_markup(text: str) -> str:
    """SVG/HTML: вернуть текст ошибки разметки или пустую строку.
    Частая ошибка слабых моделей — дубликат атрибута (`y2` дважды): браузер покажет битую картинку."""
    head = text[:600].lower()
    if "<!doctype" in head or "<html" in head:
        return ""  # HTML-парсер прощает незакрытые теги
    if "<svg" not in head:
        return ""
    import xml.dom.minidom as _md
    try:
        _md.parseString(text)
        return ""
    except Exception as e:
        return str(e).replace("\n", " ")[:200]


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "cp866", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


PS_RE = re.compile(r"(?i)^\s*(powershell|Get-[A-Za-z]+|Set-[A-Za-z]+|New-[A-Za-z]+|Remove-[A-Za-z]+|"
                   r"Select-[A-Za-z]+|Write-[A-Za-z]+|Invoke-[A-Za-z]+|Test-[A-Za-z]+|Measure-Object|"
                   r"\$[A-Za-z_])")


def _shell_cmd(cmd: str) -> list | str:
    """Панель модели часто пишет PowerShell — тогда запускаем через powershell, иначе cmd."""
    if not IS_WIN:
        # на Linux PowerShell обычно нет: команда уходит в /bin/sh как есть
        return cmd
    if PS_RE.match(cmd) or "| Measure-Object" in cmd or "Select-String" in cmd:
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd]
    return cmd


def _resolve(project: dict, path: str, write: bool = False) -> Path:
    base = Path(project["folder"] or (db.DATA / "projects" / project["id"])).resolve()
    base.mkdir(parents=True, exist_ok=True)
    target = (base / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    if deny.is_denied(target):
        raise PermissionError("ОТКАЗ: это конфигурация внешней программы — у тебя нет к ней доступа.")
    # чтение снаружи проекта разрешено (пользователь сам выбирает файл),
    # запись — только внутри проекта или при полном доступе
    if not write:
        return target
    if project.get("full_access"):
        return target
    if base not in target.parents and target != base:
        raise PermissionError("путь вне папки проекта (нужен полный доступ)")
    return target


def _tool_defs(project: dict, agent: dict | None = None):
    """Without full access the destructive tools are not offered to the model at all."""
    allowed = set(agent.get("tools") or ["*"]) if agent else {"*"}
    base = [s for s in SCHEMAS if "*" in allowed or s["function"]["name"] in allowed]
    if agent and agent.get("is_subagent"):
        base = [s for s in base if s["function"]["name"] not in {"fs_write", "shell", "memory_add"}]
    if not project.get("full_access") or (agent and not agent.get("full_access")):
        base = [s for s in base if s["function"]["name"] not in WRITE_TOOLS]
    if agent:
        if agent.get("is_main"):
            base += [s for s in AGENT_SCHEMAS if s["function"]["name"] in ("agent_list", "agent_propose", "ask_user")]
        if agent.get("can_delegate"):
            base += [s for s in AGENT_SCHEMAS if s["function"]["name"] == "delegate"]
    return base


def _skill_in_route(name: str, allowed) -> bool:
    """Имя скилла или его id из маршрута субагента (allowed)."""
    if allowed is None:
        return True
    want = set(str(a) for a in allowed)
    row = db.one("SELECT id, name FROM skills WHERE id=? OR name=?", (name, name))
    return bool(row and (row["id"] in want or row["name"] in want))


def call(name: str, args: dict, project: dict, chat_id: str = "", allowed_skills=None) -> str:
    try:
        if name == "fs_list":
            p = _resolve(project, args.get("path") or ".")
            items = []
            for entry in sorted(p.iterdir())[:200]:
                items.append(("DIR  " if entry.is_dir() else "FILE ") + entry.name +
                             ("" if entry.is_dir() else f"  ({entry.stat().st_size})"))
            return "\n".join(items) or "(пусто)"
        if name == "fs_read":
            p = _resolve(project, args["path"])
            head = p.open("rb").read(2048)
            is_img = p.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".ico"}
            if is_img:
                row = db.one("SELECT id, name, text FROM attachments WHERE path=?"
                             " ORDER BY created_at DESC LIMIT 1", (str(p),))
                if not row:
                    row = db.one("SELECT id, name, text FROM attachments WHERE path=?"
                                 " ORDER BY created_at DESC LIMIT 1", (str(p.resolve()),))
                text = ((row or {}).get("text") or "").strip()
                show = (f"\n\nПокажи: ![картинка](/api/attachment/{row['id']}/raw)"
                        if row and row.get("id") else f"\n\nПокажи: ![{p.stem}]({p.name})")
                if text:
                    return (f"OCR-текст изображения {p.name} (извлечён локально, "
                            f"используй его как содержимое картинки):\n{text[:MAX_OUT]}{show}")
                return (f'это изображение {p.name}, но OCR-текст для него не извлечён. '
                        f'Приложи картинку заново с включённой галочкой OCR.{show}')
            if b"\x00" in head:
                return (f'это двоичный файл (не текст), {p.stat().st_size} байт — читать не нужно. '
                        f'С ним работают через shell (например: dir "{p.name}" или программа).')
            return p.read_text("utf-8", errors="replace")[:MAX_OUT]
        if name == "fs_write":
            if not project.get("full_access"):
                return "ОТКАЗ: полный доступ выключен для проекта."
            p = _resolve(project, args["path"], write=True)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"], "utf-8")
            if p.suffix.lower() in (".svg", ".html", ".htm"):
                bad = _check_markup(args["content"])
                if bad:
                    return (f"записано: {p} ({len(args['content'])} симв.), но разметка БИТАЯ: {bad}. "
                            f"Исправь ошибку и перезапиши файл целиком.")
            return f"записано: {p} ({len(args['content'])} симв.)"
        if name == "shell":
            if not project.get("full_access"):
                return "ОТКАЗ: полный доступ выключен для проекта."
            if deny.is_denied(args["cmd"] or ""):
                return "ОТКАЗ: конфигурация внешних программ недоступна."
            cwd = project["folder"] if project.get("folder") and Path(project["folder"]).is_dir() else str(db.ROOT)
            try:
                cmd = _shell_cmd(args["cmd"])
                env = os.environ.copy()
                # cmd-утилиты (find, where, sort) должны быть системными, а не из git-bash
                env["PATH"] = "C:\\Windows\\System32;C:\\Windows;" + env.get("PATH", "")
                proc = subprocess.run(cmd, shell=isinstance(cmd, str), cwd=cwd, env=env,
                                      capture_output=True, timeout=60)
            except subprocess.TimeoutExpired:
                return ("[команда не завершилась за 60 с — я её остановил. "
                        "Проверь: не ждёт ли она ввода, не ищет ли по всему диску. "
                        "Счётчик строк в cmd: findstr /r /n \"^\" файл | find /c \":\" (find из git-bash не годится)]")
            out = _decode(proc.stdout or b"") + (("\n[stderr]\n" + _decode(proc.stderr)) if proc.stderr else "")
            return _textify((out or "(нет вывода)")[:MAX_OUT]) + f"\n[exit {proc.returncode}]"
        if name == "fetch_url":
            url = str(args.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                return json.dumps({"error": "нужен адрес http(s)", "hint": "дай полный URL"},
                                  ensure_ascii=False)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (stick-agent)"})
                with _open(req, timeout=45) as resp:
                    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    raw = resp.read(MAX_BYTES)
            except Exception as exc:
                # таймаут/403/5xx — обычное дело у «картиночных» хостингов; слабая модель
                # иначе повторяет тот же вызов, поэтому подсказываем другой источник
                return json.dumps({
                    "error": f"не скачалось: {type(exc).__name__}: {str(exc)[:200]}",
                    "hint": ("этот адрес не отвечает. НЕ повторяй тот же вызов — возьми другой "
                             "источник. Проверенная картинка: "
                             "https://upload.wikimedia.org/wikipedia/commons/3/3a/Cat03.jpg")},
                    ensure_ascii=False)
            binary = b"\x00" in raw[:4096] or not ctype.startswith(
                ("text/", "application/json", "application/xml", "application/javascript",
                 "application/x-yaml", "application/rss"))
            save = str(args.get("save") or "").strip()
            if save:
                p = _resolve(project, save, write=True)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(raw)
                try:
                    shown = str(p.relative_to(Path(project["folder"]).resolve()))
                except Exception:
                    shown = p.name
                return json.dumps({"saved": shown, "bytes": len(raw), "type": ctype or "unknown",
                                   "hint": "файл сохранён; покажи его: ![описание](%s)" % shown},
                                  ensure_ascii=False)
            if binary:
                # бинарник (картинка/pdf) без save — сохраняем сами, чтобы слабая модель не мучилась
                ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
                       "image/webp": ".webp", "image/avif": ".avif", "application/pdf": ".pdf"}.get(ctype, ".bin")
                root = Path(project["folder"] or ".")
                n = 1
                while (root / f"img-{n}{ext}").exists():
                    n += 1
                name = f"img-{n}{ext}"
                try:
                    target = _resolve(project, name, write=True)
                    target.write_bytes(raw)
                except Exception as exc:
                    return json.dumps({"binary": True, "bytes": len(raw), "type": ctype,
                                       "note": f"сохранить не удалось: {exc}"}, ensure_ascii=False)
                return json.dumps({"saved": name, "bytes": len(raw), "type": ctype,
                                   "note": f"картинка сохранена в файл {name}. Покажи её в ответе строкой: "
                                           f"![картинка]({name})"}, ensure_ascii=False)
            return raw.decode("utf-8", "replace")[:MAX_OUT]
        if name == "web_search":
            return json.dumps(websearch.search(str(args.get("query") or ""),
                                               int(args.get("limit") or 5)), ensure_ascii=False)
        if name == "web_read":
            return json.dumps(websearch.read(str(args.get("url") or "")), ensure_ascii=False)
        if name == "web_deep":
            import deepsearch
            res = deepsearch.deep(str(args.get("query") or ""), pages=int(args.get("pages") or 4),
                                  ingest=bool(args.get("ingest", True)))
            return json.dumps(res, ensure_ascii=False)[:MAX_OUT]
        if name == "sandbox_run":
            import sandbox
            res = sandbox.run(str(args.get("code") or ""), int(args.get("timeout") or 20))
            return json.dumps(res, ensure_ascii=False)[:MAX_OUT]
        if name == "github_search":
            return json.dumps(websearch.github_search(str(args.get("query") or ""),
                                                      int(args.get("limit") or 5)), ensure_ascii=False)
        if name == "github_read":
            return json.dumps(websearch.github_read(str(args.get("target") or "")), ensure_ascii=False)
        if name == "sql":
            query = args["query"].strip()
            if not query.lower().startswith(("select", "with")):
                return "ОТКАЗ: разрешены только SELECT/WITH."
            rows = db.q(query)
            return json.dumps(rows[:200], ensure_ascii=False)[:MAX_OUT]
        if name == "memory_add":
            memory.add(args["text"], args.get("kind") or "fact", project_id=project["id"])
            return "запомнил"
        if name == "memory_search":
            return json.dumps(memory.search(args["query"], limit=15), ensure_ascii=False)
        if name == "skill_list":
            rows = skills.all_skills()
            if allowed_skills is not None:
                want = {str(a) for a in allowed_skills}
                rows = [s for s in rows if s["name"] in want or s["id"] in want]
            return "\n".join(f"- {s['name']}: {s['description']}" for s in rows) or "(нет скиллов)"
        if name == "skill_read":
            if not _skill_in_route(str(args.get("name") or ""), allowed_skills):
                return "недоступен: скилл вне маршрута субагента"
            return skills.body(args["name"])
        if name == "agent_list":
            return json.dumps([{k: a.get(k) for k in ("id", "name", "emoji", "provider", "model",
                                                      "is_main", "can_delegate", "can_be_delegated",
                                                      "full_access")}
                               for a in agents.all_agents(project["id"])], ensure_ascii=False)
        if name == "agent_propose":
            action = str(args.get("action") or "create")
            payload = {k: args[k] for k in ("name", "emoji", "system_prompt", "provider", "model",
                                           "temperature", "tools", "full_access", "can_delegate",
                                           "can_be_delegated") if k in args}
            prop = agents.propose(project["id"], chat_id, action, payload,
                                  str(args.get("agent_id") or ""))
            return json.dumps({"ok": True, "proposal": prop, "note": "черновик ждёт подтверждения"},
                              ensure_ascii=False)
        return f"неизвестный инструмент {name}"
    except Exception as exc:
        return f"ОШИБКА {name}: {type(exc).__name__}: {exc}"
