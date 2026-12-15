"""Draft a workflow specification and validate it. A draft is a proposal: it is
never scheduled, activated or executed by this server (there is no scheduler)."""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from gohvio_core.dictionary import core as dict_core

from .contracts import Finding, WorkflowInput, WorkflowSpec
from .knowledge import Knowledge, approve_question, has_approver_value

STEP_TEMPLATES: Dict[str, List[Dict[str, Any]]] = {
    "discrepancy_check": [
        {"do": "identify_discrepancies", "why": "Match records across the two sources and list disagreements"},
        {"do": "investigate_discrepancy", "why": "Attach evidence and the code-classified cause to each new one"},
        {"do": "report", "why": "Send new and still-open discrepancies to the named owner"},
    ],
    "metric_reconciliation": [
        {"do": "get_data_dictionary", "why": "Load the definition that applies and its version"},
        {"do": "reconcile_metrics", "why": "Compute the metric in each source with that definition"},
        {"do": "report", "why": "Report each value, the gap and the records behind it"},
    ],
    "guardrail_check": [
        {"do": "get_business_context", "why": "Load the business's active guardrails"},
        {"do": "run_guardrails", "why": "Evaluate them on each source (planned tool; not in this version)"},
        {"do": "report", "why": "Report failing records to the rule owner"},
    ],
}


def draft(wf: WorkflowInput, kn: Knowledge, connected: List[Dict[str, Any]]) -> Tuple[WorkflowSpec, List[Finding]]:
    checks: List[Finding] = []

    def fail(code: str, text: str) -> None:
        checks.append(Finding(id=f"v_{code}_{len(checks)}", kind="validation", title=text, cause=code))

    defs: List[str] = []
    standard_defs: List[str] = []  # Gohvio standard calculations: used, labelled, never "approved"
    for name in wf.terms:
        r = kn.term(name)
        unapproved = r.term if r and r.layer == "business" and not r.term.approved else \
            next((t for t in kn.business_entries(name) if not t.approved), None)
        if r is None:
            fail("NO_DEFINITION", f'"{name}" is not in the business definitions.')
        elif unapproved is not None and not (r.layer == "business" and r.term.approved):
            # Defined but unapproved: say so, even when a Gohvio default also exists.
            if unapproved.status == "active":
                fail("NOT_APPROVED", approve_question(name, dict_core.term_key(name) in kn.community["default_terms"],
                                                      calculable=kn.default_calculable(name)))
            elif unapproved.status == "proposed":
                fail("NOT_APPROVED", approve_question(name, dict_core.term_key(name) in kn.community["default_terms"],
                                                      proposed=True, has_value=has_approver_value(unapproved.approved_by),
                                                      calculable=kn.default_calculable(name)))
            else:
                fail("NOT_APPROVED", f'"{name}" is {unapproved.status}, so it is not approved.')
        elif r.layer != "business" and r.term.compute is not None and wf.kind == "metric_reconciliation":
            # Gohvio's standard calculation (Emily, 13 Dec 2026): usable, and said every time.
            standard_defs.append(r.term.term)
            checks.append(Finding(id=f"v_NOTE_{len(checks)}", kind="validation", cause="CONFLICT_NOTE",
                                  title=f'"{name}" uses Gohvio\'s standard definition ({r.term.calculation}) because '
                                        f'your definitions have no entry named "{r.term.term}". ' + (kn.standard_note(name) or
                                        "Add your own to definitions.yaml to change it.")))
            if alike := kn.lookalike(name):  # same question as reconcile_metrics and get_data_dictionary
                fail("LOOKALIKE", kn.not_applicable_question(r.term.term, alike) or
                     f'Your business defines "{alike}". If that is what you mean by "{r.term.term}", '
                     f'use "{alike}" in this workflow instead; otherwise it uses Gohvio\'s standard definition.')
        elif r.layer != "business":
            fail("COMMUNITY_DEFAULT", f'"{name}" only has Gohvio\'s standard definition; the business has not defined it.')
        elif conflict := kn.term_conflict(name):
            fail("CONFLICT", conflict)
        else:
            defs.append(f"{r.term.term} v{r.term.version}")
            for q in kn.term_questions(name):  # e.g. a losing unapproved rival: flagged, not blocking
                checks.append(Finding(id=f"v_NOTE_{len(checks)}", kind="validation", title=q, cause="CONFLICT_NOTE"))
            if wf.kind == "metric_reconciliation" and r.term.compute is None:
                fail("NO_COMPUTE", f'"{name}" has no compute block, so code cannot calculate it.')
    if wf.kind == "metric_reconciliation" and not wf.terms:
        fail("NO_DEFINITION", "A metric reconciliation needs the term it reconciles.")
    if wf.kind == "discrepancy_check" and (len(wf.sources) != 2 or wf.sources[0].object != wf.sources[1].object):
        fail("SOURCES", "A discrepancy check needs exactly two sources of the same object.")
    status = {c["system"]: c for c in connected}
    for s in wf.sources:
        c = status.get(s.system, {})
        if s.system in ("hubspot", "salesforce"):
            chk = c.get("read_check") or {}
            if chk.get("status") == "unverified" and c.get("credential_found"):
                # Configured, not pinged here: shown, never blocks. get_connected_sources checks access.
                checks.append(Finding(id=f"v_NOTE_{len(checks)}", kind="validation", cause="CONFLICT_NOTE",
                                      title=f"{s.system} is configured but unverified: run get_connected_sources "
                                            "to check read access before relying on this workflow."))
            elif chk.get("status") != "ready":
                fail("NOT_CONNECTED", f"{s.system} is not connected ({chk.get('status', 'unverified')}): "
                                      f"{(chk.get('detail') or 'no read check has succeeded').rstrip('.')}.")
        if s.system == "records":
            fail("RECORDS_SOURCE", "A recurring workflow cannot depend on records pasted in once; "
                                   "use a connected system or a file location.")
    rule_ids = sorted({rid for name in wf.terms if (r := kn.term(name)) and r.layer == "business" and r.term.approved
                       for rid in r.term.rule_ids})
    spec = WorkflowSpec(
        name=wf.name, objective=wf.objective,
        trigger={"type": wf.trigger, "detail": wf.schedule or "manual"},
        data_sources=[{"system": s.system, "object": s.object, "access_needed": "read_only"} for s in wf.sources],
        definitions_required=defs + [f"{d} (Gohvio standard)" for d in standard_defs] or list(wf.terms),
        steps=[{"n": i + 1, **st} for i, st in enumerate(STEP_TEMPLATES[wf.kind])],
        validation_rules=[f"guardrail:{r}" for r in rule_ids] + [f"definition approved: {d}" for d in defs]
                         + [f"Gohvio standard definition (your definitions have no entry named {d}): {d}" for d in standard_defs],
        expected_outputs=[{"type": "report", "to": wf.notify or "the workflow owner (to be named)"}],
        schedule_proposed=wf.schedule if wf.trigger == "schedule" else None,
        failure_conditions=["a source is not connected or refuses the credential",
                            "a required definition is missing or changed, or a business definition is not approved",
                            "no shared key between sources (discrepancy check)",
                            "a source exceeds 10,000 records (pull refused, never partial)"],
        approvals=[{"step": "activate this workflow", "who": "the business owner of each definition used"
                    + (" (Gohvio's standard definitions have no business owner: the person who activates it)"
                       if standard_defs else "")},
                   {"step": "any change to a source system", "who": "two people (not available in this version)"}],
        execution_permissions={"level": "L2 propose", "writes": False, "sends": False,
                               "note": "This server cannot run, schedule or activate workflows."},
        audit={"log_every_run": True, "record_versions": ["community release", "business rules", "definitions"],
               "keep_evidence_days": 90},
    )
    return spec, checks
