#!/usr/bin/env bash
# Install this package into .venv. This is the setup step in the README.
# Python >= 3.10. On Debian/Ubuntu, python3-venv is separate from Python;
# without it, `python3 -m venv` fails because ensurepip is missing. This script
# installs that package when apt-get and sudo (or root) are available, then retries.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

pick_python() {
  local c
  for c in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1; then
      if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
        echo "$c"
        return 0
      fi
    fi
  done
  echo "Python 3.10 or newer is required. On macOS: brew install python" >&2
  return 1
}

PY="$(pick_python)"

make_venv() {
  local err ver
  if err="$("$PY" -m venv "$ROOT/.venv" 2>&1)"; then
    return 0
  fi
  rm -rf "$ROOT/.venv"
  echo "$err" >&2
  if ! command -v apt-get >/dev/null 2>&1; then
    echo "Could not create a virtual environment with $PY. Install that Python's venv module and run this script again." >&2
    return 1
  fi
  ver="$("$PY" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
  echo "Installing python${ver}-venv so ensurepip is available." >&2
  if [ "$(id -u)" -eq 0 ]; then
    apt-get update
    apt-get install -y "python${ver}-venv"
  elif command -v sudo >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y "python${ver}-venv"
  else
    echo "Install python${ver}-venv, then run this script again." >&2
    return 1
  fi
  "$PY" -m venv "$ROOT/.venv"
}

if [ ! -x "$ROOT/.venv/bin/pip" ]; then
  make_venv
fi
"$ROOT/.venv/bin/pip" install -e "$ROOT"
echo "Installed. Next: .venv/bin/python scripts/make_demo.py"
