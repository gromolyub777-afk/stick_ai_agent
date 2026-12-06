#!/usr/bin/env python3
"""Единая точка входа стика для Windows и Linux.

Приложение целиком кроссплатформенное; этот файл только готовит окружение
(UTF-8 в консоли, sys.path) и запускает сервер из app/server.py.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

# Консоль Windows по умолчанию cp866 — русский текст в логах превращается в кракозябры.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass

os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")


def main() -> int:
    from server import main as run_server
    run_server()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
