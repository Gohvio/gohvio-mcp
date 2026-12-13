#!/usr/bin/env python3
"""Require Owner, Objective, Expected-Output, Boundaries and Escalation on a commit.

Owner defaults to Emily Goh. Escalation is `none`, or `Emily Goh` when the change
has customer, revenue or security impact. An agent that wrote the commit keeps its
Co-Authored-By line and also sets Agent.

    scripts/commit_trailers.py --message-file .git/COMMIT_EDITMSG
    scripts/commit_trailers.py --sha <commit>
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REQUIRED = ("Owner", "Objective", "Expected-Output", "Boundaries", "Escalation")
DEFAULT_OWNER = "Emily Goh"
ESCALATION_OK = {"none", "Emily Goh"}
# Co-authored-by values that mean an agent wrote the commit. A human co-author does not.
AGENT_MARKERS = ("claude", "grok", "cursor", "copilot", "anthropic", "openai", "gemini", "gpt-")


def trailers(message: str) -> dict[str, str]:
    """Git trailer block: the trailing run of `Key: value` lines."""
    lines = message.splitlines()
    found: dict[str, str] = {}
    block: list[str] = []
    for line in reversed(lines):
        if not line.strip():
            if block:
                break
            continue
        if re.match(r"^[A-Za-z0-9-]+(?: [A-Za-z0-9-]+)*: .+", line):
            block.append(line)
            continue
        break
    for line in reversed(block):
        key, value = line.split(":", 1)
        found[key.strip()] = value.strip()
    return found


def agent_wrote(message: str) -> bool:
    for line in message.splitlines():
        if line.lower().startswith("co-authored-by:") and any(m in line.lower() for m in AGENT_MARKERS):
            return True
    return False


def problems(message: str) -> list[str]:
    got = trailers(message)
    missing = [key for key in REQUIRED if not got.get(key)]
    out: list[str] = []
    if missing:
        out.append("missing " + ", ".join(missing))
    if got.get("Escalation") and got["Escalation"] not in ESCALATION_OK:
        out.append("Escalation must be 'none' or 'Emily Goh'")
    if agent_wrote(message) and not got.get("Agent"):
        out.append("an agent wrote this commit: add an Agent trailer naming it, and keep Co-Authored-By")
    return out


HELP = f"""Commit message needs these trailers at the end:
  Owner: {DEFAULT_OWNER}
  Objective: <what this commit is for>
  Expected-Output: <what should be true afterwards>
  Boundaries: <what this commit does not do>
  Escalation: none
      or Emily Goh when the change has customer, revenue or security impact
  Agent: <name> when an agent wrote the commit
Keep Co-Authored-By lines."""


def check_message(message: str) -> int:
    bad = problems(message)
    if not bad:
        return 0
    print(HELP, file=sys.stderr)
    for item in bad:
        print(f"- {item}", file=sys.stderr)
    return 1


def message_of(sha: str) -> str:
    return subprocess.check_output(["git", "log", "-1", "--format=%B", sha], text=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check commit message trailers.")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--message-file", type=Path)
    group.add_argument("--sha")
    args = ap.parse_args(argv)
    message = args.message_file.read_text(encoding="utf-8") if args.message_file else message_of(args.sha)
    code = check_message(message)
    if code and args.sha:
        print(f"commit {args.sha}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
