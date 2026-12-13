#!/usr/bin/env bash
# CI: every commit on this pull request after the commit-msg hook landed must
# carry the trailers. Commits already on the base, and commits from before the
# hook (including the included history of other pull requests), are not rewritten.
# A GitHub pull_request checkout is a merge commit; that merge is skipped.
# Usage: scripts/check_commit_trailers.sh <base-sha>
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
base="${1:-}"
intro="$(git log --diff-filter=A --format=%H --reverse -- .githooks/commit-msg | head -1)"
if [ -z "$intro" ]; then
  echo "commit-msg hook is not in this history"
  exit 1
fi
if [ -z "$base" ] || ! git cat-file -e "${base}^{commit}" 2>/dev/null; then
  echo "base commit not available: ${base:-<none>}"
  exit 1
fi
fail=0
while read -r sha; do
  parents="$(git rev-list --parents -n 1 "$sha")"
  # a merge has two parents; the pull_request ref is one of these and is not a real commit
  set -- $parents
  if [ "$#" -gt 2 ]; then
    continue
  fi
  if ! git merge-base --is-ancestor "$intro" "$sha"; then
    continue
  fi
  echo "trailers $sha $(git log -1 --format=%s "$sha")"
  if ! python3 "$ROOT/scripts/commit_trailers.py" --sha "$sha"; then
    fail=1
  fi
done < <(git rev-list --reverse "${base}..HEAD")
exit "$fail"
