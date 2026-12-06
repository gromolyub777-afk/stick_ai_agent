"""Обновление стика прямо из GitHub — без git и без сторонних пакетов.

Стик — это дерево файлов, поэтому обновление сводится к трём шагам:
взять архив релиза с codeload.github.com, распаковать его на место и
перезапустить сервер. `data/`, `venv/` и `.env` не трогаются никогда:
там живут память, окружение и ключи пользователя.

Проверка версии — GitHub API (`/releases/latest`). Архив тянется без токена:
репозиторий публичный. Токен нужен только если когда-нибудь закрыть доступ —
тогда его можно положить в `STICK_GH_TOKEN`.
"""
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from version import REPO, VERSION

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "last_update.json"
IS_WIN = os.name == "nt"
UA = "stick-agent/" + VERSION

# эти каталоги принадлежат пользователю, а не релизу
SKIP_TOP = {".git", "venv", ".venv", "env", "data", "node_modules",
            "__pycache__", ".idea", ".vscode"}
SKIP_REL = {".env"}
SKIP_PREFIX = ("tests/_", "tools/localmcp/data/", "data/")

API = "https://api.github.com/repos/" + REPO
CDN = "https://codeload.github.com/" + REPO

_CACHE = {"t": 0.0, "rel": None}


class UpdateError(RuntimeError):
    """Понятная человеку причина, почему обновиться не вышло."""


# ── сеть ────────────────────────────────────────────────────────────────────

def _request(url: str, timeout: float = 60.0) -> bytes:
    headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    token = (os.environ.get("STICK_GH_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        if exc.code == 404:
            raise UpdateError("github не нашёл релиз — проверь тег и доступ к репозиторию")
        if exc.code in (401, 403):
            raise UpdateError("github не пускает (лимит запросов или нужен токен): " + detail)
        raise UpdateError(f"github ответил {exc.code}: {detail or exc.reason}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError("нет связи с github: %s" % exc)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Не идём по редиректу, а читаем его: /releases/latest отвечает 302 на тег."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _latest_via_redirect() -> dict:
    """Запасной путь без API: анонимный API легко упирается в 60 запросов/час."""
    req = urllib.request.Request("https://github.com/%s/releases/latest" % REPO,
                                 headers={"User-Agent": UA})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=20) as resp:  # обычно сразу редирект
            location = resp.geturl()
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location") or ""
        if not location:
            raise UpdateError("github не ответил на запрос последнего релиза")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError("нет связи с github: %s" % exc)
    tag = location.rstrip("/").rsplit("/", 1)[-1]
    if not tag:
        raise UpdateError("не удалось разобрать адрес релиза: %s" % location)
    return {"tag_name": tag, "name": tag, "body": "",
            "html_url": "https://github.com/%s/releases/tag/%s" % (REPO, tag),
            "published_at": "", "assets": []}


def latest_release(force: bool = False) -> dict:
    """Последний релиз с кэшем на минуту — у анонимного API лимит 60 запросов/час."""
    if not force and _CACHE["rel"] and time.time() - _CACHE["t"] < 60:
        return _CACHE["rel"]
    try:
        raw = _request(API + "/releases/latest", timeout=20)
        rel = json.loads(raw.decode("utf-8"))
    except UpdateError:
        # лимит API или закрытый доступ — тег всё равно виден по редиректу
        rel = _latest_via_redirect()
    except Exception as exc:
        raise UpdateError("github вернул не JSON: %s" % exc)
    _CACHE["rel"], _CACHE["t"] = rel, time.time()
    return rel


# ── версии ──────────────────────────────────────────────────────────────────

def _parts(tag: str) -> tuple:
    nums = re.findall(r"\d+", tag or "")
    return tuple(int(x) for x in nums[:4]) or (0,)


def newer(tag: str, current: str = VERSION) -> bool:
    """Строго ли `tag` новее `current` (1.1.0 > 1.0.9, v-префикс не мешает)."""
    return _parts(tag) > _parts(current)


def check(force: bool = True) -> dict:
    """Спросить github, есть ли релиз новее этого."""
    rel = latest_release(force=force)
    tag = str(rel.get("tag_name") or "")
    if not tag:
        raise UpdateError("у последнего релиза нет тега")
    return {"ok": True, "repo": REPO, "current": VERSION,
            "tag": tag, "latest": tag.lstrip("vV"),
            "has_update": newer(tag),
            "name": rel.get("name") or tag,
            "notes": (rel.get("body") or "").strip()[:4000],
            "published_at": rel.get("published_at") or "",
            "url": rel.get("html_url") or ("https://github.com/%s/releases" % REPO),
            "size": sum(int(a.get("size") or 0) for a in rel.get("assets") or [])}


def status() -> dict:
    """Локальное состояние без сети: что запущено и когда обновлялись."""
    last = {}
    try:
        last = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        pass
    cached = _CACHE["rel"] or {}
    return {"ok": True, "current": VERSION, "repo": REPO, "root": str(ROOT),
            "last_update": last,
            "cached": {"tag": cached.get("tag_name") or "",
                       "checked_at": time.strftime("%Y-%m-%d %H:%M:%S",
                                                   time.localtime(_CACHE["t"] or 0))} if cached else {}}


# ── распаковка ──────────────────────────────────────────────────────────────

def _relative(name: str) -> Path | None:
    """Путь внутри архива → путь относительно корня стика, или None если не нужен."""
    path = Path(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts:
        return None
    parts = path.parts[1:]  # github кладёт всё в stick-<tag>/
    if not parts:
        return None
    rel = Path(*parts)
    text = rel.as_posix()
    if rel.parts[0] in SKIP_TOP:
        return None
    if text in SKIP_REL or text.startswith(".env."):
        return None
    if text.endswith(".pyc") or text.startswith(SKIP_PREFIX):
        return None
    return rel


def _same(old: bytes, new: bytes) -> bool:
    """Одинаковое содержимое, даже если локально файл лежит с CRLF.

    Архивы с github собраны на Linux и приходят с LF, а рабочая копия на
    Windows может быть выгружена с CRLF — без этой проверки обновление
    переписывало бы полфайла ради переводов строк.
    """
    if old == new:
        return True
    return old.replace(b"\r\n", b"\n") == new.replace(b"\r\n", b"\n")


def _write(path: Path, data: bytes) -> None:
    """Пишем через временный файл: обрыв на середине не оставит полфайла."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _unpack(raw: bytes, root: Path | None = None) -> dict:
    root = Path(root or ROOT)
    added, changed, skipped = [], [], 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            rel = _relative(member.name)
            if rel is None:
                skipped += 1
                continue
            handle = tar.extractfile(member)
            if handle is None:
                skipped += 1
                continue
            data = handle.read()
            target = root / rel
            try:
                if target.is_file() and _same(target.read_bytes(), data):
                    continue
            except OSError:
                pass
            (changed if target.exists() else added).append(rel.as_posix())
            _write(target, data)
    return {"added": added, "changed": changed, "skipped": skipped}


def apply(tag: str = "") -> dict:
    """Скачать релиз и разложить файлы по месту. Возвращает список изменений."""
    if not tag:
        tag = str(latest_release(force=True).get("tag_name") or "")
    if not tag:
        raise UpdateError("не удалось определить версию релиза")
    if not newer(tag):
        return {"ok": True, "updated": False, "tag": tag, "current": VERSION,
                "reason": "установлена та же версия или новее"}
    url = "%s/tar.gz/refs/tags/%s" % (CDN, urllib.parse.quote(tag, safe=""))
    raw = _request(url, timeout=180)
    if len(raw) > 80 * 1024 * 1024:
        raise UpdateError("архив релиза больше 80 МБ — похоже, туда попали данные")
    res = _unpack(raw)
    res.update({"ok": True, "updated": True, "tag": tag, "current": VERSION,
                "from": VERSION, "to": tag.lstrip("vV"),
                "changed_total": len(res["changed"]), "added_total": len(res["added"]),
                "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    res["files"] = (res["changed"] + res["added"])[:120]
    res.pop("added", None)
    res.pop("changed", None)
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({"tag": tag, "to": res["to"], "from": VERSION,
                                     "at": res["at"], "files": len(res["files"])},
                                    ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return res


# ── перезапуск ──────────────────────────────────────────────────────────────

def restart(delay: float = 2.5) -> None:
    """Поднять новый процесс, который стартует чуть позже — старый ещё держит порт.

    main.py читает STICK_RESTART_AFTER и спит перед запуском; за это время
    текущий процесс успевает выйти и освободить порт.
    """
    env = dict(os.environ)
    env["STICK_RESTART_AFTER"] = "%.1f" % delay
    flags = 0
    if IS_WIN:
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([sys.executable, str(ROOT / "main.py")], cwd=str(ROOT), env=env,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags)


def cleanup() -> None:
    """Подчистить недописанные временные файлы после неудачного обновления."""
    try:
        for path in ROOT.rglob("*.new"):
            try:
                path.unlink()
            except OSError:
                pass
    except Exception:
        pass
