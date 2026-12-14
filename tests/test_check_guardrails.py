"""check_guardrails (Emily, 14 Dec 2026, option A): one source is enough to ask where the data breaks
the approved guardrails. Read only; drafts never run; every count comes from the rules engine."""
import os
import sys

import anyio

from conftest import DATA
from lumi.chat_guardrails import ChatGuardrails
from lumi.contracts import SourceRef
from lumi.engine import LumiEngine
import pytest


@pytest.fixture
def chat(tmp_path):
    return ChatGuardrails(tmp_path / "state", volume=True, online=True)


@pytest.fixture
def eng(home, chat):
    return LumiEngine(home, chat=chat)


def _approve(eng, text, who="Dana"):
    ids = [g["rule_id"] for g in eng.add_guardrails(text).data["guardrails"]]
    eng.approve_guardrails(ids, who)
    return ids


def _row(result, rid):
    return next(g for g in result.data["guardrails"] if g["rule_id"] == rid)


def test_one_source_is_checked_with_the_same_counts_as_a_comparison(eng, accounts):
    (rid,) = _approve(eng, "Every account must have a country")
    one = eng.check_guardrails([accounts[0]])
    assert one.status == "ok" and one.tool == "check_guardrails" and len(one.sources) == 1
    pair = eng.identify_discrepancies(*accounts)
    same = next(g for g in pair.data["guardrails"] if g["rule_id"] == rid and g["source"] == one.sources[0].name)
    row = _row(one, rid)
    assert (row["failing_records"], row["checked_records"]) == (same["failing_records"], same["checked_records"])
    assert row["approved_by"] == "Dana" and row["origin"] == "chat"
    assert one.versions.business_rules == pair.versions.business_rules  # the rules fingerprint is recorded
    assert "Guardrails, on every record read:" in one.summary
    if row["failing_records"]:
        assert f"{row['failing_records']} of {row['checked_records']} records" in one.summary


def test_up_to_ten_record_ids_are_given_per_rule(eng, home, chat, tmp_path):
    import pandas as pd
    path = tmp_path / "files"
    path.mkdir()
    pd.DataFrame([{"Record ID": 100 + i, "Company name": f"C{i}", "Country/Region": ""} for i in range(25)]) \
        .to_csv(path / "a.csv", index=False)
    (home / "sources.yaml").write_text(f"files:\n  allowed_paths: ['{path}']\n")
    eng = LumiEngine(home, chat=chat)
    (rid,) = _approve(eng, "Every account must have a country")
    row = _row(eng.check_guardrails([SourceRef(system="file", object="account", path=str(path / "a.csv"))]), rid)
    assert row["failing_records"] == 25 and row["examples"] == [str(100 + i) for i in range(10)]


def test_a_draft_is_never_checked_and_the_result_says_so(eng, accounts):
    ids = [g["rule_id"] for g in eng.add_guardrails("Every account must have a country").data["guardrails"]]
    res = eng.check_guardrails([accounts[0]])
    assert not any(g["rule_id"] in ids for g in res.data["guardrails"])
    assert "1 draft guardrail(s) from the chat are not applied until approved" in res.summary


def test_no_rule_for_the_object_asks_instead_of_saying_all_clear(eng):
    src = SourceRef(system="records", object="contact", records=[{"email": ""}], label="netsuite")
    res = eng.check_guardrails([src])
    assert res.status == "needs_clarification" and res.data["guardrails"] == []
    assert "nothing was checked" in res.summary and "add_guardrails" in res.questions[0]


def test_a_rule_whose_column_is_missing_is_reported_not_passed(eng):
    (rid,) = _approve(eng, "Every contact must have an email")
    res = eng.check_guardrails([SourceRef(system="records", object="contact", records=[{"name": "A"}],
                                          label="netsuite")])
    row = _row(res, rid)
    assert res.status == "partial" and "not_checked" in row and "failing_records" not in row
    assert res.certainty.not_covered


@pytest.mark.parametrize("n", [0, 5])
def test_it_takes_one_to_four_sources(eng, accounts, n):
    assert eng.check_guardrails([accounts[0]] * n).error.code == "INVALID_INPUT"


def test_it_never_builds_a_connector_for_file_sources_and_changes_nothing(home, chat, accounts):
    calls = []

    def factory(system):
        calls.append(system)
        raise AssertionError("no connector should be built")

    eng = LumiEngine(home, connector_factory=factory, chat=chat)
    _approve(eng, "Every account must have a country")
    saved = chat.path.read_bytes()
    eng.check_guardrails(list(accounts))
    assert calls == [] and chat.path.read_bytes() == saved
    assert eng.check_guardrails([accounts[0]]).approval.required is False


def test_check_over_stdio_with_one_source(home, tmp_path):
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters

    env = {**os.environ, "LUMI_STATE_DIR": str(tmp_path / "state")}
    params = StdioServerParameters(command=sys.executable, args=["-m", "gohvio_mcp", "--home", str(home)], env=env)
    a = {"system": "file", "object": "account", "path": str(DATA / "hubspot_companies.csv")}

    async def go():
        async with Client(params) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert tools["check_guardrails"].annotations.read_only_hint is True
            added = await c.call_tool("add_guardrails", {"text": "Every account must have a country"})
            rid = added.structured_content["data"]["guardrails"][0]["rule_id"]
            await c.call_tool("approve_guardrails", {"rule_ids": [rid], "approved_by": "Dana"})
            res = (await c.call_tool("check_guardrails", {"sources": [a]})).structured_content
            assert res["status"] in ("ok", "partial")
            assert any(g["rule_id"] == rid and "failing_records" in g for g in res["data"]["guardrails"])
    anyio.run(go)
