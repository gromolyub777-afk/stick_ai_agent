"""gpt2giga supervisor: runs the bundled proxy on the stick, keeps its log local."""
import os
import re
import signal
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
_PY_CACHE: str | None = None


def _spawn_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def proxy_python() -> str:
    """Интерпретатор, в котором есть gpt2giga.

    Приложение может быть запущено из venv (start_windows.bat / start_linux.sh),
    а прокси живёт в портативном runtime — поэтому проверяем оба и берём тот,
    где модуль реально импортируется. Иначе GigaChat молча не поднимался бы.
    """
    global _PY_CACHE
    if _PY_CACHE:
        return _PY_CACHE
    candidates = [sys.executable]
    embedded = ROOT / "runtime" / "python" / ("python.exe" if os.name == "nt" else "bin/python3")
    if embedded.exists():
        candidates.insert(0, str(embedded))
    for exe in candidates:
        try:
            probe = subprocess.run([exe, "-c", "import gpt2giga"], capture_output=True,
                                   timeout=25, **_spawn_kwargs())
            if probe.returncode == 0:
                _PY_CACHE = exe
                return exe
        except Exception:
            continue
    _PY_CACHE = sys.executable
    return _PY_CACHE


def port_open(port: int = 8090, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.6)
        return sock.connect_ex((host, port)) == 0


def _port_pid(port: int = 8090) -> int:
    """PID процесса, который слушает порт (0, если никто).

    Нужен, когда прокси остался от прошлого запуска стика: своего subprocess-хэндла
    на него уже нет (PROC is None), и stop() раньше просто ничего не делал.
    """
    if os.name == "nt":
        try:
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                                 timeout=15).stdout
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
    # POSIX: ss умеет показать pid без прав root для своих процессов; lsof — запасной путь
    for cmd in (["ss", "-tlnpH", f"sport = :{port}"], ["lsof", "-ti", f"tcp:{port}", "-sTCP:LISTEN"]):
        try:
            out = subprocess.run(cmd, capture_output=True, timeout=15).stdout
        except Exception:
            continue
        text = out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out)
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if cmd[0] == "lsof":
                if line.isdigit():
                    return int(line)
                continue
            match = re.search(r"pid=(\d+)", line)
            if match:
                return int(match.group(1))
    return 0


def _is_proxy_pid(pid: int) -> bool:
    """Наш ли это gpt2giga — чтобы не убить чужой сервер на том же порту."""
    if os.name != "nt":
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(bytes([0]), b" ")
            return b"gpt2giga" in cmdline
        except Exception:
            return False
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
            "python": proxy_python(),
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
        return {"ok": False, "error": "нет GIGACHAT_CREDENTIALS в runtime/gpt2giga/.env"}
    return start(wait=wait)


def maybe_autostart() -> dict:
    """Автозапуск при старте стика: поднимает прокси сам, если так настроено.

    Вызывается из main() в отдельном потоке: подъём uvicorn не должен
    задерживать старт сервера. Без настройки/кредов ничего не делает.
    """
    if db.setting("auto_proxy", "1") != "1":
        db.log("info", "gpt2giga.autostart", {"note": "выключен настройкой"})
        return {"ok": False, "error": "автозапуск выключен"}
    result = ensure_started(wait=60)
    db.log("info" if result.get("ok") else "error", "gpt2giga.autostart",
           {"ok": result.get("ok"), "note": result.get("note") or result.get("error")})
    return result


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
    spawn = _spawn_kwargs()
    if os.name != "nt":
        # своя сессия → stop() гасит всю группу (uvicorn-воркеры) одним killpg
        spawn["start_new_session"] = True
    log_handle = open(LOG, "a", encoding="utf-8", errors="replace")
    log_handle.write(f"\n=== start {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
    log_handle.flush()
    exe = proxy_python()
    PROC = subprocess.Popen([exe, "-c", "import gpt2giga; gpt2giga.run()"],
                            cwd=str(GIGA_DIR), env=env, stdout=log_handle,
                            stderr=subprocess.STDOUT, **spawn)
    db.log("info", "gpt2giga.start", {"pid": PROC.pid, "python": exe})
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
        else:
            # uvicorn плодит воркеров — гасим всю группу, иначе порт остаётся занят
            try:
                if proc is not None:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                else:
                    os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            deadline = time.time() + 8
            while time.time() < deadline:
                if not _pid_alive(pid) and (proc is None or proc.poll() is not None):
                    break
                time.sleep(0.25)
            else:
                try:
                    if proc is not None:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    else:
                        os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        if proc is not None:
            try:
                proc.wait(8)
            except subprocess.TimeoutExpired:
                proc.kill()
        db.log("info", "gpt2giga.stop", {"pid": pid, "orphan": not owned})
    return {"ok": True, **status()}


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False
    except Exception:
        return False


def tail_log(lines: int = 200) -> str:
    if not LOG.exists():
        return ""
    with open(LOG, "r", encoding="utf-8", errors="replace") as fh:
        return "".join(fh.readlines()[-lines:])
