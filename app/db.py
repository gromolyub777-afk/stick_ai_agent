"""SQLite layer: schema, migrations, small helpers. stdlib only."""
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB_PATH = DATA / "brain.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS projects(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT DEFAULT '',
  full_access INTEGER DEFAULT 0, archived INTEGER DEFAULT 0,
  created_at TEXT, sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS chats(
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT DEFAULT 'Новый чат',
  provider TEXT DEFAULT '', model TEXT DEFAULT '', archived INTEGER DEFAULT 0,
  tool_calls INTEGER DEFAULT 0, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT NOT NULL, role TEXT NOT NULL,
  content TEXT DEFAULT '', reasoning TEXT DEFAULT '', tools TEXT DEFAULT '',
  tin INTEGER DEFAULT 0, tout INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS providers(
  name TEXT PRIMARY KEY, kind TEXT DEFAULT 'openai', label TEXT DEFAULT '',
  base_url TEXT DEFAULT '', api_key TEXT DEFAULT '', model_default TEXT DEFAULT '',
  extra TEXT DEFAULT '{}', enabled INTEGER DEFAULT 1, sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS skills(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT DEFAULT '',
  tags TEXT DEFAULT '', path TEXT DEFAULT '', uses INTEGER DEFAULT 0,
  source_chat TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS proposals(
  id TEXT PRIMARY KEY, chat_id TEXT DEFAULT '', name TEXT DEFAULT '',
  description TEXT DEFAULT '', draft TEXT DEFAULT '', reason TEXT DEFAULT '',
  status TEXT DEFAULT 'new', created_at TEXT);
CREATE TABLE IF NOT EXISTS memories(
  id TEXT PRIMARY KEY, kind TEXT DEFAULT 'fact', scope TEXT DEFAULT 'global',
  project_id TEXT DEFAULT '', text TEXT NOT NULL, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, level TEXT, chat_id TEXT,
  provider TEXT, event TEXT, payload TEXT);
CREATE INDEX IF NOT EXISTS idx_msg_chat ON messages(chat_id, id);
CREATE INDEX IF NOT EXISTS idx_logs_ts ON logs(id DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS fts_msg USING fts5(content, chat_id UNINDEXED, tokenize='unicode61');
CREATE VIRTUAL TABLE IF NOT EXISTS fts_skill USING fts5(name, description, body, tags, id UNINDEXED);
CREATE VIRTUAL TABLE IF NOT EXISTS fts_mem USING fts5(text, kind UNINDEXED, id UNINDEXED, tokenize='unicode61');
"""

_lock = threading.Lock()


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def uid(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:12]


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with _lock, connect() as con:
        con.executescript(SCHEMA)
        cols = {row[1] for row in con.execute("PRAGMA table_info(chats)")}
        if "summary" not in cols:
            con.execute("ALTER TABLE chats ADD COLUMN summary TEXT DEFAULT ''")
        if "summary_upto" not in cols:
            con.execute("ALTER TABLE chats ADD COLUMN summary_upto INTEGER DEFAULT 0")
        if "summary_at" not in cols:
            con.execute("ALTER TABLE chats ADD COLUMN summary_at TEXT DEFAULT ''")
        # snapshot the db on start; keep the last 3
        con.execute("PRAGMA journal_mode=WAL")
        if con.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0:
            con.execute(
                "INSERT INTO projects(id,name,folder,full_access,created_at,sort) VALUES(?,?,?,?,?,?)",
                (uid("p_"), "Личное", str(ROOT / "data" / "projects" / "personal"), 0, now(), 0),
            )
            con.execute(
                "INSERT INTO chats(id,project_id,title,provider,model,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (uid("c_"), con.execute("SELECT id FROM projects").fetchone()[0],
                 "Первый чат", "", "", now(), now()),
            )
    try:
        import shutil
        snap = DATA / "backups"
        snap.mkdir(exist_ok=True)
        target = snap / time.strftime("brain-%Y%m%d-%H%M%S.db")
        shutil.copy2(DB_PATH, target)
        olds = sorted(snap.glob("brain-*.db"))
        for old in olds[:-3]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


def q(sql: str, args=()):
    with connect() as con:
        cur = con.execute(sql, args)
        return [dict(r) for r in cur.fetchall()]


def one(sql: str, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def run(sql: str, args=()):
    with connect() as con:
        cur = con.execute(sql, args)
        con.commit()
        return cur.lastrowid


def setting(key: str, default=None):
    row = one("SELECT value FROM meta WHERE key=?", (key,))
    return row["value"] if row else default


def set_setting(key: str, value) -> None:
    run("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)))


def log(level: str, event: str, payload=None, chat_id: str = "", provider: str = "") -> None:
    body = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        run("INSERT INTO logs(ts,level,chat_id,provider,event,payload) VALUES(?,?,?,?,?,?)",
            (ts, level, chat_id, provider, event, body[:20000]))
        logs_dir = DATA / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        with open(logs_dir / (time.strftime("%Y-%m-%d") + ".jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": ts, "level": level, "event": event, "chat_id": chat_id,
                                 "provider": provider, "payload": body[:20000]}, ensure_ascii=False) + "\n")
    except Exception:
        pass
