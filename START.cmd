@echo off
chcp 65001>nul
rem стик · portable agent shell. Everything stays on this drive.
setlocal
cd /d "%~dp0"

if exist "runtime\python\python.exe" goto portable
goto system

:portable
"runtime\python\python.exe" "app\server.py"
goto done

:system
where py >nul 2>&1
if %errorlevel%==0 (
  echo [стик] встроенный python не найден, использую системный: py -3
  py -3 "app\server.py"
  goto done
)
where python >nul 2>&1
if %errorlevel%==0 (
  echo [стик] встроенный python не найден, использую системный: python
  python "app\server.py"
  goto done
)
echo.
echo  Не найден Python.
echo  1) положи embeddable Python в runtime\python\ (python.exe внутри)
echo  2) или установи Python 3.10+ в систему
echo.
pause
exit /b 1

:done
if errorlevel 1 pause
