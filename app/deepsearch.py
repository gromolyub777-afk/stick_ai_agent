"""Глубокий поиск: несколько страниц → выжимка → факты в граф знаний.

Обычный web_search отдаёт сниппеты, web_read — одну страницу. Здесь цикл целиком:
поиск → параллельное чтение топ-N страниц → один проход извлечения фактов моделью
(тем же SYSTEM/онтологией, что и сборка графа) → запись в граф с источником
web:<домен> → markdown-выжимка в рабочем пространстве.

Факты из интернета поддерживают confidence ниже, чем свои: 0.55 против 0.9 —
если модель ошибётся, такие рёбра первыми уйдут из контекста.
"""

import json
import os
import re
import threading
import time
import urllib.parse

import db
import graph
import websearch

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(os.path.dirname(HERE), "data", "inbox", "web")
MAX_PAGES = 6
PER_PAGE = 7000
CONF = 0.55


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlparse(url).hostname or "").removeprefix("www.")
    except Exception:
        return ""


def _slug(query: str) -> str:
    s = re.sub(r"[^\wа-яА-ЯёЁ]+", "-", query.strip().lower()).strip("-")
    return (s or "поиск")[:60]


def _read_one(item: dict) -> dict:
    url = item.get("url") or ""
    try:
        page = websearch.read(url)
    except Exception as exc:
        return {"url": url, "title": item.get("title") or "", "ok": False,
                "error": f"{type(exc).__name__}: {exc}", "text": "", "chars": 0}
    text = (page.get("text") or "").strip()
    return {"url": url, "title": page.get("title") or item.get("title") or _host(url),
            "ok": bool(page.get("ok")), "text": text, "chars": len(text),
            "error": "" if page.get("ok") else (page.get("error") or "")}


def gather(query: str, pages: int = 4) -> dict:
    """Поиск + чтение страниц. Возвращает список страниц (частично может быть пустым)."""
    pages = max(1, min(MAX_PAGES, int(pages or 4)))
    found = websearch.search(query, limit=pages + 2)
    items = found.get("items") or []
    if not items:
        return {"ok": False, "query": query, "error": found.get("error") or "поиск не дал результатов",
                "backends": found.get("backends") or [], "pages": []}
    picked, seen = [], set()
    for it in items:
        url = it.get("url") or ""
        if not url or url in seen:
            continue
        seen.add(url)
        picked.append(it)
        if len(picked) >= pages:
            break
    out = [None] * len(picked)

    def work(i, it):
        out[i] = _read_one(it)

    threads = [threading.Thread(target=work, args=(i, it), daemon=True)
               for i, it in enumerate(picked)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=45)
    pages_out = [p for p in out if p]
    ok_pages = [p for p in pages_out if p.get("ok") and p.get("chars", 0) > 400]
    return {"ok": bool(ok_pages), "query": query, "pages": pages_out,
            "error": "" if ok_pages else "страницы не прочитались"}


NAV = re.compile(r"^(поиск|войти|регистрац|подписа|корзин|меню|главная|наверх|"
                 r"перейти|читать далее|поделит|скачать|версия для|©|все права)", re.I)


def _clean(text: str) -> str:
    """Выкидываем строки-обвязку: пустые, слишком короткие без знаков конца фразы, меню."""
    out = []
    for ln in text.splitlines():
        t = ln.strip()
        if len(t) < 3:
            continue
        if len(t) <= 42 and not re.search(r"[.!?:;)]", t) and not t[0].isupper():
            continue
        if NAV.match(t) or (len(t) <= 28 and t.count(" ") >= 1 and not re.search(r"[.!?:;]", t)):
            continue
        out.append(t)
    return "\n".join(out)


def _corpus(pages: list) -> str:
    parts = []
    for i, p in enumerate(pages, 1):
        parts.append(f"### {i}. {p['title']} — {p['url']}\n{_clean(p['text'])[:PER_PAGE]}")
    return "\n\n".join(parts)


def extract(corpus: str, provider: str = "", model: str = "") -> dict:
    """Один проход «страницы → JSON графа». Возвращает {data, raw, model, provider}."""
    provider = str(provider or db.setting("graph_provider") or "gigachat")
    prow = graph.llm_provider(provider)
    model = str(model or db.setting("graph_model") or prow.get("model_default") or "")
    ont = graph.ontology_lock()
    brief = graph.ontology_brief(ont)
    brief += (" Это выжимка из веб-страниц: бери только то, что прямо написано в тексте,"
              " не достраивай по памяти. До 40 сущностей и 90 связей."
              " Игнорируй обвязку сайта: меню, хлебные крошки, кнопки, футеры, рекламу,"
              " блоки «поиск по…», «войти», «подписаться», списки ссылок внизу страницы.")
    raw = graph.llm_chat(prow, model, [
        {"role": "system", "content": graph.SYSTEM},
        {"role": "user", "content": brief + "\n\nКОРПУС:\n" + corpus[:26000] +
                                            "\n\nВерни JSON графа знаний."},
    ], temperature=0.1, max_tokens=6000)
    data = graph._extract_json(raw)
    if not isinstance(data, dict) or not (data.get("entities") or data.get("relations")):
        raise RuntimeError("модель вернула не JSON графа")
    return {"data": data, "raw": raw, "provider": provider, "model": model}


LANGS = {"english", "deutsch", "español", "italiano", "português", "русский", "日本語",
         "العربية", "български", "বাংলা", "čeština", "dansk", "ελληνικά", "eesti", "فارسی",
         "suomi", "ગુજરાતી", "עברית", "हिन्दी", "hrvatski", "magyar", "indonesia", "ಕನ್ನಡ",
         "한국어", "lietuvių", "latviešu", "മലയാളം", "मराठी", "nederlands", "norsk", "polski",
         "română", "slovenčina", "slovenščina", "српски", "svenska", "kiswahili", "தமிழ்",
         "తెలుగు", "ไทย", "türkçe", "українська", "اردو", "tiếng việt", "中文", "home",
         "explore", "my manuals", "saved manuals", "links", "войти", "меню"}


def _drop_nav(data: dict) -> dict:
    """Выкидываем сущности-обвязку сайта (языковые меню, «поиск по…», кнопки)."""
    def bad(name: str) -> bool:
        n = (name or "").strip().lower()
        return (not n or n in LANGS or len(n) <= 2 or n.startswith("поиск по")
                or NAV.match(n) is not None)
    keep = [e for e in (data.get("entities") or []) if not bad(e.get("name"))]
    names = {str(e.get("name") or "").strip().lower() for e in keep}
    data["entities"] = keep
    data["relations"] = [r for r in (data.get("relations") or [])
                         if str(r.get("from") or "").strip().lower() in names
                         and str(r.get("to") or "").strip().lower() in names]
    return data


def _write_md(query: str, pages: list, data: dict, stat: dict) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    name = time.strftime("%Y%m%d-%H%M%S_") + _slug(query) + ".md"
    path = os.path.join(OUT_DIR, name)
    lines = [f"# {query}", "", f"источников: {len(pages)} · "
             f"сущностей: {stat.get('entities', 0)} · связей: {stat.get('relations', 0)}",
             "", "## источники"]
    for i, p in enumerate(pages, 1):
        lines.append(f"{i}. [{p['title'] or p['url']}]({p['url']}) — {p.get('chars', 0)} симв.")
    ents = data.get("entities") or []
    if ents:
        lines += ["", "## сущности"]
        for e in ents[:60]:
            ru = (e.get("attrs") or {}).get("ru") or ""
            lines.append(f"- **{e.get('name')}** ({e.get('kind') or 'concept'})" + (f" — {ru}" if ru else ""))
    rels = data.get("relations") or []
    if rels:
        lines += ["", "## связи"]
        for r in rels[:120]:
            lines.append(f"- {r.get('from')} — {r.get('rel')} → {r.get('to')}")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    return path


def deep(query: str, pages: int = 4, ingest: bool = True,
         provider: str = "", model: str = "") -> dict:
    """Поиск → чтение → извлечение → (по желанию) запись в граф + md-выжимка."""
    query = (query or "").strip()
    if len(query) < 3:
        return {"ok": False, "error": "слишком короткий запрос"}
    t0 = time.time()
    got = gather(query, pages)
    if not got.get("ok"):
        return {"ok": False, "query": query, "error": got.get("error") or "страницы не читаются",
                "pages": [{"title": p["title"], "url": p["url"], "chars": p.get("chars", 0),
                           "error": p.get("error", "")} for p in got.get("pages") or []],
                "seconds": round(time.time() - t0, 1)}
    good = [p for p in got["pages"] if p.get("ok") and p.get("chars", 0) > 400]
    corpus = _corpus(good)
    try:
        ex = extract(corpus, provider=provider, model=model)
    except Exception as exc:
        db.log("error", "web.deep.extract", {"query": query, "error": str(exc)[:400]})
        return {"ok": False, "query": query, "error": f"извлечение не удалось: {exc}",
                "pages": [{"title": p["title"], "url": p["url"], "chars": p.get("chars", 0)}
                          for p in got["pages"]], "seconds": round(time.time() - t0, 1)}
    data = _drop_nav(ex["data"])
    for r in data.get("relations") or []:
        try:
            r["confidence"] = min(float(r.get("confidence") or CONF), CONF)
        except (TypeError, ValueError):
            r["confidence"] = CONF

    stat, path = {"entities": len(data.get("entities") or []),
                  "relations": len(data.get("relations") or [])}, ""
    if ingest:
        host = _host(good[0]["url"]) if good else ""
        ont = graph.ontology_lock()
        res = graph.commit_extraction(data, source="web:" + (host or "search"),
                                      allowed_rels=ont.get("rels") or None)
        stat.update({"nodes": res.get("nodes", 0), "edges": res.get("edges", 0),
                     "mapped": res.get("mapped", 0)})
    path = _write_md(query, got["pages"], data, stat)
    out = {"ok": True, "query": query, "model": ex["model"], "provider": ex["provider"],
           "pages": [{"title": p["title"], "url": p["url"], "chars": p.get("chars", 0),
                      "ok": p.get("ok")} for p in got["pages"]],
           "entities": stat["entities"], "relations": stat["relations"],
           "ingested": bool(ingest), "nodes_added": stat.get("nodes", 0),
           "edges_added": stat.get("edges", 0),
           "file": path,
           "file_rel": path.replace("\\", "/"),
           "top": [e.get("name") for e in (data.get("entities") or [])[:14]],
           "usage": graph.out_usage(ex["raw"]),
           "seconds": round(time.time() - t0, 1)}
    db.log("info", "web.deep", {"query": query, "pages": len(good), "ents": out["entities"],
                                "edges": out["edges_added"], "sec": out["seconds"]})
    return out


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "gost 2.702 правила выполнения электрических схем"
    print(json.dumps(deep(q, pages=3), ensure_ascii=False, indent=1)[:4000])
