"""Long-term memory: SQLite rows + FTS + a human-readable MEMORY.md mirror."""
import re
from pathlib import Path

import db

MEM_FILE = db.DATA / "memory" / "MEMORY.md"


def add(text: str, kind: str = "fact", scope: str = "global", project_id: str = "") -> str:
    text = text.strip()
    if not text:
        return ""
    mid = db.uid("m_")
    db.run("INSERT INTO memories(id,kind,scope,project_id,text,created_at,updated_at)"
           " VALUES(?,?,?,?,?,?,?)", (mid, kind, scope, project_id, text, db.now(), db.now()))
    db.run("INSERT INTO fts_mem(text,kind,id) VALUES(?,?,?)", (text, kind, mid))
    export()
    db.log("info", "memory.add", {"kind": kind, "chars": len(text)})
    return mid


def search(query: str, limit: int = 15):
    words = [w for w in re.findall(r"[\wа-яё]+", query) if len(w) > 2]
    if not words:
        return db.q("SELECT text, kind FROM memories ORDER BY rowid DESC LIMIT ?", (limit,))
    match = " OR ".join(w + "*" for w in words[:8])
    try:
        return db.q("SELECT m.text, m.kind FROM fts_mem f JOIN memories m ON m.id=f.id"
                    " WHERE fts_mem MATCH ? ORDER BY rank LIMIT ?", (match, limit))
    except Exception:
        return db.q("SELECT text, kind FROM memories WHERE text LIKE ? LIMIT ?", ("%" + words[0] + "%", limit))


def all_rows(limit: int = 400):
    return db.q("SELECT * FROM memories ORDER BY rowid DESC LIMIT ?", (limit,))


def forget(mid: str) -> None:
    db.run("DELETE FROM memories WHERE id=?", (mid,))
    db.run("DELETE FROM fts_mem WHERE id=?", (mid,))
    export()


def digest(limit: int = 30, chars: int = 1600) -> str:
    rows = db.q("SELECT text FROM memories ORDER BY rowid DESC LIMIT ?", (limit,))
    out, total = [], 0
    for row in rows:
        line = "- " + row["text"].replace("\n", " ")
        if total + len(line) > chars:
            break
        out.append(line)
        total += len(line)
    return "\n".join(reversed(out))


def export() -> None:
    MEM_FILE.parent.mkdir(parents=True, exist_ok=True)
    rows = db.q("SELECT text, kind FROM memories ORDER BY rowid")
    lines = ["# Память агента", ""]
    for row in rows:
        lines.append(f"- [{row['kind']}] {row['text']}")
    MEM_FILE.write_text("\n".join(lines) + "\n", "utf-8")
