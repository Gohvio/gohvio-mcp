"""Gohvio's standard definitions that describe a number can be calculated (Emily, 13 Dec 2026,
option 1): a business that has not written its own ARR or Customer gets the number with
Gohvio's standard definition, and Lumi says so every time. A business entry, approved or
not, still comes first. Expected values are counted from the demo CSVs, not typed in."""
import csv
from pathlib import Path

import yaml

from conftest import DATA
from lumi.contracts import Period, SourceRef, WorkflowInput

YEAR = Period(start="2026-01-01", end="2026-12-31")
LABEL = "Gohvio's standard definition (your business has not defined"


def _engine(home):
    from lumi.engine import LumiEngine
    return LumiEngine(home)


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


def test_the_dictionary_says_how_lumi_calculates_the_standard_definition(home):
    _drop(home, "ARR")
    r = _engine(home).get_data_dictionary("ARR")
    assert r.status == "ok" and "Using Gohvio's standard definition" in r.summary
    assert "Lumi calculates it as: Sum of Amount on deals whose stage is Closed Won" in r.summary


def test_a_workflow_can_reconcile_a_standard_definition_and_says_so(home):
    _drop(home, "ARR")
    r = _engine(home).draft_workflow(WorkflowInput(
        name="ARR check", objective="Monthly ARR", kind="metric_reconciliation", terms=["ARR"],
        sources=[SourceRef(system="file", object="deal", path=str(DATA / "hubspot_deals.csv"))]))
    assert not any(c.cause == "COMMUNITY_DEFAULT" for c in r.findings)
    assert any("uses Gohvio's standard definition" in c.title for c in r.findings)
    rules = r.data["workflow"]["validation_rules"]
    assert "Gohvio standard definition (not defined by your business): ARR" in rules
    assert not any(x.startswith("definition approved") for x in rules)


def test_an_empty_period_is_a_true_zero_not_a_stage_problem(home, deals):
    _drop(home, "ARR")
    r = _engine(home).reconcile_metrics("ARR", list(deals), Period(start="2025-01-01", end="2025-03-31"))
    assert [c.value for c in r.calculations] == [0.0, 0.0]
    assert not any("no record matches" in q for q in r.questions)
