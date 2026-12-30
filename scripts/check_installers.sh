#!/usr/bin/env bash
# Build both one-click installers and prove each on a clean setup (scripts/smoke_install.py).
# Needs uv and Python 3.10+ on PATH.
#   check_installers.sh          build, then test (CI)
#   check_installers.sh build    only build dist/
#   check_installers.sh test     only test the files already in dist/ (the release)
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python}"
step="${1:-all}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if [ "$step" != test ]; then
  rm -rf dist
  "$PY" scripts/build_installer.py
  # From a clean copy of the tracked files: a used checkout's build/ can hide a missing file.
  git checkout-index --all --prefix="$tmp/src/"
  uv build --quiet --wheel --out-dir dist "$tmp/src"
fi
[ "$step" != build ] || exit 0

if command -v npx >/dev/null 2>&1; then
  "$PY" -m zipfile -e dist/gohvio-mcp.mcpb "$tmp/mcpb"
  npx -y @anthropic-ai/mcpb@2.1.2 validate "$tmp/mcpb/manifest.json"
fi
# One after the other: the first answer is timed, and a second install beside it would slow it.
fail=0
"$PY" scripts/smoke_install.py dist/gohvio-mcp.mcpb || fail=1
"$PY" scripts/smoke_install.py dist/gohvio_mcp-*.whl || fail=1
exit "$fail"
