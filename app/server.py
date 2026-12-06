"""HTTP server: static UI + JSON API + SSE chat stream. stdlib only, no dependencies."""
import json
import mimetypes
import hashlib
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import agents  # noqa: E402
import attachments  # noqa: E402
import db  # noqa: E402
import gigakeys  # noqa: E402
import graph  # noqa: E402
import domains  # noqa: E402
import sandbox  # noqa: E402
import deepsearch  # noqa: E402
import llm  # noqa: E402
import memory  # noqa: E402
import plugins  # noqa: E402
import proc  # noqa: E402
import skills  # noqa: E402
import workspace  # noqa: E402
import tools  # noqa: E402
import update  # noqa: E402
from version import VERSION  # noqa: E402

ROOT = db.ROOT
STATIC = ROOT / "app" / "static"


_UI_VER = {"t": 0.0, "v": ""}


def ui_version() -> str:
    """Отпечаток UI-файлов: страница сама перезагрузится, когда они изменились."""
    now = time.time()
    if now - _UI_VER["t"] < 1.0:
        return _UI_VER["v"]
    h = hashlib.sha1()
    for name in sorted(p.name for p in STATIC.iterdir() if p.suffix in (".html", ".js", ".css")):
        try:
            st = (STATIC / name).stat()
            h.update(("%s:%d:%d;" % (name, st.st_size, int(st.st_mtime))).encode())
        except OSError:
            pass
    _UI_VER["t"], _UI_VER["v"] = now, h.hexdigest()[:12]
    return _UI_VER["v"]
IS_WIN = os.name == "nt"


def run_chat(chat_id: str, text: str, emit, should_stop=None, attachment_ids=None,
             ocr: bool = True) -> None:
    """Один ход агента — общий путь SSE-чата и блокирующего api.chat плагинов."""
    try:
        PLUGINS.user_message(text, {"chat_id": chat_id,
                                    "attachment_ids": attachment_ids or []})
    except Exception:
        pass  # хуки плагинов не должны мешать чату
    agent.run(chat_id, text, emit, should_stop=should_stop,
              attachment_ids=attachment_ids, ocr=ocr)


def chat_once(text: str, model=None, provider=None) -> str:
    """Блокирующий чат для плагинов: тот же agent.run, ответ — текстом.

    Гоняем во временном чате и сразу удаляем его: истории плагинов пока не нужны,
    а чужие реплики не должны попадать в диалоги интерфейса.
    """
    text = (text or "").strip()
    if not text:
        return "ошибка: пустое сообщение"
    project = db.one("SELECT * FROM projects WHERE archived=0 ORDER BY sort, created_at LIMIT 1")
    if not project:
        return "ошибка: в стике нет ни одного проекта"
    provider_name = (str(provider or "").strip()
                     or db.setting("default_provider", "deepseek") or "deepseek")
    try:
        prov = llm.get_provider(provider_name)
    except Exception as exc:
        return f"ошибка: {exc}"
    model_name = (str(model or "").strip() or db.setting("default_model", "")
                  or prov["model_default"])
    aid = (agents.ensure_main(project["id"]) or {}).get("id", "")
    cid = db.uid("c_tg_")
    db.run("INSERT INTO chats(id,project_id,title,provider,model,agent_id,created_at,updated_at)"
           " VALUES(?,?,?,?,?,?,?,?)",
           (cid, project["id"], "Плагин", provider_name, model_name, aid, db.now(), db.now()))
    parts = []

    def emit(kind, payload):
        if kind == "delta" and isinstance(payload, dict) and payload.get("kind") == "text":
            parts.append(str(payload.get("text") or ""))
        elif kind == "error" and isinstance(payload, dict):
            parts.append("\n[ошибка: " + str(payload.get("message") or "неизвестно") + "]")

    try:
        run_chat(cid, text, emit)
    except Exception as exc:
        db.log("error", "plugin.chat_failed", {"error": repr(exc),
                                               "tb": traceback.format_exc()[-1200:]})
        return f"ошибка агента: {type(exc).__name__}: {exc}"
    finally:
        # shortcut: временный чат на каждый вызов; если плагинам понадобится
        # история диалога — завести отдельный чат на пользователя.
        try:
            db.run("DELETE FROM fts_msg WHERE chat_id=?", (cid,))
            db.run("DELETE FROM messages WHERE chat_id=?", (cid,))
            db.run("DELETE FROM subagent_runs WHERE chat_id=?", (cid,))
            db.run("DELETE FROM chats WHERE id=?", (cid,))
        except Exception:
            pass
    answer = "".join(parts).strip()
    return answer or "агент не вернул текста"


PLUGINS = plugins.PluginManager(services={"chat": chat_once})


def json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def free_port(start: int = 8730) -> int:
    for port in range(start, start + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


# chat_id -> threading.Event: «стоп» из интерфейса прерывает текущую генерацию
STOPS = {}
STOPS_LOCK = threading.Lock()
# chat_id -> True: один ход на чат. Второй запрос не должен писать в ту же историю.
RUNS = {}
RUNS_LOCK = threading.Lock()


def running_chats():
    with RUNS_LOCK:
        return list(RUNS)


def public_provider(row):
    """Провайдер для UI: модели и признак «свой» без служебного extra и ключа."""
    item = dict(row)
    extra = json.loads(item.pop("extra", None) or "{}")
    if "api_key" in item:
        item["has_key"] = 1 if item["api_key"] else 0
        item.pop("api_key")
    preset = llm.PRESETS.get(item["name"], {})
    item["models"] = (extra["_models"] if "_models" in extra
                      else preset.get("models") or [])
    item["custom"] = item["name"] not in llm.PRESETS
    return item


def fs_list(raw: str) -> dict:
    """Содержимое папки для встроенного выбора папки проекта.
    Системные диалоги не используем: в app-окне они не появляются и запрос висит."""
    raw = (raw or "").strip().strip('"')
    if not raw:
        if IS_WIN:
            drives = []
            for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
                root = Path(letter + ":\\")
                try:
                    if root.exists():
                        drives.append({"name": letter + ":", "path": str(root)})
                except OSError:
                    continue
            return {"path": "", "parent": "", "dirs": drives,
                    "home": str(Path.home()), "roots": True}
        raw = str(Path.home())
    p = Path(raw).expanduser()
    try:
        if p.is_file():
            p = p.parent
        if not p.exists():
            return {"path": str(p), "parent": str(p.parent) if p.parent != p else "",
                    "dirs": [], "error": "такой папки нет"}
        p = p.resolve()
    except OSError as exc:
        return {"path": raw, "parent": "", "dirs": [], "error": str(exc)}
    dirs, skipped = [], 0
    try:
        for child in sorted(p.iterdir(), key=lambda x: x.name.lower()):
            if child.name.startswith((".", "$")):
                continue
            try:
                if not child.is_dir():
                    continue
            except OSError:
                continue
            dirs.append({"name": child.name, "path": str(child)})
    except PermissionError:
        return {"path": str(p), "parent": str(p.parent), "dirs": [], "error": "нет доступа"}
    except OSError as exc:
        return {"path": str(p), "parent": str(p.parent), "dirs": [], "error": str(exc)}
    if len(dirs) > 500:
        skipped, dirs = len(dirs) - 500, dirs[:500]
    parent = "" if p.parent == p else str(p.parent)
    return {"path": str(p), "parent": parent, "dirs": dirs, "home": str(Path.home()),
            "skipped": skipped}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # закрытый браузер/вкладка — это не ошибка, шуметь в консоли незачем
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "stick-agent/" + VERSION

    def log_message(self, fmt, *args):
        pass

    # ---------- helpers ----------
    def send_json(self, obj, code: int = 200):
        body = json_bytes(obj)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_text(self, text: str, code: int = 200, ctype: str = "text/plain; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    MAX_BODY = 64 * 1024 * 1024

    def guard(self) -> bool:
        """Локальный сервер: пускаем только свой origin.
        Без этого чужая страница в браузере могла дёргать /api (CSRF) и
        подсовывать свой Host (DNS-rebinding)."""
        host = (self.headers.get("Host") or "").lower()
        hostname = host.rsplit(":", 1)[0] if ":" in host else host
        if hostname not in ("127.0.0.1", "localhost", "[::1]"):
            self.send_json({"error": "forbidden host"}, 403)
            return False
        origin = (self.headers.get("Origin") or "").strip().rstrip("/")
        if origin:
            port = self.server.server_port
            allowed = {f"http://127.0.0.1:{port}", f"http://localhost:{port}",
                       f"http://[::1]:{port}"}
            if origin not in allowed:
                self.send_json({"error": "forbidden origin"}, 403)
                return False
        if self.command in ("POST", "PATCH", "PUT") and not self.path.startswith("/api/upload"):
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.send_json({"error": "неверный Content-Length"}, 400)
                return False
            if length > self.MAX_BODY:
                self.send_json({"error": "слишком большое тело"}, 413)
                return False
            if length and ctype not in ("application/json", "multipart/form-data"):
                self.send_json({"error": "нужен application/json"}, 415)
                return False
        return True

    def body(self) -> dict:
        # читаем тело один раз: часть роутов зовёт body() повторно после общего
        # чтения, а второй read() на keep-alive соединении уже ждал бы вечно
        cached = getattr(self, "_body_cache", None)
        if cached is not None:
            return cached
        length = int(self.headers.get("Content-Length") or 0)
        if length > self.MAX_BODY:
            length = 0
        if not length:
            self._body_cache = {}
            return self._body_cache
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
            self._body_cache = value if value is not None else {}
        except Exception:
            self._body_cache = {}
        return self._body_cache

    def route(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed.path, urllib.parse.parse_qs(parsed.query)

    def plugin_call(self, method: str, path: str, body=None, qs=None):
        """Динамический роут плагина: None от менеджера — это 404."""
        try:
            res = PLUGINS.dispatch(method, path, body, qs)
        except Exception as exc:
            db.log("error", "plugin.dispatch_error", {"path": path, "error": repr(exc)})
            return self.send_json({"error": str(exc)}, 500)
        if res is None:
            return self.send_text("not found", 404)
        code, payload = res
        if isinstance(payload, str):
            return self.send_text(payload, code)
        return self.send_json(payload, code)

    # ---------- project files (картинки в чате) ----------
    FILE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".svg", ".pdf"}

    def send_file(self, qs):
        rel = (qs.get("path") or [""])[0].strip()
        if not rel:
            return self.send_json({"error": "path required"}, 400)
        roots = [(Path(r["folder"]) if r["folder"] else (db.DATA / "projects" / r["id"])).resolve()
                 for r in db.q("SELECT id, folder FROM projects")]
        roots.append((db.DATA / "projects").resolve())
        roots.append((db.DATA / "inbox").resolve())
        cand = Path(rel)
        if not cand.is_absolute() and "/" not in rel and "\\" not in rel:
            # ссылки из старых сообщений содержат только имя файла вложения
            row = db.one("SELECT path FROM attachments WHERE name=?"
                         " ORDER BY created_at DESC LIMIT 1", (rel,))
            if row:
                cand = Path(row["path"])
        for base in roots:
            try:
                p = (cand if cand.is_absolute() else base / cand).resolve()
                inside = p == base or os.path.commonpath([str(p), str(base)]) == str(base)
            except Exception:
                continue
            if not inside or not p.is_file():
                continue
            if p.suffix.lower() not in self.FILE_EXT:
                return self.send_json({"error": "type not allowed"}, 403)
            if p.stat().st_size > 30 * 1024 * 1024:
                return self.send_json({"error": "too large"}, 413)
            data = p.read_bytes()
            ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            # svg/xml не должен исполнить скрипт на нашем origin
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src data:")
            self.send_header("Content-Disposition",
                             "inline; filename*=UTF-8''" + urllib.parse.quote(p.name, safe=""))
            self.end_headers()
            self.wfile.write(data)
            return
        return self.send_json({"error": "not found"}, 404)

    # ---------- static ----------
    def open_link(self, url: str):
        """Ссылку из чата открываем в системном браузере, а не новым app-окном."""
        url = (url or "").strip()
        if not re.match(r"^https?://[^\s]+$", url, re.I) or len(url) > 2048:
            return self.send_json({"ok": False, "error": "разрешены только http/https ссылки"}, 400)
        try:
            if IS_WIN:
                os.startfile(url)  # noqa: S606 — открывает браузер по умолчанию
            else:
                import webbrowser
                webbrowser.open(url)
            db.log("info", "link.open", {"url": url[:300]})
            return self.send_json({"ok": True})
        except Exception as exc:
            db.log("warn", "link.open_failed", {"error": str(exc)[:200], "url": url[:300]})
            return self.send_json({"ok": False, "error": str(exc)[:200]}, 500)

    def serve_static(self, path: str):
        rel = "index.html" if path in ("/", "") else path[len("/static/"):]
        target = (STATIC / rel).resolve()
        if STATIC.resolve() not in target.parents and target != STATIC.resolve():
            return self.send_text("forbidden", 403)
        if not target.exists() or target.is_dir():
            return self.send_text("not found", 404)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if target.suffix == ".woff2":
            ctype = "font/woff2"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # no-store: правки интерфейса видны сразу, без жёсткой перезагрузки
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ---------- GET ----------
    def handle_one_request(self):
        # тело относится к одному запросу, а Handler живёт всё keep-alive соединение
        self._body_cache = None
        super().handle_one_request()

    def do_GET(self):
        if not self.guard():
            return
        path, qs = self.route()
        try:
            if path == "/" or path == "/agora":
                return self.serve_static("/static/agora.html")
            if path.startswith("/static/"):
                return self.serve_static(path)
            if path == "/api/file":
                return self.send_file(qs)
            if path == "/api/ping":
                return self.send_json({"ok": True, "pid": os.getpid(), "version": VERSION})
            if path == "/api/update":
                return self.send_json(update.status())
            if path == "/api/settings":
                rows = db.q("SELECT key, value FROM meta ORDER BY key")
                st = {r["key"]: r["value"] for r in rows}
                return self.send_json({"ok": True, "settings": st, **st})
            if path == "/api/ui/version":
                return self.send_json({"v": ui_version()})
            if path == "/api/fs/list":
                return self.send_json(fs_list((qs.get("path") or [""])[0]))
            if path == "/api/ws/roots":
                return self.send_json(workspace.roots())
            if path == "/api/ws/tree":
                return self.send_json(workspace.tree(
                    (qs.get("path") or [""])[0],
                    int((qs.get("depth") or ["3"])[0] or 3)))
            if path == "/api/ws/read":
                return self.send_json(workspace.read_text((qs.get("path") or [""])[0]))
            if path == "/api/ws/doc":
                return self.send_json(workspace.read_office((qs.get("path") or [""])[0]))
            if path == "/api/open-link":
                u = (qs.get("u") or [""])[0]
                return self.open_link(u)
            if path == "/api/plugins":
                return self.send_json(PLUGINS.listing())
            if path.startswith("/api/plugins/") and path.endswith("/config"):
                parts = path.strip("/").split("/")
                if len(parts) == 4:
                    res = PLUGINS.get_config(parts[2])
                    if res is None:
                        return self.send_json({"error": "плагин не найден"}, 404)
                    return self.send_json(res)
            if path.startswith("/api/plugin/"):
                return self.plugin_call("GET", path, qs=qs)
            if path == "/api/bootstrap":
                return self.send_json({
                    "version": VERSION, "root": str(ROOT),
                    "projects": db.q("SELECT * FROM projects WHERE archived=0 ORDER BY sort, created_at"),
                    "chats": db.q("SELECT id,project_id,title,provider,model,agent_id,reasoning,archived,updated_at"
                                  " FROM chats WHERE archived=0 ORDER BY updated_at DESC"),
                    "providers": [
                        public_provider(r)
                        for r in db.q("SELECT name,label,base_url,model_default,kind,enabled,extra,"
                                      "CASE WHEN api_key='' THEN 0 ELSE 1 END AS has_key "
                                      "FROM providers ORDER BY sort")
                    ],
                    "settings": {k: db.setting(k, d) for k, d in
                                 (("agent_name", None), ("lang", "ru"), ("theme", "light"), ("hue", 221),
                                  ("default_provider", None), ("default_model", None), ("log_mode", None),
                                  ("max_steps", None), ("subagents_mode", None), ("subagents_limit", None),
                                  ("subagents_timeout", None), ("subagents_write", None),
                                  ("attach_allow_any", None), ("pattern", "none"), ("mascot", 1),
                                  ("auto_proxy", "1"))},
                    "giga_keys": [gigakeys.public(k) for k in gigakeys.all_keys()],
                    "giga_status": proc.status(),
                    "skills": len(skills.all_skills()),
                    "proposals": db.q("SELECT id,chat_id,name,description,status,created_at"
                                      " FROM proposals WHERE status='new' ORDER BY created_at DESC"),
                    "data": str(db.DATA),
                    "data_size": f"{sum(f.stat().st_size for f in db.DATA.rglob('*') if f.is_file()) / 1048576:.1f} МБ",
                    "languages": sorted(p.stem for p in (STATIC / "i18n").glob("*.json")),
                    "giga": proc.status(),
                    "giga_creds": bool(db.setting("giga_creds", "")),
                    "running": running_chats(),
                })
            if path == "/api/chats":
                pid = (qs.get("project") or [""])[0]
                if pid:
                    return self.send_json(db.q("SELECT * FROM chats WHERE project_id=? ORDER BY updated_at DESC", (pid,)))
                return self.send_json(db.q("SELECT * FROM chats ORDER BY updated_at DESC LIMIT 100"))
            if path.startswith("/api/chats/") and path.endswith("/messages"):
                cid = path.split("/")[3]
                # tool rows are needed by the UI to rebuild one assistant message
                # with its tool calls/results (they are hidden from the chat list,
                # not from the message view).
                return self.send_json(db.q("SELECT id,role,content,reasoning,tools,tin,tout,agent_id,created_at"
                                           " FROM messages WHERE chat_id=? ORDER BY id", (cid,)))
            if path.startswith("/api/chats/") and path.endswith("/state"):
                cid = path.split("/")[3]
                with RUNS_LOCK:
                    running = cid in RUNS
                with STOPS_LOCK:
                    stopping = bool(STOPS.get(cid) and STOPS[cid].is_set())
                last = db.one("SELECT id FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 1", (cid,))
                return self.send_json({"chat_id": cid, "running": running, "stopping": stopping,
                                       "last_id": (last or {}).get("id", 0),
                                       "question": agent.pending_question(cid)})
            if path.startswith("/api/chats/") and path.endswith("/context"):
                cid = path.split("/")[3]
                return self.send_json(agent.context_stats(cid))
            if path == "/api/agents":
                pid = (qs.get("project") or [""])[0]
                return self.send_json(agents.all_agents(pid) if pid else
                                      [agents.public(r) for r in db.q("SELECT * FROM agents ORDER BY project_id, is_main DESC, sort")])
            if path == "/api/agent-proposals":
                pid = (qs.get("project") or [""])[0]
                if not pid:
                    return self.send_json([])
                return self.send_json(agents.proposals(pid))
            if path == "/api/attachments":
                cid = (qs.get("chat") or [""])[0]
                if not cid:
                    return self.send_json([])
                rows = db.q("SELECT * FROM attachments WHERE chat_id=? ORDER BY id", (cid,))
                return self.send_json([attachments.public(r) for r in rows])
            if path == "/api/subagent-runs":
                cid = (qs.get("chat") or [""])[0]
                if not cid:
                    return self.send_json([])
                return self.send_json(db.q("SELECT * FROM subagent_runs WHERE chat_id=? ORDER BY id", (cid,)))
            if path.startswith("/api/attachment/") and path.endswith("/raw"):
                aid = path.split("/")[3]
                row = db.one("SELECT * FROM attachments WHERE id=?", (aid,))
                if not row:
                    return self.send_text("not found", 404)
                p = Path(row["path"])
                if not p.is_file():
                    return self.send_text("file missing", 404)
                if p.stat().st_size > 100 * 1024 * 1024:
                    return self.send_text("too large", 413)
                data = p.read_bytes()
                ctype = row["mime"] or mimetypes.guess_type(str(p))[0] or "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Disposition",
                                 "inline; filename*=UTF-8''" + urllib.parse.quote(row["name"], safe=""))
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/skills":
                return self.send_json(skills.all_skills())
            if path.startswith("/api/skills/") and path.endswith("/file"):
                sid = path.split("/")[3]
                row = db.one("SELECT path FROM skills WHERE id=?", (sid,))
                if not row or not Path(row["path"]).exists():
                    return self.send_text("не найдено", 404)
                return self.send_text(Path(row["path"]).read_text("utf-8", errors="replace"))
            if path == "/api/proposals":
                return self.send_json(db.q("SELECT * FROM proposals ORDER BY created_at DESC LIMIT 50"))
            if path == "/api/memory":
                return self.send_json(memory.all_rows())
            if path == "/api/logs":
                level = (qs.get("level") or [""])[0]
                chat = (qs.get("chat") or [""])[0]
                text = (qs.get("q") or [""])[0]
                _qv = int((qs.get("limit") or ["300"])[0])
                limit = 5000 if _qv == 0 else min(_qv, 5000)
                sql = "SELECT * FROM logs WHERE 1=1"
                args = []
                if level and level != "all":
                    sql += " AND level=?"
                    args.append(level)
                if chat:
                    sql += " AND chat_id=?"
                    args.append(chat)
                if text:
                    sql += " AND (event LIKE ? OR payload LIKE ?)"
                    args += [f"%{text}%", f"%{text}%"]
                sql += " ORDER BY id DESC LIMIT ?"
                args.append(limit)
                return self.send_json(db.q(sql, tuple(args)))
            if path == "/api/gigachat/status":
                return self.send_json(proc.status())
            if path == "/api/gigachat/keys":
                keys = [gigakeys.public(k) for k in gigakeys.all_keys()]
                return self.send_json({"keys": keys,
                                       "active": next((k for k in keys if k["active"]), None),
                                       "status": proc.status(),
                                       "scopes": [{"value": v, "label": n}
                                                  for v, n in gigakeys.SCOPES.items()]})
            if path == "/api/gigachat/log":
                return self.send_text(proc.tail_log(int((qs.get("lines") or ["300"])[0])))
            if path == "/api/graph":
                return self.send_json(graph.load())
            if path == "/api/graph/stats":
                return self.send_json(graph.stats())
            if path == "/api/graph/domains":
                return self.send_json({"packs": domains.packs()})
            if path == "/api/sandbox/runs":
                return self.send_json({"runs": sandbox.runs()})
            if path.startswith("/api/providers/") and path.endswith("/models"):
                name = path.split("/")[3]
                try:
                    prov = llm.get_provider(name)
                    extra_models = (prov.get("extra_obj") or {}).get("_models") or []
                    try:
                        live = llm.list_models(prov)
                    except Exception:
                        live = []
                    models = list(dict.fromkeys(live + extra_models))
                    if not models:
                        return self.send_json({"error": "не удалось получить список моделей"}, 400)
                    return self.send_json({"models": models})
                except Exception as exc:
                    return self.send_json({"error": str(exc)}, 400)
            if path == "/api/search":
                q = (qs.get("q", [""])[0] or "").strip()[:120]
                if len(q) < 2:
                    return self.send_json({"q": q, "chats": [], "messages": [], "agents": []})
                like = "%" + q.replace("%", "").replace("_", "") + "%"
                chats = db.q(
                    "SELECT id, project_id, title FROM chats WHERE archived=0 AND title LIKE ? "
                    "ORDER BY updated_at DESC LIMIT 8", (like,))
                msgs = db.q(
                    "SELECT m.id, m.chat_id, c.title AS chat_title, c.project_id, m.role, "
                    "       substr(replace(m.content, char(10), ' '), "
                    "              CASE WHEN instr(m.content, ?) > 30 THEN instr(m.content, ?) - 30 ELSE 1 END, 120) AS snippet "
                    "FROM messages m JOIN chats c ON c.id = m.chat_id "
                    "WHERE c.archived = 0 AND m.content LIKE ? "
                    "ORDER BY m.id DESC LIMIT 12", (q, q, like))
                agent_rows = db.q("SELECT id, name, emoji FROM agents WHERE name LIKE ? LIMIT 6", (like,))
                return self.send_json({"q": q, "chats": chats, "messages": msgs, "agents": agent_rows})

            if path.startswith("/api/i18n/"):
                lang = path.rsplit("/", 1)[-1].replace("..", "")
                target = STATIC / "i18n" / f"{lang}.json"
                if target.exists():
                    return self.send_text(target.read_text("utf-8"), ctype="application/json; charset=utf-8")
                return self.send_json({})
            return self.send_text("not found", 404)
        except Exception as exc:
            db.log("error", "http.get_error", {"path": path, "error": repr(exc)})
            return self.send_json({"error": str(exc)}, 500)

    # ---------- POST ----------
    def do_POST(self):
        if not self.guard():
            return
        path, qs = self.route()
        try:
            if path == "/api/update/check":
                self.body()
                try:
                    res = update.check(force=True)
                except update.UpdateError as exc:
                    return self.send_json({"ok": False, "error": str(exc),
                                           "current": VERSION}, 502)
                db.log("info", "update.checked", {"current": VERSION, "latest": res.get("tag"),
                                                  "has_update": res.get("has_update")})
                return self.send_json(res)
            if path == "/api/update/apply":
                data = self.body()
                try:
                    res = update.apply(str(data.get("tag") or ""))
                except update.UpdateError as exc:
                    return self.send_json({"ok": False, "error": str(exc)}, 502)
                except Exception as exc:
                    db.log("error", "update.failed", {"error": traceback.format_exc(limit=4)})
                    return self.send_json({"ok": False, "error": "обновление упало: %s" % exc}, 500)
                db.log("info" if res.get("updated") else "debug", "update.applied",
                       {"from": res.get("from"), "to": res.get("to"),
                        "changed": res.get("changed_total"), "added": res.get("added_total"),
                        "updated": res.get("updated")})
                if res.get("updated"):
                    threading.Thread(target=restart_soon, daemon=True).start()
                    res["restarting"] = True
                return self.send_json(res)
            if path.startswith("/api/chats/") and path.endswith("/stop"):
                cid = path.split("/")[3]
                self.body()  # drain body; otherwise it poisons the keep-alive connection
                with STOPS_LOCK:
                    ev = STOPS.get(cid)
                if ev is not None:
                    ev.set()
                db.log("info", "chat.stop", {"chat": cid, "active": ev is not None})
                return self.send_json({"ok": True, "stopped": ev is not None})
            if path.startswith("/api/chats/") and path.endswith("/answer"):
                cid = path.split("/")[3]
                data = self.body()
                ok = agent.answer_question(cid, str(data.get("request_id") or ""),
                                           data.get("answers") or {})
                return self.send_json({"ok": ok}, 200 if ok else 409)
            if path.startswith("/api/chats/") and path.endswith("/send"):
                return self.stream_chat(path.split("/")[3])
            if path.startswith("/api/chats/") and path.endswith("/compress"):
                cid = path.split("/")[3]
                self.body()
                stats = agent.compress(cid)
                db.log("info", "chat.compress", {"chat": cid, "pct": stats.get("pct")})
                return self.send_json({"ok": True, **stats})
            if path == "/api/graph/build":
                data = self.body()
                try:
                    res = graph.build(provider=str(data.get("provider") or ""),
                                      model=str(data.get("model") or ""),
                                      pass2=bool(data.get("pass2", True)),
                                      force=bool(data.get("force", False)))
                    return self.send_json({"ok": True, **res})
                except Exception as exc:
                    return self.send_json({"ok": False, "error": str(exc)}, 500)
            if path == "/api/graph/domains":
                data = self.body()
                pid = str(data.get("id") or "").strip()
                force = bool(data.get("force"))
                try:
                    res = domains.import_all(force=force) if pid in ("", "all") else domains.import_pack(pid, force=force)
                    db.log("info", "graph.domain", {"id": pid or "all", "ok": res.get("ok")})
                    return self.send_json({"ok": True, **res, "stats": graph.stats()})
                except Exception as exc:
                    return self.send_json({"ok": False, "error": str(exc)}, 500)
            if path == "/api/sandbox/run":
                data = self.body()
                res = sandbox.run(str(data.get("code") or ""), data.get("timeout") or 20)
                return self.send_json(res)
            if path == "/api/sandbox/file":
                data = self.body()
                return self.send_json(sandbox.read_file(str(data.get("run_id") or ""),
                                                        str(data.get("name") or "")))
            if path == "/api/sandbox/clear":
                data = self.body()
                return self.send_json(sandbox.clear(str(data.get("run_id") or "")))
            if path == "/api/web/deep":
                data = self.body()
                q = str(data.get("query") or "").strip()
                if len(q) < 3:
                    return self.send_json({"ok": False, "error": "слишком короткий запрос"}, 400)
                res = deepsearch.deep(q, pages=data.get("pages") or 4,
                                      ingest=bool(data.get("ingest", True)))
                return self.send_json(res)
            if path == "/api/graph/query":
                data = self.body()
                mode = (data.get("mode") or "shadow").strip()
                if mode not in ("shadow", "active"):
                    mode = "shadow"
                return self.send_json(graph.query(str(data.get("text") or ""), mode=mode))
            if path == "/api/graph/feedback":
                data = self.body()
                try:
                    inj = int(data.get("injection_id") or 0)
                except (TypeError, ValueError):
                    inj = 0
                return self.send_json(graph.feedback(str(data.get("edge_id") or ""),
                                                     str(data.get("action") or "rejected"),
                                                     injection_id=inj,
                                                     node_ids=data.get("node_ids") or []))
            if path == "/api/pick-file":
                self.body()
                script = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    "$d=New-Object System.Windows.Forms.OpenFileDialog; "
                    "$d.Title='Прикрепить файл'; $d.CheckFileExists=$true; "
                    "if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){[Console]::Out.Write($d.FileName)}"
                )
                try:
                    res = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script],
                                         capture_output=True, timeout=240)
                    picked = res.stdout.decode("utf-8", "replace").strip()
                except Exception as exc:
                    return self.send_json({"error": str(exc)}, 500)
                return self.send_json({"path": picked} if picked else {"cancelled": True})
            if path == "/api/upload":
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return self.send_json({"error": "пустой файл"}, 400)
                if length > 100 * 1024 * 1024:
                    return self.send_json({"error": "файл больше 100 МБ"}, 413)
                _, qs = self.route()
                name = Path((qs.get("name") or ["dropped.bin"])[0]).name or "dropped.bin"
                inbox = db.DATA / "inbox"
                inbox.mkdir(parents=True, exist_ok=True)
                target = inbox / db.uid("f_") / name
                target.parent.mkdir(parents=True, exist_ok=True)
                remaining = length
                with target.open("wb") as fh:
                    while remaining > 0:
                        chunk = self.rfile.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        fh.write(chunk)
                        remaining -= len(chunk)
                do_ocr = (qs.get("ocr") or ["0"])[0] in ("1", "true")
                pid = (qs.get("project") or [""])[0]
                cid = (qs.get("chat") or [""])[0]
                if cid and not pid:
                    chat = db.one("SELECT project_id FROM chats WHERE id=?", (cid,))
                    pid = (chat or {}).get("project_id", "")
                res = attachments.store(pid, cid, str(target), do_ocr)
                if not res.get("ok"):
                    target.unlink(missing_ok=True)
                    return self.send_json(res, 400)
                return self.send_json(res)
            data = self.body()
            if path.startswith("/api/plugins/"):
                parts = path.strip("/").split("/")
                if len(parts) == 4 and parts[3] in ("enable", "disable", "config"):
                    name = parts[2]
                    if parts[3] == "enable":
                        res = PLUGINS.enable(name)
                    elif parts[3] == "disable":
                        res = PLUGINS.disable(name)
                    else:
                        values = data.get("config") if isinstance(data.get("config"), dict) else data
                        res = PLUGINS.set_config(name, values)
                    return self.send_json(res, 200 if res.get("ok") else 400)
            if path.startswith("/api/plugin/"):
                return self.plugin_call("POST", path, body=data, qs=qs)
            if path == "/api/attachments":
                p = str(data.get("path") or "").strip()
                if not p:
                    return self.send_json({"error": "path required"}, 400)
                pid = str(data.get("project_id") or "")
                cid = str(data.get("chat_id") or "")
                if cid and not pid:
                    chat = db.one("SELECT project_id FROM chats WHERE id=?", (cid,))
                    pid = (chat or {}).get("project_id", "")
                if db.setting("attach_allow_any", "1") != "1" and pid:
                    project = db.one("SELECT folder FROM projects WHERE id=?", (pid,)) or {}
                    base = Path(project.get("folder") or (db.DATA / "projects" / pid)).resolve()
                    try:
                        inside = Path(p).resolve() == base or os.path.commonpath(
                            [str(Path(p).resolve()), str(base)]) == str(base)
                    except Exception:
                        inside = False
                    if not inside:
                        return self.send_json({"error": "файлы вне проекта запрещены в настройках"}, 403)
                res = attachments.store(pid, cid, p, bool(data.get("ocr")))
                return self.send_json(res, 200 if res.get("ok") else 400)
            if path == "/api/agents":
                pid = str(data.get("project_id") or "")
                if not pid:
                    return self.send_json({"error": "project_id required"}, 400)
                return self.send_json(agents.create(pid, data))
            if path == "/api/agent-proposals":
                pid = str(data.get("project_id") or "")
                if not pid:
                    return self.send_json({"error": "project_id required"}, 400)
                return self.send_json(agents.propose(
                    pid, str(data.get("chat_id") or ""), str(data.get("action") or "create"),
                    data.get("payload") or {}, str(data.get("agent_id") or "")))
            if path.startswith("/api/agent-proposals/") and path.endswith("/accept"):
                self.body()
                return self.send_json(agents.accept_proposal(path.split("/")[3]))
            if path.startswith("/api/agent-proposals/") and path.endswith("/reject"):
                self.body()
                return self.send_json(agents.reject_proposal(path.split("/")[3]))
            if path == "/api/projects":
                name = str(data.get("name") or "").strip()[:120] or "Проект"
                pid = db.uid("p_")
                folder = str(data.get("folder") or "").strip() or str(db.DATA / "projects" / pid)
                try:
                    target = Path(folder).expanduser()
                    target.mkdir(parents=True, exist_ok=True)
                    folder = str(target.resolve())
                except OSError as exc:
                    return self.send_json({"error": f"папка недоступна: {exc}"}, 400)
                db.run("INSERT INTO projects(id,name,folder,full_access,created_at,sort) VALUES(?,?,?,?,?,?)",
                       (pid, name, folder, 1 if data.get("full_access") else 0,
                        db.now(), int(db.setting("project_seq", "0") or 0)))
                db.set_setting("project_seq", int(db.setting("project_seq", "0") or 0) + 1)
                agents.ensure_main(pid)
                db.log("info", "project.create", {"id": pid, "folder": folder})
                return self.send_json(db.one("SELECT * FROM projects WHERE id=?", (pid,)))
            if path == "/api/chats":
                cid = db.uid("c_")
                provider = data.get("provider") or db.setting("default_provider", "deepseek")
                model = data.get("model") or ""
                main = agents.main_agent(data["project_id"])
                db.run("INSERT INTO chats(id,project_id,title,provider,model,agent_id,created_at,updated_at)"
                       " VALUES(?,?,?,?,?,?,?,?)",
                       (cid, data["project_id"], data.get("title") or "Новый чат", provider, model,
                        data.get("agent_id") or (main or {}).get("id", ""), db.now(), db.now()))
                return self.send_json(db.one("SELECT * FROM chats WHERE id=?", (cid,)))
            if path == "/api/settings":
                for key, value in data.items():
                    db.set_setting(key, value)
                return self.send_json({"ok": True})
            if path in ("/api/window/minimize", "/api/window/close"):
                act = path.rsplit("/", 1)[-1]
                ok = app_window_action(act)
                return self.send_json({"ok": ok, "action": act})
            if path == "/api/skills/reindex":
                self.body()
                return self.send_json({"count": skills.scan()})
            if path.startswith("/api/proposals/") and path.endswith("/accept"):
                self.body()
                pid = path.split("/")[3]
                row = db.one("SELECT * FROM proposals WHERE id=?", (pid,))
                if not row:
                    return self.send_json({"error": "нет такого предложения"}, 404)
                saved = skills.save_from_draft(row["draft"], row["chat_id"])
                db.run("UPDATE proposals SET status='accepted' WHERE id=?", (pid,))
                db.log("info", "skill.saved", saved)
                return self.send_json({"ok": True, **saved})
            if path.startswith("/api/proposals/") and path.endswith("/reject"):
                self.body()
                pid = path.split("/")[3]
                db.run("UPDATE proposals SET status='rejected' WHERE id=?", (pid,))
                return self.send_json({"ok": True})
            if path == "/api/skills/save":
                saved = skills.save_from_draft(data.get("draft", ""), data.get("chat_id", ""))
                return self.send_json({"ok": True, **saved})
            if path == "/api/memory":
                mid = memory.add(data.get("text", ""), data.get("kind", "fact"))
                return self.send_json({"ok": True, "id": mid})
            if path == "/api/fs/check":
                folder = data.get("folder", "")
                p = Path(folder)
                return self.send_json({"exists": p.exists(), "is_dir": p.is_dir(),
                                       "items": len(list(p.iterdir())) if p.is_dir() else 0})
            if path == "/api/gigachat/keys":
                data = self.body() or {}
                try:
                    res = gigakeys.add(data.get("title", ""), data.get("key", ""),
                                       data.get("scope", gigakeys.DEFAULT_SCOPE))
                except ValueError as exc:
                    return self.send_json({"ok": False, "error": str(exc)}, 400)
                res["keys"] = [gigakeys.public(k) for k in gigakeys.all_keys()]
                res["active"] = next((k for k in res["keys"] if k["active"]), None)
                res["status"] = proc.status()
                return self.send_json(res)
            if path.startswith("/api/gigachat/keys/"):
                parts = path.strip("/").split("/")
                if len(parts) < 5:
                    return self.send_json({"error": "не хватает действия"}, 404)
                try:
                    key_id = int(parts[3])
                except ValueError:
                    return self.send_json({"error": "неверный id ключа"}, 400)
                action = parts[4]
                data = self.body() or {}
                if action == "check":
                    row = gigakeys.get(key_id)
                    if not row:
                        return self.send_json({"error": "ключ не найден"}, 404)
                    ok, message = gigakeys.check(row)
                    current = gigakeys.active()
                    return self.send_json({
                        "ok": ok, "message": message,
                        "keys": [gigakeys.public(k) for k in gigakeys.all_keys()],
                        "active": gigakeys.public(current) if current else None,
                    })
                if action == "use":
                    res = gigakeys.use(key_id)
                elif action == "delete":
                    res = gigakeys.remove(key_id)
                elif action == "toggle":
                    res = gigakeys.toggle(key_id, bool(data.get("enabled", True)))
                else:
                    return self.send_json({"error": "неизвестное действие"}, 404)
                res["keys"] = [gigakeys.public(k) for k in gigakeys.all_keys()]
                res["active"] = next((k for k in res["keys"] if k["active"]), None)
                res["status"] = proc.status()
                return self.send_json(res, 200 if res.get("ok") else 400)
            if path == "/api/gigachat/start":
                data = self.body() or {}
                credentials = (data.get("credentials") or "").strip()
                if credentials:
                    try:
                        return self.send_json(gigakeys.set_active_credentials(
                            credentials, data.get("scope") or gigakeys.DEFAULT_SCOPE))
                    except ValueError as exc:
                        return self.send_json({"ok": False, "error": str(exc)}, 400)
                return self.send_json(gigakeys.ensure_running())
            if path == "/api/gigachat/stop":
                self.body()
                return self.send_json(proc.stop())
            if path == "/api/providers/models":
                data = self.body() or {}
                name = (data.get("name") or "").strip()
                row = db.one("SELECT * FROM providers WHERE name=?", (name,)) if name else None
                if name and not row:
                    return self.send_json({"error": "провайдер не найден"}, 404)
                base_url = (data.get("base_url") or (row["base_url"] if row else "") or "").strip().rstrip("/")
                parsed = urllib.parse.urlparse(base_url)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    return self.send_json({"error": "base_url должен начинаться с http:// или https://"}, 400)
                typed_key = (data.get("api_key") or "").strip()
                extra = {}
                if row:
                    try:
                        extra = json.loads((row["extra"] if row["extra"] else "") or "{}")
                    except ValueError:
                        extra = {}
                prov = {"name": name or "probe", "base_url": base_url,
                        "api_key": typed_key or ((row["api_key"] if row else "") or ""),
                        "extra_obj": extra}
                try:
                    models = llm.list_models(prov)
                except urllib.error.HTTPError as exc:
                    message = ("ключ не подошёл" if exc.code in (401, 403)
                               else "эндпоинт не найден — проверь base_url" if exc.code == 404
                               else "слишком много запросов" if exc.code == 429
                               else f"сервер ответил HTTP {exc.code}")
                    db.log("warn", "provider.models", {"provider": name or "probe", "ok": False,
                                                       "status": exc.code})
                    return self.send_json({"ok": False, "error": message}, 400)
                except Exception as exc:
                    db.log("warn", "provider.models", {"provider": name or "probe", "ok": False,
                                                        "error": type(exc).__name__})
                    return self.send_json({"ok": False, "error": "нет связи с сервером"}, 400)
                models = list(dict.fromkeys(str(m) for m in models if str(m).strip()))
                db.log("info", "provider.models", {"provider": name or "probe", "count": len(models)})
                return self.send_json({"ok": True, "models": models})
            if path == "/api/providers":
                data = self.body() or {}
                name = (data.get("name") or "").strip().lower()
                if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,40}", name):
                    return self.send_json({"error": "имя: латиница, цифры, дефис или подчёркивание"}, 400)
                if name in llm.PRESETS or db.one("SELECT name FROM providers WHERE name=?", (name,)):
                    return self.send_json({"error": "провайдер с таким именем уже есть"}, 400)
                base_url = (data.get("base_url") or "").strip().rstrip("/")
                parsed = urllib.parse.urlparse(base_url)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    return self.send_json({"error": "base_url должен начинаться с http:// или https://"}, 400)
                label = (data.get("label") or "").strip()[:80] or name
                models = data.get("models") or []
                if isinstance(models, str):
                    models = models.split(",")
                models = [str(m).strip() for m in models if str(m).strip()][:80]
                model_default = (data.get("model_default") or "").strip() or (models[0] if models else "")
                api_key = (data.get("api_key") or "").strip()
                sort = (db.one("SELECT COALESCE(MAX(sort), 0) + 1 AS n FROM providers") or {"n": 1})["n"]
                db.run("INSERT INTO providers(name,kind,label,base_url,api_key,model_default,extra,enabled,sort)"
                       " VALUES(?,?,?,?,?,?,?,?,?)",
                       (name, "openai", label, base_url, api_key, model_default,
                        json.dumps({"_models": models}), 1, sort))
                db.log("info", "provider.added", {"provider": name, "models": len(models)})
                return self.send_json(public_provider(db.one("SELECT * FROM providers WHERE name=?", (name,))))
            if path.startswith("/api/providers/") and path.endswith("/check"):
                name = path.split("/")[3]
                body = self.body() or {}
                try:
                    prov = llm.get_provider(name)
                except RuntimeError as exc:
                    return self.send_json({"ok": False, "error": str(exc)}, 404)
                typed_key = (body.get("api_key") or "").strip()
                if typed_key:
                    prov["api_key"] = typed_key
                try:
                    models = llm.list_models(prov)
                except urllib.error.HTTPError as exc:
                    message = ("ключ не подошёл" if exc.code in (401, 403)
                               else "эндпоинт не найден — проверь base_url" if exc.code == 404
                               else "слишком много запросов" if exc.code == 429
                               else f"сервер ответил HTTP {exc.code}")
                    db.log("warn", "provider.check", {"provider": name, "ok": False,
                                                      "status": exc.code})
                    return self.send_json({"ok": False, "error": message}, 400)
                except Exception as exc:
                    db.log("warn", "provider.check", {"provider": name, "ok": False,
                                                      "error": type(exc).__name__})
                    return self.send_json({"ok": False, "error": "нет связи с сервером"}, 400)
                saved = False
                if body.get("save") and typed_key:
                    db.run("UPDATE providers SET api_key=? WHERE name=?", (typed_key, name))
                    saved = True
                # у своих и у Cloud.ru модели не зашиты в пресет — запоминаем то,
                # что реально отдал эндпоинт, только если выбора ещё нет:
                # иначе «проверить» затрёт галочки, которые поставил пользователь
                models_saved = False
                if name == "cloudru" or name not in llm.PRESETS:
                    row = db.one("SELECT extra FROM providers WHERE name=?", (name,))
                    extra = json.loads((row["extra"] if row else "") or "{}")
                    if "_models" not in extra:
                        extra["_models"] = models[:80]
                        db.run("UPDATE providers SET extra=? WHERE name=?", (json.dumps(extra), name))
                        models_saved = True
                db.log("info", "provider.check", {"provider": name, "ok": True,
                                                  "count": len(models), "saved": saved})
                return self.send_json({"ok": True, "count": len(models),
                                       "models": models[:12], "saved": saved,
                                       "models_saved": models_saved})
            if path == "/api/open-data":
                self.body()
                target = str(db.DATA)
                if os.name == "nt":
                    subprocess.Popen(["explorer", target])
                else:
                    subprocess.Popen(["xdg-open", target])
                return self.send_json({"ok": True, "path": target})
            if path == "/api/shutdown":
                self.body()
                def _bye():
                    # os._exit обходит finally в main(): прокси иначе остаётся
                    # висеть на 8090 после перезапуска стика
                    try:
                        proc.stop()
                    finally:
                        try:
                            (db.DATA / "stick.lock").unlink(missing_ok=True)
                        except Exception:
                            pass
                        os._exit(0)
                threading.Timer(0.4, _bye).start()
                return self.send_json({"ok": True})
            return self.send_text("not found", 404)
        except Exception as exc:
            db.log("error", "http.post_error", {"path": path, "error": repr(exc),
                                                "tb": traceback.format_exc()[-1200:]})
            return self.send_json({"error": str(exc)}, 500)

    # ---------- PATCH / DELETE ----------
    def do_PATCH(self):
        if not self.guard():
            return
        path, qs = self.route()
        data = self.body()
        try:
            if path == "/api/graph":
                return self.send_json(graph.patch(data or {}))
            if path.startswith("/api/plugin/"):
                return self.plugin_call("PATCH", path, body=data, qs=qs)
            if path.startswith("/api/projects/"):
                pid = path.split("/")[3]
                if not db.one("SELECT id FROM projects WHERE id=?", (pid,)):
                    return self.send_json({"error": "проект не найден"}, 404)
                if "folder" in data:
                    folder = str(data.get("folder") or "").strip()
                    if folder:
                        try:
                            target = Path(folder).expanduser()
                            target.mkdir(parents=True, exist_ok=True)
                            data["folder"] = str(target.resolve())
                        except OSError as exc:
                            return self.send_json({"error": f"папка недоступна: {exc}"}, 400)
                for key in ("name", "folder", "archived"):
                    if key in data:
                        db.run(f"UPDATE projects SET {key}=? WHERE id=?", (data[key], pid))
                if "full_access" in data:
                    db.run("UPDATE projects SET full_access=? WHERE id=?", (1 if data["full_access"] else 0, pid))
                return self.send_json(db.one("SELECT * FROM projects WHERE id=?", (pid,)))
            if path.startswith("/api/chats/"):
                cid = path.split("/")[3]
                for key in ("title", "model", "provider", "agent_id", "archived", "reasoning"):
                    if key in data:
                        db.run(f"UPDATE chats SET {key}=? WHERE id=?", (data[key], cid))
                return self.send_json(db.one("SELECT * FROM chats WHERE id=?", (cid,)))
            if path.startswith("/api/agent-proposals/"):
                prop = agents.edit_proposal(path.split("/")[3], data.get("payload") or data)
                return self.send_json(prop or {"error": "черновик не найден"}, 200 if prop else 404)
            if path.startswith("/api/agents/"):
                aid = path.split("/")[3]
                updated = agents.update(aid, data)
                return self.send_json(updated or {"error": "агент не найден"}, 200 if updated else 404)
            if path.startswith("/api/providers/"):
                name = path.split("/")[3]
                if not db.one("SELECT name FROM providers WHERE name=?", (name,)):
                    return self.send_json({"error": "провайдер не найден"}, 404)
                for key in ("base_url", "model_default", "extra", "label"):
                    if key in data:
                        db.run(f"UPDATE providers SET {key}=? WHERE name=?", (data[key], name))
                if "models" in data:
                    row = db.one("SELECT extra FROM providers WHERE name=?", (name,))
                    extra = json.loads((row["extra"] if row else "") or "{}")
                    models = data["models"] or []
                    if isinstance(models, str):
                        models = models.split(",")
                    extra["_models"] = [str(m).strip() for m in models if str(m).strip()][:80]
                    db.run("UPDATE providers SET extra=? WHERE name=?", (json.dumps(extra), name))
                if data.get("api_key"):
                    db.run("UPDATE providers SET api_key=? WHERE name=?", (data["api_key"], name))
                if "enabled" in data:
                    db.run("UPDATE providers SET enabled=? WHERE name=?", (1 if data["enabled"] else 0, name))
                return self.send_json({"ok": True})
            return self.send_text("not found", 404)
        except Exception as exc:
            return self.send_json({"error": str(exc)}, 500)

    def do_DELETE(self):
        if not self.guard():
            return
        path, qs = self.route()
        try:
            if path.startswith("/api/plugin/"):
                return self.plugin_call("DELETE", path, qs=qs)
            if path.startswith("/api/providers/"):
                name = path.split("/")[3]
                if name in llm.PRESETS:
                    return self.send_json({"error": "встроенного провайдера нельзя удалить"}, 400)
                if not db.one("SELECT name FROM providers WHERE name=?", (name,)):
                    return self.send_json({"error": "провайдер не найден"}, 404)
                db.run("DELETE FROM providers WHERE name=?", (name,))
                if db.setting("default_provider") == name:
                    db.set_setting("default_provider", "")
                db.log("info", "provider.deleted", {"provider": name})
                return self.send_json({"ok": True})
            if path.startswith("/api/projects/"):
                pid = path.split("/")[3].split("?")[0]
                if not db.one("SELECT id FROM projects WHERE id=?", (pid,)):
                    return self.send_text("not found", 404)
                chat_ids = [row["id"] for row in (db.q("SELECT id FROM chats WHERE project_id=?", (pid,)) or [])]
                for cid in chat_ids:
                    db.run("DELETE FROM fts_msg WHERE chat_id=?", (cid,))
                    db.run("DELETE FROM proposals WHERE chat_id=?", (cid,))
                db.run("DELETE FROM messages WHERE chat_id IN (SELECT id FROM chats WHERE project_id=?)", (pid,))
                attachments.forget(project_id=pid)
                db.run("DELETE FROM attachments WHERE project_id=?", (pid,))
                db.run("DELETE FROM subagent_runs WHERE chat_id IN (SELECT id FROM chats WHERE project_id=?)", (pid,))
                db.run("DELETE FROM chats WHERE project_id=?", (pid,))
                db.run("DELETE FROM agent_proposals WHERE project_id=?", (pid,))
                db.run("DELETE FROM agents WHERE project_id=?", (pid,))
                db.run("DELETE FROM memories WHERE project_id=?", (pid,))
                db.run("DELETE FROM projects WHERE id=?", (pid,))
                db.log("info", "project.deleted", {"project": pid, "chats": len(chat_ids)})
                return self.send_json({"ok": True, "chats": len(chat_ids)})
            if path.startswith("/api/chats/"):
                cid = path.split("/")[3]
                db.run("DELETE FROM messages WHERE chat_id=?", (cid,))
                attachments.forget(chat_id=cid)
                db.run("DELETE FROM attachments WHERE chat_id=?", (cid,))
                db.run("DELETE FROM subagent_runs WHERE chat_id=?", (cid,))
                db.run("DELETE FROM chats WHERE id=?", (cid,))
                return self.send_json({"ok": True})
            if path.startswith("/api/attachments/"):
                attachments.forget(att_id=path.split("/")[3])
                db.run("DELETE FROM attachments WHERE id=?", (path.split("/")[3],))
                return self.send_json({"ok": True})
            if path.startswith("/api/agents/"):
                return self.send_json(agents.remove(path.split("/")[3]))
            if path.startswith("/api/agent-proposals/"):
                db.run("DELETE FROM agent_proposals WHERE id=?", (path.split("/")[3],))
                return self.send_json({"ok": True})
            if path.startswith("/api/memory/"):
                memory.forget(path.split("/")[3])
                return self.send_json({"ok": True})
            if path.startswith("/api/skills/"):
                sid = path.split("/")[3]
                row = db.one("SELECT path FROM skills WHERE id=?", (sid,))
                if row:
                    Path(row["path"]).unlink(missing_ok=True)
                    try:
                        Path(row["path"]).parent.rmdir()
                    except OSError:
                        pass
                db.run("DELETE FROM skills WHERE id=?", (sid,))
                db.run("DELETE FROM fts_skill WHERE id=?", (sid,))
                return self.send_json({"ok": True})
            return self.send_text("not found", 404)
        except Exception as exc:
            return self.send_json({"error": str(exc)}, 500)

    # ---------- SSE ----------
    def ensure_gigachat(self, chat_id: str, emit) -> bool:
        """Прокси GigaChat поднимается по требованию.

        Без этого первый же запрос к 127.0.0.1:8090 падает с «подключение не
        установлено»: прокси запускается только кнопкой в настройках, а после
        старта ему нужно несколько секунд, чтобы начать слушать порт.
        """
        row = db.one("SELECT provider FROM chats WHERE id=?", (chat_id,))
        if not row or (row["provider"] or "") != "gigachat":
            return True
        if proc.port_open():
            return True
        res = proc.ensure_started(wait=60)
        if res.get("ok"):
            return True
        reason = str(res.get("error") or "прокси не запустился")
        db.log("error", "gigachat.autostart_failed", {"error": reason}, chat_id=chat_id)
        emit("error", {"message": "GigaChat: " + reason})
        return False

    def stream_chat(self, chat_id: str):
        data = self.body()
        text = (data.get("text") or "").strip()
        attachment_ids = data.get("attachment_ids") or []
        # ocr: true — распознавать картинки локально (Tesseract);
        #      false — отдать изображение модели, если она умеет смотреть
        ocr = data.get("ocr")
        ocr = True if ocr is None else bool(ocr)
        if not text and not attachment_ids:
            return self.send_json({"error": "пустое сообщение"}, 400)
        # one generation per chat: a second tab / refreshed page must not
        # interleave its messages into the same history
        with RUNS_LOCK:
            if chat_id in RUNS:
                db.log("warn", "chat.already_running", {}, chat_id=chat_id)
                return self.send_json({"error": "generation already running",
                                       "running": True}, 409)
            RUNS[chat_id] = True
        stop = threading.Event()
        with STOPS_LOCK:
            STOPS[chat_id] = stop
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            emit_lock = threading.Lock()

            def emit(kind: str, payload):
                try:
                    body = f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
                    # subagent threads may emit simultaneously; one write per event
                    with emit_lock:
                        self.wfile.write(body)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    # клиент закрыл вкладку — просим агент остановиться как можно
                    # скорее, иначе он допишет историю без читателя
                    stop.set()
                    raise SystemExit

            try:
                if self.ensure_gigachat(chat_id, emit):
                    run_chat(chat_id, text, emit, should_stop=stop.is_set,
                             attachment_ids=attachment_ids, ocr=ocr)
                    try:
                        emit("context", agent.context_stats(chat_id))
                    except Exception:
                        pass
            except SystemExit:
                raise
            except (BrokenPipeError, ConnectionResetError):
                stop.set()
            except Exception as exc:
                db.log("error", "sse.error", {"error": repr(exc), "tb": traceback.format_exc()[-1500:]},
                       chat_id=chat_id)
                try:
                    emit("error", {"message": f"{type(exc).__name__}: {exc}"})
                except (BrokenPipeError, ConnectionResetError, SystemExit):
                    pass
        finally:
            stop.set()
            with STOPS_LOCK:
                STOPS.pop(chat_id, None)
            with RUNS_LOCK:
                RUNS.pop(chat_id, None)
            self.close_connection = True


def _chrome_binary() -> Path | None:
    """Портативный Chromium (Windows/Linux), иначе системный браузер."""
    if IS_WIN:
        for rel in (("runtime", "chromium", "chrome-win64", "chrome.exe"),
                    ("runtime", "chromium", "chrome.exe")):
            path = ROOT.joinpath(*rel)
            if path.exists():
                return path
        return None
    for rel in (("runtime", "chromium", "chrome-linux64", "chrome"),
                ("runtime", "chromium", "chrome-linux", "chrome"),
                ("runtime", "chromium", "chrome")):
        path = ROOT.joinpath(*rel)
        if path.exists() and os.access(path, os.X_OK):
            return path
    import shutil
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def _popen_flags() -> dict:
    """На Windows окно браузера/консоль не должно всплывать; на POSIX флага нет."""
    if not IS_WIN:
        return {}
    return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}


def _screen_size() -> tuple:
    """Полный размер экрана, без вычета панели задач: (w, h)."""
    if not IS_WIN:
        return 1920, 1080
    try:
        import ctypes
        w = int(ctypes.windll.user32.GetSystemMetrics(0))
        h = int(ctypes.windll.user32.GetSystemMetrics(1))
        if w > 300 and h > 300:
            return w, h
    except Exception:
        pass
    return 1920, 1080


def _chrome_app_windows() -> set:
    """Видимые окна Chromium (класс Chrome_WidgetWin_1) — чтобы поймать своё app-окно."""
    if not IS_WIN:
        return set()
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = set()
        proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, _lparam):
            buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, buf, 128)
            if buf.value == "Chrome_WidgetWin_1" and user32.IsWindowVisible(hwnd):
                found.add(int(hwnd))
            return True

        user32.EnumWindows(proto(cb), 0)
        return found
    except Exception:
        return set()


def _new_app_window(before: set, wait: float = 20.0) -> int | None:
    """Ждёт появления настоящего app-окна Chromium (крошечные служебные пропускает)."""
    if not IS_WIN:
        return None
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    deadline = time.time() + wait
    best = None
    while time.time() < deadline:
        for hwnd in _chrome_app_windows() - before:
            r = wintypes.RECT()
            if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
                continue
            rw, rh = r.right - r.left, r.bottom - r.top
            if rw >= 400 and rh >= 300 and (best is None or rw * rh > best[0]):
                best = (rw * rh, hwnd)
        if best is not None:
            return best[1]
        time.sleep(0.25)
    return None


_APP_HWND: int = 0


def _app_title_key() -> str:
    try:
        return str(db.setting("agent_name") or "стик").strip().lower()
    except Exception:
        return "стик"


def _app_window() -> int | None:
    """Окно приложения: запомненное при запуске, иначе ищем по заголовку страницы."""
    global _APP_HWND
    if not IS_WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        if _APP_HWND and user32.IsWindow(wintypes.HWND(_APP_HWND)):
            return _APP_HWND
        key = _app_title_key()
        for hwnd in _chrome_app_windows():
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(wintypes.HWND(hwnd), buf, 256)
            if buf.value and key and key in buf.value.lower():
                _APP_HWND = hwnd
                return hwnd
    except Exception:
        pass
    return None


def app_window_action(action: str) -> bool:
    """Свернуть/закрыть окно изнутри страницы: у безрамочного окна нет системных кнопок."""
    if not IS_WIN:
        return False
    hwnd = _app_window()
    if hwnd is None:
        db.log("warn", "window.no_handle", {"action": action})
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        if action == "minimize":
            user32.ShowWindow(wintypes.HWND(hwnd), 6)  # SW_MINIMIZE
            ok = True
        elif action == "close":
            ok = bool(user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0))  # WM_CLOSE
        else:
            return False
        db.log("info", "window." + action, {"hwnd": hwnd, "ok": ok})
        return ok
    except Exception as exc:
        db.log("warn", "window.failed", {"action": action, "error": str(exc)})
        return False


def _watch_app_window(before: set) -> None:
    """Запоминает hwnd окна и добивает его до настоящего фуллскрина 16:9 без рамки."""
    global _APP_HWND
    hwnd = _new_app_window(before)
    if hwnd is None:
        db.log("warn", "window.not_found", {})
        return
    _APP_HWND = hwnd
    sw, sh = _screen_size()
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        for _ in range(3):
            r = wintypes.RECT()
            if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
                break
            if (r.left, r.top, r.right - r.left, r.bottom - r.top) == (0, 0, sw, sh):
                break
            SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
            user32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, sw, sh,
                                SWP_NOZORDER | SWP_NOACTIVATE)
            time.sleep(1.0)
        db.log("info", "browser.fullscreen", {"hwnd": hwnd, "screen": [sw, sh]})
    except Exception as exc:
        db.log("warn", "browser.fullscreen_failed", {"error": str(exc)})


def restart_soon() -> None:
    """Ответ уже ушёл клиенту — поднимаем новый процесс и выходим сами."""
    time.sleep(0.8)
    try:
        update.restart()
    except Exception:
        db.log("error", "update.restart_failed", {"error": traceback.format_exc(limit=3)})
        return
    time.sleep(0.6)
    os._exit(0)


def open_window(port: int) -> None:
    url = f"http://127.0.0.1:{port}/"
    chrome = _chrome_binary()
    if chrome is not None:
        profile = db.DATA / "browser-profile"
        profile.mkdir(parents=True, exist_ok=True)
        # chrome — лаунчер: он сам выходит через ~0.5с, окно живёт в дочернем
        # процессе. Поэтому здесь не проверяем код возврата и не перезапускаем.
        before = _chrome_app_windows()
        sw, sh = _screen_size()
        args = [str(chrome), f"--app={url}", f"--user-data-dir={profile}",
                "--no-first-run", "--no-default-browser-check",
                "--disable-features=Translate,MediaRouter",
                "--start-fullscreen", "--window-position=0,0", f"--window-size={sw},{sh}",
                "--disable-background-mode", "--disable-component-update",
                "--allow-file-access-from-files", "--disk-cache-size=52428800",
                "--disable-infobars", "--test-type"]

        try:
            subprocess.Popen(args, close_fds=True, **_popen_flags())
            if IS_WIN:
                threading.Thread(target=_watch_app_window, args=(before,), daemon=True).start()
            db.log("info", "browser.launch", {"app": url, "binary": str(chrome)})
            return
        except Exception as exc:
            db.log("warn", "browser.launch_failed", {"error": str(exc)})
    import webbrowser
    webbrowser.open(url)


def _pid_alive(pid: int) -> bool:
    if not IS_WIN:
        try:
            os.kill(pid, 0)
            return True
        except (ProcessLookupError, PermissionError):
            return False
        except Exception:
            return False
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                             timeout=5, **_popen_flags())
        return str(pid).encode() in (out.stdout or b"")
    except Exception:
        return False


def live_instance() -> int | None:
    """Порт уже работающего стика (чтобы второй запуск не открывал второе окно)."""
    try:
        data = json.loads((db.DATA / "stick.lock").read_text(encoding="utf-8"))
        port, pid = int(data["port"]), int(data["pid"])
    except Exception:
        return None
    if pid == os.getpid() or not _pid_alive(pid):
        return None
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            if r.status == 200:
                return port
    except Exception:
        return None
    return None


def stick_window_open(port: int) -> bool:
    """Есть ли уже живое окно стика на этом порту (чтобы не плодить окна)."""
    if not IS_WIN:
        return False
    try:
        ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
              "Select-Object -ExpandProperty CommandLine")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True,
                             timeout=15, **_popen_flags())
        return f"--app=http://127.0.0.1:{port}/" in (out.stdout or b"").decode("utf-8", "replace")
    except Exception:
        return False


def main():
    db.init()
    graph.init()
    PLUGINS.scan()
    llm.seed_presets()
    gigakeys.bootstrap()
    skills.scan()
    memory.export()
    other = live_instance()
    if other:
        print(f"  стик уже запущен: http://127.0.0.1:{other}/")
        if os.environ.get("STICK_NO_BROWSER") != "1" and not stick_window_open(other):
            open_window(other)
        return
    if not db.setting("lang"):
        db.set_setting("lang", "ru")
        db.set_setting("theme", "light")
        db.set_setting("hue", "221")
        db.set_setting("default_provider", "deepseek")
        db.set_setting("log_mode", "compact")
        db.set_setting("agent_name", "Стик")
    port = free_port(int(os.environ.get("STICK_PORT", "8730")))
    server = Server(("127.0.0.1", port), Handler)
    lock = db.DATA / "stick.lock"
    try:
        lock.write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
    except Exception:
        pass
    db.log("info", "server.start", {"port": port, "pid": os.getpid()})
    print(f"\n  СТИК · локальный агент", flush=True)
    print(f"  http://127.0.0.1:{port}/", flush=True)
    print(f"  данные: {db.DATA}", flush=True)
    print("  Ctrl+C — остановить\n", flush=True)
    threading.Thread(target=proc.maybe_autostart, daemon=True).start()
    if os.environ.get("STICK_NO_BROWSER") != "1":
        threading.Timer(0.8, lambda: open_window(port)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  остановлено")
    finally:
        try:
            lock.unlink(missing_ok=True)
        except Exception:
            pass
        try:
            proc.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
