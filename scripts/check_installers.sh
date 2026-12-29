#!/usr/bin/env bash
# Build both one-click installers and prove each on a clean setup (scripts/smoke_install.py).
# Needs uv and Python 3.10+ on PATH. CI and the release run this same file.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python}"
rm -rf dist
"$PY" scripts/build_installer.py
uv build --quiet --wheel --out-dir dist
if command -v npx >/dev/null 2>&1; then
  mkdir -p dist/check && "$PY" -m zipfile -e dist/gohvio-mcp.mcpb dist/check
  npx -y @anthropic-ai/mcpb@2.1.2 validate dist/check/manifest.json
  rm -rf dist/check
fi
"$PY" scripts/smoke_install.py dist/gohvio-mcp.mcpb > dist/mcpb.log 2>&1 & a=$!
"$PY" scripts/smoke_install.py dist/gohvio_mcp-*.whl > dist/wheel.log 2>&1 & b=$!
fail=0
wait "$a" || fail=1
wait "$b" || fail=1
cat dist/mcpb.log dist/wheel.log
rm -f dist/*.log
exit "$fail"
