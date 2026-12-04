"""HTTP server: static UI + JSON API + SSE chat stream. stdlib only, no dependencies."""
import json
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import agents  # noqa: E402
import attachments  # noqa: E402
import db  # noqa: E402
import llm  # noqa: E402
import memory  # noqa: E402
import proc  # noqa: E402
import skills  # noqa: E402
import tools  # noqa: E402

ROOT = db.ROOT
STATIC = ROOT / "app" / "static"
VERSION = "0.1.0"
IS_WIN = os.name == "nt"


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
        length = int(self.headers.get("Content-Length") or 0)
        if length > self.MAX_BODY:
            length = 0
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def route(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed.path, urllib.parse.parse_qs(parsed.query)

    # ---------- project files (картинки в чате) ----------
    FILE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".svg", ".pdf"}

    def send_file(self, qs):
        rel = (qs.get("path") or [""])[0].strip()
        if not rel:
            return self.send_json({"error": "path required"}, 400)
        roots = [(Path(r["folder"]) if r["folder"] else (db.DATA / "projects" / r["id"])).resolve()
                 for r in db.q("SELECT id, folder FROM projects")]
        roots.append((db.DATA / "projects").resolve())
        cand = Path(rel)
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
            self.send_header("Content-Disposition", 'inline; filename="%s"' % p.name)
            self.end_headers()
            self.wfile.write(data)
            return
        return self.send_json({"error": "not found"}, 404)

    # ---------- static ----------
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
    def do_GET(self):
        if not self.guard():
            return
        path, qs = self.route()
        try:
            if path == "/" or path.startswith("/static/"):
                return self.serve_static(path)
            if path == "/api/file":
                return self.send_file(qs)
            if path == "/api/ping":
                return self.send_json({"ok": True, "pid": os.getpid()})
            if path == "/api/bootstrap":
                return self.send_json({
                    "version": VERSION, "root": str(ROOT),
                    "projects": db.q("SELECT * FROM projects WHERE archived=0 ORDER BY sort, created_at"),
                    "chats": db.q("SELECT id,project_id,title,provider,model,agent_id,reasoning,archived,updated_at"
                                  " FROM chats WHERE archived=0 ORDER BY updated_at DESC"),
                    "providers": [
                        dict(r, models=llm.PRESETS.get(r["name"], {}).get("models", []))
                        for r in db.q("SELECT name,label,base_url,model_default,kind,enabled,"
                                      "CASE WHEN api_key='' THEN 0 ELSE 1 END AS has_key FROM providers ORDER BY sort")
                    ],
                    "settings": {k: db.setting(k, d) for k, d in
                                 (("agent_name", None), ("lang", "ru"), ("theme", "light"), ("hue", 221),
                                  ("default_provider", None), ("default_model", None), ("log_mode", None),
                                  ("max_steps", None), ("subagents_mode", None), ("subagents_limit", None),
                                  ("subagents_timeout", None), ("subagents_write", None),
                                  ("attach_allow_any", None), ("pattern", "none"), ("mascot", 1))},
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
                self.send_header("Content-Disposition", 'inline; filename="%s"' % row["name"])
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
                limit = min(int((qs.get("limit") or ["300"])[0]), 2000)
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
            if path == "/api/gigachat/log":
                return self.send_text(proc.tail_log(int((qs.get("lines") or ["300"])[0])))
            if path.startswith("/api/providers/") and path.endswith("/models"):
                name = path.split("/")[3]
                try:
                    return self.send_json({"models": llm.list_models(llm.get_provider(name))})
                except Exception as exc:
                    return self.send_json({"error": str(exc)}, 400)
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
        path, _ = self.route()
        try:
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
                pid = db.uid("p_")
                folder = data.get("folder") or str(db.DATA / "projects" / pid)
                Path(folder).mkdir(parents=True, exist_ok=True)
                db.run("INSERT INTO projects(id,name,folder,full_access,created_at,sort) VALUES(?,?,?,?,?,?)",
                       (pid, data.get("name") or "Проект", folder, 1 if data.get("full_access") else 0,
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
            if path == "/api/gigachat/start":
                values = {"GIGACHAT_CREDENTIALS": data.get("credentials") or db.setting("giga_creds", ""),
                          "GIGACHAT_SCOPE": data.get("scope") or db.setting("giga_scope", "GIGACHAT_API_PERS"),
                          "GIGACHAT_MODEL": data.get("model") or db.setting("giga_model", "GigaChat-2-Max"),
                          "GIGACHAT_VERIFY_SSL_CERTS": "false",
                          "GIGACHAT_USE_BUNDLED_CA": "true"}
                if values["GIGACHAT_CREDENTIALS"]:
                    db.set_setting("giga_creds", values["GIGACHAT_CREDENTIALS"])
                    db.set_setting("giga_scope", values["GIGACHAT_SCOPE"])
                    db.set_setting("giga_model", values["GIGACHAT_MODEL"])
                elif not db.setting("giga_creds", ""):
                    return self.send_json({"ok": False, "error": "нет авторизационных данных "
                                           "GigaChat: вставь client_id:client_secret"}, 400)
                proc.write_env(values)
                return self.send_json(proc.start())
            if path == "/api/gigachat/stop":
                self.body()
                return self.send_json(proc.stop())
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
        path, _ = self.route()
        data = self.body()
        try:
            if path.startswith("/api/projects/"):
                pid = path.split("/")[3]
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
                for key in ("base_url", "model_default", "extra", "label"):
                    if key in data:
                        db.run(f"UPDATE providers SET {key}=? WHERE name=?", (data[key], name))
                if "api_key" in data:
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
        path, _ = self.route()
        try:
            if path.startswith("/api/projects/"):
                pid = path.split("/")[3].split("?")[0]
                if not db.one("SELECT id FROM projects WHERE id=?", (pid,)):
                    return self.send_text("not found", 404)
                chat_ids = [row["id"] for row in (db.q("SELECT id FROM chats WHERE project_id=?", (pid,)) or [])]
                for cid in chat_ids:
                    db.run("DELETE FROM fts_msg WHERE chat_id=?", (cid,))
                    db.run("DELETE FROM proposals WHERE chat_id=?", (cid,))
                db.run("DELETE FROM messages WHERE chat_id IN (SELECT id FROM chats WHERE project_id=?)", (pid,))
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
                db.run("DELETE FROM attachments WHERE chat_id=?", (cid,))
                db.run("DELETE FROM subagent_runs WHERE chat_id=?", (cid,))
                db.run("DELETE FROM chats WHERE id=?", (cid,))
                return self.send_json({"ok": True})
            if path.startswith("/api/attachments/"):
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
                    agent.run(chat_id, text, emit, should_stop=stop.is_set,
                              attachment_ids=attachment_ids)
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


def open_window(port: int) -> None:
    url = f"http://127.0.0.1:{port}/"
    chrome = _chrome_binary()
    if chrome is not None:
        profile = db.DATA / "browser-profile"
        profile.mkdir(parents=True, exist_ok=True)
        # chrome — лаунчер: он сам выходит через ~0.5с, окно живёт в дочернем
        # процессе. Поэтому здесь не проверяем код возврата и не перезапускаем.
        args = [str(chrome), f"--app={url}", f"--user-data-dir={profile}",
                "--no-first-run", "--no-default-browser-check",
                "--disable-features=Translate,MediaRouter", "--window-size=1280,860",
                "--disable-background-mode", "--disable-component-update",
                "--allow-file-access-from-files", "--disk-cache-size=52428800",
                "--disable-infobars", "--test-type"]
        try:
            subprocess.Popen(args, close_fds=True, **_popen_flags())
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
    llm.seed_presets()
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
