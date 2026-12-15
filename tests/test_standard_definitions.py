"""Gohvio's standard definitions that describe a number can be calculated (Emily, 13 Dec 2026,
option 1): a business that has not written its own ARR or Customer gets the number with
Gohvio's standard definition, and Gohvio MCP says so every time. A business entry, approved or
not, still comes first. Expected values are counted from the demo CSVs, not typed in."""
import csv
from pathlib import Path

import pytest
import yaml

from conftest import DATA
from gohvio_rules.contracts import Period, SourceRef, WorkflowInput

YEAR = Period(start="2026-01-01", end="2026-12-31")
LABEL = "Gohvio's standard definition (your definitions have no entry named"


def _engine(home):
    from gohvio_rules.engine import GohvioEngine
    return GohvioEngine(home)


def _drop(home: Path, name: str):
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"] = [t for t in d["terms"] if t["term"] != name]
    p.write_text(yaml.safe_dump(d))


def _closed_won(path: Path):
    with path.open() as f:
        rows = list(csv.DictReader(f))
    stage = "Deal Stage" if "Deal Stage" in rows[0] else "Stage"
    won = [r for r in rows if r[stage] == "Closed Won" and r["Close Date"].startswith("2026")]
    return len(won), sum(float(r["Amount"]) for r in won)


def test_arr_uses_gohvios_standard_definition_when_the_business_has_none(home, deals):
    _drop(home, "ARR")
    r = _engine(home).reconcile_metrics("ARR", list(deals), YEAR)
    (_, hub), (_, sf) = _closed_won(DATA / "hubspot_deals.csv"), _closed_won(DATA / "salesforce_opportunities.csv")
    assert r.status in ("ok", "partial") and [c.value for c in r.calculations] == [hub, sf]
    assert r.data["gap"] == round(sf - hub, 2) and LABEL in r.summary
    applied = r.definitions_applied
    assert [(d.term, d.layer, d.approved, d.approved_by) for d in applied] == [("ARR", "community_default", False, "")]


def test_customer_counts_closed_won_deals(home, deals):
    r = _engine(home).reconcile_metrics("Customer", list(deals), YEAR)  # the demo has no Customer entry
    expected = [_closed_won(DATA / "hubspot_deals.csv")[0], _closed_won(DATA / "salesforce_opportunities.csv")[0]]
    assert [c.value for c in r.calculations] == [float(n) for n in expected] and LABEL in r.summary


def test_an_unapproved_business_entry_still_blocks_the_standard_definition(home, deals):
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    next(t for t in d["terms"] if t["term"] == "ARR").pop("approved_by")
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).reconcile_metrics("ARR", list(deals), YEAR)
    assert r.status == "needs_clarification" and r.calculations == [] and "not approved" in r.summary


def test_an_approved_business_entry_wins_and_is_labelled_with_its_approver(engine, deals):
    r = engine.reconcile_metrics("ARR", list(deals), YEAR)
    assert 'approved_by "CFO"' in r.summary and LABEL not in r.summary
    assert r.definitions_applied[0].layer == "business"


def test_no_matching_stage_gives_no_total_and_says_why(home, tmp_path):
    _drop(home, "ARR")
    rows = (DATA / "hubspot_deals.csv").read_text().replace("Closed Won", "Won")
    f = tmp_path / "renamed_stage.csv"
    f.write_text(rows)
    (home / "sources.yaml").write_text(f"files:\n  allowed_paths: ['{DATA}', '{tmp_path}']\n")
    r = _engine(home).reconcile_metrics("ARR", [SourceRef(system="file", object="deal", path=str(f))], YEAR)
    assert r.status == "needs_clarification" and r.calculations[0].value is None
    assert any("no record matches Gohvio's standard definition of ARR" in q for q in r.questions)


def test_a_text_only_standard_definition_is_still_not_calculated(engine, deals):
    r = engine.reconcile_metrics("Lead source", list(deals), YEAR)
    assert r.status == "needs_clarification" and r.calculations == [] and "has not defined" in r.summary


def test_the_dictionary_says_how_gohvio_mcp_calculates_the_standard_definition(home):
    _drop(home, "ARR")
    r = _engine(home).get_data_dictionary("ARR")
    assert r.status == "ok" and "Using Gohvio's standard definition" in r.summary
    assert "Gohvio MCP calculates it as: Sum of Amount on deals whose stage is Closed Won" in r.summary


def test_a_workflow_can_reconcile_a_standard_definition_and_says_so(home):
    _drop(home, "ARR")
    r = _engine(home).draft_workflow(WorkflowInput(
        name="ARR check", objective="Monthly ARR", kind="metric_reconciliation", terms=["ARR"],
        sources=[SourceRef(system="file", object="deal", path=str(DATA / "hubspot_deals.csv"))]))
    assert not any(c.cause == "COMMUNITY_DEFAULT" for c in r.findings)
    assert any("uses Gohvio's standard definition" in c.title for c in r.findings)
    rules = r.data["workflow"]["validation_rules"]
    assert "Gohvio standard definition (your definitions have no entry named ARR): ARR" in rules
    assert not any(x.startswith("definition approved") for x in rules)


def test_an_empty_period_is_a_true_zero_not_a_stage_problem(home, deals):
    _drop(home, "ARR")
    r = _engine(home).reconcile_metrics("ARR", list(deals), Period(start="2025-01-01", end="2025-03-31"))
    assert [c.value for c in r.calculations] == [0.0, 0.0]
    assert not any("no record matches" in q for q in r.questions)


def test_a_text_only_standard_term_is_not_offered_as_a_calculation(home):
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"].append({"term": "Lead source", "definition": "Where the lead came from"})
    p.write_text(yaml.safe_dump(d))
    q = _engine(home).get_data_dictionary("Lead source").questions
    assert any("explains the term but has no calculation" in x for x in q)
    assert not any("delete your entry" in x for x in q)


def test_customer_is_shown_as_a_whole_count(home, deals):
    r = _engine(home).reconcile_metrics("Customer", list(deals), YEAR)
    assert ".00" not in r.summary.split(":", 1)[1].split("Gap")[0]


def _one_file(home, tmp_path, text):
    f = tmp_path / "deals_edit.csv"
    f.write_text(text)
    (home / "sources.yaml").write_text(f"files:\n  allowed_paths: ['{DATA}', '{tmp_path}']\n")
    return [SourceRef(system="file", object="deal", path=str(f))]


def test_blank_close_dates_are_missing_data_not_a_zero(home, tmp_path):
    _drop(home, "ARR")
    lines = (DATA / "hubspot_deals.csv").read_text().splitlines()
    rows = [lines[0]] + [",".join(c if i != 4 else "" for i, c in enumerate(l.split(","))) for l in lines[1:]]
    src = _one_file(home, tmp_path, "\n".join(rows) + "\n")
    r = _engine(home).reconcile_metrics("ARR", src, YEAR)
    assert r.calculations[0].value is None
    assert any("no total is given because close_date is blank" in q for q in r.questions)


def test_an_unreadable_amount_counted_as_zero_is_said_in_the_answer(home, tmp_path):
    _drop(home, "ARR")
    text = (DATA / "hubspot_deals.csv").read_text().replace(",11000,", ",n/a,", 1)
    src = _one_file(home, tmp_path, text)
    r = _engine(home).reconcile_metrics("ARR", src, YEAR)
    assert any("counted as 0" in q for q in r.questions)


@pytest.mark.parametrize("name", ["ARR total", "Annual Recurring Revenue", "\uff21\uff32\uff32", "\u0410RR"])
def test_a_business_term_with_a_similar_name_is_pointed_out(home, deals, name):
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    next(t for t in d["terms"] if t["term"] == "ARR")["term"] = name
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).reconcile_metrics("ARR", list(deals), YEAR)
    assert LABEL in r.summary and any(f'Your business defines "{name}"' in q for q in r.questions)


@pytest.mark.parametrize("term", ["ARR", "Customer"])
def test_every_standard_answer_says_what_it_is_and_that_businesses_differ(home, deals, term):
    _drop(home, term)
    e = _engine(home)
    for text in (e.reconcile_metrics(term, list(deals), YEAR).summary, e.get_data_dictionary(term).summary):
        assert "Businesses define" in text and "approved_by" in text
    if term == "ARR":
        assert "Sales definition of ARR (booked value), not recognised revenue" in text
    wf = e.draft_workflow(WorkflowInput(name="Monthly check", objective="Monthly reconciliation", kind="metric_reconciliation", terms=[term],
                                        sources=[SourceRef(system="file", object="deal", path=str(DATA / "hubspot_deals.csv"))]))
    assert any("Businesses define" in c.title for c in wf.findings)


def test_no_period_is_said_and_a_count_gap_is_whole(home, deals):
    _drop(home, "ARR")
    e = _engine(home)
    assert "all close_date values (no period given)" in e.reconcile_metrics("ARR", list(deals)).summary
    assert "Gap -1 (" in e.reconcile_metrics("Customer", list(deals), YEAR).summary


def test_any_entry_naming_customer_or_client_is_asked_about(home, deals):
    """Emily, 14 Dec 2026: customers should match client; plurals and punctuation ignored. A wrong
    match only adds a question; a miss would wrongly say the business has not defined Customer."""
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"].append({"term": "Clients", "definition": "Who pays us"})
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).reconcile_metrics("Customer", list(deals), YEAR)
    assert any('Your business defines "Clients"' in q for q in r.questions)


@pytest.mark.parametrize("name", ["Annual Recurring Revenue", "Annual recurring revenue (ARR)", "Total ARR", "A.R.R.",
                                  "\uff21\uff32\uff32", "\u0410RR"])
def test_a_plainly_written_lookalike_is_still_asked_about(home, deals, name):
    """Hulk, round 3: a business entry with only term, definition and approved_by (kind "definition")
    under another spelling of ARR must still be pointed out, not passed over for the standard."""
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"] = [t for t in d["terms"] if t["term"] != "ARR"]
    d["terms"].append({"term": name, "definition": "Our recurring revenue", "approved_by": "CFO"})
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).reconcile_metrics("ARR", list(deals), YEAR)
    assert any(f'Your business defines "{name}"' in q for q in r.questions)


@pytest.mark.parametrize("name", ["Recurring revenue", "MRR", "Annual Run Rate", "Revenue"])
def test_recurring_revenue_is_not_taken_for_arr(home, deals, name):
    """Emily, 14 Dec 2026: "recurring revenue could refer to monthly. ARR = annual recurring revenue."
    These entries are not ARR, so Gohvio MCP does not ask about them; it uses the standard, labelled."""
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"] = [t for t in d["terms"] if t["term"] != "ARR"]
    d["terms"].append({"term": name, "definition": "Our own", "approved_by": "CFO"})
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).reconcile_metrics("ARR", list(deals), YEAR)
    assert LABEL in r.summary and not any("Your business defines" in q for q in r.questions)


def test_the_dictionary_also_asks_about_an_alias(home):
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"] = [x for x in d["terms"] if x["term"] != "ARR"]
    d["terms"].append({"term": "Annual Recurring Revenue", "definition": "Ours", "approved_by": "CFO"})
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).get_data_dictionary("ARR")
    assert r.status == "needs_clarification" and any('Your business defines "Annual Recurring Revenue"' in q
                                                     for q in r.questions)


@pytest.mark.parametrize("term,name", [("ARR", "Annual Recurring Revenue"), ("Customer", "Client")])
def test_a_workflow_draft_asks_about_an_alias_too(home, term, name):
    """Hulk, 14 Dec 2026: every tool asks the same question about an alias, workflows included."""
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"] = [x for x in d["terms"] if x["term"] != term]
    d["terms"].append({"term": name, "definition": "Ours", "approved_by": "CFO"})
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).draft_workflow(WorkflowInput(
        name="Monthly check", objective="Monthly reconciliation", kind="metric_reconciliation", terms=[term],
        sources=[SourceRef(system="file", object="deal", path=str(DATA / "hubspot_deals.csv"))]))
    assert r.status == "needs_clarification" and any(f'Your business defines "{name}"' in q for q in r.questions)


@pytest.mark.parametrize("topic", ["Customer", "customer reconciliation", "Customers"])
def test_business_context_shows_and_asks_about_an_alias_entry(home, topic):
    """Dr Strange, 14 Dec 2026: with only an approved "Clients" entry, Claude was told the business
    had no approved definitions for customer reconciliation. The context now shows the entry and asks."""
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"] = [x for x in d["terms"] if x["term"] != "Customer"]
    d["terms"].append({"term": "Clients", "definition": "Accounts with a paid invoice", "approved_by": "CFO"})
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).get_business_context(topic)
    assert r.status == "needs_clarification"
    assert [row["term"] for row in r.data["definitions"]] == ["Clients"]
    assert any('Your business defines "Clients", which may be what "Customer" means here' in q for q in r.questions)
    assert all(a.term != "Clients" for a in r.definitions_applied)  # not applied until confirmed


def test_business_context_does_not_ask_when_the_term_itself_is_defined(home):
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"].append({"term": "Customer", "definition": "An account with a won deal", "approved_by": "CFO"})
    d["terms"].append({"term": "Clients", "definition": "Accounts with a paid invoice", "approved_by": "CFO"})
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).get_business_context("Customer")
    assert not any("which may be what" in q for q in r.questions)


def test_business_context_recurring_revenue_topic_is_not_arr(home):
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"] = [x for x in d["terms"] if x["term"] != "ARR"]
    d["terms"].append({"term": "Annual Recurring Revenue", "definition": "Ours", "approved_by": "CFO"})
    p.write_text(yaml.safe_dump(d))
    assert not any("which may be what" in q for q in _engine(home).get_business_context("recurring revenue").questions)
    assert any("which may be what \"ARR\"" in q for q in _engine(home).get_business_context("ARR").questions)


def test_business_context_does_not_offer_a_removed_alias_entry(home):
    """Hulk, 14 Dec 2026: a "Clients" entry the business removed is not offered as Customer."""
    status = "removed"
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"].append({"term": "Clients", "definition": "Old", "approved_by": "CFO", "status": status})
    p.write_text(yaml.safe_dump(d))
    assert not any("which may be what" in q for q in _engine(home).get_business_context("Customer").questions)


@pytest.mark.parametrize("status,asked", [("active", True), ("removed", False), ("not_applicable", True)])
def test_every_tool_skips_an_alias_entry_the_business_removed(home, deals, status, asked):
    """Emily, 14 Dec 2026: "Yes, skip removed". Clients still counts as Customer; only an entry the
    business marked removed is skipped, the same in all four tools. not_applicable is still asked
    (Hulk): skipping it let the standard calculate a concept the business said does not apply."""
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"].append({"term": "Clients", "definition": "Accounts with a paid invoice", "approved_by": "CFO",
                       "status": status})
    p.write_text(yaml.safe_dump(d))
    e = _engine(home)
    wf = e.draft_workflow(WorkflowInput(name="Monthly check", objective="Monthly reconciliation",
                                        kind="metric_reconciliation", terms=["Customer"],
                                        sources=[SourceRef(system="file", object="deal",
                                                           path=str(DATA / "hubspot_deals.csv"))]))
    results = [e.reconcile_metrics("Customer", list(deals), YEAR), e.get_data_dictionary("Customer"),
               wf, e.get_business_context("customer reconciliation")]
    for r in results:
        assert any('"Clients"' in q for q in r.questions) is asked, r.tool


def test_a_not_applicable_arr_alias_is_asked_about_not_overridden(home, deals):
    """Hulk, 14 Dec 2026: the business marked "Annual Recurring Revenue" not_applicable; Gohvio MCP must ask,
    not silently calculate Gohvio's standard ARR."""
    p = home / "business/definitions.yaml"
    d = yaml.safe_load(p.read_text())
    d["terms"] = [x for x in d["terms"] if x["term"] != "ARR"]
    d["terms"].append({"term": "Annual Recurring Revenue", "definition": "Not used here", "approved_by": "CFO",
                       "status": "not_applicable"})
    p.write_text(yaml.safe_dump(d))
    r = _engine(home).reconcile_metrics("ARR", list(deals), YEAR)
    assert r.status == "needs_clarification"
    assert any('marked "Annual Recurring Revenue" not_applicable' in q and "disregard" in q for q in r.questions)
    assert not any("ask for" in q for q in r.questions)  # never suggests using an entry marked not applicable
