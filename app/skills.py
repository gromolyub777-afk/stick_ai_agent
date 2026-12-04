"""Hermes-compatible skills: data/skills/<name>/SKILL.md (+ references/)."""
import json
import re
from pathlib import Path

import db

SKILLS_DIR = db.DATA / "skills"
PROPOSALS_DIR = SKILLS_DIR / "_proposals"


def parse_frontmatter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    raw = text[3:end]
    meta = {}
    for line in raw.splitlines():
        line = line.rstrip()
        if not line or line.startswith((" ", "\t", "#")) or ":" not in line:
            continue
        key, _, value = line.partition(":")
        value = value.strip().strip('"').strip("'")
        if value.startswith("[") and value.endswith("]"):
            meta[key] = [v.strip().strip('"').strip("'") for v in value[1:-1].split(",") if v.strip()]
        else:
            meta[key] = value
    hermes = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("tags:"):
            value = stripped[5:].strip().strip("[]")
            hermes["tags"] = [v.strip() for v in value.split(",") if v.strip()]
    if hermes:
        meta["hermes"] = hermes
    return meta


def split_body(text: str) -> str:
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end == -1:
        return text
    body = text[end + 4:]
    return body[1:] if body.startswith("\n") else body


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9а-яё]+", "-", name.lower()).strip("-")
    return slug[:60] or "skill"


def scan() -> int:
    """Reindex every SKILL.md on disk. Returns count."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    seen, count = set(), 0
    for path in SKILLS_DIR.rglob("SKILL.md"):
        if "_proposals" in path.parts:
            continue
        text = path.read_text("utf-8", errors="replace")
        meta = parse_frontmatter(text)
        name = meta.get("name") or path.parent.name
        sid = slugify(name)
        seen.add(sid)
        db.run("INSERT INTO skills(id,name,description,tags,path,uses,created_at,updated_at)"
               " VALUES(?,?,?,?,?,0,?,?) ON CONFLICT(id) DO UPDATE SET"
               " name=excluded.name, description=excluded.description, tags=excluded.tags,"
               " path=excluded.path, updated_at=excluded.updated_at",
               (sid, name, meta.get("description", ""), json.dumps(meta.get("hermes", {}).get("tags", [])),
                str(path), db.now(), db.now()))
        body = split_body(text)
        db.run("DELETE FROM fts_skill WHERE id=?", (sid,))
        db.run("INSERT INTO fts_skill(name,description,body,tags,id) VALUES(?,?,?,?,?)",
               (name, meta.get("description", ""), body, " ".join(meta.get("hermes", {}).get("tags", [])), sid))
        count += 1
    for row in db.q("SELECT id FROM skills"):
        if row["id"] not in seen:
            db.run("DELETE FROM skills WHERE id=?", (row["id"],))
            db.run("DELETE FROM fts_skill WHERE id=?", (row["id"],))
    return count


def all_skills():
    return db.q("SELECT * FROM skills ORDER BY uses DESC, name")


def body(name: str) -> str:
    row = db.one("SELECT path FROM skills WHERE id=? OR name=?", (name, name))
    if not row:
        return f"скилл '{name}' не найден"
    text = Path(row["path"]).read_text("utf-8", errors="replace")
    db.run("UPDATE skills SET uses=uses+1 WHERE path=?", (row["path"],))
    return text[:20000]


def index_for_prompt(limit: int = 80) -> str:
    rows = db.q("SELECT name, description FROM skills ORDER BY uses DESC, updated_at DESC LIMIT ?", (limit,))
    return "\n".join(f"- {r['name']}: {r['description']}" for r in rows)


def save_from_draft(draft: str, source_chat: str = "") -> dict:
    meta = parse_frontmatter(draft)
    name = meta.get("name") or "new-skill"
    sid = slugify(name)
    folder = SKILLS_DIR / sid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(draft, "utf-8")
    db.run("INSERT INTO skills(id,name,description,tags,path,source_chat,created_at,updated_at)"
           " VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
           " description=excluded.description, path=excluded.path, updated_at=excluded.updated_at",
           (sid, name, meta.get("description", ""), json.dumps(meta.get("hermes", {}).get("tags", [])),
            str(folder / "SKILL.md"), source_chat, db.now(), db.now()))
    scan()
    return {"id": sid, "name": name, "description": meta.get("description", "")}


def detect_repetition(prompt: str, chat_id: str, limit: int = 80) -> dict | None:
    """Cheap similarity over past user prompts — the 'frequent task' trigger."""
    words = {w for w in re.findall(r"[\wа-яё]+", prompt.lower()) if len(w) > 3}
    if len(words) < 3:
        return None
    best, best_score = None, 0.0
    rows = db.q("SELECT chat_id, content FROM messages WHERE role='user' ORDER BY id DESC LIMIT ?", (limit,))
    for row in rows:
        if row["chat_id"] == chat_id:
            continue
        other = {w for w in re.findall(r"[\wа-яё]+", (row["content"] or "").lower()) if len(w) > 3}
        if not other:
            continue
        score = len(words & other) / len(words | other)
        if score > best_score:
            best, best_score = row, score
    if best_score >= 0.55:
        return {"similarity": round(best_score, 2), "chat_id": best["chat_id"],
                "prompt": (best["content"] or "")[:200]}
    return None
