#!/bin/bash
# Double-click to start AI Day Trader (Mac). Paper trading only.
# First run creates a private Python environment and installs packages (a few minutes).
cd "$(dirname "$0")" || exit 1

PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and try again."
  read -r -p "Press Enter to close." _; exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up (this happens once)..."
  "$PY" -m venv .venv || { read -r -p "Setup failed. Press Enter to close." _; exit 1; }
fi
if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
  .venv/bin/python -m pip install --upgrade pip >/dev/null
  .venv/bin/python -m pip install -r requirements.txt || { read -r -p "Install failed. Press Enter to close." _; exit 1; }
  touch .venv/.installed
fi

exec .venv/bin/python launch.py
