@echo off
rem Double-click to start AI Day Trader (Windows). Paper trading only.
rem First run creates a private Python environment and installs packages (a few minutes).
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during setup, then try again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up ^(this happens once^)...
  %PY% -m venv .venv || (echo Setup failed. & pause & exit /b 1)
)
if not exist ".venv\.installed" (
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (echo Install failed. & pause & exit /b 1)
  type nul > ".venv\.installed"
)

".venv\Scripts\python.exe" launch.py
pause
