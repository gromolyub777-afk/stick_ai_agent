#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LocalMCP — локальный сервер гибридного поиска для стика.

Один файл, без обязательных зависимостей: keyword-поиск (BM25) + семантические
векторы (собственный hashing-эмбеддер, либо sentence-transformers/ollama, если
они установлены) + бесплатный веб без ключей (DuckDuckGo HTML, Wikipedia API).

    python LocalMCP.py serve                  # HTTP + MCP на 127.0.0.1:8766
    python LocalMCP.py index                  # перестроить индекс
    python LocalMCP.py search "гибридный поиск"
    python LocalMCP.py stdio                  # MCP по stdin/stdout

HTTP:
    GET  /search?q=...&k=8&sources=all|local|web   JSON
    GET  /health                                   JSON
    GET  /stats                                    JSON
    POST /index          {"paths": ["..."]}        переиндексация
    POST /mcp            JSON-RPC 2.0 (initialize, tools/list, tools/call)

Конфигурация — config.json рядом с файлом (или --config). Офлайн: --offline
либо web.offline=true / web.enabled=false.
"""
from __future__ import annotations

import argparse
import fnmatch
import gzip
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable

VERSION = "1.0.0"
MCP_PROTOCOL = "2024-11-05"
HERE = Path(__file__).resolve().parent

# --------------------------------------------------------------------------
# Конфигурация
# --------------------------------------------------------------------------

DEFAULT_CONFIG: dict[str, Any] = {
    "server": {"host": "127.0.0.1", "port": 8766},
    "index": {
        "roots": ["../.."],
        "extensions": [".md", ".txt", ".py", ".rst", ".toml", ".yaml", ".yml", ".cfg"],
        "exclude_dirs": [".git", ".hg", "venv", ".venv", "node_modules", "__pycache__",
                         "data", "runtime", "releases", "screenshots", "dist", "build"],
        "exclude_globs": ["*.min.js", "*.min.css", "package-lock.json"],
        "max_file_bytes": 1_048_576,
        "chunk_chars": 900,
        "chunk_overlap": 160,
        "data_dir": "data",
    },
    "embeddings": {"backend": "auto", "dim": 512,
                   "model": "intfloat/multilingual-e5-small",
                   "ollama_url": "http://127.0.0.1:11434", "ollama_model": "nomic-embed-text"},
    "search": {"semantic_weight": 0.7, "keyword_weight": 0.3, "top_k": 8, "min_score": 0.0,
               "min_semantic": 0.05},
    "web": {"enabled": True, "offline": False,
            "engines": ["wikipedia", "bing", "duckduckgo"],
            "timeout": 6, "max_results": 5, "wikipedia_langs": ["ru", "en"],
            "cache_ttl": 600, "ddg_region": "",
            # Поисковики банят «честные» UA ботов, Википедия — наоборот, требует
            # контакт в UA и отвечает 429 на браузерный. Поэтому два разных UA.
            "user_agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/131.0 Safari/537.36"),
            "wiki_user_agent": f"LocalMCP/{VERSION} (+https://github.com/stick; local search)"},
}

_PATH_KEYS = {("index", "roots"), ("index", "data_dir")}


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, val in (extra or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], val)
        else:
            out[key] = val
    return out


class Config:
    """Обёртка над словарём: cfg["web"]["timeout"], cfg.get(("web", "timeout"))."""

    def __init__(self, data: dict, base_dir: Path):
        self.data = _merge(DEFAULT_CONFIG, data)
        self.base_dir = base_dir
        self._apply_env()

    def _apply_env(self) -> None:
        if os.environ.get("LOCALMCP_OFFLINE"):
            self.data["web"]["offline"] = True
        if os.environ.get("LOCALMCP_PORT"):
            try:
                self.data["server"]["port"] = int(os.environ["LOCALMCP_PORT"])
            except ValueError:
                pass

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, path: tuple[str, str], default: Any = None) -> Any:
        node: Any = self.data
        for part in path:
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def paths(self) -> list[Path]:
        out = []
        for raw in self.data["index"]["roots"]:
            p = Path(os.path.expandvars(str(raw)))
            if not p.is_absolute():
                p = (self.base_dir / p)
            out.append(p.resolve())
        return out

    def data_dir(self) -> Path:
        p = Path(os.path.expandvars(str(self.data["index"]["data_dir"])))
        if not p.is_absolute():
            p = self.base_dir / p
        p.mkdir(parents=True, exist_ok=True)
        return p.resolve()

    @property
    def offline(self) -> bool:
        return bool(self.data["web"].get("offline")) or not self.data["web"].get("enabled", True)


def load_config(path: Path | None = None) -> Config:
    cfg_path = Path(path) if path else HERE / "config.json"
    raw: dict = {}
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"config: {cfg_path}: {exc}", file=sys.stderr)
    return Config(raw, cfg_path.resolve().parent)


# --------------------------------------------------------------------------
# Токенизация, стемминг, BM25
# --------------------------------------------------------------------------

WORD_RE = re.compile(r"[a-zа-яё0-9]{2,}", re.IGNORECASE)
_STOP = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то", "все", "она",
    "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за", "бы", "по", "только", "ее",
    "мне", "было", "вот", "от", "меня", "еще", "нет", "о", "из", "ему", "теперь", "когда",
    "даже", "ну", "вдруг", "ли", "если", "уже", "или", "ни", "быть", "был", "него", "до",
    "вас", "нибудь", "опять", "уж", "вам", "ведь", "там", "потом", "себя", "ничего", "ей",
    "может", "они", "тут", "где", "есть", "надо", "ней", "для", "мы", "тебя", "их", "чем",
    "была", "сам", "чтоб", "без", "будто", "чего", "раз", "тоже", "себе", "под", "будет",
    "ж", "тогда", "кто", "этот", "того", "потому", "этого", "какой", "совсем", "ним",
    "здесь", "этом", "один", "почти", "мой", "тем", "чтобы", "нее", "сейчас", "были",
    "куда", "зачем", "всех", "никогда", "можно", "при", "наконец", "два", "об", "другой",
    "хоть", "после", "над", "больше", "тот", "через", "эти", "нас", "про", "всего", "них",
    "какая", "много", "разве", "три", "эту", "моя", "впрочем", "хорошо", "свою", "этой",
    "перед", "иногда", "лучше", "чуть", "том", "нельзя", "такой", "им", "более", "всегда",
    "конечно", "всю", "между",
    "the", "of", "and", "to", "in", "a", "is", "that", "for", "on", "with", "as", "by",
    "at", "from", "it", "an", "be", "are", "this", "was", "or", "which", "but", "not",
}
_SUFFIXES_RU = ("иями", "ями", "ами", "ов", "ев", "ий", "ый", "ая", "ое", "ые", "их", "ых",
                "ом", "ем", "ах", "ях", "ую", "юю", "ия", "ие", "ой", "ей", "ую", "ся", "сь")
_SUFFIXES_EN = ("ing", "edly", "ed", "es", "s")


def stem(word: str) -> str:
    w = word.lower()
    for suf in _SUFFIXES_RU:
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    for suf in _SUFFIXES_EN:
        if len(w) > len(suf) + 2 and w.endswith(suf):
            if suf == "s" and w.endswith(("ss", "us", "is")):
                return w
            return w[: -len(suf)]
    return w


def tokenize(text: str) -> list[str]:
    return [stem(m.group(0)) for m in WORD_RE.finditer(text or "") if m.group(0).lower() not in _STOP]


class Bm25:
    """Классический BM25 (k1=1.5, b=0.75) поверх списка токенов документов."""

    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.n = len(docs)
        self.lens = [len(d) for d in docs]
        self.avgdl = (sum(self.lens) / self.n) if self.n else 0.0
        self.tf: list[Counter] = [Counter(d) for d in docs]
        self.df: Counter = Counter()
        for counter in self.tf:
            self.df.update(counter.keys())

    def idf(self, term: str) -> float:
        df = self.df.get(term, 0)
        return math.log(1.0 + (self.n - df + 0.5) / (df + 0.5))

    def scores(self, query: str) -> list[float]:
        terms = tokenize(query)
        if not terms or not self.n:
            return [0.0] * self.n
        out = [0.0] * self.n
        for term in set(terms):
            idf = self.idf(term)
            for i, counter in enumerate(self.tf):
                freq = counter.get(term)
                if not freq:
                    continue
                dl = self.lens[i] or 1
                denom = freq + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1))
                out[i] += idf * freq * (self.k1 + 1) / denom
        return out


# --------------------------------------------------------------------------
# Эмбеддинги: hashing (по умолчанию), sentence-transformers, ollama
# --------------------------------------------------------------------------

class HashingEmbedder:
    """Детерминированный офлайн-эмбеддер: слова + символьные триграммы.

    Не нейросеть, но даёт устойчивый «семантический» сигнал по словоформам и
    опечаткам. Служит заглушкой, пока не подключён настоящий энкодер.
    """

    name = "hashing"

    def __init__(self, dim: int = 512):
        self.dim = int(dim)
        self._salt = b"localmcp-v1"

    def _hash(self, token: str) -> int:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8, salt=self._salt).digest()
        return int.from_bytes(digest, "big")

    def encode(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        tokens = tokenize(text)
        if not tokens:
            return vec
        for token, count in Counter(tokens).items():
            h = self._hash(token)
            vec[h % self.dim] += (1.0 if (h >> 63) & 1 else -1.0) * (1.0 + math.log(count))
        for token in tokens:
            padded = f"#{token}#"
            for i in range(len(padded) - 2):
                gram = padded[i:i + 3]
                h = self._hash("3:" + gram)
                vec[h % self.dim] += 0.35 * (1.0 if (h >> 63) & 1 else -1.0)
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def encode_batch(self, texts: Iterable[str]) -> list[list[float]]:
        return [self.encode(t) for t in texts]


class SentenceTransformerEmbedder:  # pragma: no cover - зависит от внешнего пакета
    """Заглушка под настоящие эмбеддинги: работает, если пакет установлен."""

    name = "sentence-transformers"

    def __init__(self, model: str):
        from sentence_transformers import SentenceTransformer  # noqa: WPS433
        self._model = SentenceTransformer(model)
        self.dim = int(self._model.get_sentence_embedding_dimension())

    def encode(self, text: str) -> list[float]:
        return [float(x) for x in self._model.encode(text, normalize_embeddings=True)]

    def encode_batch(self, texts: Iterable[str]) -> list[list[float]]:
        return [[float(x) for x in row] for row in
                self._model.encode(list(texts), normalize_embeddings=True, batch_size=32)]


class OllamaEmbedder:  # pragma: no cover - требует локального ollama
    """Заглушка под ollama: POST /api/embeddings, без облака и ключей."""

    name = "ollama"

    def __init__(self, url: str, model: str):
        self.url, self.model, self.dim = url.rstrip("/"), model, 768

    def encode(self, text: str) -> list[float]:
        payload = json.dumps({"model": self.model, "prompt": text}).encode("utf-8")
        req = urllib.request.Request(self.url + "/api/embeddings", data=payload,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            vec = [float(x) for x in json.loads(resp.read().decode("utf-8"))["embedding"]]
        self.dim = len(vec)
        return vec

    def encode_batch(self, texts: Iterable[str]) -> list[list[float]]:
        return [self.encode(t) for t in texts]


def build_embedder(cfg: Config):
    backend = str(cfg.get(("embeddings", "backend"), "auto")).lower()
    dim = int(cfg.get(("embeddings", "dim"), 512))
    if backend in ("auto", "sentence-transformers", "st"):
        try:
            emb = SentenceTransformerEmbedder(cfg.get(("embeddings", "model")))
            print(f"embeddings: {emb.name} dim={emb.dim}", file=sys.stderr)
            return emb
        except Exception:
            if backend != "auto":
                print("embeddings: sentence-transformers недоступен, беру hashing",
                      file=sys.stderr)
    if backend == "ollama":
        try:
            emb = OllamaEmbedder(cfg.get(("embeddings", "ollama_url")),
                                 cfg.get(("embeddings", "ollama_model")))
            emb.dim = len(emb.encode("ping"))
            print(f"embeddings: {emb.name} dim={emb.dim}", file=sys.stderr)
            return emb
        except Exception as exc:
            print(f"embeddings: ollama недоступен ({exc}), беру hashing", file=sys.stderr)
    return HashingEmbedder(dim)


# --------------------------------------------------------------------------
# Векторный индекс: FAISS, если установлен, иначе чистый Python
# --------------------------------------------------------------------------

class PureVectorBackend:
    name = "pure"

    def __init__(self, vectors: list[list[float]]):
        self.vectors = vectors
        self.dim = len(vectors[0]) if vectors else 0

    def search(self, query: list[float], k: int) -> list[tuple[int, float]]:
        out = []
        for i, vec in enumerate(self.vectors):
            if len(vec) != len(query):
                continue
            out.append((i, sum(a * b for a, b in zip(query, vec))))
        out.sort(key=lambda item: item[1], reverse=True)
        return out[:k]


class FaissVectorBackend:  # pragma: no cover - зависит от faiss
    name = "faiss"

    def __init__(self, vectors: list[list[float]]):
        import faiss  # noqa: WPS433
        import numpy as np  # noqa: WPS433
        matrix = np.asarray(vectors, dtype="float32")
        self.index = faiss.IndexFlatIP(matrix.shape[1])
        faiss.normalize_L2(matrix)
        self.index.add(matrix)
        self.dim = int(matrix.shape[1])

    def search(self, query: list[float], k: int) -> list[tuple[int, float]]:
        import numpy as np  # noqa: WPS433
        vec = np.asarray([query], dtype="float32")
        norm = np.linalg.norm(vec) or 1.0
        vec = vec / norm
        scores, ids = self.index.search(vec, min(k, self.index.ntotal))
        return [(int(i), float(s)) for i, s in zip(ids[0], scores[0]) if i >= 0]


def build_vector_backend(vectors: list[list[float]]):
    if not vectors:
        return PureVectorBackend([])
    try:
        return FaissVectorBackend(vectors)
    except Exception:
        return PureVectorBackend(vectors)


# --------------------------------------------------------------------------
# Чанки и документы
# --------------------------------------------------------------------------

@dataclass
class Chunk:
    id: int
    path: str
    title: str
    text: str
    start: int = 0

    def to_dict(self) -> dict:
        return {"id": self.id, "path": self.path, "title": self.title,
                "text": self.text, "start": self.start}


def _hard_split(para: str, limit: int) -> list[str]:
    """Режет абзац длиннее limit по предложениям, затем по словам."""
    if len(para) <= limit:
        return [para]
    pieces, cur = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+", para):
        while len(sentence) > limit:
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(sentence[:limit])
            sentence = sentence[limit:]
        if cur and len(cur) + 1 + len(sentence) > limit:
            pieces.append(cur)
            cur = sentence
        else:
            cur = (cur + " " + sentence) if cur else sentence
    if cur:
        pieces.append(cur)
    return pieces


def split_chunks(text: str, limit: int, overlap: int) -> list[tuple[str, int]]:
    """Режет текст по абзацам, склеивая до limit символов, с перекрытием.

    Возвращает (кусок, смещение начала в исходном тексте). Каждый кусок
    не длиннее limit + overlap + 2 символа.
    """
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [(text, 0)]
    paras: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if para:
            paras.extend(_hard_split(para, limit))
    out: list[tuple[str, int]] = []
    buf, buf_start, pos = "", 0, 0
    for para in paras:
        if buf and len(buf) + 2 + len(para) > limit:
            out.append((buf, buf_start))
            tail = buf[-overlap:] if overlap > 0 else ""
            buf_start = max(0, pos - len(tail))
            buf = (tail.rstrip() + "\n\n" + para) if tail.strip() else para
        else:
            if not buf:
                buf_start = pos
            buf = (buf + "\n\n" + para) if buf else para
        pos += len(para) + 2
    if buf.strip():
        out.append((buf, buf_start))
    return out


def collect_files(roots: list[Path], cfg: Config) -> list[Path]:
    index_cfg = cfg["index"]
    exts = {e.lower() for e in index_cfg["extensions"]}
    skip_dirs = {d.lower() for d in index_cfg["exclude_dirs"]}
    skip_globs = [g.lower() for g in index_cfg.get("exclude_globs") or []]
    max_bytes = int(index_cfg["max_file_bytes"])
    files: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        if not root.exists():
            print(f"index: корень не найден: {root}", file=sys.stderr)
            continue
        if root.is_file():
            candidates = [root]
        else:
            candidates = sorted(root.rglob("*"))
        for path in candidates:
            try:
                if not path.is_file():
                    continue
                if path.suffix.lower() not in exts:
                    continue
                if any(part.lower() in skip_dirs for part in path.parts):
                    continue
                name = path.name.lower()
                if any(_glob_match(name, g) for g in skip_globs):
                    continue
                size = path.stat().st_size
                if size == 0 or size > max_bytes:
                    continue
                key = str(path.resolve()).lower()
                if key in seen:
                    continue
                seen.add(key)
                files.append(path)
            except OSError:
                continue
    return files


def _glob_match(name: str, pattern: str) -> bool:
    import fnmatch
    return fnmatch.fnmatch(name, pattern)


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8", "utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def make_snippet(text: str, query: str, width: int = 220) -> str:
    flat = " ".join(text.split())
    terms = tokenize(query)
    if not terms:
        return flat[:width] + ("…" if len(flat) > width else "")
    low = flat.lower()
    best = -1
    for term in terms:
        pos = low.find(term[:6])
        if pos >= 0 and (best < 0 or pos < best):
            best = pos
    if best < 0:
        return flat[:width] + ("…" if len(flat) > width else "")
    start = max(0, best - width // 3)
    piece = flat[start:start + width]
    return ("…" if start else "") + piece + ("…" if start + width < len(flat) else "")


# --------------------------------------------------------------------------
# Веб-поиск без ключей
# --------------------------------------------------------------------------

def _http_get(url: str, timeout: float, ua: str) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": ua, "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8", "Accept-Encoding": "identity",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data


class _DuckParser(HTMLParser):
    """Разбор html.duckduckgo.com: ссылка result__a + сниппет result__snippet."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []
        self._cur: dict | None = None
        self._mode: str | None = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        cls = attrs.get("class") or ""
        if tag == "a" and "result__a" in cls:
            self._finish()
            self._cur = {"title": "", "url": _clean_ddg_url(attrs.get("href") or ""),
                         "snippet": ""}
            self._mode = "title"
        elif self._cur is not None and "result__snippet" in cls:
            self._mode = "snippet"

    def handle_endtag(self, tag):
        if self._mode and tag in ("a", "div", "span"):
            self._mode = None

    def handle_data(self, data):
        if not self._cur or not self._mode:
            return
        self._cur[self._mode] += data

    def _finish(self):
        if self._cur and self._cur["title"].strip() and self._cur["url"]:
            self.items.append({
                "title": " ".join(self._cur["title"].split()),
                "url": self._cur["url"],
                "snippet": " ".join(self._cur["snippet"].split()),
            })
        self._cur, self._mode = None, None

    def close(self):
        super().close()
        self._finish()


def _clean_ddg_url(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    if "duckduckgo.com/l/" in href:
        query = urllib.parse.urlparse(href).query
        target = urllib.parse.parse_qs(query).get("uddg")
        if target:
            return urllib.parse.unquote(target[0])
    return href


def search_duckduckgo(query: str, limit: int, timeout: float, ua: str,
                      region: str = "") -> list[dict]:
    params = {"q": query}
    if region:
        params["kl"] = region
    url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode(params)
    body = _http_get(url, timeout, ua).decode("utf-8", errors="replace")
    if "challenge" in body or "result__a" not in body:
        raise RuntimeError("DuckDuckGo просит капчу (запросы с этого IP ограничены)")
    parser = _DuckParser()
    parser.feed(body)
    parser.close()
    return parser.items[:limit]


class _BingParser(HTMLParser):
    """Разбор bing.com: блок li.b_algo с h2>a (заголовок) и p (сниппет)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []
        self._cur: dict | None = None
        self._title = False
        self._snippet = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        cls = attrs.get("class") or ""
        if tag == "li" and "b_algo" in cls:
            self._finish()
            self._cur = {"title": "", "url": "", "snippet": ""}
            return
        if self._cur is None:
            return
        if tag == "h2":
            self._title = True
        elif tag == "a" and self._title and not self._cur["url"]:
            self._cur["url"] = _clean_bing_url(attrs.get("href") or "")
        elif tag == "p" and self._cur["title"] and not self._cur["snippet"]:
            self._snippet = True

    def handle_endtag(self, tag):
        if tag == "h2":
            self._title = False
        elif tag == "p":
            self._snippet = False
        elif tag == "li" and self._cur is not None:
            self._finish()

    def handle_data(self, data):
        if self._cur is None:
            return
        if self._title:
            self._cur["title"] += data
        elif self._snippet:
            self._cur["snippet"] += data

    def _finish(self):
        if self._cur:
            item = self._cur
            if item["title"].strip() and item["url"].startswith("http"):
                self.items.append({"title": " ".join(item["title"].split()),
                                   "url": item["url"],
                                   "snippet": " ".join(item["snippet"].split())})
        self._cur, self._title, self._snippet = None, False, False

    def close(self):
        super().close()
        self._finish()


def _clean_bing_url(href: str) -> str:
    """Bing заворачивает ссылки в /ck/a?...&u=a1<base64url>."""
    if "bing.com/ck/a" not in href:
        return href
    query = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
    raw = (query.get("u") or [""])[0]
    if raw.startswith("a1"):
        raw = raw[2:]
        raw += "=" * (-len(raw) % 4)
        try:
            return base64url_decode(raw)
        except Exception:
            return href
    return href


def base64url_decode(value: str) -> str:
    import base64
    data = base64.urlsafe_b64decode(value.encode("ascii"))
    return data.decode("utf-8", errors="replace")


def search_bing(query: str, limit: int, timeout: float, ua: str) -> list[dict]:
    url = "https://www.bing.com/search?" + urllib.parse.urlencode(
        {"q": query, "setlang": "ru", "count": max(10, limit)})
    body = _http_get(url, timeout, ua).decode("utf-8", errors="replace")
    if "b_algo" not in body:
        raise RuntimeError("Bing не отдал результаты (страница-заглушка)")
    parser = _BingParser()
    parser.feed(body)
    parser.close()
    return parser.items[:limit]


def search_searx(query: str, limit: int, timeout: float, ua: str, base: str) -> list[dict]:
    """Свой SearXNG (метапоиск: Google/Bing/DDG) — без ключей, JSON или HTML."""
    base = base.rstrip("/")
    url = base + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
    try:
        doc = json.loads(_http_get(url, timeout, ua).decode("utf-8", errors="replace"))
        rows = doc.get("results") or []
        return [{"title": r.get("title", ""), "url": r.get("url", ""),
                 "snippet": r.get("content", "")} for r in rows[:limit]]
    except Exception:
        pass
    url = base + "/search?" + urllib.parse.urlencode({"q": query})
    body = _http_get(url, timeout, ua).decode("utf-8", errors="replace")
    parser = _SearxParser()
    parser.feed(body)
    parser.close()
    if not parser.items:
        raise RuntimeError("SearXNG не отдал результатов (нет JSON и пустая HTML-выдача)")
    return parser.items[:limit]


class _SearxParser(HTMLParser):
    """HTML-выдача SearXNG: article.result → h3 > a + p.content."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict] = []
        self._cur: dict | None = None
        self._mode: str | None = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        cls = attrs.get("class") or ""
        if tag == "article" and "result" in cls.split():
            self._finish()
            self._cur = {"title": "", "url": "", "snippet": ""}
            self._depth = 1
            return
        if self._cur is None:
            return
        if tag == "article":
            self._depth += 1
        elif tag == "h3":
            self._mode = "title"
        elif tag == "a" and self._mode == "title" and not self._cur["url"]:
            self._cur["url"] = attrs.get("href") or ""
        elif tag == "p" and "content" in cls:
            self._mode = "snippet"

    def handle_endtag(self, tag):
        if self._cur is None:
            return
        if tag in ("h3", "p"):
            self._mode = None
        elif tag == "article":
            self._depth -= 1
            if self._depth <= 0:
                self._finish()

    def handle_data(self, data):
        if not self._cur or not self._mode:
            return
        self._cur[self._mode] += data

    def _finish(self):
        if self._cur and self._cur["title"].strip() and self._cur["url"].startswith("http"):
            self.items.append({"title": " ".join(self._cur["title"].split()),
                               "url": self._cur["url"],
                               "snippet": " ".join(self._cur["snippet"].split())})
        self._cur, self._mode, self._depth = None, None, 0

    def close(self):
        super().close()
        self._finish()


def search_wikipedia(query: str, limit: int, timeout: float, ua: str,
                     langs: list[str]) -> list[dict]:
    out: list[dict] = []
    for lang in langs:
        try:
            params = {
                "action": "query", "format": "json", "utf8": 1, "generator": "search",
                "gsrsearch": query, "gsrlimit": limit, "prop": "extracts|info",
                "inprop": "url", "exintro": 1, "explaintext": 1, "redirects": 1,
            }
            url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params)
            doc = json.loads(_http_get(url, timeout, ua).decode("utf-8", errors="replace"))
            pages = list(((doc.get("query") or {}).get("pages") or {}).values())
            pages.sort(key=lambda p: p.get("index", 99))
            for page in pages:
                extract = " ".join((page.get("extract") or "").split())
                if not extract:
                    continue
                out.append({"title": page.get("title", ""),
                            "url": page.get("fullurl") or f"https://{lang}.wikipedia.org/",
                            "snippet": extract[:400],
                            "engine": "wikipedia", "lang": lang})
        except Exception as exc:
            print(f"web: wikipedia[{lang}]: {exc}", file=sys.stderr)
        if len(out) >= limit:
            break
    return out[:limit]


# --------------------------------------------------------------------------
# Гибридный индекс
# --------------------------------------------------------------------------

class LocalIndex:
    """Хранит чанки, BM25 и векторы; ищет локально и в вебе, сливает по весам."""

    def __init__(self, cfg: Config, embedder=None):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.embedder = embedder or build_embedder(cfg)
        self.chunks: list[Chunk] = []
        self.vectors: list[list[float]] = []
        self.backend = PureVectorBackend([])
        self.bm25 = Bm25([])
        self.built_at: float | None = None
        self.files: list[str] = []
        self._web_cache: dict[tuple, tuple[float, list[dict]]] = {}
        self._web_errors: list[str] = []
        self._data = cfg.data_dir()
        self._index_path = self._data / "index.json"
        self._vectors_path = self._data / "vectors.json"
        self.load()

    # --- персистентность -------------------------------------------------
    def load(self) -> None:
        if not self._index_path.exists():
            return
        try:
            doc = json.loads(self._index_path.read_text(encoding="utf-8"))
            chunks = [Chunk(**item) for item in doc.get("chunks", [])]
            vectors = []
            if self._vectors_path.exists():
                vectors = json.loads(self._vectors_path.read_text(encoding="utf-8")).get("vectors", [])
            if len(vectors) != len(chunks):
                vectors = [self.embedder.encode(c.title + "\n" + c.text) for c in chunks]
            with self.lock:
                self.chunks, self.vectors = chunks, vectors
                self.files = doc.get("files", [])
                self.built_at = doc.get("built_at")
                self.backend = build_vector_backend(self.vectors)
                self.bm25 = Bm25([tokenize(c.title + " " + c.text) for c in self.chunks])
        except Exception as exc:
            print(f"index: не прочитался ({exc}), начинаю с пустого", file=sys.stderr)

    def save(self) -> None:
        doc = {"version": 1, "built_at": self.built_at, "files": self.files,
               "embedder": self.embedder.name, "dim": self.embedder.dim,
               "chunks": [c.to_dict() for c in self.chunks]}
        tmp = self._index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._index_path)
        vec_tmp = self._vectors_path.with_suffix(".tmp")
        vec_tmp.write_text(json.dumps({"dim": self.embedder.dim,
                                       "vectors": [[round(v, 4) for v in vec]
                                                   for vec in self.vectors]}),
                           encoding="utf-8")
        vec_tmp.replace(self._vectors_path)

    # --- индексация ------------------------------------------------------
    def reindex(self, roots: list[Path] | None = None) -> dict:
        t0 = time.perf_counter()
        roots = roots or self.cfg.paths()
        files = collect_files(roots, self.cfg)
        chunks: list[Chunk] = []
        limit = int(self.cfg.get(("index", "chunk_chars"), 900))
        overlap = int(self.cfg.get(("index", "chunk_overlap"), 160))
        for path in files:
            try:
                text = read_text(path)
            except OSError as exc:
                print(f"index: {path}: {exc}", file=sys.stderr)
                continue
            title = path.name
            for piece, start in split_chunks(text, limit, overlap):
                chunks.append(Chunk(id=len(chunks), path=str(path), title=title,
                                    text=piece, start=start))
        vectors = self.embedder.encode_batch([c.title + "\n" + c.text for c in chunks])
        with self.lock:
            self.chunks, self.vectors, self.files = chunks, vectors, [str(p) for p in files]
            self.built_at = time.time()
            self.backend = build_vector_backend(vectors)
            self.bm25 = Bm25([tokenize(c.title + " " + c.text) for c in chunks])
            self.save()
        return {"files": len(files), "chunks": len(chunks),
                "dim": self.embedder.dim, "embedder": self.embedder.name,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}

    # --- локальный поиск -------------------------------------------------
    def _local(self, query: str, k: int) -> list[dict]:
        with self.lock:
            if not self.chunks:
                return []
            qvec = self.embedder.encode(query)
            sem_hits = dict(self.backend.search(qvec, max(k * 6, 24)))
            kw_scores = self.bm25.scores(query)
        sem_w = float(self.cfg.get(("search", "semantic_weight"), 0.7))
        kw_w = float(self.cfg.get(("search", "keyword_weight"), 0.3))
        min_sem = float(self.cfg.get(("search", "min_semantic"), 0.05))

        # Обе оценки приводим к 0…1 в пределах выдачи: косинус и BM25 имеют
        # разный масштаб, иначе веса 0.7/0.3 не значат то, что написано.
        max_sem = max((s for s in sem_hits.values() if s >= min_sem), default=0.0) or 1.0
        max_kw = max(kw_scores, default=0.0) or 1.0
        results: list[dict] = []
        seen_paths: set[str] = set()
        candidates = sorted(set(sem_hits) | {i for i, s in enumerate(kw_scores) if s > 0})
        for idx in candidates:
            sem = sem_hits.get(idx, 0.0)
            kw = kw_scores[idx] if idx < len(kw_scores) else 0.0
            if sem < min_sem and kw <= 0:
                continue
            sem_n = max(0.0, min(1.0, sem / max_sem))
            kw_n = max(0.0, kw) / max_kw
            score = sem_w * sem_n + kw_w * kw_n
            chunk = self.chunks[idx]
            if chunk.path in seen_paths:
                continue
            seen_paths.add(chunk.path)
            results.append({
                "source": "local", "kind": "hybrid",
                "path": chunk.path, "title": chunk.title,
                "url": Path(chunk.path).as_uri(),
                "snippet": make_snippet(chunk.text, query),
                "score": round(score, 4),
                "semantic": round(sem_n, 4),
                "keyword": round(kw_n, 4),
                "char_start": chunk.start,
                "chunk_id": chunk.id,
            })
            if len(results) >= k * 3:
                break
        return results

    # --- веб -------------------------------------------------------------
    def web_search(self, query: str, limit: int | None = None) -> list[dict]:
        if self.cfg.offline:
            return []
        web = self.cfg["web"]
        limit = int(limit or web.get("max_results", 5))
        key = (query.strip().lower(), limit)
        cached = self._web_cache.get(key)
        if cached and time.time() - cached[0] < float(web.get("cache_ttl", 600)):
            return cached[1]
        timeout = float(web.get("timeout", 6))
        ua = str(web.get("user_agent") or f"LocalMCP/{VERSION}")
        wiki_ua = str(web.get("wiki_user_agent") or ua)
        engines = [e.lower() for e in (web.get("engines") or [])]
        items: list[dict] = []
        errors: list[str] = []

        def _run(engine: str, fn) -> None:
            try:
                for rank, item in enumerate(fn()):
                    item.update({"engine": engine, "rank": rank})
                    items.append(item)
            except Exception as exc:
                errors.append(f"{engine}: {exc}")
                print(f"web: {engine}: {exc}", file=sys.stderr)

        if "wikipedia" in engines:
            langs = [str(x) for x in (web.get("wikipedia_langs") or ["ru", "en"])]
            _run("wikipedia", lambda: search_wikipedia(query, limit, timeout, wiki_ua, langs))
        if "bing" in engines:
            _run("bing", lambda: search_bing(query, limit, timeout, ua))
        if "duckduckgo" in engines:
            region = str(web.get("ddg_region") or "")
            _run("duckduckgo", lambda: search_duckduckgo(query, limit, timeout, ua, region))
        searx_url = str(web.get("searx_url") or "").strip()
        if searx_url:
            _run("searx", lambda: search_searx(query, limit, timeout, ua, searx_url))

        # Без cookies поисковики иногда отдают спам-выдачу: оставляем только
        # результаты, где в заголовке или сниппете есть хоть один термин запроса.
        q_terms = set(tokenize(query))
        relevant = []
        for item in items:
            if not q_terms:
                relevant.append(item)
                continue
            hay = set(tokenize(item.get("title", "") + " " + item.get("snippet", "")))
            if q_terms & hay:
                relevant.append(item)
        dropped = len(items) - len(relevant)
        items = relevant
        # позиция в выдаче важнее движка: 0.55, 0.50, 0.45 …; второй движок
        # идёт с небольшим понижением, чтобы дубли ru/en не были равны.
        weight = float(web.get("weight", 0.75))
        order = {name: i for i, name in enumerate(engines)}
        for item in items:
            base_score = max(0.05, 0.55 - 0.05 * int(item.get("rank", 0)))
            penalty = 1 - 0.06 * order.get(item.get("engine"), 0)
            item["score"] = round(base_score * weight * penalty, 4)
            item["source"] = "web"
            item["kind"] = "web"
        items.sort(key=lambda r: r["score"], reverse=True)
        items = items[:limit]
        if dropped:
            errors.append(f"отброшено нерелевантных: {dropped}")
        with self.lock:
            self._web_errors = errors
        self._web_cache[key] = (time.time(), items)
        return items

    # --- всё вместе ------------------------------------------------------
    def search(self, query: str, k: int | None = None, sources: str = "all",
               min_score: float | None = None) -> dict:
        t0 = time.perf_counter()
        query = (query or "").strip()
        if not query:
            raise ValueError("пустой запрос: нужен параметр q")
        k = int(k or self.cfg.get(("search", "top_k"), 8))
        k = max(1, min(k, 50))
        sources = (sources or "all").lower()
        if sources not in ("all", "local", "web"):
            raise ValueError("sources: all|local|web")
        results: list[dict] = []
        if sources in ("all", "local"):
            results.extend(self._local(query, k))
        if sources in ("all", "web"):
            results.extend(self.web_search(query, limit=max(3, k // 2)))
        threshold = float(self.cfg.get(("search", "min_score"), 0.0) if min_score is None
                          else min_score)
        results = [r for r in results if r["score"] >= threshold]
        results.sort(key=lambda r: r["score"], reverse=True)
        results = results[:k]
        for rank, item in enumerate(results, 1):
            item["rank"] = rank
        return {
            "query": query,
            "count": len(results),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "results": results,
            "stats": {
                "local": sum(1 for r in results if r["source"] == "local"),
                "web": sum(1 for r in results if r["source"] == "web"),
                "semantic_weight": self.cfg.get(("search", "semantic_weight")),
                "keyword_weight": self.cfg.get(("search", "keyword_weight")),
                "offline": self.cfg.offline,
                "chunks": len(self.chunks),
                "files": len(self.files),
                "embedder": self.embedder.name,
                "web_errors": list(self._web_errors),
            },
        }

    def stats(self) -> dict:
        return {"version": VERSION, "files": len(self.files), "chunks": len(self.chunks),
                "dim": self.embedder.dim, "embedder": self.embedder.name,
                "backend": self.backend.name,
                "built_at": self.built_at,
                "built_at_iso": (time.strftime("%Y-%m-%d %H:%M:%S",
                                               time.localtime(self.built_at))
                                 if self.built_at else None),
                "offline": self.cfg.offline,
                "roots": [str(p) for p in self.cfg.paths()]}

    def chunk_text(self, chunk_id: int) -> dict:
        with self.lock:
            if not (0 <= chunk_id < len(self.chunks)):
                raise KeyError("нет такого чанка")
            chunk = self.chunks[chunk_id]
        return chunk.to_dict()


# --------------------------------------------------------------------------
# MCP (JSON-RPC 2.0): общий обработчик для HTTP и stdio
# --------------------------------------------------------------------------

TOOLS = [
    {
        "name": "search",
        "description": "Гибридный поиск: локальные файлы (семантика + ключевые слова) "
                       "и бесплатный веб (DuckDuckGo, Wikipedia).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "поисковый запрос"},
                "k": {"type": "integer", "minimum": 1, "maximum": 50, "default": 8},
                "sources": {"type": "string", "enum": ["all", "local", "web"], "default": "all"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "reindex",
        "description": "Перестроить индекс: обойти каталоги и заново посчитать векторы.",
        "inputSchema": {
            "type": "object",
            "properties": {"paths": {"type": "array", "items": {"type": "string"}}},
        },
    },
    {"name": "stats", "description": "Состояние индекса: файлы, чанки, эмбеддер, время сборки.",
     "inputSchema": {"type": "object", "properties": {}}},
]


class McpServer:
    def __init__(self, index: LocalIndex):
        self.index = index

    def handle(self, doc: dict) -> dict | None:
        """Возвращает ответ на запрос; None для нотификаций."""
        if not isinstance(doc, dict) or doc.get("jsonrpc") != "2.0":
            return self._error(None, -32600, "invalid request")
        method = doc.get("method")
        req_id = doc.get("id")
        if req_id is None:
            return None  # нотификация (notifications/initialized)
        try:
            if method == "initialize":
                return self._result(req_id, {
                    "protocolVersion": MCP_PROTOCOL,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "localmcp", "version": VERSION},
                })
            if method == "ping":
                return self._result(req_id, {})
            if method == "tools/list":
                return self._result(req_id, {"tools": TOOLS})
            if method == "tools/call":
                params = doc.get("params") or {}
                return self._call_tool(req_id, str(params.get("name") or ""),
                                       params.get("arguments") or {})
            return self._error(req_id, -32601, f"unknown method: {method}")
        except Exception as exc:
            return self._error(req_id, -32603, f"{type(exc).__name__}: {exc}")

    def _call_tool(self, req_id, name: str, args: dict) -> dict:
        if name == "search":
            query = str(args.get("query") or "").strip()
            if not query:
                return self._error(req_id, -32602, "нужен аргумент query")
            data = self.index.search(query, k=args.get("k"),
                                     sources=str(args.get("sources") or "all"))
        elif name == "reindex":
            roots = [Path(p) for p in (args.get("paths") or [])] or None
            data = self.index.reindex(roots)
        elif name == "stats":
            data = self.index.stats()
        else:
            return self._error(req_id, -32602, f"unknown tool: {name}")
        return self._result(req_id, {"content": [{"type": "text",
                                                  "text": json.dumps(data, ensure_ascii=False)}],
                                     "isError": False})

    @staticmethod
    def _result(req_id, payload) -> dict:
        return {"jsonrpc": "2.0", "id": req_id, "result": payload}

    @staticmethod
    def _error(req_id, code: int, message: str) -> dict:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


# --------------------------------------------------------------------------
# REST-роутер и HTTP-адаптеры (stdlib по умолчанию, Flask — если установлен)
# --------------------------------------------------------------------------

class Router:
    def __init__(self, index: LocalIndex, cfg: Config):
        self.index = index
        self.cfg = cfg
        self.mcp = McpServer(index)

    def dispatch(self, method: str, path: str, query: dict[str, list[str]],
                 body: dict) -> tuple[int, dict]:
        method = method.upper()
        try:
            if path == "/health" and method == "GET":
                return 200, {"ok": True, "version": VERSION,
                             "chunks": len(self.index.chunks),
                             "offline": self.cfg.offline}
            if path == "/stats" and method == "GET":
                return 200, self.index.stats()
            if path == "/search" and method == "GET":
                q = (query.get("q") or query.get("query") or [""])[0]
                if not q.strip():
                    return 400, {"error": "нужен параметр q"}
                k = _as_int((query.get("k") or [None])[0], None)
                sources = (query.get("sources") or ["all"])[0]
                min_score = _as_float((query.get("min_score") or [None])[0], None)
                data = self.index.search(q, k=k, sources=sources, min_score=min_score)
                fmt = (query.get("format") or ["json"])[0].lower()
                if fmt in ("text", "md"):
                    return 200, {"format": fmt, "text": render_text(data), **data}
                return 200, data
            if path == "/doc" and method == "GET":
                chunk_id = _as_int((query.get("id") or [""])[0], -1)
                if chunk_id is None or chunk_id < 0:
                    return 400, {"error": "нужен параметр id"}
                return 200, self.index.chunk_text(chunk_id)
            if path == "/index" and method == "POST":
                paths = body.get("paths") if isinstance(body, dict) else None
                roots = [Path(os.path.expandvars(str(p))) for p in paths] if paths else None
                return 200, self.index.reindex(roots)
            if path == "/mcp":
                if method != "POST":
                    return 405, {"error": "только POST"}
                answer = self.mcp.handle(body if isinstance(body, dict) else {})
                return 200, answer or {"jsonrpc": "2.0", "id": None, "result": {}}
            if path == "/":
                return 200, {"name": "LocalMCP", "version": VERSION,
                             "endpoints": ["/search?q=", "/health", "/stats", "/mcp"]}
            return 404, {"error": "нет такого пути", "path": path}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except KeyError as exc:
            return 404, {"error": str(exc).strip("'")}
        except Exception as exc:  # сервер не должен падать из-за запроса
            print(f"router: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 500, {"error": f"{type(exc).__name__}: {exc}"}


def _as_int(raw, default):
    try:
        return int(raw) if raw not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _as_float(raw, default):
    try:
        return float(raw) if raw not in (None, "") else default
    except (TypeError, ValueError):
        return default


def render_text(data: dict) -> str:
    lines = [f"«{data['query']}» — {data['count']} за {data['elapsed_ms']} мс"]
    for item in data["results"]:
        where = item.get("engine") or "local"
        lines.append(f"{item['rank']}. [{item['score']:.2f}] {item['title']} ({where})")
        lines.append(f"    {item.get('url') or item.get('path')}")
        if item.get("snippet"):
            lines.append(f"    {item['snippet']}")
    return "\n".join(lines)


class _Handler(BaseHTTPRequestHandler):
    server_version = f"LocalMCP/{VERSION}"
    router: Router = None  # подставляется фабрикой
    quiet = False

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = _as_int(self.headers.get("Content-Length"), 0) or 0
        if length <= 0 or length > 8 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length)
        try:
            doc = json.loads(raw.decode("utf-8"))
            return doc if isinstance(doc, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        code, payload = self.router.dispatch("GET", parsed.path,
                                             urllib.parse.parse_qs(parsed.query), {})
        self._send(code, payload)

    def do_POST(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        code, payload = self.router.dispatch("POST", parsed.path,
                                             urllib.parse.parse_qs(parsed.query), self._body())
        self._send(code, payload)

    def log_message(self, fmt, *args):  # тише в консоли
        if not self.quiet:
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))


def make_handler(router: Router, quiet: bool = False):
    return type("BoundHandler", (_Handler,), {"router": router, "quiet": quiet})


def run_http(cfg: Config, router: Router) -> None:
    host = str(cfg.get(("server", "host"), "127.0.0.1"))
    port = int(cfg.get(("server", "port"), 8766))
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"внимание: слушаю {host} — поиск доступен из сети", file=sys.stderr)
    if str(cfg.get(("server", "engine"), "")).lower() == "flask":
        try:
            from flask import Flask, jsonify, request  # noqa: WPS433
            app = Flask("localmcp")

            @app.route("/<path:path>", methods=["GET", "POST"])
            def _flask(path):  # pragma: no cover - требует flask
                code, payload = router.dispatch(request.method, "/" + path,
                                                request.args.to_dict(flat=False),
                                                request.get_json(silent=True) or {})
                return jsonify(payload), code

            app.run(host=host, port=port, threaded=True)
            return
        except ImportError:
            print("flask не установлен, работаю на stdlib", file=sys.stderr)
    httpd = ThreadingHTTPServer((host, port), make_handler(router))
    print(f"LocalMCP {VERSION} · http://{host}:{port}/ · чанков: {len(router.index.chunks)}",
          file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nостановлен", file=sys.stderr)
    finally:
        httpd.server_close()


def run_stdio(cfg: Config, router: Router) -> None:
    """MCP по stdin/stdout: по одному JSON-RPC объекту на строку."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(f"LocalMCP {VERSION} stdio · чанков: {len(router.index.chunks)}", file=sys.stderr)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            doc = json.loads(line)
        except json.JSONDecodeError as exc:
            answer = {"jsonrpc": "2.0", "id": None,
                      "error": {"code": -32700, "message": f"parse error: {exc}"}}
        else:
            answer = router.mcp.handle(doc)
        if answer is not None:
            sys.stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
            sys.stdout.flush()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="LocalMCP", description="Локальный гибридный поиск")
    parser.add_argument("--config", default=None, help="путь к config.json")
    parser.add_argument("--offline", action="store_true", help="не ходить в сеть")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("serve", help="HTTP + MCP сервер")
    sub.add_parser("stdio", help="MCP через stdin/stdout")
    sub.add_parser("index", help="перестроить индекс")
    sub.add_parser("stats", help="состояние индекса")
    p_search = sub.add_parser("search", help="поиск из консоли")
    p_search.add_argument("query", nargs="+")
    p_search.add_argument("-k", type=int, default=None)
    p_search.add_argument("--sources", default="all")
    p_search.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    cfg = load_config(Path(args.config) if args.config else None)
    if args.offline:
        cfg.data["web"]["offline"] = True
    index = LocalIndex(cfg)
    router = Router(index, cfg)

    cmd = args.cmd or "serve"
    if cmd == "serve":
        run_http(cfg, router)
    elif cmd == "stdio":
        run_stdio(cfg, router)
    elif cmd == "index":
        print(json.dumps(index.reindex(), ensure_ascii=False, indent=1))
    elif cmd == "stats":
        print(json.dumps(index.stats(), ensure_ascii=False, indent=1))
    elif cmd == "search":
        data = index.search(" ".join(args.query), k=args.k, sources=args.sources)
        print(json.dumps(data, ensure_ascii=False, indent=1) if args.json else render_text(data))
    else:
        parser.print_help()
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
