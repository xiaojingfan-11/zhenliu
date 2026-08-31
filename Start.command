#!/bin/zsh
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"
export PATH="/usr/local/bin:/opt/homebrew/bin:$PATH"
PYTHON="$ROOT/runtime/venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
  # Prefer the standalone Tk-enabled Python 3.11 installed for this Mac.
  # The newest Homebrew Python may not include tkinter, which would make a
  # double-click appear to do nothing.
  if [[ -x "/opt/homebrew/bin/python3.11" ]]; then
    PYTHON="/opt/homebrew/bin/python3.11"
  else
    PYTHON="$(command -v python3)"
  fi
  "$PYTHON" -m venv "$ROOT/runtime/venv"
  PYTHON="$ROOT/runtime/venv/bin/python"
  "$PYTHON" -m pip install --disable-pip-version-check -r "$ROOT/requirements-stage0b.txt"
fi
exec "$PYTHON" "$ROOT/zhenliu_app.py"
