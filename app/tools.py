"""Agent tools: filesystem, shell, http, sql, memory, skills."""
import json
import os
import subprocess
import urllib.request
from pathlib import Path

import db
import memory
import skills

MAX_OUT = 20000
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
        "name": "fetch_url", "description": "Скачать страницу/файл по http(s) и вернуть текст.",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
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
            return p.read_text("utf-8", errors="replace")[:MAX_OUT]
        if name == "fs_write":
            if not project.get("full_access"):
                return "ОТКАЗ: полный доступ выключен для проекта."
            p = _resolve(project, args["path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"], "utf-8")
            return f"записано: {p} ({len(args['content'])} симв.)"
        if name == "shell":
            if not project.get("full_access"):
                return "ОТКАЗ: полный доступ выключен для проекта."
            low_cmd = (args["cmd"] or "").lower()
            if "appdata\\local\\hermes" in low_cmd or "appdata/local/hermes" in low_cmd:
                return "ОТКАЗ: конфигурация внешних программ недоступна."
            cwd = project["folder"] if project.get("folder") and Path(project["folder"]).is_dir() else str(db.ROOT)
            proc = subprocess.run(args["cmd"], shell=True, cwd=cwd, capture_output=True,
                                  timeout=180, text=True, errors="replace")
            out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
            return (out or "(нет вывода)")[:MAX_OUT] + f"\n[exit {proc.returncode}]"
        if name == "fetch_url":
            req = urllib.request.Request(args["url"], headers={"User-Agent": "Mozilla/5.0 (stick-agent)"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read(MAX_OUT * 3)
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
