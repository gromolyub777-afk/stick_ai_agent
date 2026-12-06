"""SQLite layer: schema, migrations, small helpers. stdlib only."""
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# STICK_DATA позволяет держать второй профиль (тесты, CI) отдельно от рабочей базы
DATA = Path(os.environ.get("STICK_DATA") or (ROOT / "data"))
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
CREATE TABLE IF NOT EXISTS agents(
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, name TEXT NOT NULL,
  emoji TEXT DEFAULT '🤖', system_prompt TEXT DEFAULT '',
  provider TEXT DEFAULT '', model TEXT DEFAULT '', temperature REAL DEFAULT 0.4,
  tools TEXT DEFAULT '[]', full_access INTEGER DEFAULT 0,
  can_delegate INTEGER DEFAULT 0, can_be_delegated INTEGER DEFAULT 1,
  is_main INTEGER DEFAULT 0, is_builtin INTEGER DEFAULT 0, sort INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS attachments(
  id TEXT PRIMARY KEY, project_id TEXT DEFAULT '', chat_id TEXT DEFAULT '',
  message_id INTEGER DEFAULT 0, path TEXT NOT NULL, name TEXT DEFAULT '',
  mime TEXT DEFAULT '', size INTEGER DEFAULT 0, kind TEXT DEFAULT 'file',
  ocr INTEGER DEFAULT 0, text TEXT DEFAULT '', status TEXT DEFAULT 'ready',
  preview TEXT DEFAULT '', error TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS agent_proposals(
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, chat_id TEXT DEFAULT '',
  agent_id TEXT DEFAULT '', action TEXT DEFAULT 'create', payload TEXT DEFAULT '{}',
  status TEXT DEFAULT 'new', created_at TEXT);
CREATE TABLE IF NOT EXISTS subagent_runs(
  id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, message_id INTEGER DEFAULT 0,
  agent_id TEXT DEFAULT '', name TEXT DEFAULT '', model TEXT DEFAULT '',
  task TEXT DEFAULT '', result TEXT DEFAULT '', status TEXT DEFAULT 'running',
  usage TEXT DEFAULT '{}', created_at TEXT, finished_at TEXT);
CREATE TABLE IF NOT EXISTS plugins(
  name TEXT PRIMARY KEY, enabled INTEGER DEFAULT 1, config TEXT DEFAULT '{}',
  error TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS tg_users(
  tg_id INTEGER PRIMARY KEY, username TEXT DEFAULT '', full_name TEXT DEFAULT '',
  status TEXT DEFAULT 'pending', selected_model TEXT DEFAULT '',
  allowed_models TEXT DEFAULT '', active_chat_id TEXT DEFAULT '',
  created_at TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS giga_keys(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
  credentials TEXT NOT NULL, scope TEXT DEFAULT 'GIGACHAT_API_PERS',
  enabled INTEGER DEFAULT 1, active INTEGER DEFAULT 0,
  last_ok_at TEXT DEFAULT '', last_error TEXT DEFAULT '',
  created_at TEXT);
CREATE INDEX IF NOT EXISTS idx_msg_chat ON messages(chat_id, id);
CREATE INDEX IF NOT EXISTS idx_agent_project ON agents(project_id, is_main DESC, sort);
CREATE INDEX IF NOT EXISTS idx_attach_chat ON attachments(chat_id, id);
CREATE INDEX IF NOT EXISTS idx_subrun_chat ON subagent_runs(chat_id, id);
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


class _Connection(sqlite3.Connection):
    """Соединение, которое закрывается на выходе из `with`.

    Штатный `with sqlite3.connect(...)` только коммитит: файл остаётся открытым
    до сборки мусора, а на Windows это блокирует удаление базы (тесты, бэкапы).
    """

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=15, factory=_Connection)
    con.row_factory = sqlite3.Row
    # WAL задаётся сразу после открытия: внутри транзакции (init) SQLite
    # отказывается менять режим журнала — "cannot change into wal mode"
    con.execute("PRAGMA journal_mode=WAL")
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
        if "agent_id" not in cols:
            con.execute("ALTER TABLE chats ADD COLUMN agent_id TEXT DEFAULT ''")
        if "reasoning" not in cols:
            con.execute("ALTER TABLE chats ADD COLUMN reasoning INTEGER DEFAULT 0")
        acols = {row[1] for row in con.execute("PRAGMA table_info(attachments)")}
        if "preview" not in acols:
            # сжатая копия картинки в data/vision: модель помнит её между сообщениями
            con.execute("ALTER TABLE attachments ADD COLUMN preview TEXT DEFAULT ''")
        mcols = {row[1] for row in con.execute("PRAGMA table_info(messages)")}
        if "context" not in mcols:
            con.execute("ALTER TABLE messages ADD COLUMN context TEXT DEFAULT ''")
        if "agent_id" not in mcols:
            con.execute("ALTER TABLE messages ADD COLUMN agent_id TEXT DEFAULT ''")
        pcols = {row[1] for row in con.execute("PRAGMA table_info(plugins)")}
        for col, ddl in (("enabled", "INTEGER DEFAULT 1"), ("config", "TEXT DEFAULT '{}'"),
                         ("error", "TEXT"), ("created_at", "TEXT")):
            if col not in pcols:
                con.execute(f"ALTER TABLE plugins ADD COLUMN {col} {ddl}")
        # telegram-плагин: доступ по заявкам, выбранная модель и будущая привязка
        # к чату стика. Колонки добавляем по одной: база живёт на флешке и
        # мигрируется на месте, пересоздавать её нельзя.
        tcols = {row[1] for row in con.execute("PRAGMA table_info(tg_users)")}
        for col, ddl in (("username", "TEXT DEFAULT ''"), ("full_name", "TEXT DEFAULT ''"),
                         ("status", "TEXT DEFAULT 'pending'"),
                         ("selected_model", "TEXT DEFAULT ''"),
                         ("allowed_models", "TEXT DEFAULT ''"),
                         ("active_chat_id", "TEXT DEFAULT ''"),
                         ("created_at", "TEXT"), ("last_seen", "TEXT")):
            if col not in tcols:
                con.execute(f"ALTER TABLE tg_users ADD COLUMN {col} {ddl}")
        # старая схема (name/model) → новые поля. Раньше запись в tg_users
        # появлялась только у допущенных юзеров, поэтому все старые строки — allowed.
        if "name" in tcols:
            con.execute("UPDATE tg_users SET full_name=name"
                        " WHERE (full_name IS NULL OR full_name='') AND name IS NOT NULL AND name<>''")
        if "model" in tcols:
            con.execute("UPDATE tg_users SET selected_model=model"
                        " WHERE (selected_model IS NULL OR selected_model='')"
                        " AND model IS NOT NULL AND model<>''")
        if "status" not in tcols:
            con.execute("UPDATE tg_users SET status='allowed'")
        con.execute("UPDATE tg_users SET status='pending' WHERE status IS NULL OR status=''")
        # every project gets its built-in main agent "стик"; old chats move to it
        for proj in con.execute("SELECT id FROM projects").fetchall():
            pid = proj[0]
            main = con.execute("SELECT id FROM agents WHERE project_id=? AND is_main=1",
                               (pid,)).fetchone()
            if not main:
                aid = "a_stik_" + pid[2:]
                con.execute(
                    "INSERT INTO agents(id,project_id,name,emoji,system_prompt,provider,model,"
                    "temperature,tools,full_access,can_delegate,can_be_delegated,is_main,is_builtin,"
                    "sort,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (aid, pid, "стик", "✦", "", "", "", 0.4, '["*"]', 1, 1, 0, 1, 1, 0,
                     now(), now()))
                main = (aid,)
            con.execute("UPDATE chats SET agent_id=? WHERE project_id=? AND (agent_id IS NULL OR agent_id='')",
                        (main[0], pid))
        defaults = {
            "subagents_mode": "main", "subagents_limit": "4", "subagents_timeout": "180",
            "subagents_write": "0", "attach_allow_any": "1",
            "vision_memory": "1", "vision_memory_count": "2",
        }
        for key, val in defaults.items():
            con.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)", (key, val))
        # snapshot the db on start; keep the last 3
        if con.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0:
            con.execute(
                "INSERT INTO projects(id,name,folder,full_access,created_at,sort) VALUES(?,?,?,?,?,?)",
                (uid("p_"), "Личное", str(DATA / "projects" / "personal"), 0, now(), 0),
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
