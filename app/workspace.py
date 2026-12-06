"""Рабочее пространство: дерево проекта, чтение файлов и офисных документов.

Никаких внешних зависимостей: docx/xlsx/pptx разбираются стандартным zipfile +
ElementTree, текст отдаётся как есть, бинарники (pdf/картинки) — по /api/file.
"""
from __future__ import annotations

import os
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import db

TEXT_EXT = {
    ".md", ".markdown", ".txt", ".rst", ".json", ".jsonl", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".conf", ".env", ".csv", ".tsv", ".log",
    ".xml", ".drawio", ".svg", ".html", ".htm", ".css", ".scss",
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte",
    ".sh", ".bash", ".ps1", ".bat", ".cmd", ".sql", ".go", ".rs", ".rb", ".php",
    ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".swift", ".lua",
    ".mermaid", ".mmd", ".puml", ".plantuml", ".dot", ".gv", ".tex", ".bib",
}
OFFICE_EXT = {".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt"}
MEDIA_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".ico"}

MAX_TEXT = 2 * 1024 * 1024
MAX_NODES = 4000
SKIP_NAMES = {"__pycache__", "node_modules", ".git", ".idea", ".vscode", "venv", ".venv",
              "dist", "build", ".pytest_cache"}


def _project_roots() -> list[dict]:
    """Папки проектов + общие каталоги данных. Порядок важен: первый — «текущий»."""
    out: list[dict] = []
    try:
        rows = db.q("SELECT id, name, folder FROM projects WHERE archived=0 ORDER BY sort, created_at")
    except Exception:
        rows = []
    for r in rows:
        folder = (r["folder"] or "").strip().strip('"')
        base = Path(folder) if folder else (db.DATA / "projects" / r["id"])
        out.append({"name": r["name"] or r["id"], "path": base, "kind": "project"})
    out.append({"name": "проекты", "path": db.DATA / "projects", "kind": "dir"})
    out.append({"name": "диаграммы", "path": db.DATA / "diagrams", "kind": "dir"})
    out.append({"name": "входящие", "path": db.DATA / "inbox", "kind": "dir"})
    return out


def _has_files(p: Path, depth: int = 2) -> bool:
    """Есть ли внутри хоть один файл (папки-пустышки не считаем содержимым)."""
    try:
        for child in p.iterdir():
            if child.name.startswith("."):
                continue
            if child.is_file():
                return True
            if depth > 1 and child.is_dir() and _has_files(child, depth - 1):
                return True
    except OSError:
        return False
    return False


def _clean_roots() -> list[dict]:
    seen, out = set(), []
    for r in _project_roots():
        try:
            p = Path(r["path"]).expanduser()
            if not p.exists():
                continue
            key = str(p.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            out.append({"name": r["name"], "path": str(p.resolve()), "kind": r["kind"],
                        "_full": _has_files(p) if p.is_dir() else False})
        except OSError:
            continue
    # папки с содержимым — вперёд: пустой проект не должен закрывать собой всё
    flags = [(r, r.pop("_full")) for r in out]
    return [r for r, f in flags if f] + [r for r, f in flags if not f]


def roots() -> dict:
    items = _clean_roots()
    return {"roots": items, "current": items[0]["path"] if items else ""}


def _inside(path: Path, root: Path) -> bool:
    try:
        return path == root or os.path.commonpath([str(path), str(root)]) == str(root)
    except (ValueError, OSError):
        return False


def resolve(raw: str) -> tuple[Path | None, str]:
    """Путь -> абсолютный файл внутри разрешённых корней."""
    raw = (raw or "").strip().strip('"')
    if not raw:
        return None, "путь не указан"
    cand = Path(raw).expanduser()
    if not cand.is_absolute():
        base = _clean_roots()
        if not base:
            return None, "нет доступных папок проекта"
        cand = Path(base[0]["path"]) / cand
    try:
        cand = cand.resolve()
    except OSError as exc:
        return None, str(exc)
    for r in _clean_roots():
        root = Path(r["path"])
        if _inside(cand, root) and cand.exists():
            return cand, ""
    return None, "файл вне папок проекта"


def _node(p: Path) -> dict:
    ext = p.suffix.lower()
    try:
        st = p.stat()
    except OSError:
        st = None
    kind = "dir" if p.is_dir() else "file"
    node = {"name": p.name, "path": str(p), "type": kind, "ext": ext,
            "size": int(st.st_size) if st else 0,
            "mtime": int(st.st_mtime) if st else 0}
    if kind == "file":
        node["kind"] = ("text" if ext in TEXT_EXT else
                        "office" if ext in OFFICE_EXT else
                        "media" if ext in MEDIA_EXT else "other")
    return node


def _walk(p: Path, depth: int, budget: list[int]) -> list[dict]:
    if budget[0] <= 0:
        return []
    out: list[dict] = []
    try:
        children = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
    except OSError:
        return []
    for child in children:
        if budget[0] <= 0:
            break
        if child.name.startswith((".", "$")) or child.name in SKIP_NAMES:
            continue
        # служебные вложения стика (f_<hash>) — это не файлы проекта
        if re.match(r"^f_[0-9a-f]{12,}", child.name):
            continue
        budget[0] -= 1
        node = _node(child)
        if node["type"] == "dir":
            if depth > 1:
                node["children"] = _walk(child, depth - 1, budget)
            node["has_children"] = True
        out.append(node)
    return out


def tree(raw: str = "", depth: int = 3) -> dict:
    depth = max(1, min(int(depth or 3), 6))
    roots_info = roots()
    if not (raw or "").strip():
        base = Path(roots_info["current"]) if roots_info["current"] else None
    else:
        base, err = resolve(raw)
        if base is None:
            return {"ok": False, "error": err, **roots_info}
    if base is None:
        return {"ok": False, "error": "нет папок проекта", **roots_info}
    budget = [MAX_NODES]
    if base.is_file():
        base = base.parent
    return {"ok": True, "path": str(base), "name": base.name,
            "children": _walk(base, depth, budget), **roots_info,
            "truncated": budget[0] <= 0}


def read_text(raw: str) -> dict:
    p, err = resolve(raw)
    if p is None:
        return {"ok": False, "error": err}
    if p.is_dir():
        return {"ok": False, "error": "это папка"}
    ext = p.suffix.lower()
    if ext not in TEXT_EXT:
        return {"ok": False, "error": "не текстовый формат", "ext": ext}
    size = p.stat().st_size
    if size > MAX_TEXT:
        return {"ok": False, "error": "файл больше 2 МБ", "size": size}
    data = p.read_bytes()
    text = data.decode("utf-8", "replace")
    return {"ok": True, "path": str(p), "name": p.name, "ext": ext, "size": size,
            "lang": _lang(ext), "text": text}


def _lang(ext: str) -> str:
    return {
        ".py": "python", ".js": "js", ".mjs": "js", ".cjs": "js", ".ts": "ts", ".tsx": "tsx",
        ".jsx": "jsx", ".json": "json", ".jsonl": "json", ".md": "md", ".markdown": "md",
        ".xml": "xml", ".drawio": "xml", ".svg": "xml", ".html": "html", ".htm": "html",
        ".css": "css", ".scss": "css", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml",
        ".sql": "sql", ".sh": "sh", ".bash": "sh", ".ps1": "ps1", ".bat": "bat",
        ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cs": "cs", ".go": "go",
        ".rs": "rs", ".rb": "rb", ".php": "php", ".java": "java", ".mermaid": "mermaid",
        ".mmd": "mermaid", ".puml": "plantuml", ".plantuml": "plantuml",
    }.get(ext, "text")


# ---------- офис без зависимостей ----------

def _ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _docx(z: zipfile.ZipFile) -> dict:
    xml = z.read("word/document.xml")
    root = ET.fromstring(xml)
    blocks: list[dict] = []
    body = None
    for el in root.iter():
        if _ns(el.tag) == "body":
            body = el
            break
    for el in list(body if body is not None else root):
        name = _ns(el.tag)
        if name == "p":
            txt = "".join(t.text or "" for t in el.iter() if _ns(t.tag) == "t")
            blocks.append({"type": "p", "text": txt})
        elif name == "tbl":
            rows = []
            for tr in (tr for tr in el if _ns(tr.tag) == "tr"):
                cells = []
                for tc in (tc for tc in tr if _ns(tc.tag) == "tc"):
                    cells.append("".join(t.text or "" for t in tc.iter() if _ns(t.tag) == "t").strip())
                rows.append(cells)
            blocks.append({"type": "table", "rows": rows})
    if not blocks:
        txt = "\n".join(t.text or "" for t in root.iter() if _ns(t.tag) == "t")
        blocks = [{"type": "p", "text": txt}]
    return {"kind": "docx", "blocks": blocks}


def _xlsx(z: zipfile.ZipFile) -> dict:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root:
            shared.append("".join(t.text or "" for t in si.iter() if _ns(t.tag) == "t"))
    sheets = []
    names = [n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)]
    for idx, name in enumerate(sorted(names), 1):
        root = ET.fromstring(z.read(name))
        rows = []
        for row in root.iter():
            if _ns(row.tag) != "row":
                continue
            cells: dict[int, str] = {}
            for c in row:
                if _ns(c.tag) != "c":
                    continue
                ref = c.get("r") or ""
                col = 0
                for ch in ref:
                    if ch.isalpha():
                        col = col * 26 + (ord(ch.upper()) - 64)
                col = max(0, col - 1)
                t = c.get("t")
                v = None
                for child in c:
                    if _ns(child.tag) in ("v", "t"):
                        v = child.text or ""
                        break
                if v is None:
                    continue
                if t == "s":
                    try:
                        v = shared[int(v)]
                    except (ValueError, IndexError):
                        pass
                cells[col] = v
            if cells:
                width = max(cells) + 1
                rows.append([cells.get(i, "") for i in range(width)])
        sheets.append({"name": "Лист %d" % idx, "rows": rows})
    return {"kind": "xlsx", "sheets": sheets}


def _pptx(z: zipfile.ZipFile) -> dict:
    slides = []
    names = [n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)]
    for idx, name in enumerate(sorted(names, key=lambda s: int(re.findall(r"\d+", s)[-1])), 1):
        root = ET.fromstring(z.read(name))
        texts = [t.text for t in root.iter() if _ns(t.tag) == "t" and (t.text or "").strip()]
        slides.append({"n": idx, "texts": texts})
    return {"kind": "pptx", "slides": slides}


def read_office(raw: str) -> dict:
    p, err = resolve(raw)
    if p is None:
        return {"ok": False, "error": err}
    ext = p.suffix.lower()
    if ext not in OFFICE_EXT:
        return {"ok": False, "error": "не офисный формат", "ext": ext}
    if ext in (".doc", ".xls", ".ppt"):
        return {"ok": False, "error": "старый формат .%s — пересохраните в .%sx" % (ext[1:], ext[1:])}
    if p.stat().st_size > 40 * 1024 * 1024:
        return {"ok": False, "error": "файл больше 40 МБ"}
    try:
        with zipfile.ZipFile(p) as z:
            if ext == ".docx":
                data = _docx(z)
            elif ext == ".xlsx":
                data = _xlsx(z)
            else:
                data = _pptx(z)
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        return {"ok": False, "error": "не удалось прочитать: %s" % exc}
    return {"ok": True, "path": str(p), "name": p.name, "size": p.stat().st_size, **data}


def read_drawio(raw: str) -> dict:
    """Отдаём XML как текст + сами страницы, чтобы фронт нарисовал без draw.io."""
    res = read_text(raw)
    if not res.get("ok"):
        return res
    return res
