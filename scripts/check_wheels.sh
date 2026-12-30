#!/usr/bin/env bash
# Every package must have a ready-made file for each computer the README offers, so no customer
# needs a compiler: the versions in uv.lock (Claude Desktop) and the versions the wheel in dist/
# gets today (Cursor, VS Code). Resolves only: nothing is installed. Needs uv, and
# scripts/check_installers.sh build first.
set -euo pipefail
cd "$(dirname "$0")/.."
wheel="$(ls "$PWD"/dist/gohvio_mcp-*.whl)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
uv export --quiet --frozen --no-dev --no-emit-project -o "$tmp/lock.txt"
cp "$wheel" "$tmp/"
cd "$tmp"  # outside the repo, as a customer: inside it uv would read this repo's settings
echo "gohvio-mcp @ file://$tmp/$(basename "$wheel")" > wheel.in
for platform in aarch64-apple-darwin x86_64-apple-darwin x86_64-pc-windows-msvc; do
  for python in 3.13 3.14; do
    on=(--quiet --no-config --python-platform "$platform" --python-version "$python")
    uv pip compile "${on[@]}" --no-emit-package gohvio-mcp wheel.in -o "wheel-$platform-$python.txt" > /dev/null
    for list in lock.txt "wheel-$platform-$python.txt"; do
      uv pip install "${on[@]}" --dry-run --only-binary :all: --target none -r "$list"
    done
    echo "PASS ready-made packages for $platform, Python $python (Claude Desktop; Cursor and VS Code)"
  done
done
