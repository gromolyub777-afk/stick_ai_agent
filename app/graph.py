"""Graph memory (Phase 1).

Schema + extraction (single-pass) + Graph-to-Text serializer + shadow query.

Design notes
------------
* Every node/edge carries provenance (`source`) and a confidence.
* Manual edits (origin='manual') are never overwritten by a model rebuild.
* Reads never pollute decay counters in shadow mode: last_accessed/access_count
  are bumped only when a subgraph is actually injected into a chat context.
* Phase 2 (clusters, verify pass, ontology lock, negative facts) and Phase 3
  (PPR, routing, contradiction resolution, archival) build on this module.
"""
import datetime
import hashlib
import json
import re
import time

import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS graph_nodes(
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT DEFAULT 'entity',
  parent_id TEXT,
  summary_text TEXT DEFAULT '',
  weight REAL DEFAULT 1.0,
  confidence REAL DEFAULT 1.0,
  attrs TEXT DEFAULT '{}',
  source TEXT DEFAULT '',
  hash TEXT DEFAULT '',
  is_important INTEGER DEFAULT 0,
  is_archived INTEGER DEFAULT 0,
  created_at INTEGER,
  updated_at INTEGER,
  last_accessed INTEGER,
  access_count INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS graph_edges(
  id TEXT PRIMARY KEY,
  from_id TEXT NOT NULL,
  to_id TEXT NOT NULL,
  rel TEXT NOT NULL,
  weight REAL DEFAULT 1.0,
  confidence REAL DEFAULT 0.6,
  source TEXT DEFAULT '',
  origin TEXT DEFAULT 'model',
  valid_from INTEGER,
  valid_until INTEGER,
  created_at INTEGER,
  updated_at INTEGER,
  last_accessed INTEGER,
  access_count INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS graph_builds(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider TEXT,
  model TEXT,
  status TEXT,
  nodes_count INTEGER DEFAULT 0,
  edges_count INTEGER DEFAULT 0,
  ontology TEXT DEFAULT '{}',
  started INTEGER,
  finished INTEGER,
  error TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS graph_feedback(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  edge_id TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  factor REAL DEFAULT 1.0,
  created_at INTEGER,
  target_kind TEXT DEFAULT 'edge',
  node_ids TEXT DEFAULT '',
  injection_id INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS graph_injections(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id TEXT DEFAULT '',
  created_at INTEGER,
  nodes INTEGER DEFAULT 0,
  edges INTEGER DEFAULT 0,
  tokens INTEGER DEFAULT 0,
  node_ids TEXT DEFAULT '[]',
  set_hash TEXT DEFAULT '',
  budget INTEGER DEFAULT 0,
  ms INTEGER DEFAULT 0,
  helpful INTEGER,
  rated_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_gi_chat ON graph_injections(chat_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_gn_name ON graph_nodes(name);
CREATE INDEX IF NOT EXISTS idx_gn_kind ON graph_nodes(kind);
CREATE INDEX IF NOT EXISTS idx_ge_from ON graph_edges(from_id);
CREATE INDEX IF NOT EXISTS idx_ge_to ON graph_edges(to_id);
"""

HALF_LIFE_DAYS = 30.0
DECAY_FLOOR = 0.12

KIND_LABEL = {
    "entity": "сущность", "fact": "факт", "cluster": "кластер",
    "skill": "скилл", "project": "проект", "concept": "концепт",
    "tool": "инструмент", "model": "модель", "person": "человек", "org": "организация",
}
REL_RU = {
    "uses": "использует", "use": "использует", "requires": "требует",
    "creates": "создаёт", "generates": "генерирует", "converts": "преобразует",
    "describes": "описывает", "searches": "ищет", "tracks": "отслеживает",
    "works-with": "работает с", "works_with": "работает с", "stores": "хранит",
    "designs": "проектирует", "produces": "производит", "supports": "поддерживает",
    "manages": "управляет", "edits": "редактирует", "reads": "читает",
    "writes": "пишет", "runs": "запускает", "connects": "соединяет",
    "relates-to": "относится к", "related-to": "относится к", "part-of": "входит в",
    "depends-on": "зависит от", "handles": "обрабатывает", "analyzes": "анализирует",
    "extracts": "извлекает", "monitors": "отслеживает", "adds": "добавляет",
    "lists": "перечисляет", "completes": "завершает", "sends": "отправляет",
    "fetches": "загружает", "parses": "разбирает", "renders": "рендерит",
    "implements": "реализует", "builds": "собирает", "deploys": "разворачивает",
    "installs": "устанавливает", "configures": "настраивает", "tests": "тестирует",
    "avoids": "избегает", "avoid": "избегает", "rejects": "отвергает", "reject": "отвергает",
    "forbids": "запрещает", "forbid": "запрещает", "excludes": "исключает",
    "не использует": "избегает", "не поддерживает": "избегает",
}

# типы рёбер с отрицательной полярностью: «X избегает Y», «X отвергает Y»
NEG_RELS = ("избегает", "отвергает", "запрещает", "исключает", "не использует", "не поддерживает")
NEG_ALIASES = {
    "avoid": "избегает", "avoids": "избегает", "avoided": "избегает",
    "reject": "отвергает", "rejects": "отвергает", "rejected": "отвергает",
    "forbid": "запрещает", "forbids": "запрещает", "exclude": "исключает",
    "excludes": "исключает", "deprecated": "отвергает", "instead of": "избегает",
}


# ---------------------------------------------------------------- bilingual matching
# Узлы графа почти все английские (из имён скиллов и описаний), а пишет
# пользователь по-русски. Дешёвое решение без пересборки: словарь основ
# «русское слово → английские синонимы» + транслитерация брендов
# («гигачат» → gigachat). Обратный словарь нужен, когда узел русский,
# а запрос английский.
RU_EN = {
    "сервер": ("server", "service", "host", "backend", "daemon", "localhost"),
    "служба": ("service", "server", "daemon"),
    "память": ("memory", "brain", "recall", "mnemonic"),
    "мозг": ("brain", "memory"),
    "проект": ("project", "workspace"),
    "папка": ("folder", "dir", "directory"),
    "файл": ("file", "files"),
    "документ": ("document", "doc", "docx", "docs"),
    "таблица": ("table", "sheet", "xlsx", "grid"),
    "отчёт": ("report", "docx", "document"),
    "модель": ("model", "llm"),
    "провайдер": ("provider", "vendor"),
    "граф": ("graph", "knowledge"),
    "связь": ("edge", "relation", "link"),
    "узел": ("node", "vertex"),
    "кластер": ("cluster", "group"),
    "скилл": ("skill", "skills"),
    "навык": ("skill", "skills"),
    "плагин": ("plugin", "extension"),
    "инструмент": ("tool", "utility"),
    "поиск": ("search", "query", "find"),
    "запрос": ("query", "request", "prompt"),
    "изображение": ("image", "picture", "img", "visual"),
    "картинка": ("image", "picture", "img"),
    "видео": ("video", "mp4", "animation"),
    "анимация": ("animation", "motion", "video"),
    "звук": ("sound", "audio"),
    "голос": ("voice", "speech", "tts", "audio"),
    "речь": ("speech", "voice", "stt"),
    "диаграмма": ("diagram", "drawio", "flowchart", "schema"),
    "схема": ("schema", "scheme", "diagram"),
    "блок": ("block", "node"),
    "рисунок": ("drawing", "picture", "illustration"),
    "шрифт": ("font", "typography"),
    "тема": ("theme", "topic", "style"),
    "цвет": ("color", "palette", "hue"),
    "интерфейс": ("ui", "interface", "frontend", "shell"),
    "кнопка": ("button", "btn"),
    "окно": ("window", "dialog", "panel"),
    "панель": ("panel", "dock", "board"),
    "настройки": ("settings", "config", "options"),
    "конфиг": ("config", "settings"),
    "ключ": ("key", "apikey", "token"),
    "токен": ("token", "usage", "cost"),
    "контекст": ("context", "prompt", "window"),
    "сжатие": ("compress", "compression", "summary"),
    "сводка": ("summary", "digest"),
    "ошибка": ("error", "bug", "fail", "exception"),
    "баг": ("bug", "error", "issue"),
    "тест": ("test", "tests", "unittest", "qa"),
    "проверка": ("check", "test", "verify"),
    "сборка": ("build", "bundle", "assembly"),
    "запуск": ("run", "launch", "start", "boot"),
    "остановка": ("stop", "abort", "cancel"),
    "перезапуск": ("restart", "relaunch"),
    "установка": ("install", "setup"),
    "обновление": ("update", "upgrade"),
    "база": ("database", "db", "sqlite", "storage"),
    "данные": ("data", "dataset", "records"),
    "код": ("code", "source", "script"),
    "скрипт": ("script", "python", "js"),
    "функция": ("function", "method", "def"),
    "модуль": ("module", "package", "lib"),
    "сеть": ("network", "net", "http"),
    "порт": ("port", "socket", "listen"),
    "бот": ("bot", "telegram", "tg"),
    "телеграм": ("telegram", "tg", "bot"),
    "сообщение": ("message", "msg", "chat"),
    "чат": ("chat", "conversation", "dialog"),
    "пользователь": ("user", "person", "account"),
    "агент": ("agent", "assistant", "subagent"),
    "субагент": ("subagent", "agent", "delegate"),
    "задача": ("task", "job", "todo"),
    "заметка": ("note", "notes", "obsidian"),
    "статья": ("article", "paper", "post"),
    "исследование": ("research", "study", "paper"),
    "статистика": ("stats", "statistics", "metrics"),
    "метрика": ("metric", "stats", "measure"),
    "производительность": ("performance", "speed", "fps"),
    "скорость": ("speed", "performance", "latency"),
    "раскладка": ("layout", "position", "place"),
    "анимации": ("animation", "motion", "transition"),
    "звукозапись": ("record", "voice", "audio"),
    "распознавание": ("recognition", "ocr", "stt", "asr"),
    "перевод": ("translation", "translate"),
    "скиллов": ("skill", "skills"),
}

_EN_RU = {}
for _ru, _ens in RU_EN.items():
    for _en in _ens:
        _EN_RU.setdefault(_en, set()).add(_ru)

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def translit(word: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in (word or "").lower())


def _ru_root(tok: str):
    """«сервера», «сервером» → сервер: грубая основа, максимум три буквы долой."""
    for cut in range(0, 4):
        base = tok[:len(tok) - cut] if cut else tok
        if len(base) < 4:
            break
        if base in RU_EN:
            return base
    return None


def _expand_tokens(tokens) -> list:
    """[(слово, вес)]: оригинал 1.0, ru-синоним 0.8, транслит 0.5.

    Веса важны: строчка «сервер использует nginx» не должна весить столько же,
    сколько буквальное имя узла, иначе хвост раздувается.
    """
    out, seen = [], set()

    def add(t, w):
        t = (t or "").strip()
        if len(t) < 3 or t in seen:
            return
        seen.add(t)
        out.append((t, w))

    for t in tokens:
        add(t, 1.0)
        root = _ru_root(t)
        if root:
            for en in RU_EN[root]:
                add(en, 0.8)
        for ru in _EN_RU.get(t, ()):
            add(ru, 0.8)
        if re.search(r"[а-яё]", t):
            add(translit(t), 0.5)
    return out


def rel_ru(rel: str) -> str:
    rel = re.sub(r"\s+", " ", (rel or "").strip())
    key = rel.casefold()
    if key in REL_RU:
        return REL_RU[key]
    spaced = key.replace("-", " ").replace("_", " ")
    if spaced in REL_RU:
        return REL_RU[spaced]
    return rel
KIND_ALIAS = {
    "skill": "skill", "скилл": "skill", "навык": "skill",
    "project": "project", "проект": "project",
    "concept": "concept", "концепт": "concept", "тег": "concept", "tag": "concept", "тема": "concept",
    "tool": "tool", "инструмент": "tool", "утилита": "tool",
    "model": "model", "модель": "model", "llm": "model",
    "person": "person", "человек": "person", "персона": "person",
    "org": "org", "организация": "org", "компания": "org",
    "fact": "fact", "факт": "fact", "entity": "entity", "сущность": "entity",
}


def kind_norm(kind) -> str:
    return KIND_ALIAS.get((kind or "").strip().lower(), "entity")


def _ensure_column(con, table: str, col: str, decl: str) -> None:
    cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    if col not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def init() -> None:
    with db.connect() as con:
        con.executescript(SCHEMA)
        # фаза 2: метка верификации рёбер и статистика сборки
        _ensure_column(con, "graph_edges", "verified", "INTEGER DEFAULT 0")
        for col, decl in (("pass2", "INTEGER DEFAULT 0"), ("clusters", "INTEGER DEFAULT 0"),
                          ("verified_edges", "INTEGER DEFAULT 0"), ("dropped_edges", "INTEGER DEFAULT 0"),
                          ("corpus_hash", "TEXT DEFAULT ''")):
            _ensure_column(con, "graph_builds", col, decl)
        for col, decl in (("target_kind", "TEXT DEFAULT 'edge'"), ("node_ids", "TEXT DEFAULT ''"),
                          ("injection_id", "INTEGER DEFAULT 0")):
            _ensure_column(con, "graph_feedback", col, decl)
    if db.setting("graph_to_chat_enabled") is None:
        db.set_setting("graph_to_chat_enabled", "0")
    if db.setting("graph_model") is None:
        db.set_setting("graph_model", "")


def _now() -> int:
    return int(time.time())


def _sha(text: str, n: int = 16) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:n]


def norm(name: str) -> str:
    name = (name or "").strip().strip("«»\"'").strip()
    name = re.sub(r"\s+", " ", name)
    return name[:120]


def key_of(name: str) -> str:
    return norm(name).casefold()


def node_id(name: str, kind: str = "entity") -> str:
    # kind is not part of the id: one canonical node per name, kind is an attribute
    return "n_" + _sha(key_of(name))


def edge_id(a: str, rel: str, b: str) -> str:
    return "e_" + _sha(key_of(a) + "|" + rel.strip().casefold() + "|" + key_of(b))


def _jload(raw, default):
    try:
        return json.loads(raw) if raw else default
    except Exception:
        return default


def _decay(last_accessed, updated_at) -> float:
    ts = int(last_accessed or updated_at or 0)
    if not ts:
        return 1.0
    days = max(0.0, (time.time() - ts) / 86400.0)
    return DECAY_FLOOR + (1 - DECAY_FLOOR) * (0.5 ** (days / HALF_LIFE_DAYS))


def effective(node_or_edge: dict) -> float:
    try:
        w = float(node_or_edge.get("weight") or 1.0)
        c = float(node_or_edge.get("confidence") or 0.6)
        imp = 3.0 if node_or_edge.get("is_important") else 1.0
        return w * c * imp * _decay(node_or_edge.get("last_accessed"),
                                    node_or_edge.get("updated_at"))
    except Exception:
        return 0.0


# ---------------------------------------------------------------- write side

def _upsert_node(con, name: str, kind: str = "entity", source: str = "", attrs=None,
                 confidence: float = 1.0, weight: float = 1.0, summary: str = "",
                 parent_id: str = "", important: bool = False, source_hash: str = ""):
    name = norm(name)
    if not name:
        return None
    nid = node_id(name, kind)
    now = _now()
    row = con.execute("SELECT * FROM graph_nodes WHERE id=?", (nid,)).fetchone()
    merged = dict(_jload((row["attrs"] if row else "{}"), {}))
    for k, v in (attrs or {}).items():
        if v not in (None, ""):
            merged.setdefault(k, v) if k not in merged else None
    if row:
        con.execute("UPDATE graph_nodes SET weight=MAX(weight,?), confidence=MAX(confidence,?),"
                    " attrs=?, updated_at=?, hash=COALESCE(NULLIF(?,''),hash),"
                    " is_important=MAX(is_important,?),"
                    " kind=CASE WHEN kind='entity' AND ?!='entity' THEN ? ELSE kind END WHERE id=?",
                    (float(weight), float(confidence), json.dumps(merged, ensure_ascii=False),
                     now, source_hash, int(important), kind, kind, nid))
    else:
        con.execute("INSERT INTO graph_nodes(id,name,kind,parent_id,summary_text,weight,"
                    "confidence,attrs,source,hash,is_important,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (nid, name, kind, parent_id or "", summary, float(weight), float(confidence),
                     json.dumps(merged, ensure_ascii=False), source, source_hash,
                     int(important), now, now))
    return nid


def _upsert_edge(con, a_id: str, b_id: str, rel: str, source: str = "", origin: str = "model",
                 confidence: float = 0.6, weight: float = 1.0):
    rel = re.sub(r"\s+", " ", rel_ru((rel or "").strip()))[:80]
    if not a_id or not b_id or not rel or a_id == b_id:
        return None
    eid = "e_" + _sha(a_id + "|" + rel.casefold() + "|" + b_id)
    now = _now()
    row = con.execute("SELECT * FROM graph_edges WHERE id=?", (eid,)).fetchone()
    if row:
        if origin == "manual" and row["origin"] != "manual":
            con.execute("UPDATE graph_edges SET origin='manual', weight=?, confidence=?,"
                        " updated_at=?, source=? WHERE id=?",
                        (max(float(weight), float(row["weight"])), float(confidence), now,
                         source or row["source"], eid))
        elif row["origin"] == "manual":
            pass  # manual wins, model never overwrites it
        else:
            con.execute("UPDATE graph_edges SET weight=weight+?, confidence=MAX(confidence,?),"
                        " updated_at=?, source=CASE WHEN source='' THEN ? ELSE source END WHERE id=?",
                        (float(weight), float(confidence), now, source, eid))
    else:
        con.execute("INSERT INTO graph_edges(id,from_id,to_id,rel,weight,confidence,source,"
                    "origin,valid_from,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (eid, a_id, b_id, rel, float(weight), float(confidence), source,
                     origin, now, now, now))
    return eid


# ---------------------------------------------------------------- read side

def _nodes(where: str = "WHERE is_archived=0", args=()):
    return db.q("SELECT * FROM graph_nodes " + where + " ORDER BY weight DESC, name", args)


def _edges(where: str = "", args=()):
    sql = "SELECT * FROM graph_edges"
    if where:
        sql += " WHERE " + where
    return db.q(sql + " ORDER BY weight DESC", args)


def load() -> dict:
    nodes = _nodes()
    edges = _edges()
    last = db.one("SELECT * FROM graph_builds WHERE status IN ('done','running')"
                  " ORDER BY id DESC LIMIT 1")
    if last:
        last["ontology"] = _jload(last.get("ontology"), {})
    counts = {
        "nodes": len(nodes), "edges": len(edges),
        "archived": db.one("SELECT COUNT(*) c FROM graph_nodes WHERE is_archived=1")["c"],
        "clusters": sum(1 for n in nodes if n.get("kind") == "cluster"),
        "verified_edges": db.one("SELECT COUNT(*) c FROM graph_edges WHERE verified=1")["c"],
    }
    return {
        "nodes": nodes, "edges": edges, "meta": {
            "counts": counts,
            "last_build": last,
            "graph_to_chat_enabled": db.setting("graph_to_chat_enabled", "0") == "1",
            "graph_model": db.setting("graph_model", ""),
            "injections": _injection_stats(),
        },
    }


def _injection_stats() -> dict:
    """Наблюдаемость: сколько памяти уходит в чат и как часто её признают полезной."""
    day = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    since = int(day.timestamp())
    today = db.one("SELECT COUNT(*) n, AVG(tokens) t, AVG(nodes) nd FROM graph_injections"
                   " WHERE created_at>=?", (since,)) or {}
    rated = db.one("SELECT COUNT(helpful) c,"
                   " SUM(CASE WHEN helpful=1 THEN 1 ELSE 0 END) h FROM graph_injections") or {}
    total = db.one("SELECT COUNT(*) n FROM graph_injections") or {"n": 0}
    c = int(rated.get("c") or 0)
    return {"today": int(today.get("n") or 0),
            "avg_tokens": int(round(float(today.get("t") or 0))),
            "avg_nodes": round(float(today.get("nd") or 0), 1),
            "total": int(total.get("n") or 0),
            "rated": c,
            "hit_rate": round(int(rated.get("h") or 0) * 100.0 / c, 1) if c else None}


def stats() -> dict:
    g = load()
    kinds = db.q("SELECT kind, COUNT(*) c FROM graph_nodes WHERE is_archived=0 GROUP BY kind")
    rels = db.q("SELECT rel, COUNT(*) c FROM graph_edges GROUP BY rel ORDER BY c DESC LIMIT 20")
    return {**g["meta"], "by_kind": kinds, "top_rel": rels,
            "injections": _injection_stats(),
            "ontology": {**ontology_lock(), "brief": ontology_brief(ontology_lock())},
            "builds": db.q("SELECT id,provider,model,status,nodes_count,edges_count,clusters,"
                           "verified_edges,dropped_edges,pass2,started,finished,error"
                           " FROM graph_builds ORDER BY id DESC LIMIT 10")}


# ---------------------------------------------------------------- ontology (фаза 2)

def _rel_key(s: str) -> str:
    return re.sub(r"[\s_\-]+", " ", (s or "").strip().casefold().replace("ё", "е"))


def ontology_lock() -> dict:
    """Словарь типов, выученный по уже собранному графу (динамическая онтология)."""
    try:
        rels = [r["rel"] for r in db.q(
            "SELECT rel, COUNT(*) c FROM graph_edges WHERE rel!='входит в'"
            " GROUP BY rel ORDER BY c DESC LIMIT 40")]
        kinds = [r["kind"] for r in db.q(
            "SELECT kind, COUNT(*) c FROM graph_nodes WHERE kind!='cluster'"
            " GROUP BY kind ORDER BY c DESC LIMIT 12")]
    except Exception:
        rels, kinds = [], []
    row = db.one("SELECT ontology FROM graph_builds WHERE status='done' ORDER BY id DESC LIMIT 1")
    prev = _jload((row or {}).get("ontology"), {}) or {}
    return {"rels": rels, "kinds": kinds, "version": int(prev.get("version") or 0)}


def ontology_brief(ont: dict) -> str:
    if not ont.get("rels"):
        return ("СЛОВАРЬ ЕЩЁ НЕ ЗАДАН: граф пуст. Предложи его сам — добавь в ответ поле "
                "\"ontology\": {\"kinds\": [...], \"rels\": [...]}, 6–12 типов рёбер, покрывающих корпус.")
    return ("ЖЁСТКИЙ СЛОВАРЬ СВЯЗЕЙ (только эти rel): " + ", ".join(ont["rels"][:40]) +
            ". Если факт не выражается словарём — используй «относится к». "
            "Типы узлов: " + ", ".join(ont.get("kinds") or ["entity", "concept", "skill"]) + ".")


def canon_rel(rel: str, allowed: list):
    """Привести rel к словарю. Возвращает (rel|None, mapped: bool)."""
    rel = (rel or "").strip()
    if not rel:
        return None, False
    alias = NEG_ALIASES.get(rel.casefold())
    cand = alias or rel_ru(rel)
    # отрицательные типы живут вне словаря: «избегает»/«отвергает» не схлопываем
    if _rel_key(cand) in {_rel_key(x) for x in NEG_RELS}:
        return cand, False
    if not allowed:
        return cand, False
    key = _rel_key(cand)
    for a in allowed:
        if _rel_key(a) == key:
            return a, False
    for a in allowed:
        if _rel_key(a) == _rel_key("относится к"):
            return a, True
    return cand, True


SYSTEM = (
    "Ты — архитектор когнитивной системы. Из корпуса знаний извлекаешь граф: "
    "сущности и связи между ними. Отвечаешь СТРОГО одним JSON-объектом без пояснений и без markdown. "
    "Схема: {\"entities\":[{\"name\":\"...\",\"kind\":\"skill|project|concept|tool|model|person|org|fact\"}],"
    "\"relations\":[{\"from\":\"...\",\"rel\":\"глагол в 3-м лице\",\"to\":\"...\",\"confidence\":0.0}],"
    "\"ontology\":{\"kinds\":[...],\"rels\":[...]}}. "
    "СВЯЗИ ОБЯЗАТЕЛЬНЫ: у каждой сущности должно быть 1–4 связи с другими сущностями корпуса "
    "(использует, требует, входит в, описывает, заменяет, работает с, относится к). "
    "Связывай скиллы с тегами, инструментами и моделями из их описаний; теги — тоже сущности (kind=concept). "
    "rel — короткий русский глагол в 3-м лице; confidence — уверенность 0..1. "
    "ОТРИЦАТЕЛЬНЫЕ ФАКТЫ: если в корпусе сказано «не использовать X», «избегать X», «вместо X», "
    "«не надо X» — заводи ребро rel=\"избегает\" (или \"отвергает\") от субъекта к X. "
    "У сущности можно указать attrs:{\"ru\":\"русский перевод имени\"} — по нему русские "
    "запросы находят узлы с английскими именами; это дешёвый двуязычный алиас. "
    "Не выдумывай фактов вне корпуса. До 160 сущностей и до 400 связей — плотно и по делу."
)


def _corpus() -> str:
    parts = []
    mem = db.q("SELECT text, kind FROM memories ORDER BY rowid DESC LIMIT 200")
    if mem:
        parts.append("ПАМЯТЬ:")
        for row in mem:
            parts.append(f"- [{row['kind']}] {row['text'].replace(chr(10), ' ')[:400]}")
    skills = db.q("SELECT name, description, tags FROM skills ORDER BY uses DESC, name LIMIT 120")
    if skills:
        parts.append("СКИЛЛЫ:")
        for row in skills:
            tags = ", ".join(_jload(row.get("tags"), []) or [])
            parts.append(f"- {row['name']}: {(row['description'] or '')[:220]}"
                         + (f" [теги: {tags}]" if tags else ""))
    text = "\n".join(parts)
    return text[:16000]


def _salvage_json(raw: str):
    """Достроить JSON, обрезанный по max_tokens: режем по последнему целому объекту."""
    in_str = esc = False
    cut = None
    for i, ch in enumerate(raw):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "}":
            cut = i
    if cut is None:
        return None
    head = raw[:cut + 1]
    stack, in_str, esc = [], False, False
    for ch in head:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            stack.append(ch)
        elif ch in "]}":
            if stack:
                stack.pop()
    if in_str:
        return None
    tail = ""
    for ch in reversed(stack):
        tail += "}" if ch == "{" else "]"
    return re.sub(r",\s*$", "", head.rstrip()) + tail


_KEYMAP = {}
for _canon, _aliases in (
        ("entities", ("entities", "entity", "сущности", "узлы", "nodes")),
        ("relations", ("relations", "relation", "edges", "связи", "ребра", "рёбра", "links")),
        ("ontology", ("ontology", "онтология")),
        ("rels", ("rels", "relation_types", "типы_связей")),
        ("kinds", ("kinds", "types", "типы")),
        ("verified", ("verified", "verdicts", "проверка")),
        ("clusters", ("clusters", "кластеры")),
        ("title", ("title", "название", "label")),
        ("summary", ("summary", "описание", "description")),
        ("members", ("members", "члены")),
        ("name", ("name", "имя", "node_name")),
        ("kind", ("kind", "type", "тип")),
        ("from", ("from", "из", "source", "subject")),
        ("to", ("to", "в", "target", "object")),
        ("rel", ("rel", "relation_type", "predicate", "связь", "verb")),
        ("confidence", ("confidence", "conf", "weight", "уверенность", "score"))):
    for _a in _aliases:
        _KEYMAP.setdefault(_a, _canon)
del _canon, _aliases, _a


def _norm_obj(obj):
    """Ключи JSON от модели приводим к схеме: ENTITIES/СУЩНОСТИ/entities → entities."""
    if isinstance(obj, list):
        return [_norm_obj(x) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kk = str(k).strip().casefold()
            out[_KEYMAP.get(kk, kk)] = _norm_obj(v)
        return out
    return obj


def _trim_partial_json(raw: str):
    """Вывод обрезан по max_tokens: отрезаем незавершённый хвост и закрываем скобки."""
    stack, in_str, esc, last = [], False, False, None
    for i, ch in enumerate(raw):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            stack.append(ch)
        elif ch in "]}":
            if stack:
                stack.pop()
            if not stack:
                return raw[:i + 1]
            last = i
        elif ch == "," and stack:
            last = i
    if last is None:
        return None
    head = raw[:last]
    stack, in_str, esc = [], False, False
    for ch in head:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            stack.append(ch)
        elif ch in "]}":
            if stack:
                stack.pop()
    tail = "".join("}" if c == "{" else "]" for c in reversed(stack))
    return re.sub(r",\s*$", "", head.rstrip()) + tail


def _extract_json(text: str):
    """Разобрать ответ модели максимально терпимо: fences, лишний текст, обрезка, РЕГИСТР ключей."""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    start = text.find("{")
    if start < 0:
        return None
    raw = text[start:text.rfind("}") + 1] if text.rfind("}") > start else text[start:]
    for candidate in (raw, _salvage_json(raw), _trim_partial_json(raw)):
        if not candidate:
            continue
        try:
            return _norm_obj(json.loads(candidate))
        except Exception:
            continue
    return None


def _human_provider_error(exc) -> str:
    """Ошибку провайдера — в человеческую фразу: сырой JSON в панели графа не показываем."""
    txt = str(exc or "").strip()
    low = txt.casefold()
    if "no such model" in low or "model not found" in low or "invalid model" in low:
        return "выбранной модели нет у провайдера — выбери другую"
    if "401" in low or "403" in low or "unauthorized" in low or "invalid api key" in low:
        return "провайдер отклонил ключ (401/403) — проверь ключ в настройках"
    if "429" in low:
        return "провайдер ограничил запросы (429) — подожди и повтори"
    if "timeout" in low or "timed out" in low:
        return "провайдер не ответил вовремя — повтори сборку"
    if "connection" in low or "refused" in low or "urlopen" in low or "getaddrinfo" in low:
        return "нет связи с провайдером — проверь прокси и интернет"
    line = re.sub(r"\s+", " ", txt.split("\n")[0])[:160]
    if line.startswith("{") or line.startswith("["):
        return "провайдер вернул ошибку — подробности в логах"
    return line or "провайдер вернул ошибку"


def build(provider: str = "", model: str = "", pass2: bool = True,
          clusters: bool = True, force: bool = False) -> dict:
    """Полная сборка: extract → verify → расчёт кластеров → запись онтологии.

    Инкрементальность: корпус хешируется, и если он не менялся с прошлой удачной
    сборки, LLM не вызывается вообще (`skipped=True`). Второй проход получает
    только рёбра без отметки `verified` — уже проверенные не оплачиваются заново.
    """
    init()
    provider = provider or (db.setting("graph_provider") or "gigachat")
    corpus = _corpus()
    if not corpus.strip():
        raise RuntimeError("нет источников: память и скиллы пусты")
    chash = _sha(corpus, 24)
    if not force:
        prev = db.one("SELECT id,corpus_hash FROM graph_builds WHERE status='done'"
                      " ORDER BY id DESC LIMIT 1")
        if prev and (prev.get("corpus_hash") or "") == chash:
            total_nodes = (db.one("SELECT COUNT(*) c FROM graph_nodes WHERE is_archived=0") or {"c": 0})["c"]
            total_edges = (db.one("SELECT COUNT(*) c FROM graph_edges WHERE valid_until IS NULL")
                           or {"c": 0})["c"]
            return {"build_id": prev["id"], "skipped": True, "reason": "corpus_unchanged",
                    "provider": provider, "model": model, "nodes": total_nodes,
                    "edges": total_edges, "seconds": 0.0,
                    "note": "корпус не менялся с прошлой сборки — LLM не вызывалась"}
    # провайдер нужен только реальной сборке: пропуск по хешу не должен требовать ключей
    prow = llm_provider(provider)
    model = model or db.setting("graph_model") or prow.get("model_default")
    ont = ontology_lock()
    bid = db.run("INSERT INTO graph_builds(provider,model,status,started,pass2,corpus_hash)"
                 " VALUES(?,?,?,?,?,?)",
                 (provider, model, "running", _now(), int(bool(pass2)), chash))
    t0 = time.time()
    try:
        data, out = None, ""
        for attempt in range(3):
            brief = ontology_brief(ont)
            body_text = corpus if attempt == 0 else corpus[:14000 if attempt == 1 else 8000]
            if attempt == 1:
                brief += (" Компактно: не более 80 сущностей и 200 связей,"
                          " кратчайшие имена, только главные факты.")
            elif attempt == 2:
                brief += (" Строго JSON без пояснений и без markdown:"
                          " не более 40 сущностей и 120 связей.")
            try:
                out = llm_chat(prow, model, [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": brief + "\n\nКОРПУС:\n" + body_text +
                                                "\n\nВерни JSON графа знаний."},
                ], temperature=0.15 if attempt == 0 else 0.0, max_tokens=8000)
            except Exception as exc:
                db.log("error", "graph.build.provider",
                       {"provider": provider, "model": model, "error": str(exc)[:800]})
                raise RuntimeError(_human_provider_error(exc)) from None
            data = _extract_json(out)
            if isinstance(data, dict) and (isinstance(data.get("relations"), list) or
                                           isinstance(data.get("entities"), list)):
                break
            data = None
        if not data:
            db.log("error", "graph.build.bad_json",
                   {"provider": provider, "model": model, "out": (out or "")[:1500]})
            raise RuntimeError("модель вернула ответ не в формате графа —"
                               " попробуй ещё раз или выбери модель посильнее")
        result = commit_extraction(data, source="model:" + model, build_id=bid,
                                   allowed_rels=ont.get("rels") or None,
                                   allowed_kinds=ont.get("kinds") or None)
        # онтология: модель предложила словарь → фиксируем; иначе выводим из данных
        proposal = data.get("ontology") if isinstance(data.get("ontology"), dict) else {}
        ont_rels = [canon_rel(str(r), None)[0] for r in (proposal.get("rels") or [])]
        ont_rels = [r for r in ont_rels if r]
        ont_kinds = [kind_norm(k) for k in (proposal.get("kinds") or [])]
        ontology = {
            "rels": (ont_rels[:40] or list(result["ontology"]["rels"])),
            "kinds": sorted(set(ont_kinds or list(result["ontology"]["kinds"]))),
            "version": ont.get("version", 0) + 1,
        }
        # второй проход: подтверждение каждого ребра по корпусу
        vstats = {"checked": 0, "kept": 0, "dropped": 0, "skipped": 0}
        if pass2:
            try:
                # инкрементально: уже подтверждённые рёбра второй раз не проверяем
                done = {r["id"] for r in db.q("SELECT id FROM graph_edges WHERE verified=1")}
                fresh = [p for p in result["pairs"] if p["edge_id"] not in done]
                vstats["reused"] = len(result["pairs"]) - len(fresh)
                verdicts = verify_pairs(prow, model, corpus, fresh) if fresh else {}
                vstats.update(_apply_verdicts(fresh, verdicts))
                vstats["skipped"] = max(0, len(fresh) - vstats["checked"])
            except Exception as exc:
                vstats = {"checked": 0, "kept": 0, "dropped": 0,
                          "skipped": len(result["pairs"]), "error": str(exc)[:200]}
                db.log("warn", "graph.verify_skipped", {"error": str(exc)[:300]})
        tags = commit_tags()
        cl = build_clusters(prow, model, "model:" + model) if clusters else {"clusters": 0, "members": 0}
        total_nodes = (db.one("SELECT COUNT(*) c FROM graph_nodes WHERE is_archived=0") or {"c": 0})["c"]
        total_edges = (db.one("SELECT COUNT(*) c FROM graph_edges WHERE valid_until IS NULL") or {"c": 0})["c"]
        db.run("UPDATE graph_builds SET status='done', nodes_count=?, edges_count=?, ontology=?,"
               " verified_edges=?, dropped_edges=?, clusters=?, finished=?, corpus_hash=? WHERE id=?",
               (total_nodes, total_edges, json.dumps(ontology, ensure_ascii=False),
                vstats["kept"], vstats["dropped"], cl["clusters"], _now(), chash, bid))
        db.set_setting("graph_model", model)
        db.set_setting("graph_provider", provider)
        db.log("info", "graph.build", {"model": model, "nodes": total_nodes, "edges": total_edges,
                                       "clusters": cl["clusters"], "verify": vstats,
                                       "sec": round(time.time() - t0, 1)})
        return {"build_id": bid, "provider": provider, "model": model,
                "entities": result["entities"], "relations": result["relations"],
                "nodes": total_nodes, "edges": total_edges,
                "mapped_rels": result.get("mapped", 0),
                "tag_edges": tags["edges"], "clusters": cl, "verify": vstats,
                "ontology": ontology, "seconds": round(time.time() - t0, 1),
                "usage": out_usage(out)}
    except Exception as exc:
        db.run("UPDATE graph_builds SET status='error', error=?, finished=? WHERE id=?",
               (str(exc)[:500], _now(), bid))
        db.log("error", "graph.build_error", {"model": model, "error": str(exc)[:400]})
        raise


def llm_provider(name: str):
    import llm
    return llm.get_provider(name)


def llm_chat(provider, model, messages, temperature=None, max_tokens=None):
    import llm
    if max_tokens:
        provider = dict(provider)
        extra = dict(provider.get("extra_obj") or {})
        extra["max_tokens"] = int(max_tokens)
        provider["extra_obj"] = extra
    res = llm.chat(provider, model, messages, temperature=temperature, chat_id="graph-build")
    return (res or {}).get("text") or ""


def out_usage(out) -> dict:
    return {}


def commit_extraction(data: dict, source: str = "model", build_id: int = 0,
                       allowed_rels=None, allowed_kinds=None) -> dict:
    """Insert entities/relations transactionally. Returns counts + ontology + pairs for verify."""
    ents = [e for e in (data.get("entities") or []) if isinstance(e, dict) and norm(e.get("name"))]
    rels = [r for r in (data.get("relations") or []) if isinstance(r, dict)
            and norm(r.get("from")) and norm(r.get("to")) and (r.get("rel") or "").strip()]
    allowed_kinds = set(allowed_kinds or [])
    kinds, reltypes = {}, {}
    pairs, mapped, dropped = [], 0, 0
    with db.connect() as con:
        ids = {}
        for e in ents:
            kind = kind_norm(e.get("kind"))
            if allowed_kinds and kind not in allowed_kinds:
                kind = "entity" if "entity" in allowed_kinds or not allowed_kinds else kind
            kinds[kind] = kinds.get(kind, 0) + 1
            nid = _upsert_node(con, e["name"], kind, source=source, attrs=e.get("attrs") or {},
                               confidence=float(e.get("confidence") or 0.9))
            ids[key_of(e["name"])] = nid
        for r in rels:
            a, b = key_of(r["from"]), key_of(r["to"])
            if a == b:
                continue
            if a not in ids:
                ids[a] = _upsert_node(con, r["from"], "entity", source=source, confidence=0.5)
            if b not in ids:
                ids[b] = _upsert_node(con, r["to"], "entity", source=source, confidence=0.5)
            rel, remapped = canon_rel(r.get("rel"), allowed_rels)
            if not rel:
                dropped += 1
                continue
            if remapped:
                mapped += 1
            reltypes[rel] = reltypes.get(rel, 0) + 1
            conf = float(r.get("confidence") or 0.6)
            eid = _upsert_edge(con, ids[a], ids[b], rel, source=source, confidence=conf)
            if eid:
                pairs.append({"edge_id": eid, "rel": rel, "confidence": conf,
                              "from_name": norm(r["from"]), "to_name": norm(r["to"])})
    return {"entities": len(ents), "relations": len(rels), "nodes": len(set(ids.values())),
            "edges": len(pairs), "pairs": pairs, "mapped": mapped, "dropped_rels": dropped,
            "ontology": {"kinds": kinds, "rels": dict(sorted(reltypes.items(),
                                                             key=lambda kv: -kv[1])[:40])}}


# ---------------------------------------------------------------- verify (фаза 2)

VERIFY_SYSTEM = (
    "Ты — верификатор графа знаний. Тебе дают корпус и пронумерованные связи. "
    "Для каждой связи реши, следует ли она буквально из корпуса: ok=true только если факт "
    "прямо подтверждается текстом, иначе ok=false. Не домысливай. "
    "Отвечай СТРОГО JSON: {\"verified\":[{\"i\":0,\"ok\":true,\"confidence\":0.0}]} — по одному "
    "элементу на каждую связь, без пояснений."
)


def verify_pairs(prow, model, corpus: str, pairs: list, chunk: int = 40) -> dict:
    """Второй проход Extract → Verify. Возвращает {edge_id: (ok, confidence)}."""
    verdicts = {}
    for start in range(0, len(pairs), chunk):
        part = pairs[start:start + chunk]
        lines = [f'{i}. {p["from_name"]} —{p["rel"]}→ {p["to_name"]}' for i, p in enumerate(part)]
        out = llm_chat(prow, model, [
            {"role": "system", "content": VERIFY_SYSTEM},
            {"role": "user", "content": "КОРПУС:\n" + corpus + "\n\nСВЯЗИ:\n" +
                                        "\n".join(lines) + "\n\nВерни JSON."},
        ], temperature=0.0, max_tokens=4000)
        data = _extract_json(out) or {}
        for item in (data.get("verified") or []):
            if not isinstance(item, dict):
                continue
            try:
                i = int(item.get("i"))
            except Exception:
                continue
            if 0 <= i < len(part):
                verify_item = part[i]
                ok = bool(item.get("ok"))
                conf = float(item.get("confidence") or verify_item["confidence"])
                verdicts[verify_item["edge_id"]] = (ok, conf)
    return verdicts


def _apply_verdicts(pairs: list, verdicts: dict) -> dict:
    now, kept, dropped = _now(), 0, 0
    with db.connect() as con:
        for p in pairs:
            v = verdicts.get(p["edge_id"])
            if v is None:
                continue
            ok, conf = v
            row = con.execute("SELECT origin FROM graph_edges WHERE id=?", (p["edge_id"],)).fetchone()
            if not row:
                continue
            if row["origin"] == "manual":       # ручные правки модель не трогает
                kept += 1
                continue
            if ok:
                con.execute("UPDATE graph_edges SET verified=1, confidence=MAX(confidence,?),"
                            " updated_at=? WHERE id=?", (min(1.0, max(0.35, conf)), now, p["edge_id"]))
                kept += 1
            else:
                con.execute("DELETE FROM graph_edges WHERE id=? AND origin!='manual'", (p["edge_id"],))
                dropped += 1
    return {"checked": len(verdicts), "kept": kept, "dropped": dropped}


# ---------------------------------------------------------------- clusters (фаза 2)

CLUSTER_SYSTEM = (
    "Ты — архивист графа знаний. Даны кластеры: имя, состав и внутренние связи. "
    "Для каждого кластера верни короткое название (2–5 слов, без кавычек) и summary из 2–3 предложений "
    "по-русски — что это за группа и что её связывает. Только по составу, без выдумок. "
    "Отвечай СТРОГО JSON: {\"clusters\":[{\"i\":0,\"title\":\"...\",\"summary\":\"...\"}]}."
)


def _lpa(nodes: list, adj: dict, iters: int = 12) -> list:
    """Детерминированная label propagation: устойчивые сообщества без внешних зависимостей."""
    label = {n: n for n in nodes}
    order = sorted(nodes)
    for _ in range(iters):
        changed = 0
        for n in order:
            cnt = {}
            for o, w in (adj.get(n) or {}).items():
                if o in label:
                    cnt[label[o]] = cnt.get(label[o], 0.0) + float(w)
            if not cnt:
                continue
            best = max(sorted(cnt.items()), key=lambda kv: kv[1])[0]
            if label[n] != best:
                label[n] = best
                changed += 1
        if not changed:
            break
    groups = {}
    for n, lab in label.items():
        groups.setdefault(lab, []).append(n)
    return list(groups.values())


def build_clusters(prow, model, source: str = "model", max_clusters: int = 10,
                   min_size: int = 4) -> dict:
    """Сообщества → узел kind='cluster' с summary_text, дети получают parent_id."""
    nodes = _nodes("WHERE is_archived=0 AND kind!='cluster'")
    if len(nodes) < min_size:
        return {"clusters": 0, "members": 0}
    by_id = {n["id"]: n for n in nodes}
    edges = [e for e in _edges("valid_until IS NULL")
             if e["from_id"] in by_id and e["to_id"] in by_id]
    adj = {}
    for e in edges:
        w = effective(e)
        adj.setdefault(e["from_id"], {})[e["to_id"]] = w
        adj.setdefault(e["to_id"], {})[e["from_id"]] = w
    groups = [g for g in _lpa(list(by_id), adj) if len(g) >= min_size]
    groups.sort(key=lambda g: (-len(g), sorted(g)[0]))
    groups = groups[:max_clusters]
    if not groups:
        return {"clusters": 0, "members": 0}
    payload = []
    for i, g in enumerate(groups):
        gs = set(g)
        facts = []
        for e in edges:
            if e["from_id"] in gs and e["to_id"] in gs:
                facts.append(f'{by_id[e["from_id"]]["name"]} {e["rel"]} {by_id[e["to_id"]]["name"]}')
        payload.append({"i": i, "size": len(g),
                        "members": [by_id[x]["name"] for x in sorted(g)][:16],
                        "facts": facts[:10]})
    titles = {}
    try:
        out = llm_chat(prow, model, [
            {"role": "system", "content": CLUSTER_SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False) + "\n\nВерни JSON."},
        ], temperature=0.2, max_tokens=3000)
        data = _extract_json(out) or {}
        for c in (data.get("clusters") or []):
            if isinstance(c, dict):
                try:
                    titles[int(c.get("i"))] = c
                except Exception:
                    pass
    except Exception as exc:
        db.log("warn", "graph.cluster_summary_failed", {"error": str(exc)[:200]})
    made, members = 0, 0
    with db.connect() as con:
        for old in con.execute("SELECT id FROM graph_nodes WHERE kind='cluster'").fetchall():
            con.execute("UPDATE graph_nodes SET parent_id='' WHERE parent_id=?", (old["id"],))
            con.execute("DELETE FROM graph_edges WHERE from_id=? OR to_id=?", (old["id"], old["id"]))
            con.execute("DELETE FROM graph_nodes WHERE id=?", (old["id"],))
        for i, g in enumerate(groups):
            t = titles.get(i) or {}
            title = (str(t.get("title") or "").strip() or
                     "кластер: " + ", ".join(by_id[x]["name"] for x in sorted(g)[:2]))[:80]
            summary = (str(t.get("summary") or "").strip() or
                       "Объединяет: " + ", ".join(by_id[x]["name"] for x in sorted(g)[:8]))
            cid = "c_" + _sha("|".join(sorted(g)))
            con.execute(
                "INSERT OR REPLACE INTO graph_nodes(id,name,kind,parent_id,summary_text,weight,"
                "confidence,attrs,source,hash,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, title, "cluster", "", summary, 1.2, 0.9,
                 json.dumps({"children": g, "algo": "lpa", "size": len(g)}, ensure_ascii=False),
                 source, "", _now(), _now()))
            for x in g:
                con.execute("UPDATE graph_nodes SET parent_id=? WHERE id=?", (cid, x))
                _upsert_edge(con, x, cid, "входит в", source=source, confidence=0.9, weight=0.8)
            made += 1
            members += len(g)
    db.log("info", "graph.clusters", {"clusters": made, "members": members})
    return {"clusters": made, "members": members}


def commit_tags() -> dict:
    """Deterministic structural layer: skill → tag edges straight from the DB."""
    edges = nodes = 0
    with db.connect() as con:
        for row in db.q("SELECT name, tags FROM skills"):
            sid = _upsert_node(con, row["name"], "skill", source="skills.tags", confidence=1.0)
            if sid:
                nodes += 1
            for tag in (_jload(row.get("tags"), []) or []):
                tag = norm(str(tag))
                if not tag:
                    continue
                tid = _upsert_node(con, tag, "concept", source="skills.tags",
                                   confidence=1.0, weight=0.9)
                eid = sid and _upsert_edge(con, str(sid), str(tid), "относится к",
                                           source="skills.tags", confidence=1.0, weight=0.9)
                if eid:
                    con.execute("UPDATE graph_edges SET verified=1 WHERE id=?", (eid,))
                    edges += 1
    return {"nodes": nodes, "edges": edges}


# ---------------------------------------------------------------- serialization

def _cap(s: str) -> str:
    s = (s or "").strip()
    return s[:1].upper() + s[1:] if s else s


def serialize_subgraph(nodes: list, edges: list, max_sentences: int = 60) -> str:
    """Graph-to-Text: natural Russian sentences instead of raw JSON."""
    by_id = {n["id"]: n for n in nodes}
    lines, used = [], 0
    out_edges = [e for e in edges if e.get("from_id") in by_id and e.get("to_id") in by_id
                 and e["from_id"] != e["to_id"]]
    out_edges.sort(key=lambda e: -effective(e))
    seen, uniq = set(), []
    for e in out_edges:
        pair = (e["from_id"], e["to_id"])
        if pair in seen:
            continue
        seen.add(pair)
        uniq.append(e)
    out_edges = uniq
    # «входит в» выводим не отдельными строками, а составом кластера
    children = {}
    for e in out_edges:
        if (e["rel"] or "").strip() == "входит в":
            children.setdefault(e["to_id"], []).append(by_id[e["from_id"]]["name"])
    out_edges = [e for e in out_edges if (e["rel"] or "").strip() != "входит в"]
    grouped = {}
    for e in out_edges:
        grouped.setdefault(e["from_id"], []).append(e)
    for cid in children:
        if cid not in grouped:
            grouped[cid] = []
    order = sorted([n for n in nodes if n["id"] in grouped],
                   key=lambda n: -max([effective(e) for e in grouped[n["id"]]] or [0.0]))
    for n in order:
        name = _cap(n["name"])
        kind = ""
        if n.get("kind") and n["kind"] != "entity":
            kind = f" — {KIND_LABEL.get(n['kind'], n['kind'])}"
        if n.get("summary_text"):
            lines.append(f"{name}{kind}. {n['summary_text'].strip()}")
        else:
            lines.append(f"{name}{kind}.")
        kids = children.get(n["id"]) or []
        if kids:
            shown = ", ".join(_cap(k) for k in kids[:10])
            more = f" и ещё {len(kids) - 10}" if len(kids) > 10 else ""
            lines.append(f"{name} включает: {shown}{more}.")
        used += 1
        for e in grouped[n["id"]][:8]:
            to = by_id.get(e["to_id"])
            if not to:
                continue
            tail = ""
            if float(e.get("confidence") or 0.6) < 0.5:
                tail = " (низкая уверенность)"
            lines.append(f"{name} {e['rel']} {to['name']}{tail}.")
            used += 1
            if used >= max_sentences:
                return "\n".join(lines)
    return "\n".join(lines)


# ---------------------------------------------------------------- query

def _tokens(text: str):
    return [w.casefold() for w in re.findall(r"[\wа-яё]+", (text or "").lower()) if len(w) > 2]


def _node_hay(n: dict) -> str:
    attrs = n.get("attrs") or n.get("attrs_obj") or {}
    if isinstance(attrs, str):
        attrs = _jload(attrs, {})
    return " ".join([n.get("name", ""), n.get("summary_text") or "",
                     " ".join(str(v) for v in (attrs or {}).values())]).casefold()


def _contradiction_clean(edges: list) -> tuple:
    """Drop the weaker edge when A→B and A→¬B coexist (Phase 3 full version)."""
    neg = re.compile(r"^(не |нет |без |избегает|отвергает|запрещает|исключает|avoid|reject)", re.I)
    best, dropped = {}, []
    for e in edges:
        key = (e["from_id"], e["to_id"])
        best.setdefault(key, []).append(e)
    keep = []
    for group in best.values():
        if len(group) < 2:
            keep.extend(group)
            continue
        pos = [e for e in group if not neg.search(e["rel"] or "")]
        negs = [e for e in group if neg.search(e["rel"] or "")]
        if pos and negs:
            # отрицание информативнее: «X избегает Y» вытесняет «X использует Y»
            winner = max(negs, key=effective)
            keep.append(winner)
            dropped.extend([e["id"] for e in group if e is not winner])
        else:
            keep.extend(group)
    return keep, dropped


def _ppr_scores(seed_scores: dict, edges: list, damping: float = 0.85,
                iters: int = 20, seed_weight: float = 0.4) -> dict:
    """Personalized PageRank с поправкой на «притяжение хабов».

    Масса сидов растекается по рёбрам (`weight*confidence`) и гаснет с расстоянием.
    На ненаправленном графе PPR сам по себе ранжирует по степени узла, поэтому
    узел-хаб легко обгоняет точное совпадение. Итог смешивается с приором сидов
    (`seed_weight`): совпавший узел всегда выше своих соседей, а дальние узлы
    остаются только за счёт перенесённой массы.
    """
    adj, total_w = {}, {}
    for e in edges:
        w = max(effective(e), 1e-6)
        a, b = e["from_id"], e["to_id"]
        adj.setdefault(a, []).append((b, w))
        adj.setdefault(b, []).append((a, w))
        total_w[a] = total_w.get(a, 0.0) + w
        total_w[b] = total_w.get(b, 0.0) + w
    total = sum(seed_scores.values()) or 1.0
    p0 = {k: v / total for k, v in seed_scores.items() if v > 0}
    if not p0:
        return {}
    r = dict(p0)
    for _ in range(iters):
        nxt = {}
        for nid, mass in r.items():
            if mass <= 0:
                continue
            tw = total_w.get(nid) or 0.0
            if tw <= 0:
                for k, v in p0.items():
                    nxt[k] = nxt.get(k, 0.0) + mass * v
                continue
            for other, w in adj.get(nid, ()):
                nxt[other] = nxt.get(other, 0.0) + damping * mass * w / tw
        for k, v in p0.items():
            nxt[k] = nxt.get(k, 0.0) + (1.0 - damping) * v
        tot = sum(nxt.values()) or 1.0
        r = {k: v / tot for k, v in nxt.items()}
    return {k: (1.0 - seed_weight) * r.get(k, 0.0) + seed_weight * p0.get(k, 0.0)
            for k in set(r) | set(p0)}


INJ_MIN_REL = 0.15    # узел слабее 15% от лидера в контекст не идёт
INJ_MAX_NODES = 14    # потолок узлов в одной инъекции (12–15)
DUP_WINDOW = 1800     # столько секунд «та же тема» ещё считается повтором
DUP_JACCARD = 0.85


def select_for_context(nodes: list, edges: list, budget: int = 420,
                       min_rel: float = INJ_MIN_REL,
                       max_nodes: int = INJ_MAX_NODES) -> dict:
    """Точность инъекции: сначала хвост по score, потом бюджет — по узлам.

    Бюджет меряем по готовой склейке и выкидываем самый слабый узел целиком:
    обрезать фразу посередине дороже, чем потерять один узел из четырнадцати.
    """
    ranked = sorted(nodes, key=lambda n: -float(n.get("score") or 0.0))
    if not ranked:
        return {"nodes": [], "edges": [], "text": "", "tokens": 0,
                "dropped_low": 0, "dropped_isolated": 0, "dropped_budget": 0, "top": 0.0}
    top = float(ranked[0].get("score") or 0.0) or 1.0
    keep = [n for n in ranked if float(n.get("score") or 0.0) >= top * min_rel]
    dropped_low = len(ranked) - len(keep)
    if len(keep) > max_nodes:
        dropped_low += len(keep) - max_nodes
        keep = keep[:max_nodes]
    dropped_budget, dropped_isolated, sub_edges, text, tokens = 0, 0, [], "", 0
    while keep:
        ids = {n["id"] for n in keep}
        sub_edges = [e for e in edges if e["from_id"] in ids and e["to_id"] in ids]
        # serialize показывает только узлы со связями внутри подграфа: одиночка
        # в текст не попадает, поэтому из счётчика и из keep её убираем честно
        linked = {e["from_id"] for e in sub_edges} | {e["to_id"] for e in sub_edges}
        pruned = [n for n in keep if n["id"] in linked]
        if len(pruned) != len(keep):
            dropped_isolated += len(keep) - len(pruned)
            keep = pruned
            continue
        text = serialize_subgraph(keep, sub_edges)
        tokens = max(1, len(text) // 4) if text else 0
        if tokens <= budget or len(keep) == 1:
            break
        keep = keep[:-1]
        dropped_budget += 1
    if tokens > budget:          # даже один узел не влезает — лучше молчать
        return {"nodes": [], "edges": [], "text": "", "tokens": 0,
                "dropped_low": dropped_low, "dropped_isolated": dropped_isolated,
                "dropped_budget": dropped_budget + len(keep), "top": top}
    return {"nodes": keep, "edges": sub_edges if text else [],
            "text": text, "tokens": tokens, "dropped_low": dropped_low,
            "dropped_isolated": dropped_isolated,
            "dropped_budget": dropped_budget, "top": top}


def _duplicate_for_chat(chat_id: str, set_hash: str, ids: list) -> int:
    """Тот же набор узлов уже уходил в этот чат недавно → не платим второй раз."""
    if not chat_id:
        return 0
    last = db.one("SELECT id,created_at,set_hash,node_ids FROM graph_injections"
                  " WHERE chat_id=? ORDER BY id DESC LIMIT 1", (chat_id,))
    if not last:
        return 0
    if _now() - int(last.get("created_at") or 0) > DUP_WINDOW:
        return 0
    if (last.get("set_hash") or "") == set_hash:
        return int(last["id"])
    prev = set(_jload(last.get("node_ids"), []) or [])
    cur = set(ids)
    if prev and cur and len(prev & cur) / float(len(prev | cur)) >= DUP_JACCARD:
        return int(last["id"])
    return 0


def context_for(text: str, budget: int = 420, chat_id: str = "") -> dict:
    """Подграф под реплику пользователя — для инъекции в контекст чата.

    Гейт — `graph_to_chat_enabled`: выключенный граф ничего не отправляет и не
    трогает счётчики. Инъекция записывается в `graph_injections` (наблюдаемость
    и обратная связь по чипу памяти), повтор того же набора в том же чате
    в пределах получаса отбрасывается как `duplicate`.
    """
    empty = {"injected": False, "text": "", "nodes": 0, "edges": 0, "tokens": 0}
    if db.setting("graph_to_chat_enabled", "0") != "1":
        return {**empty, "reason": "off"}
    if not (text or "").strip():
        return {**empty, "reason": "empty"}
    t0 = time.time()
    res = query(text, mode="active", touch=False)
    sel = select_for_context(res["subgraph"]["nodes"], res["subgraph"]["edges"], budget)
    body = (sel["text"] or "").strip()
    if not body:
        if not sel["nodes"]:
            reason = "isolated" if sel["dropped_isolated"] else "no_match"
        else:
            reason = "budget"
        return {**empty, "reason": reason,
                "est_tokens_full": res.get("est_tokens", 0)}
    ids = [n["id"] for n in sel["nodes"]]
    set_hash = _sha("|".join(sorted(ids)), 16)
    dup = _duplicate_for_chat(chat_id, set_hash, ids)
    if dup:
        return {**empty, "reason": "duplicate", "dup_of": dup,
                "est_tokens_full": sel["tokens"]}
    now = _now()
    with db.connect() as con:
        for n in sel["nodes"]:
            con.execute("UPDATE graph_nodes SET last_accessed=?, access_count=access_count+1"
                        " WHERE id=?", (now, n["id"]))
        for e in sel["edges"]:
            con.execute("UPDATE graph_edges SET last_accessed=?, access_count=access_count+1"
                        " WHERE id=?", (now, e["id"]))
    inj_id = db.run(
        "INSERT INTO graph_injections(chat_id,created_at,nodes,edges,tokens,node_ids,"
        "set_hash,budget,ms) VALUES(?,?,?,?,?,?,?,?,?)",
        (chat_id, now, len(sel["nodes"]), len(sel["edges"]), sel["tokens"],
         json.dumps(ids, ensure_ascii=False), set_hash, budget,
         int((time.time() - t0) * 1000)))
    return {"injected": True, "text": body,
            "nodes": len(sel["nodes"]), "edges": len(sel["edges"]),
            "tokens": sel["tokens"], "injection_id": inj_id, "set_hash": set_hash,
            "truncated": bool(sel["dropped_budget"]),
            "dropped_low": sel["dropped_low"], "dropped_budget": sel["dropped_budget"],
            "top_score": round(sel["top"], 3),
            "est_tokens_full": res.get("est_tokens", sel["tokens"])}


def query(text: str, mode: str = "shadow", limit: int = 90, touch: bool = True) -> dict:
    init()
    tokens = _expand_tokens(_tokens(text))
    nodes = _nodes()
    edges_all = _edges("valid_until IS NULL")
    scores = {}
    for n in nodes:
        hay = _node_hay(n)
        name = n["name"].casefold()
        s = 0.0
        for t, w in tokens:
            if t in name:
                s += 2.0 * w
            elif t in hay:
                s += 0.6 * w
            elif len(t) >= 5 and t[:5] in hay:
                # грубая основа: «документа» и «документы» — один узел
                s += (1.0 if t[:5] in name else 0.5) * w
        if s:
            scores[n["id"]] = s * effective(n)
    seeds = sorted(scores.items(), key=lambda kv: -kv[1])[:6]
    seed_ids = {i for i, _ in seeds}
    # PPR вместо фиксированных «двух шагов»: масса гаснет по расстоянию сама,
    # а сильные рёбра проводят её дальше, чем слабые.
    reached = _ppr_scores(dict(seeds), edges_all)
    # иерархия: задет ребёнок — подтягиваем родителя-кластер с его summary
    parent = {n["id"]: n.get("parent_id") for n in nodes if n.get("parent_id")}
    for nid in list(reached):
        pid = parent.get(nid)
        if pid and reached.get(pid, 0) < reached[nid] * 0.8:
            reached[pid] = reached[nid] * 0.8
    ranked = sorted(reached.items(), key=lambda kv: -kv[1])
    floor = (ranked[0][1] if ranked else 0.0) * 0.02
    chosen = [(i, sc) for i, sc in ranked[:limit] if sc >= floor]
    ids = {i for i, _ in chosen}
    sub_nodes = [dict(n) for n in nodes if n["id"] in ids]
    sub_edges = [e for e in edges_all if e["from_id"] in ids and e["to_id"] in ids]
    sub_edges, dropped = _contradiction_clean(sub_edges)
    for n in sub_nodes:
        n["attrs_obj"] = _jload(n.get("attrs"), {})
        n["score"] = round(reached.get(n["id"], 0.0), 3)
    text_out = serialize_subgraph(sub_nodes, sub_edges)
    enabled = db.setting("graph_to_chat_enabled", "0") == "1"
    injected = bool(mode == "active" and enabled and text_out)
    if injected and touch:
        now = _now()
        with db.connect() as con:
            for n in sub_nodes:
                con.execute("UPDATE graph_nodes SET last_accessed=?, access_count=access_count+1"
                            " WHERE id=?", (now, n["id"]))
            for e in sub_edges:
                con.execute("UPDATE graph_edges SET last_accessed=?, access_count=access_count+1"
                            " WHERE id=?", (now, e["id"]))
    return {
        "mode": mode, "enabled": enabled, "injected": injected,
        "query": text,
        "seeds": [{"name": n["name"], "score": round(sc, 3)}
                  for i, sc in seeds for n in nodes if n["id"] == i],
        "subgraph": {"nodes": sub_nodes, "edges": sub_edges},
        "serialized_text": text_out,
        "dropped_contradictions": dropped,
        "est_tokens": max(1, len(text_out) // 4),
        "debug": {
            "candidates": len(reached), "kept": len(sub_nodes), "edges": len(sub_edges),
            "tokens": tokens[:24],
            "decay_half_life_days": HALF_LIFE_DAYS,
            "note": "shadow: подграф посчитан, в контекст чата НЕ отправлен"
                    if not injected else "active: подграф уйдёт в контекст",
        },
    }


# ---------------------------------------------------------------- manual edits

def patch(data: dict) -> dict:
    op = (data.get("op") or "").strip()
    with db.connect() as con:
        if op == "add_edge":
            a = _upsert_node(con, data.get("from", ""), data.get("from_kind", "entity"), source="manual")
            b = _upsert_node(con, data.get("to", ""), data.get("to_kind", "entity"), source="manual")
            eid = _upsert_edge(con, a, b, data.get("rel", ""), source="manual", origin="manual",
                               confidence=float(data.get("confidence") or 1.0),
                               weight=float(data.get("weight") or 1.5))
            return {"ok": bool(eid), "edge_id": eid}
        if op == "delete_edge":
            eid = data.get("edge_id") or ""
            con.execute("DELETE FROM graph_edges WHERE id=? AND origin!='manual'", (eid,))
            con.execute("DELETE FROM graph_edges WHERE id=? AND origin='manual'", (eid,))
            return {"ok": True}
        if op == "add_node":
            nid = _upsert_node(con, data.get("name", ""), data.get("kind", "entity"),
                               source="manual", important=bool(data.get("important")),
                               summary=data.get("summary", ""))
            return {"ok": bool(nid), "node_id": nid}
        if op == "archive_node":
            con.execute("UPDATE graph_nodes SET is_archived=1 WHERE id=?", (data.get("node_id"),))
            return {"ok": True}
        if op == "important":
            con.execute("UPDATE graph_nodes SET is_important=? WHERE id=?",
                        (int(bool(data.get("value", True))), data.get("node_id")))
            return {"ok": True}
    return {"ok": False, "error": "op: add_edge | delete_edge | add_node | archive_node | important"}


def feedback(edge_id: str = "", action: str = "rejected", injection_id: int = 0,
             node_ids=None) -> dict:
    """Обратная связь: ребро, набор узлов или конкретная инъекция.

    Клик по чипу памяти приходит как `injection_id` + `useful|useless`: оценка
    ложится в `graph_injections` (для «доли попаданий»), а вес узлов подкручивается —
    так граф учится на том, что реально пригодилось, а не на ручном фидбеке в панели.
    """
    action = (action or "").strip()
    good = action in ("useful", "accepted", "ok", "1", "true")
    node_ids = [str(i) for i in (node_ids or []) if i]
    out = {"ok": True, "action": action}
    if injection_id:
        row = db.one("SELECT * FROM graph_injections WHERE id=?", (int(injection_id),))
        if not row:
            return {"ok": False, "error": "injection not found"}
        db.run("UPDATE graph_injections SET helpful=?, rated_at=? WHERE id=?",
               (1 if good else 0, _now(), int(injection_id)))
        if not node_ids:
            node_ids = [str(i) for i in (_jload(row.get("node_ids"), []) or [])]
        out["injection_id"] = int(injection_id)
    if node_ids:
        factor = 1.2 if good else 0.75
        with db.connect() as con:
            for nid in node_ids:
                con.execute("UPDATE graph_nodes SET weight=MIN(2.5, MAX(0.05, weight*?)),"
                            " updated_at=? WHERE id=?", (factor, _now(), nid))
        db.run("INSERT INTO graph_feedback(edge_id,action,factor,created_at,target_kind,"
               "node_ids,injection_id) VALUES(?,?,?,?,?,?,?)",
               ("", "useful" if good else "useless", factor, _now(), "nodes",
                json.dumps(node_ids, ensure_ascii=False), int(injection_id or 0)))
        out["nodes"] = len(node_ids)
    if edge_id:
        factor = 0.5 if action == "rejected" else 1.15
        row = db.one("SELECT * FROM graph_edges WHERE id=?", (edge_id,))
        if not row:
            return {"ok": False, "error": "edge not found"}
        db.run("UPDATE graph_edges SET weight=MAX(0.05, weight*?), updated_at=? WHERE id=?",
               (factor, _now(), edge_id))
        db.run("INSERT INTO graph_feedback(edge_id,action,factor,created_at,target_kind)"
               " VALUES(?,?,?,?,?)", (edge_id, action, factor, _now(), "edge"))
        out.update({"edge_id": edge_id, "factor": factor,
                    "weight": round(max(0.05, float(row["weight"]) * factor), 3)})
    if not (edge_id or out.get("injection_id") or out.get("nodes")):
        return {"ok": False, "error": "edge_id | injection_id | node_ids"}
    return out
