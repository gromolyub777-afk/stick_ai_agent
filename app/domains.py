"""Домены знаний: готовые наборы сущностей и связей, которые заливаются в граф
без модели (детерминированно, из файлов app/knowledge/domains/*.json).

Так граф получает базовые предметные области (drawio, UML, схемотехника ГОСТ,
Multisim/SPICE) независимо от того, доступна ли LLM: факты не извлекаются, а
импортируются. Импорт идемпотентен: повторный вызов с тем же содержимым ничего
не дублирует, изменившийся файл перезаливает только свои факты.
"""

import hashlib
import json
import os
import time

import graph

HERE = os.path.dirname(os.path.abspath(__file__))
PACK_DIR = os.path.join(HERE, "knowledge", "domains")
STATE = os.path.join(os.path.dirname(HERE), "data", "domains.json")


def _state_path() -> str:
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = os.path.join(base, "data", "domains.json")
    return p if os.path.isdir(os.path.dirname(p)) else STATE


def _load_state() -> dict:
    try:
        with open(_state_path(), encoding="utf-8") as fh:
            return json.load(fh) or {}
    except Exception:
        return {}


def _save_state(st: dict) -> None:
    p = _state_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(st, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def pack_files() -> list:
    if not os.path.isdir(PACK_DIR):
        return []
    return sorted(os.path.join(PACK_DIR, f) for f in os.listdir(PACK_DIR) if f.endswith(".json"))


def _read(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def packs() -> list:
    """Список доменов: что лежит на диске и залито ли в граф."""
    st = _load_state()
    out = []
    for path in pack_files():
        try:
            p = _read(path)
        except Exception as exc:
            out.append({"id": os.path.basename(path)[:-5], "title": "битый файл",
                        "error": str(exc), "entities": 0, "relations": 0})
            continue
        done = st.get(p.get("id") or "")
        out.append({
            "id": p.get("id") or os.path.basename(path)[:-5],
            "title": p.get("title") or p.get("id"),
            "about": p.get("about") or "",
            "entities": len(p.get("entities") or []),
            "relations": len(p.get("relations") or []),
            "imported": bool(done),
            "imported_at": (done or {}).get("at", 0),
            "changed": bool(done) and done.get("hash") != _hash(p),
        })
    return out


def _hash(p: dict) -> str:
    raw = json.dumps({"e": p.get("entities"), "r": p.get("relations")},
                     ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def import_pack(pid: str, force: bool = False) -> dict:
    path = os.path.join(PACK_DIR, pid + ".json")
    if not os.path.isfile(path):
        return {"ok": False, "error": f"домен не найден: {pid}"}
    p = _read(path)
    st = _load_state()
    h = _hash(p)
    prev = st.get(pid) or {}
    if prev.get("hash") == h and not force:
        return {"ok": True, "skipped": True, "id": pid, "entities": prev.get("entities", 0),
                "relations": prev.get("relations", 0), "reason": "уже залито, файл не менялся"}

    rels = [r.get("rel") for r in (p.get("relations") or []) if r.get("rel")]
    vocab = list(dict.fromkeys(rels))          # словарь домена: связи не схлопываются
    graph.init()
    res = graph.commit_extraction(
        {"entities": p.get("entities") or [], "relations": p.get("relations") or []},
        source="domain:" + pid, allowed_rels=vocab)
    st[pid] = {"hash": h, "at": int(time.time()),
               "entities": res.get("entities", 0), "relations": res.get("edges", 0),
               "title": p.get("title", pid)}
    _save_state(st)
    return {"ok": True, "id": pid, "title": p.get("title", pid),
            "entities": res.get("entities", 0), "relations": res.get("edges", 0),
            "nodes": res.get("nodes", 0), "mapped": res.get("mapped", 0),
            "dropped_rels": res.get("dropped_rels", 0)}


def import_all(force: bool = False) -> dict:
    done = []
    for item in packs():
        r = import_pack(item["id"], force=force)
        done.append(r)
    total_e = sum(int(r.get("entities") or 0) for r in done if r.get("ok"))
    total_r = sum(int(r.get("relations") or 0) for r in done if r.get("ok"))
    return {"ok": all(r.get("ok") for r in done), "packs": done,
            "entities": total_e, "relations": total_r}


def domain_of(node: dict) -> str:
    src = (node.get("source") or "")
    return src.split(":", 1)[1] if src.startswith("domain:") else ""


if __name__ == "__main__":
    import sys
    graph.init()
    arg = (sys.argv[1] if len(sys.argv) > 1 else "all").strip()
    force = "--force" in sys.argv
    if arg in ("list", "ls"):
        for it in packs():
            flag = "✓" if it.get("imported") else "·"
            print(f"{flag} {it['id']:<10} {it['entities']:>3} сущностей, {it['relations']:>3} связей  {it['title']}")
    elif arg == "all":
        res = import_all(force)
        for r in res["packs"]:
            print(("✓ " if r.get("ok") else "✗ ") + json.dumps(r, ensure_ascii=False))
        print(f"итого: {res['entities']} сущностей, {res['relations']} связей")
    else:
        print(json.dumps(import_pack(arg, force), ensure_ascii=False))
