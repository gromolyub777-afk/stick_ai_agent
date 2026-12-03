@echo off
rem стик · скачать портативный рантайм (Python 3.12 embeddable + Chromium for Testing + CA-бандл для HTTPS)
setlocal
cd /d "%~dp0"
set PY_VER=3.12.10
set CH_VER=158.0.8127.91

where curl >nul 2>&1 || (echo curl не найден & exit /b 1)

if not exist "runtime\python\python.exe" (
  echo [1/3] Python %PY_VER% embeddable...
  if not exist runtime mkdir runtime
  curl -L -o "%TEMP%\python-embed.zip" "https://www.python.org/ftp/python/%PY_VER%/python-%PY_VER%-embed-amd64.zip" || goto fail
  powershell -NoProfile -Command "Expand-Archive -Force '%TEMP%\python-embed.zip' 'runtime\python'" || goto fail
  del "%TEMP%\python-embed.zip"
)

if not exist "runtime\chromium\chrome-win64\chrome.exe" (
  echo [2/3] Chromium %CH_VER% ^(Chrome for Testing^)...
  if not exist runtime\chromium mkdir runtime\chromium
  curl -L -o "%TEMP%\chrome.zip" "https://storage.googleapis.com/chrome-for-testing-public/%CH_VER%/win64/chrome-win64.zip" || goto fail
  powershell -NoProfile -Command "Expand-Archive -Force '%TEMP%\chrome.zip' 'runtime\chromium'" || goto fail
  del "%TEMP%\chrome.zip"
)

if not exist "runtime\cacert.pem" (
  echo [3/3] CA-бандл для HTTPS...
  if not exist runtime mkdir runtime
  curl -L -o "runtime\cacert.pem" "https://curl.se/ca/cacert.pem" || goto fail
)

echo.
echo Готово. Запуск: START.cmd
exit /b 0

:fail
echo.
echo Ошибка загрузки. Проверь интернет и повтори GET_RUNTIME.cmd.
exit /b 1
