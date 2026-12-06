"""Песочница: запуск Python-скрипта в отдельном процессе.

Зачем отдельный процесс: скрипт может упасть, зависнуть или напечатать мегабайты —
сервер стика от этого не должен ложиться. Поэтому:
  * каждый запуск в своём каталоге data/sandbox/runs/<ts>_<id>, там же его файлы;
  * таймаут (по умолчанию 20 с) и обрезка вывода;
  * в окружение НЕ передаются ключи и токены из env сервера — только путь и локаль;
  * stdin закрыт, окно на Windows не появляется.

Это изоляция «от случайностей», а не security-граница: код по-прежнему исполняется
от имени пользователя, и доступ к файловой системе у него есть.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(os.path.dirname(HERE), "data", "sandbox", "runs")
MAX_OUT = 40000
TIMEOUT = 20
KEEP_ENV = ("PATH", "Path", "SYSTEMROOT", "SystemRoot", "WINDIR", "TEMP", "TMP",
            "TMPDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "LANG", "LC_ALL")


def _now_tag() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _run_dir(run_id: str) -> str:
    return os.path.join(ROOT, run_id)


def _env() -> dict:
    env = {k: v for k, v in os.environ.items() if k in KEEP_ENV}
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
                "STICK_SANDBOX": "1", "NO_COLOR": "1"})
    return env


def run(code: str, timeout: int = TIMEOUT, name: str = "script") -> dict:
    """Выполнить код. Возвращает stdout/stderr, код выхода, время и список файлов."""
    code = (code or "").strip("\n")
    if not code.strip():
        return {"ok": False, "error": "пустой код"}
    timeout = max(1, min(120, int(timeout or TIMEOUT)))
    run_id = f"{_now_tag()}_{uuid.uuid4().hex[:6]}"
    path = _run_dir(run_id)
    os.makedirs(path, exist_ok=True)
    script = os.path.join(path, "main.py")
    with open(script, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(code + "\n")

    kwargs = {"cwd": path, "env": _env(), "stdin": subprocess.DEVNULL,
              "capture_output": True, "timeout": timeout}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW  # type: ignore[assignment]
    t0 = time.time()
    try:
        proc = subprocess.run([sys.executable, "-X", "utf8", "-u", "main.py"],
                              **kwargs)  # type: ignore[call-overload]
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        rc = proc.returncode
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = (exc.stderr or b"").decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        rc = -1
        timed_out = True
        err += f"\nпрервано по таймауту {timeout} с"
    ms = int((time.time() - t0) * 1000)
    cut = len(out) > MAX_OUT or len(err) > MAX_OUT
    out, err = out[:MAX_OUT].replace("\r\n", "\n"), err[:MAX_OUT].replace("\r\n", "\n")
    files = list_files(run_id, skip=("main.py",))
    _trim()
    res = {"ok": rc == 0 and not timed_out, "run_id": run_id, "code": rc, "ms": ms,
           "stdout": out, "stderr": err, "truncated": cut, "files": files}
    if timed_out:
        res["error"] = f"нет ответа за {timeout} с"
    try:
        import db  # лог необязателен: модуль может использоваться и вне сервера
        db.log("info", "sandbox.run", {"run": run_id, "code": rc, "ms": ms,
                                       "files": len(files), "timeout": timed_out})
    except Exception:
        pass
    return res


def list_files(run_id: str, skip=()) -> list:
    path = _run_dir(run_id)
    if not os.path.isdir(path):
        return []
    out = []
    for base, _dirs, names in os.walk(path):
        for nm in names:
            full = os.path.join(base, nm)
            rel = os.path.relpath(full, path).replace("\\", "/")
            if rel in skip:
                continue
            try:
                out.append({"name": rel, "size": os.path.getsize(full)})
            except OSError:
                continue
    return sorted(out, key=lambda f: f["name"])


def runs(limit: int = 12) -> list:
    if not os.path.isdir(ROOT):
        return []
    names = sorted(os.listdir(ROOT), reverse=True)[:max(1, limit)]
    out = []
    for rid in names:
        path = _run_dir(rid)
        if not os.path.isdir(path):
            continue
        files = list_files(rid, skip=("main.py",))
        head = ""
        try:
            with open(os.path.join(path, "main.py"), encoding="utf-8") as fh:
                head = fh.read(400)
        except OSError:
            pass
        out.append({"run_id": rid, "files": files, "code": head})
    return out


def read_file(run_id: str, rel: str, limit: int = 200000) -> dict:
    path = os.path.normpath(os.path.join(_run_dir(run_id), rel or ""))
    base = os.path.normpath(_run_dir(run_id))
    if not path.startswith(base + os.sep) or not os.path.isfile(path):
        return {"ok": False, "error": "файл не найден"}
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        raw = fh.read(limit)
    if b"\x00" in raw[:4096]:
        return {"ok": False, "error": "бинарный файл", "size": size}
    return {"ok": True, "name": rel, "size": size,
            "text": raw.decode("utf-8", "replace").replace("\r\n", "\n"), "truncated": size > limit}


def clear(run_id: str = "", keep: int = 8) -> dict:
    if not os.path.isdir(ROOT):
        return {"ok": True, "removed": 0}
    if run_id:
        path = _run_dir(run_id)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            return {"ok": True, "removed": 1}
        return {"ok": False, "error": "прогон не найден"}
    names = sorted(os.listdir(ROOT), reverse=True)
    old = names[keep:]
    for nm in old:
        shutil.rmtree(_run_dir(nm), ignore_errors=True)
    return {"ok": True, "removed": len(old), "kept": min(len(names), keep)}


def _trim(keep: int = 40) -> None:
    """Не даём каталогу прогонов расти бесконечно."""
    try:
        names = sorted(os.listdir(ROOT), reverse=True)
        for nm in names[keep:]:
            shutil.rmtree(_run_dir(nm), ignore_errors=True)
    except OSError:
        pass


if __name__ == "__main__":
    import io
    src = sys.argv[1] if len(sys.argv) > 1 else "print('привет из песочницы')"
    if os.path.isfile(src):
        with io.open(src, encoding="utf-8") as fh:
            src = fh.read()
    print(json.dumps(run(src), ensure_ascii=False, indent=1))
