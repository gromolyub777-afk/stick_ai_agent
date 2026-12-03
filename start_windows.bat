@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

rem Чужой PYTHONPATH/PYTHONHOME (например, из другого venv) протекает внутрь
rem нашего окружения и ломает pip: пакеты видны «снаружи», но не ставятся.
set "PYTHONPATH="
set "PYTHONHOME="

rem ============================================================
rem  стик — запуск на Windows
rem  1) venv рядом с проектом (создаётся один раз)
rem  2) зависимости из requirements.txt
rem  3) main.py
rem ============================================================

set "APP_DIR=%~dp0"
set "VENV=%APP_DIR%venv"
set "PY=%VENV%\Scripts\python.exe"

rem Базовый интерпретатор для venv:
rem  1) портативный runtime, если в нём есть модуль venv (в урезанной сборке его нет);
rem  2) py -3 (лаунчер Windows);
rem  3) python из PATH.
set "EMBEDDED=%APP_DIR%runtime\python\python.exe"
set "BASE_PY="
if exist "%EMBEDDED%" (
    "%EMBEDDED%" -c "import venv" >nul 2>&1 && set "BASE_PY=%EMBEDDED%"
)
if not defined BASE_PY (
    for /f "delims=" %%i in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "BASE_PY=%%i"
)
if not defined BASE_PY set "BASE_PY=python"

echo.
echo   стик · запуск
echo   папка: %APP_DIR%

if not exist "%PY%" (
    echo   [1/3] venv не найден — создаю...
    "%BASE_PY%" -m venv "%VENV%"
    if errorlevel 1 (
        echo.
        echo   ОШИБКА: не удалось создать venv.
        echo   Нужен Python 3.10+ в PATH: https://www.python.org/downloads/
        echo.
        pause
        exit /b 1
    )
    call "%VENV%\Scripts\activate.bat"
    "%PY%" -m pip install --upgrade pip setuptools wheel
) else (
    call "%VENV%\Scripts\activate.bat"
)

echo   [2/3] зависимости...
"%PY%" -m pip install -r "%APP_DIR%requirements.txt"
if errorlevel 1 (
    echo   ВНИМАНИЕ: pip завершился с ошибкой. Ядро работает на stdlib,
    echo   поэтому пробую запустить как есть.
)

echo   [3/3] сервер...
"%PY%" "%APP_DIR%main.py" %*

if errorlevel 1 (
    echo.
    echo   сервер завершился с ошибкой.
    pause
)
endlocal
