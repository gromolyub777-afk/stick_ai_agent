"""local-search — гибридный поиск для стика через локальный MCP-сервер.

Плагин не изобретает поиск заново: он поднимает (или находит) отдельный
процесс `LocalMCP.py`, общается с ним по MCP-протоколу (JSON-RPC 2.0 поверх
HTTP) и отдаёт результат в интерфейс стика обычными HTTP-маршрутами.

    GET  /search?q=...&k=6&sources=all   поиск
    GET  /health                          состояние движка
    GET  /stats                           индекс и веса
    POST /reindex   {"paths": [...]}      переиндексация
    POST /ask       {"q": "..."}          поиск + ответ агента по источникам
    POST /check     {"value": "url"}      кнопка «проверить» в настройках
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = None
PROC = None
DEFAULT_URL = "http://127.0.0.1:8766"
DEFAULT_TOP_K = 6
# Локальный движок не должен ходить через системный прокси: иначе urlopen
# уводит запрос на 127.0.0.1:8766 в прокси-сервер и получает WinError 10061.
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class MCPError(RuntimeError):
    """Ошибка на стороне MCP-сервера или протокола."""


class MCPClient:
    """Мини-клиент MCP: initialize → tools/list → tools/call.

    Ходит по HTTP (POST /mcp), повторно инициализируется при перезапуске
    движка. Ничего не кеширует, кроме списка инструментов.
    """

    def __init__(self, base_url: str = DEFAULT_URL, timeout: float = 20.0):
        self.base = (base_url or DEFAULT_URL).rstrip("/")
        self.timeout = timeout
        self._id = 0
        self._tools: list[dict] = []
        self._ready = False

    def _post(self, payload: dict, timeout: float | None = None) -> dict:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base + "/mcp", data=data, method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"})
        with LOCAL_OPENER.open(req, timeout=timeout or self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def initialize(self) -> dict:
        self._id += 1
        doc = self._post({
            "jsonrpc": "2.0", "id": self._id, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "stick-local-search", "version": "1.0.0"}}})
        if "error" in doc:
            raise MCPError(str((doc.get("error") or {}).get("message") or "initialize failed"))
        self._ready = True
        return doc.get("result") or {}

    def tools(self, refresh: bool = False) -> list[dict]:
        if self._tools and not refresh:
            return self._tools
        self._id += 1
        doc = self._post({"jsonrpc": "2.0", "id": self._id, "method": "tools/list", "params": {}})
        if "error" in doc:
            raise MCPError(str((doc.get("error") or {}).get("message") or "tools/list failed"))
        self._tools = (doc.get("result") or {}).get("tools") or []
        return self._tools

    def call(self, name: str, arguments: dict | None = None, timeout: float | None = None) -> dict:
        self._id += 1
        doc = self._post({"jsonrpc": "2.0", "id": self._id, "method": "tools/call",
                          "params": {"name": name, "arguments": arguments or {}}},
                         timeout=timeout)
        if "error" in doc:
            raise MCPError(str((doc.get("error") or {}).get("message") or f"{name} failed"))
        result = doc.get("result") or {}
        text = ""
        for block in result.get("content") or []:
            if block.get("type") == "text":
                text = str(block.get("text") or "")
                break
        if result.get("isError"):
            raise MCPError(text or f"{name} failed")
        if not text:
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"text": text}

    # --- удобные обёртки -------------------------------------------------
    def search(self, query: str, k: int = DEFAULT_TOP_K, sources: str = "all") -> dict:
        return self.call("search", {"query": query, "k": int(k), "sources": sources})

    def reindex(self, paths: list[str] | None = None) -> dict:
        args = {"paths": paths} if paths else {}
        return self.call("reindex", args, timeout=180)

    def stats(self) -> dict:
        return self.call("stats", {})

    def health(self) -> dict | None:
        self.last_error = ""
        try:
            with LOCAL_OPENER.open(self.base + "/health", timeout=3) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # причина видна в /health плагина
            self.last_error = f"{type(exc).__name__}: {exc}"
            return None


# --------------------------------------------------------------------------
# Настройки и запуск движка
# --------------------------------------------------------------------------

def _config(ctx: dict | None = None) -> dict:
    return dict((ctx or {}).get("config") or (API.config if API is not None else {}))


def _url(ctx: dict | None = None) -> str:
    return str(_config(ctx).get("url") or DEFAULT_URL).rstrip("/")


def _client(ctx: dict | None = None) -> MCPClient:
    return MCPClient(_url(ctx))


def _engine_script(cfg: dict) -> Path | None:
    raw = str(cfg.get("mcp_path") or "").strip()
    if raw:
        path = Path(os.path.expandvars(raw)).expanduser()
        return path if path.is_file() else None
    roots = []
    if API is not None and getattr(API, "dir", None):
        roots.append(Path(API.dir))
        roots.extend(list(Path(API.dir).parents)[:3])
    roots.append(Path(__file__).resolve().parent)
    roots.extend(list(Path(__file__).resolve().parents)[:3])
    for base in roots:
        for rel in (("tools", "localmcp", "LocalMCP.py"),
                    ("localmcp", "LocalMCP.py")):
            candidate = base.joinpath(*rel)
            if candidate.is_file():
                return candidate
    return None


def _spawn(cfg: dict) -> subprocess.Popen | None:
    """Поднимает LocalMCP отдельным процессом. Команда фиксированная."""
    script = _engine_script(cfg)
    if script is None:
        return None
    args = [sys.executable, str(script), "serve"]
    conf = str(cfg.get("config_path") or "").strip()
    if conf:
        args += ["--config", str(Path(os.path.expandvars(conf)).expanduser())]
    kwargs = {"cwd": str(script.parent), "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        return subprocess.Popen(args, **kwargs)
    except OSError:
        return None


def _ensure_engine(ctx: dict | None = None, wait: float = 10.0) -> MCPClient:
    """Возвращает готовый клиент; при autostart поднимает движок и ждёт его."""
    cfg = _config(ctx)
    client = MCPClient(_url(ctx))
    if client.health():
        return client
    if not _truthy(cfg.get("autostart", True)):
        raise MCPError(f"LocalMCP не запущен: {client.base} (включите автозапуск в настройках)")
    global PROC
    if PROC is None or PROC.poll() is not None:
        PROC = _spawn(cfg)
        if PROC is None:
            raise MCPError("не нашёл LocalMCP.py — укажите путь в настройках плагина")
    deadline = time.time() + wait
    while time.time() < deadline:
        if client.health():
            return client
        time.sleep(0.25)
    raise MCPError(f"LocalMCP не поднялся за {wait:.0f} с: {client.base}")


def _truthy(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "да")
    return bool(value)


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# Хуки стика
# --------------------------------------------------------------------------

def on_load(api):
    global API
    API = api
    cfg = _config()
    if _truthy(cfg.get("autostart", True)):
        try:
            if not MCPClient(_url()).health():
                globals()["PROC"] = _spawn(cfg)
        except Exception as exc:  # автозапуск не должен ломать загрузку плагина
            api.log("autostart_failed", {"error": str(exc)[:200]})


def on_unload():
    global PROC
    if PROC is not None and PROC.poll() is None:
        try:
            PROC.terminate()
            PROC.wait(timeout=5)
        except Exception:
            try:
                PROC.kill()
            except Exception:
                pass
    PROC = None


def settings_schema():
    return [
        {"key": "url", "type": "text", "label": "Адрес LocalMCP",
         "default": DEFAULT_URL,
         "check": {"label": "Проверить", "path": "/check"}},
        {"key": "autostart", "type": "flag", "label": "Запускать движок вместе со стиком",
         "default": True},
        {"key": "top_k", "type": "number", "label": "Сколько результатов отдавать",
         "default": DEFAULT_TOP_K},
        {"key": "sources", "type": "text", "label": "Источники по умолчанию (all|local|web)",
         "default": "all"},
        {"key": "mcp_path", "type": "text",
         "label": "Путь к LocalMCP.py (пусто — искать рядом со стиком)", "default": ""},
    ]


# --------------------------------------------------------------------------
# Маршруты
# --------------------------------------------------------------------------

def search(ctx: dict):
    cfg = ctx.get("config") or {}
    query = (ctx["query"].get("q") or ctx["query"].get("query") or [""])[0].strip()
    if not query:
        return 400, {"error": "нужен параметр q"}
    k = _int((ctx["query"].get("k") or [None])[0], _int(cfg.get("top_k"), DEFAULT_TOP_K))
    sources = (ctx["query"].get("sources") or [str(cfg.get("sources") or "all")])[0]
    try:
        client = _ensure_engine(ctx)
        data = client.search(query, k=k, sources=sources)
    except MCPError as exc:
        return 503, {"error": str(exc), "query": query}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return 503, {"error": f"движок недоступен: {exc}", "query": query}
    data["engine"] = client.base
    return data


def health(ctx: dict):
    client = MCPClient(_url(ctx))
    info = client.health()
    if not info:
        return 200, {"ok": False, "url": client.base, "error": client.last_error,
                     "hint": "включите автозапуск или запустите LocalMCP.py serve"}
    return 200, {"ok": True, "url": client.base, "engine": info}


def stats(ctx: dict):
    try:
        client = _ensure_engine(ctx, wait=6)
        return client.stats()
    except MCPError as exc:
        return 503, {"error": str(exc)}


def reindex(ctx: dict):
    body = ctx.get("body") or {}
    paths = body.get("paths") if isinstance(body, dict) else None
    if paths is not None and not isinstance(paths, list):
        return 400, {"error": "paths должен быть списком строк"}
    try:
        client = _ensure_engine(ctx)
        return client.reindex([str(p) for p in paths] if paths else None)
    except MCPError as exc:
        return 503, {"error": str(exc)}


def ask(ctx: dict):
    """Поиск + ответ агента стика по найденным источникам."""
    body = ctx.get("body") or {}
    query = str(body.get("q") or body.get("query") or "").strip()
    if not query:
        return 400, {"error": "нужен q"}
    if API is None:
        return 503, {"error": "плагин не загружен ядром"}
    try:
        data = _ensure_engine(ctx).search(query, k=_int(body.get("k"), DEFAULT_TOP_K))
    except MCPError as exc:
        return 503, {"error": str(exc)}
    results = data.get("results") or []
    if not results:
        return {"answer": "Ничего не нашлось ни в файлах, ни в вебе.", "sources": []}
    blocks = []
    for i, item in enumerate(results[:6], 1):
        link = item.get("url") or item.get("path") or ""
        blocks.append(f"[{i}] {item.get('title', '')}\n{link}\n{item.get('snippet', '')}")
    prompt = ("Ответь на вопрос, опираясь только на источники ниже. Если ответа нет — "
              "скажи это прямо. В конце укажи номера использованных источников.\n\n"
              f"ВОПРОС: {query}\n\nИСТОЧНИКИ:\n" + "\n\n".join(blocks))
    sources = [{"n": i, "title": r.get("title"),
                "url": r.get("url") or r.get("path")} for i, r in enumerate(results[:6], 1)]
    try:
        answer = API.chat(prompt)
    except Exception as exc:  # модель недоступна — отдаём хотя бы источники
        return {"answer": "", "error": f"модель не ответила: {exc}".strip(),
                "query": query, "sources": sources}
    return {"answer": answer, "query": query, "sources": sources}


def check(ctx: dict):
    """Кнопка «проверить»: поднимает движок при необходимости и считает чанки."""
    body = ctx.get("body") or {}
    url = str(body.get("value") or _url(ctx)).rstrip("/")
    client = MCPClient(url)
    info = client.health()
    if not info:
        return 200, {"ok": False, "error": f"{url} не отвечает"}
    try:
        client.initialize()
        tools = [t.get("name") for t in client.tools()]
    except Exception as exc:
        return 200, {"ok": False, "error": f"MCP: {exc}"}
    return 200, {"ok": True, "url": url, "tools": tools,
                 "name": f"{info.get('chunks')} чанков, инструментов: {len(tools)}",
                 "chunks": info.get("chunks"), "offline": info.get("offline")}


def routes():
    return [
        ("GET", "/search", search),
        ("GET", "/health", health),
        ("GET", "/stats", stats),
        ("POST", "/reindex", reindex),
        ("POST", "/ask", ask),
        ("POST", "/check", check),
    ]
