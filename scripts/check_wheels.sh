#!/usr/bin/env bash
# Every package in uv.lock must have a ready-made file for each computer the README offers,
# so no customer needs a compiler. Resolves only: nothing is installed. Needs uv.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
uv export --quiet --frozen --no-dev --no-emit-project -o "$tmp/req.txt"
for platform in aarch64-apple-darwin x86_64-apple-darwin x86_64-pc-windows-msvc; do
  for python in 3.13 3.14; do
    uv pip install --quiet --dry-run --only-binary :all: --target "$tmp/none" \
      --python-platform "$platform" --python-version "$python" -r "$tmp/req.txt"
    echo "PASS ready-made packages for $platform, Python $python"
  done
done
