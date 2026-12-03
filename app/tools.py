"""Agent tools: filesystem, shell, http, sql, memory, skills."""
import json
import os
import re
import ssl
import subprocess
import urllib.request
from pathlib import Path

import db
import llm
import memory
import skills

MAX_OUT = 20000
MAX_BYTES = 25 * 1024 * 1024
IS_WIN = os.name == "nt"

SCHEMAS = [
    {"type": "function", "function": {
        "name": "fs_list", "description": "Список файлов и папок по пути внутри папки проекта.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string", "default": "."}}}},
    },
    {"type": "function", "function": {
        "name": "fs_read", "description": "Прочитать текстовый файл (первые 20k символов).",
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
]

WRITE_TOOLS = {"fs_write", "shell"}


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
    if PS_RE.match(cmd) or "| Measure-Object" in cmd or "Select-String" in cmd:
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd]
    return cmd


def _resolve(project: dict, path: str) -> Path:
    base = Path(project["folder"] or (db.DATA / "projects" / project["id"])).resolve()
    base.mkdir(parents=True, exist_ok=True)
    target = (base / path).resolve() if not Path(path).is_absolute() else Path(path).resolve()
    low = str(target).lower()
    if "\\appdata\\local\\hermes" in low or "/appdata/local/hermes" in low:
        raise PermissionError("ОТКАЗ: это конфигурация внешней программы — у тебя нет к ней доступа.")
    if project.get("full_access"):
        return target
    if base not in target.parents and target != base:
        raise PermissionError("путь вне папки проекта (нужен полный доступ)")
    return target


def _tool_defs(project: dict):
    """Without full access the destructive tools are not offered to the model at all."""
    if project.get("full_access"):
        return SCHEMAS
    return [s for s in SCHEMAS if s["function"]["name"] not in WRITE_TOOLS]


def call(name: str, args: dict, project: dict, chat_id: str = "") -> str:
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
                return (f'это картинка, читать её текстом не нужно (файл: {p.name}). '
                        f'Покажи её в чате так: ![{p.stem}]({p.name})')
            if b"\x00" in head:
                return (f'это двоичный файл (не текст), {p.stat().st_size} байт — читать не нужно. '
                        f'С ним работают через shell (например: dir "{p.name}" или программа).')
            return p.read_text("utf-8", errors="replace")[:MAX_OUT]
        if name == "fs_write":
            if not project.get("full_access"):
                return "ОТКАЗ: полный доступ выключен для проекта."
            p = _resolve(project, args["path"])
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
            low_cmd = (args["cmd"] or "").lower()
            if "appdata\\local\\hermes" in low_cmd or "appdata/local/hermes" in low_cmd:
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
                p = _resolve(project, save)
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
                    target = _resolve(project, name)
                    target.write_bytes(raw)
                except Exception as exc:
                    return json.dumps({"binary": True, "bytes": len(raw), "type": ctype,
                                       "note": f"сохранить не удалось: {exc}"}, ensure_ascii=False)
                return json.dumps({"saved": name, "bytes": len(raw), "type": ctype,
                                   "note": f"картинка сохранена в файл {name}. Покажи её в ответе строкой: "
                                           f"![картинка]({name})"}, ensure_ascii=False)
            return raw.decode("utf-8", "replace")[:MAX_OUT]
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
            return "\n".join(f"- {s['name']}: {s['description']}" for s in skills.all_skills()) or "(нет скиллов)"
        if name == "skill_read":
            return skills.body(args["name"])
        return f"неизвестный инструмент {name}"
    except Exception as exc:
        return f"ОШИБКА {name}: {type(exc).__name__}: {exc}"
