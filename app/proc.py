"""gpt2giga supervisor: runs the bundled proxy on the stick, keeps its log local."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import db

ROOT = db.ROOT
GIGA_DIR = ROOT / "runtime" / "gpt2giga"
LOG = db.DATA / "logs" / "gpt2giga.log"
PROC = None


def port_open(port: int = 8090, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.6)
        return sock.connect_ex((host, port)) == 0


def _port_pid(port: int = 8090) -> int:
    """PID процесса, который слушает порт (0, если никто).

    Нужен, когда прокси остался от прошлого запуска стика: своего subprocess-хэндла
    на него уже нет (PROC is None), и stop() раньше просто ничего не делал.
    """
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True).stdout
    except Exception:
        return 0
    text = out.decode("cp866", "replace") if isinstance(out, bytes) else str(out)
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
            if parts[1].endswith(f":{port}"):
                try:
                    return int(parts[4])
                except ValueError:
                    continue
    return 0


def _is_proxy_pid(pid: int) -> bool:
    """Наш ли это gpt2giga — чтобы не убить чужой сервер на том же порту."""
    if os.name != "nt":
        return True
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
            capture_output=True, timeout=15).stdout
        return "gpt2giga" in out.decode("utf-8", "replace")
    except Exception:
        return False


def env_file() -> Path:
    return GIGA_DIR / ".env"


def write_env(values: dict) -> None:
    """Обновляет .env, не теряя остальные ключи и уже сохранённые значения.

    Раньше файл перезаписывался целиком: пустая настройка в панели стирала
    GIGACHAT_CREDENTIALS вместе с таймаутами, и прокси отвечал 401.
    """
    GIGA_DIR.mkdir(parents=True, exist_ok=True)
    path = env_file()
    current: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            key, val = s.split("=", 1)
            current[key.strip()] = val.strip()
    for key, value in values.items():
        if value not in (None, ""):
            current[key] = str(value)
    lines = ["# создано панелью настроек стика — остальные ключи сохранены"]
    lines.extend(f"{k}={v}" for k, v in current.items())
    path.write_text("\n".join(lines) + "\n", "utf-8")


def status() -> dict:
    proc = PROC
    running = proc is not None and proc.poll() is None
    return {"running": running or port_open(), "port": port_open(),
            "pid": proc.pid if proc is not None and running else 0,
            "port_owner": 0 if running else _port_pid(),
            "python": sys.executable,
            "has_env": env_file().exists(), "log": str(LOG)}


def credentials() -> str:
    """GIGACHAT_CREDENTIALS из .env (пустая строка, если ключа нет)."""
    if not env_file().exists():
        return ""
    for line in env_file().read_text("utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("GIGACHAT_CREDENTIALS="):
            value = line.split("=", 1)[1].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            return value.strip()
    return ""


def _wait_port(wait: float) -> bool:
    deadline = time.time() + wait
    while time.time() < deadline:
        if port_open():
            return True
        if PROC is not None and PROC.poll() is not None:
            return False
        time.sleep(0.5)
    return port_open()


def ensure_started(wait: int = 60) -> dict:
    """Поднять прокси, если в .env есть ключ. Без ключа молча выходим."""
    if port_open():
        return {"ok": True, "note": "прокси уже слушает 8090", **status()}
    if not credentials():
        return {"ok": False, "error": "нет GIGACHAT_CREDENTIALS в runtime\\gpt2giga\\.env"}
    return start(wait=wait)


def start(wait: int = 40) -> dict:
    global PROC
    if port_open():
        return {"ok": True, "note": "прокси уже слушает 8090", **status()}
    if PROC is not None and PROC.poll() is None:
        # процесс уже есть, но порт ещё не слушает (uvicorn поднимается) — дождаться,
        # иначе первый же запрос к 8090 падает с «подключение не установлено»
        if _wait_port(wait):
            return {"ok": True, "note": "запущен", **status()}
        if PROC.poll() is None:
            return {"ok": False, "error": "порт 8090 не открылся за отведённое время",
                    "log": tail_log(30)}
    LOG.parent.mkdir(parents=True, exist_ok=True)
    GIGA_DIR.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    if env_file().exists():
        for line in env_file().read_text("utf-8", errors="replace").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                env[key.strip()] = value
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    log_handle = open(LOG, "a", encoding="utf-8", errors="replace")
    log_handle.write(f"\n=== start {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    log_handle.flush()
    PROC = subprocess.Popen([sys.executable, "-c", "import gpt2giga; gpt2giga.run()"],
                            cwd=str(GIGA_DIR), env=env, stdout=log_handle,
                            stderr=subprocess.STDOUT, creationflags=flags)
    db.log("info", "gpt2giga.start", {"pid": PROC.pid})
    deadline = time.time() + wait
    while time.time() < deadline:
        if port_open():
            db.log("info", "gpt2giga.ready", {"pid": PROC.pid})
            return {"ok": True, "note": "запущен", **status()}
        if PROC.poll() is not None:
            tail = tail_log(40)
            db.log("error", "gpt2giga.exited", {"code": PROC.returncode, "tail": tail[-1500:]})
            return {"ok": False, "error": f"процесс завершился с кодом {PROC.returncode}", "log": tail[-3000:]}
        time.sleep(0.7)
    return {"ok": False, "error": "не поднялся за отведённое время", "log": tail_log(40)}


def stop() -> dict:
    """Останавливает прокси вместе с дочерними процессами.

    terminate() на Windows гасит только родителя: воркеры uvicorn остаются жить
    и держат порт 8090, из-за чего после перезапуска стика на 8090 висит
    «чужой» прокси со старым кэшем токена. Если наш субпроцесс уже потерян
    (PROC is None), ищем владельца порта и гасим его — но только если это gpt2giga.
    """
    global PROC
    proc = PROC
    PROC = None
    pid = 0
    owned = False
    if proc is not None and proc.poll() is None:
        owned = True
        pid = proc.pid
    else:
        pid = _port_pid()
        if pid and not _is_proxy_pid(pid):
            db.log("warn", "gpt2giga.stop_foreign", {"pid": pid})
            pid = 0
    if pid:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif proc is not None:
            proc.terminate()
        if proc is not None:
            try:
                proc.wait(8)
            except subprocess.TimeoutExpired:
                proc.kill()
        db.log("info", "gpt2giga.stop", {"pid": pid, "orphan": not owned})
    return {"ok": True, **status()}


def tail_log(lines: int = 200) -> str:
    if not LOG.exists():
        return ""
    with open(LOG, "r", encoding="utf-8", errors="replace") as fh:
        return "".join(fh.readlines()[-lines:])
