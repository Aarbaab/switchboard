@echo off
rem Double-click to start Switchboard on Windows. The first time, it sets everything up (1-2 minutes).
rem Keep this window open while you use the app; close it (or press Ctrl+C) to stop.
cd /d "%~dp0"
echo.
echo === Switchboard ===

set "PY="
where py >nul 2>nul
if %errorlevel%==0 set "PY=py -3"
if not defined PY set "PY=python"
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
  echo Python 3.11 or newer isn't installed. Install it from python.org ^(the page is opening^).
  echo In the installer, tick "Add python.exe to PATH". Then double-click this file again.
  start "" "https://www.python.org/downloads/"
  pause
  exit /b 1
)

if not exist ".venv\installed.txt" (
  echo First run: installing what the app needs ^(1-2 minutes^)...
  %PY% -m venv .venv
  if errorlevel 1 goto failed
  ".venv\Scripts\python.exe" -m pip install -q --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -q -r requirements-dev.txt
  if errorlevel 1 goto failed
  echo ok> ".venv\installed.txt"
)

".venv\Scripts\python.exe" -m scripts.set_key --if-missing
if errorlevel 1 (
  echo No key saved yet. Double-click this file again when you have it.
  pause
  exit /b 1
)

echo Checking the key and the voice model...
".venv\Scripts\python.exe" -m scripts.check_setup
if errorlevel 1 echo The check above found a problem. The app will still start: the charts work, but calls need a working key and internet.

echo.
echo Starting the app at http://localhost:8000  ^(keep this window open; close it to stop^)
start "" cmd /c "timeout /t 5 >nul & start http://localhost:8000"
".venv\Scripts\python.exe" -m switchboard.server
pause
exit /b 0

:failed
echo.
echo Setting up failed. Check the internet connection, then double-click this file again.
pause
exit /b 1
