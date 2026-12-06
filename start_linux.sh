#!/bin/bash
# ============================================================
#  стик — запуск на Linux
#  1) venv рядом с проектом (создаётся один раз)
#  2) зависимости из requirements.txt
#  3) main.py
#
#  Первый раз:  chmod +x start_linux.sh
#  Запуск:      ./start_linux.sh
# ============================================================
set -u

cd "$(dirname "$(readlink -f "$0")")" || exit 1
# Чужой PYTHONPATH (например, из другого venv) протекает внутрь окружения и
# ломает pip: пакеты «видны», но не ставятся в наш venv.
unset PYTHONPATH PYTHONHOME
APP_DIR="$(pwd)"
VENV="$APP_DIR/venv"
PY="$VENV/bin/python"

# Портативный runtime (если положили рядом) — иначе системный python3.
BASE_PY="python3"
if [ -x "$APP_DIR/runtime/python/bin/python3" ]; then
    BASE_PY="$APP_DIR/runtime/python/bin/python3"
fi

echo
echo "  стик · запуск"
echo "  папка: $APP_DIR"

if [ ! -x "$PY" ]; then
    echo "  [1/3] venv не найден — создаю..."
    if ! "$BASE_PY" -m venv "$VENV"; then
        echo
        echo "  ОШИБКА: не удалось создать venv."
        echo "  Debian/Ubuntu: sudo apt install python3 python3-venv python3-pip"
        echo "  Fedora:        sudo dnf install python3 python3-pip"
        echo "  Arch:          sudo pacman -S python python-pip"
        echo
        exit 1
    fi
    "$PY" -m pip install --upgrade pip setuptools wheel
fi

echo "  [2/3] зависимости..."
if ! "$PY" -m pip install -r "$APP_DIR/requirements.txt"; then
    echo "  ВНИМАНИЕ: pip завершился с ошибкой. Ядро работает на stdlib —"
    echo "  пробую запустить как есть."
fi

echo "  [3/3] сервер..."
exec "$PY" "$APP_DIR/main.py" "$@"
