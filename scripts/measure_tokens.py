#!/usr/bin/env python3
"""Token cost of the tool list and one typical call.

Counted with tiktoken cl100k_base, on the JSON a client receives. No model API.

Before this change (branch with #3 then #2, measured 2026-12-13):
  tool list: 16,509 cl100k tokens (68,791 characters; about 22.9k at 3 characters
  per token, which is the reviewer's roughly 22.7k)
  identify_discrepancies: text 4,630 + structured 3,226 = 7,856, and the text was
  the pretty-printed JSON of the structured result
  The same Result schema was on all 8 tools (1,727 tokens each).

After:
  tool list: 5,130 cl100k tokens (one output schema, 299 tokens, no $defs)
  identify_discrepancies: text 68 + structured about 3,227 = about 3,295
  (the structured count moves by a couple of tokens with the pull timestamp)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import anyio
import tiktoken

ROOT = Path(__file__).resolve().parent.parent
# Headroom over the measured cost so a comment can land and a repeated schema cannot.
TOOL_LIST_CEILING = 7_000
TYPICAL_CALL_CEILING = 4_500

_ENC = tiktoken.get_encoding("cl100k_base")


def tokens(value: object) -> int:
    if not isinstance(value, str):
        value = json.dumps(value, separators=(",", ":"), default=str)
    return len(_ENC.encode(value))


def measure() -> dict[str, int]:
    from gohvio_mcp.server import build
    server = build(ROOT / "demo" / "home")

    async def go() -> dict[str, int]:
        tools = await server.list_tools()
        dumped = [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools]
        tool_list = tokens(dumped)
        schemas = [json.dumps(t.get("outputSchema"), sort_keys=True) for t in dumped]
        one_schema = tokens(dumped[0].get("outputSchema"))
        data = ROOT / "demo" / "data"
        call = await server.call_tool("identify_discrepancies", {
            "source_a": {"system": "file", "object": "account", "path": str(data / "hubspot_companies.csv")},
            "source_b": {"system": "file", "object": "account", "path": str(data / "salesforce_accounts.csv")},
        })
        text = "".join(block.text for block in call.content if getattr(block, "text", None))
        structured = json.dumps(call.structured_content, separators=(",", ":"), default=str)
        pretty = json.dumps(call.structured_content, indent=2, default=str)
        return {
            "tools": len(tools),
            "tool_list": tool_list,
            "unique_output_schemas": len(set(schemas)),
            "one_output_schema": one_schema,
            "schema_has_defs": int('"$defs"' in schemas[0]),
            "call_text": tokens(text),
            "call_structured": tokens(structured),
            "call_both": tokens(text) + tokens(structured),
            "text_is_pretty_json": int(text.strip() == pretty.strip()),
            "matched": int(call.structured_content["certainty"]["matched_records"]),
        }

    return anyio.run(go)


def main() -> int:
    numbers = measure()
    print(
        f"tool list {numbers['tool_list']} cl100k tokens "
        f"({numbers['tools']} tools, {numbers['unique_output_schemas']} unique output schema, "
        f"one schema {numbers['one_output_schema']} tokens)"
    )
    print(
        f"identify_discrepancies text {numbers['call_text']} + structured {numbers['call_structured']} "
        f"= {numbers['call_both']} cl100k tokens"
    )
    problems = []
    if numbers["tool_list"] > TOOL_LIST_CEILING:
        problems.append(f"tool list {numbers['tool_list']} exceeds {TOOL_LIST_CEILING}")
    if numbers["call_both"] > TYPICAL_CALL_CEILING:
        problems.append(f"typical call {numbers['call_both']} exceeds {TYPICAL_CALL_CEILING}")
    if numbers["text_is_pretty_json"]:
        problems.append("tool text is a second copy of the structured result")
    if numbers["schema_has_defs"]:
        problems.append("output schema still inlines $defs on every tool")
    if numbers["matched"] != 40:
        problems.append(f"typical call matched {numbers['matched']}, expected 40")
    if problems:
        for item in problems:
            print(item, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
