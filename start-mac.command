#!/bin/bash
# Double-click to start Switchboard on a Mac. The first time, it sets everything up (1-2 minutes).
# Keep this window open while you use the app; close it (or press Ctrl+C) to stop.
cd "$(dirname "$0")" || exit 1
echo ""
echo "=== Switchboard ==="

stop() { echo ""; echo "$1"; read -r -p "Press Enter to close this window." _; exit 1; }

PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  open "https://www.python.org/downloads/"
  stop "Python 3.11 or newer isn't installed. Install it from python.org (the page just opened), then double-click this file again."
fi

if [ ! -f .venv/.installed ]; then
  echo "First run: installing what the app needs (1-2 minutes)..."
  "$PY" -m venv .venv || stop "Couldn't create the Python environment."
  .venv/bin/python -m pip install -q --upgrade pip
  .venv/bin/python -m pip install -q -r requirements-dev.txt || stop "Installing failed. Check the internet connection and try again."
  touch .venv/.installed
fi

.venv/bin/python -m scripts.set_key --if-missing || stop "No key saved yet. Double-click this file again when you have it."

echo "Checking the key and the voice model..."
.venv/bin/python -m scripts.check_setup || echo "The check above found a problem. The app will still start: the charts work, but calls need a working key and internet."

echo ""
echo "Starting the app at http://localhost:8000  (keep this window open; close it to stop)"
(sleep 5; open "http://localhost:8000") &
.venv/bin/python -m switchboard.server
