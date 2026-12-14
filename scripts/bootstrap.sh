#!/usr/bin/env bash
# Install this package into .venv. This is the setup step in the README.
# Python 3.10 to 3.14. On Debian/Ubuntu, python3-venv is separate from Python;
# without it, `python3 -m venv` fails because ensurepip is missing. This script
# prints the apt-get command and stops. It installs the package itself only with
# --install-deps or when CI=true.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

INSTALL_DEPS=0
for arg in "$@"; do
  case "$arg" in
    --install-deps) INSTALL_DEPS=1 ;;
    *) echo "Unknown option: $arg" >&2; exit 2 ;;
  esac
done

pick_python() {
  local c too_new=""
  for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1; then
      if "$c" -c 'import sys; raise SystemExit(0 if (3, 10) <= sys.version_info[:2] < (3, 15) else 1)'; then
        echo "$c"
        return 0
      fi
      if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 15) else 1)'; then
        too_new="$c"
      fi
    fi
  done
  if [ -n "$too_new" ]; then
    echo "$too_new is too new: pandas has no wheels for it yet. Install a supported Python and run this script again: brew install python@3.14" >&2
  else
    echo "Python 3.10 to 3.14 is required. On macOS: brew install python@3.14" >&2
  fi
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
  if [ "${CI:-}" != "true" ] && [ "$INSTALL_DEPS" != "1" ]; then
    echo "The venv module for $PY is missing. Install it, then run this script again:" >&2
    echo "  sudo apt-get install python${ver}-venv" >&2
    echo "Or run: bash scripts/bootstrap.sh --install-deps" >&2
    return 1
  fi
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
echo "Installed. Next: step 4 of the README (create your installation)."
