"""Gohvio MCP runtime (layer 3): the eight operations, independent of any MCP SDK
or AI client. Every operation returns a `Result`, writes one audit line and
never writes to a source system.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from gohvio_core.dictionary import core as dict_core
from gohvio_core.guardrails.rules_engine import RulesEngine
from gohvio_connectors.base import ConnectorError

from . import audit, chat_guardrails as chat_gr, discrepancies as disc, metrics, workflows
from .contracts import (Action, Approval, Certainty, DefinitionApplied, ErrorInfo, Finding, Period, Result,
                        RootCause, SourceRef, SourceUsed, Versions, WorkflowInput)
from .instance import Instance, InstanceError
from .knowledge import DECLINED, Knowledge, KnowledgeError, Term, approve_question, has_approver_value, show, load as load_knowledge, _community
from .safety import NOTHING_CHANGED, SAFETY_RULES, clip, scan_untrusted

VERSION = "0.2.4"
MAX_CHECK_SOURCES = 4  # check_guardrails: sources read in one call
_CORE_COMMIT_FILE = Path(__file__).resolve().parent.parent / "gohvio_core" / "SOURCE_COMMIT"

CAUSE_PLAIN = {
    "missing_in_source": "the record exists in one system only",
    "format_mismatch": "the values differ only in formatting",
    "duplicate_key": "more than one record shares this key",
    "stale_value": "one system was updated more recently",
    "definition_mismatch": "the field is not mapped to the business definition in both systems",
    "genuine_conflict": "the two systems disagree",
}
ACTION_FOR_CAUSE = {
    "missing_in_source": "Decide whether the record should exist in both systems, and fix the sync or entry process.",
    "format_mismatch": "Agree one format for this field and standardise it at entry.",
    "duplicate_key": "Merge or retire the duplicate records before reconciling this one.",
    "stale_value": "Confirm the newer value with its owner; check the sync direction for this field.",
    "definition_mismatch": "Map the field to the business definition in both systems.",
    "genuine_conflict": "Ask the field's owner which value is right, then correct the other system.",
}
PROPOSAL_PLAIN = {"update_field": "update one field", "decide_owner": "decide which system owns this field",
                  "review_missing_record": "review a record that exists in one system only"}
READ_ONLY = Approval(required=False, note=NOTHING_CHANGED)


class GohvioEngine:
    def __init__(self, home: Path, connector_factory: Optional[Callable[[str], Any]] = None,
                 chat: Optional[chat_gr.ChatGuardrails] = None):
        self.inst = Instance(home, connector_factory)
        # Guardrails added in the chat (drafts until approved). Default: the installation's .gohvio folder (or its .lumi folder from before the rename).
        self.chat = chat or chat_gr.ChatGuardrails(chat_gr.local_state_dir(self.inst.home), volume=False, online=False)
        self._kn: Optional[Knowledge] = None
        self.config_error: Optional[KnowledgeError] = None
        self._stamp: Tuple = ()
        self._refresh()

    # ---------- business rules: reloaded when the files change ----------
    def _business_stamp(self) -> Tuple:
        biz = self.inst.home / "business"
        files = tuple(sorted((str(p), p.stat().st_mtime_ns) for p in biz.rglob("*") if p.is_file())) \
            if biz.is_dir() else ()
        return files + (self.chat.stamp(),)

    def _refresh(self) -> None:
        stamp = self._business_stamp()
        if stamp == self._stamp and (self._kn or self.config_error):
            return
        self._stamp = stamp
        try:
            self._kn, self.config_error = load_knowledge(self.inst.home, self.chat.approved_rules()), None
        except chat_gr.ChatGuardrailError as e:
            self._kn, self.config_error = None, KnowledgeError(e.message, e.next_step)
        except KnowledgeError as e:
            self._kn, self.config_error = None, e

    @property
    def kn(self) -> Knowledge:
        self._refresh()
        if self._kn is None:
            raise self.config_error  # type: ignore[misc]
        return self._kn

    # ---------- plumbing ----------
    def versions(self, terms: Optional[Dict[str, int]] = None) -> Versions:
        core = _CORE_COMMIT_FILE.read_text().strip()[:12] if _CORE_COMMIT_FILE.exists() else "unknown"
        if self._kn is None:
            return Versions(gohvio_mcp=VERSION, community=_community()["release"], core_commit=core,
                            business_rules="invalid", terms={})
        k = self._kn
        return Versions(gohvio_mcp=VERSION, community=k.community["release"], core_commit=core,
                        business_rules=f"v{k.definitions.version}/{k.guardrails.version}#{k.fingerprint}",
                        terms=terms or {})

    def _run(self, tool: str, args: Dict[str, Any], fn: Callable[[], Result],
             decision: Optional[Dict[str, Any]] = None) -> Result:
        t0 = time.monotonic()
        try:
            res = fn()
        except (ConnectorError, metrics.MetricError) as e:
            res = self._error(tool, e.code, e.message, e.next_step)
        except KnowledgeError as e:
            res = self._error(tool, "CONFIG_INVALID", e.message, e.next_step)
        except chat_gr.ChatGuardrailError as e:
            res = self._error(tool, "INVALID_INPUT", e.message, e.next_step)
        except InstanceError as e:
            res = self._error(tool, "CONFIG_INVALID", e.message, e.next_step)
        except Exception as e:  # never crash the client or skip the audit line
            res = self._error(tool, "INTERNAL", f"Unexpected error ({type(e).__name__}). {NOTHING_CHANGED}",
                              "Report it with the audit_id; the input data may have an unusual format.")
        if res.versions is None:
            res.versions = self.versions()
        res.audit_id = audit.write(self.inst.home, tool, args, res.model_dump(mode="json"),
                                   int((time.monotonic() - t0) * 1000), decision)
        return res

    def _error(self, tool: str, code: str, message: str, next_step: str = "") -> Result:
        return Result(status="error", tool=tool, tenant=self.inst.tenant, summary=message,
                      error=ErrorInfo(code=code, message=message, next_step=next_step), approval=READ_ONLY)

    def _base(self, tool: str, status: str, summary: str, **kw: Any) -> Result:
        kw.setdefault("approval", READ_ONLY)
        return Result(status=status, tool=tool, tenant=self.inst.tenant, summary=summary, **kw)

    @staticmethod
    def _used(t: Any) -> SourceUsed:
        return SourceUsed(name=t.name, system=t.system, object=t.object, records=int(len(t.frame)),
                          pulled_at=t.pulled_at, notes=list(t.notes))

    def _applied(self, names: List[str], business_only: bool = False) -> List[DefinitionApplied]:
        out, seen = [], set()
        for n in names:
            key = dict_core.term_key(n)
            if key in seen or self.kn.term_conflict(n):  # equals: nothing is applied, so nothing is listed
                continue
            seen.add(key)
            r = self.kn.term(n)
            if r and r.layer == "business" and not r.term.approved:  # not approved: not applied
                continue
            if r and not (business_only and r.layer != "business"):
                out.append(DefinitionApplied(term=r.term.term, version=r.term.version, status=r.term.status,
                                             approved=r.layer == "business" and r.term.approved,
                                             approved_by=r.term.approved_by if r.layer == "business" else "",
                                             layer=r.layer))
        return out

    def _pair(self, a: SourceRef, b: SourceRef):
        if a.object != b.object:
            raise ConnectorError("INVALID_INPUT", f"Both sources must be the same object (got {a.object} and {b.object}).",
                                 "Pass two sources of the same object, for example account and account.")
        return self.inst.load(a), self.inst.load(b)

    # ---------- guardrails over the records a tool read ----------
    def _guardrail_check(self, tables: List[Any], examples: int = 3) -> Dict[str, Any]:
        """Every guardrail that applies (guardrails.yaml, and chat guardrails the user approved) run
        on every record of each source, in code. A draft is never run."""
        out: List[Dict[str, Any]] = []
        for t in tables:
            for rule in self.kn.rules_for(t.object):
                eng = RulesEngine()
                dq = eng.add_rule_from_dict(rule.model_dump(exclude_none=True, exclude={"object", "term"}))
                res = eng.execute_rule(t.frame, dq)
                row = {"rule_id": rule.rule_id, "name": clip(rule.name, 120), "source": t.name,
                       **self.kn.rule_origin(rule.rule_id)}
                if not res.get("evaluated", True):
                    row["not_checked"] = clip(str(res.get("message", "")), 160)
                else:
                    idx = res.get("violation_indices", [])
                    row.update(failing_records=int(res.get("violations", len(idx))), checked_records=int(len(t.frame)),
                               # the record's own ID in its system, so the user can find it there
                               examples=[clip(disc._meta(t, i, "source_id") or f"row {i + 1}", 120) for i in idx[:examples]])
                out.append(row)
        failures = sum(r.get("failing_records", 0) for r in out)
        ran = [r for r in out if "not_checked" not in r]
        unchecked = len(out) - len(ran)
        if not out:
            note = "No guardrails apply to these records."
        elif not ran:
            note = f"Guardrails: nothing could be checked; {unchecked} rule(s) need columns these records don't have."
        else:  # per rule and source: one record failing two rules is two failures
            note = (f"Guardrails, on every record read: {failures} failure(s) across {len(ran)} rule check(s)"
                    + (f"; {unchecked} not checked (missing columns)" if unchecked else "") + ".")
        return {"results": out, "summary": note}

    # ---------- guardrail check on any sources, one is enough ----------
    def check_guardrails(self, sources: List[SourceRef]) -> Result:
        """Run every applicable guardrail on every record of each source. Read only; drafts never run."""
        def go() -> Result:
            if not 1 <= len(sources) <= MAX_CHECK_SOURCES:
                raise ConnectorError("INVALID_INPUT", f"Pass 1 to {MAX_CHECK_SOURCES} sources (got {len(sources)}).",
                                     "Check one source, or up to four at a time; run again for more.")
            dumps = [s.model_dump() for s in sources]
            if any(d in dumps[:i] for i, d in enumerate(dumps)):
                raise ConnectorError("INVALID_INPUT", "The same source was passed more than once.",
                                     "Pass each source once.")
            tables = [self.inst.load(s) for s in sources]
            names = [t.name for t in tables]
            if len(set(names)) < len(names):
                raise ConnectorError("INVALID_INPUT", "Two sources have the same name, so their results could not "
                                     "be told apart.", "Give each records source its own label.")
            gr = self._guardrail_check(tables, examples=10)
            rows = gr["results"]
            bare = sorted({t.object for t in tables if not self.kn.rules_for(t.object)})
            failing = sorted((r for r in rows if r.get("failing_records")), key=lambda r: -r["failing_records"])
            drafts = len(self.chat.drafts())
            parts = [gr["summary"]] if rows else []
            parts += [f"{r['name']} ({r['source']}): {r['failing_records']} of {r['checked_records']} records."
                      for r in failing[:5]]
            if len(failing) > 5:
                parts.append(f"{len(failing) - 5} more failing rule(s) in `guardrails`.")
            if bare:  # never an all-clear for records no rule looked at
                parts.append(f"No guardrails apply to {', '.join(bare)} records, so they were not checked.")
            if drafts:
                parts.append(f"{drafts} draft guardrail(s) from the chat are not applied until approved.")
            unchecked = [f"{r['source']}: {r['not_checked']}" for r in rows if "not_checked" in r]
            status = "needs_clarification" if bare else "partial" if unchecked else "ok"
            q = ([f"Which rules should {', '.join(bare)} records meet? Paste them in the chat (add_guardrails) or "
                  "add them to business/guardrails.yaml."] if bare else [])
            return self._base("check_guardrails", status, " ".join(parts), questions=q,
                              sources=[self._used(t) for t in tables],
                              untrusted_content=[f for t in tables for f in scan_untrusted(t.frame, t.name)],
                              certainty=Certainty(not_covered=unchecked), data={"guardrails": rows})
        return self._run("check_guardrails", {"sources": [s.model_dump() for s in sources]}, go)

    # ---------- 1. business context ----------
    def get_business_context(self, topic: Optional[str] = None) -> Result:
        def go() -> Result:
            kn = self.kn
            terms = [t for t in kn.definitions.terms
                     if not topic or dict_core.mentions(t.term, topic) or dict_core.mentions(t.definition, topic)
                     or dict_core.term_key(topic) == dict_core.term_key(t.term)]
            rules = [r for r in kn.guardrails.rules
                     if not topic or dict_core.mentions(f"{r.name} {r.description} {r.term or ''}", topic)]
            methods = {k: {"title": m["title"], "summary": m["summary"], "version": m["version"]}
                       for k, m in kn.community["methods"].items()}
            if topic:  # only this topic's questions
                q = list(dict.fromkeys(x for t in terms for x in kn.term_questions(t.term)))
            else:
                q = kn.conflicts()
            drafts = self.chat.drafts()
            if drafts:
                q.append(f"{len(drafts)} guardrail(s) added in the chat are drafts and are not applied. "
                         + ("To apply them, call approve_guardrails for a one-time link where you approve them with "
                            "the owner key." if self.chat.approval_url else
                            "To apply them, approve them with approve_guardrails and your name."))
            if not kn.definitions.terms:
                q.append("This business has no definitions yet. Add its terms (ARR, Customer, ...) to "
                         "business/definitions.yaml; the demo installation shows the format.")
            alias = [(std, t) for std, t in (kn.alias_entries(topic) if topic else []) if t not in terms]
            terms += [t for _, t in alias]  # the business's own entry under another name (Emily, 14 Dec 2026)
            q += [kn.not_applicable_question(std, t.term) or
                  f'Your business defines "{t.term}", which may be what "{std}" means here. Confirm it before '
                  f'using it; otherwise Gohvio\'s standard definition of "{std}" applies.' for std, t in alias]
            if kn.definitions.terms and topic and not terms and (s := kn.suggest(topic)):
                q.append(f'No definition matches "{topic}". Did you mean "{s}"?')
            data = {
                "precedence": ["core safety rules (cannot be overridden)",
                               "business definitions with approved_by filled in, and business guardrails",
                               "Gohvio's standard definitions, community methods and starter playbooks"],
                "precedence_conflicts": kn.precedence_conflicts(),
                "safety_rules": SAFETY_RULES,
                "definitions": [self._dictionary_row(t, "business") for t in terms if t.approved],
                "not_applied": [self._dictionary_row(t, "business") for t in terms if not t.approved],
                "guardrails": [{**r.model_dump(exclude_none=True), **kn.rule_origin(r.rule_id)} for r in rules],
                "guardrail_drafts": [{"rule_id": e.get("rule_id"), "rule": chat_gr.describe(e.get("rule") or {}),
                                      "from_text": e.get("from_text", "")} for e in drafts],
                "chat_guardrails_saved": self.chat.persistence(),
                "business_playbooks": sorted(kn.playbooks),
                "community_methods": methods,
                "starter_playbooks": sorted(kn.community["playbooks"]),
            }
            waiting = bool(alias) or any(not t.approved and t.status not in DECLINED for t in terms)
            return self._base("get_business_context",
                              "needs_clarification" if waiting else "ok" if (terms or rules or not topic) else "no_data",
                              f"{len(terms)} business definition(s), {sum(t.approved for t in terms)} approved, and {len(rules)} guardrail(s)"
                              + (f" about '{topic}'" if topic else "") + (f"; {len(q)} open question(s)." if q else "."),
                              # an alias entry is not applied until the user confirms it
                              definitions_applied=self._applied([t.term for t in terms if all(t is not a for _, a in alias)]),
                              data=data, questions=q)
        return self._run("get_business_context", {"topic": topic}, go)

    def _waits_over_default(self, t: Term) -> bool:
        """An unapproved business entry where a Gohvio default exists: Gohvio MCP asks instead of using
        the default (Emily, 13 Dec 2026)."""
        key = dict_core.term_key(t.term)
        return (not t.approved and t.status not in DECLINED and key in self.kn.community["default_terms"]
                and not any(x.approved for x in self.kn.business_entries(t.term)))

    @staticmethod
    def _dictionary_row(term: Term, layer: str) -> Dict[str, Any]:
        """One dictionary row. `status` and `approved` are always present.

        `model_dump(exclude_defaults=True)` would drop `status: active`, and a
        row with no status reads as an ordinary active definition. `approved`
        is a property, so it is set here rather than taken from the dump.
        """
        row = term.model_dump(exclude_defaults=True)
        row["layer"] = layer
        row["status"] = term.status
        row["approved_by"] = term.approved_by
        row["approved"] = layer == "business" and term.approved
        return row

    # ---------- 2. data dictionary ----------
    def get_data_dictionary(self, term: Optional[str] = None) -> Result:
        def go() -> Result:
            kn = self.kn
            conflicts = kn.precedence_conflicts()
            if term:
                r = kn.term(term)
                if not r:
                    s = kn.suggest(term)
                    return self._base("get_data_dictionary", "no_data",
                                      f'"{term}" is not defined by this business or in Gohvio\'s standard definitions.',
                                      questions=[f'Did you mean "{s}"?' if s else
                                                 f'How does your business define "{term}"? Add it to definitions.yaml.'])
                business = kn.business_entries(term)
                not_applied = [self._dictionary_row(t, "business") for t in business if not t.approved]
                # Two approved definitions are equals: show both, apply neither.
                if kn.term_conflict(term):
                    entries = [self._dictionary_row(t, "business") for t in business if t.approved]
                    return self._base("get_data_dictionary", "needs_clarification",
                                      f'"{term}" has {len(entries)} approved definitions. They are equals, so none is applied.',
                                      definitions_applied=[],
                                      data={"terms": entries, "not_applied": not_applied,
                                            "precedence_conflicts": conflicts},
                                      questions=kn.term_questions(term))
                # An unapproved business entry is not a definition to use, even when nothing else exists.
                if r.layer == "business" and not r.term.approved:
                    declined = r.term.status in DECLINED
                    return self._base(
                        "get_data_dictionary", "needs_clarification",
                        (f'"{r.term.term}" is marked {r.term.status} by this business, so no definition applies '
                         "and Gohvio's standard definition is not used." if declined else
                         f'"{r.term.term}" is not approved, so it is not returned as a definition to use.'
                         + (" Gohvio's standard definition is shown for reference; it is not applied."
                            if kn.community["default_terms"].get(dict_core.term_key(term)) else "")),
                        definitions_applied=[],
                        data={"terms": [], "not_applied": not_applied, "precedence_conflicts": conflicts,
                              **({"community_default": self._dictionary_row(d, "community_default")}
                                 if not declined and (d := kn.community["default_terms"].get(dict_core.term_key(term)))
                                 else {})},
                        questions=[] if declined else kn.term_questions(term) or [
                            approve_question(term, bool(kn.community["default_terms"].get(dict_core.term_key(term))),
                                             calculable=kn.default_calculable(term))])
                entries = [self._dictionary_row(r.term, r.layer)]
                if r.layer == "community_default":
                    summary = (f'Using Gohvio\'s standard definition of "{r.term.term}": your definitions have no '
                               "entry with that name. Add it to definitions.yaml to use your own.")
                    if r.term.compute is not None:
                        summary += f" Gohvio MCP calculates it as: {r.term.calculation} {kn.standard_note(r.term.term)}".rstrip()
                else:
                    summary = f'1 approved definition: "{r.term.term}" (approved_by: {show(r.term.approved_by)}).'
                alike = kn.lookalike(term) if r.layer == "community_default" else None
                ask = [kn.not_applicable_question(r.term.term, alike) or
                       f'Your business defines "{alike}". If that is what you mean by "{r.term.term}", ask for '
                       f'"{alike}" instead; this answer uses Gohvio\'s standard definition.'] if alike else []
                return self._base("get_data_dictionary", "needs_clarification" if ask else "ok", summary,
                                  definitions_applied=self._applied([r.term.term]),
                                  data={"terms": entries, "not_applied": not_applied,
                                        "precedence_conflicts": conflicts},
                                  questions=ask + kn.term_questions(term))
            written = {dict_core.term_key(t.term) for t in kn.definitions.terms}
            entries = [self._dictionary_row(t, "business") for t in kn.definitions.terms if t.approved]
            not_applied = [self._dictionary_row(t, "business") for t in kn.definitions.terms if not t.approved]
            defaults = [self._dictionary_row(t, "community_default")
                        for k, t in sorted(kn.community["default_terms"].items()) if k not in written]
            # Shown for reference only: the business wrote these terms but has not approved them.
            waits = {dict_core.term_key(t.term) for t in kn.definitions.terms if self._waits_over_default(t)}
            reference = [self._dictionary_row(t, "community_default")
                         for k, t in sorted(kn.community["default_terms"].items()) if k in waits]
            waiting = [t for t in kn.definitions.terms if not t.approved and t.status not in DECLINED]
            summary = (f"{len(entries)} approved business term(s); {len(defaults)} Gohvio standard definition(s) in use for "
                       "terms with no entry of that name in your definitions.")
            if not_applied:
                summary += f" {len(not_applied)} business term(s) are not approved and are not applied."
            return self._base("get_data_dictionary", "needs_clarification" if waiting else "ok", summary,
                              definitions_applied=self._applied([e["term"] for e in entries + defaults]),
                              data={"terms": entries + defaults, "not_applied": not_applied,
                                    "community_default": reference, "precedence_conflicts": conflicts},
                              questions=kn.conflicts())
        return self._run("get_data_dictionary", {"term": term}, go)

    # ---------- 3. connected sources ----------
    def get_connected_sources(self) -> Result:
        def go() -> Result:
            c = self.inst.connected(check=True)
            bits = []
            failed = False
            for x in c:
                if x["system"] not in ("hubspot", "salesforce"):
                    continue
                chk = dict(x["read_check"], detail=x["read_check"]["detail"].rstrip("."))
                if chk["status"] == "ready":
                    bits.append(f"{x['system']}: ready ({chk['detail']})")
                elif chk["status"] == "not_ready":
                    failed = True
                    bits.append(f"{x['system']}: not ready ({chk['detail']})")
                else:
                    bits.append(f"{x['system']}: unverified ({chk['detail']})")
            return self._base("get_connected_sources", "partial" if failed else "ok",
                              "CRM: " + "; ".join(bits) + ". A source is ready only after a read check succeeds. "
                              "Files in the allowed folders and records you pass in are always available.",
                              data={"sources": c})
        return self._run("get_connected_sources", {}, go)

    # ---------- 4. identify discrepancies ----------
    def identify_discrepancies(self, source_a: SourceRef, source_b: SourceRef, offset: int = 0) -> Result:
        def go() -> Result:
            ta, tb = self._pair(source_a, source_b)
            c = disc.compare(self.kn, source_a, source_b, ta, tb)
            flags = scan_untrusted(ta.frame, c.name_a) + scan_untrusted(tb.frame, c.name_b)
            page = c.items[offset:offset + disc.RESULT_CAP]
            key = c.pair.get("key")
            not_covered = [f"{x['field']}: {x['reason']}" for x in c.pair.get("fields_skipped", [])]
            only_a, only_b = sorted(set(ta.frame.columns) - set(tb.frame.columns)), \
                sorted(set(tb.frame.columns) - set(ta.frame.columns))
            if only_a:
                not_covered.append(f"Not compared, only in {c.name_a}: {', '.join(only_a)}.")
            if only_b:
                not_covered.append(f"Not compared, only in {c.name_b}: {', '.join(only_b)}.")
            status = "ok" if key else "no_data"
            gr = self._guardrail_check([ta, tb])
            if c.pair.get("too_large"):
                status, not_covered = "partial", not_covered + [c.pair["too_large_reason"]]
            return self._base(
                "identify_discrepancies", status, f"{disc.summary(c)} {gr['summary']}", sources=[self._used(ta), self._used(tb)],
                findings=[disc.to_finding(c, d) for d in page], root_causes=disc.root_causes(c.items),
                certainty=Certainty(key=key, matched_records=c.pair.get("matched"), not_covered=not_covered),
                truncated=len(c.items) > offset + len(page), untrusted_content=flags,
                questions=[] if key else ["Which field identifies the same record in both systems?"],
                data={"total_discrepancies": len(c.items), "offset": offset,
                      "repeated_keys": {c.name_a: c.pair.get("repeats_a"), c.name_b: c.pair.get("repeats_b")},
                      "fields_compared": c.pair.get("fields_compared"),
                      "money_gaps": [{"field": m["field"], "gap": m["dollar_gap"]}
                                     for m in c.pair.get("field_mismatches", []) if m.get("is_money")],
                      "guardrails": gr["results"]},
                recommended_actions=[Action(action="Investigate the largest group first with investigate_discrepancy.",
                                            requires_approval=False)] if c.items else [])
        return self._run("identify_discrepancies", {"source_a": source_a.model_dump(), "source_b": source_b.model_dump(),
                                                    "offset": offset}, go)

    # ---------- 5. reconcile metrics ----------
    def reconcile_metrics(self, term: str, sources: List[SourceRef], period: Optional[Period] = None) -> Result:
        def go() -> Result:
            kn = self.kn
            if len(sources) not in (1, 2):
                raise ConnectorError("INVALID_INPUT", f"Pass one or two sources (got {len(sources)}).",
                                     "Reconcile two sources at a time; run again for a third.")
            r = kn.term(term)
            standard = r is not None and r.layer == "community_default" and r.term.compute is not None
            if r is None or (r.layer != "business" and not standard):
                s = kn.suggest(term)
                return self._base("reconcile_metrics", "needs_clarification",
                                  f'This business has not defined "{term}", so it cannot be reconciled.',
                                  questions=[f'Did you mean "{s}"?' if s else f'How does your business define "{term}"? '
                                             "Add it, with a compute block, to definitions.yaml."])
            t = r.term
            if t.status in DECLINED:  # the business said this term does not apply: nothing to ask
                return self._base("reconcile_metrics", "needs_clarification",
                                  f'"{t.term}" is marked {t.status} by this business; nothing was calculated.')
            if t.status == "proposed":
                return self._base("reconcile_metrics", "needs_clarification",
                                  f'"{t.term}" is proposed in this business; nothing was calculated.',
                                  questions=[approve_question(t.term, dict_core.term_key(t.term) in kn.community["default_terms"],
                                                              proposed=True, has_value=has_approver_value(t.approved_by),
                                                              calculable=kn.default_calculable(t.term))])
            conflict = kn.term_conflict(t.term)
            if not standard and (conflict or not t.approved or t.compute is None):
                why = "has conflicting definitions" if conflict else \
                    "is not approved (no approver)" if not t.approved else "has no compute block"
                return self._base("reconcile_metrics", "needs_clarification", f'"{t.term}" {why}; nothing was calculated.',
                                  questions=[conflict or (approve_question(t.term, dict_core.term_key(t.term)
                                                                           in kn.community["default_terms"],
                                                                           calculable=kn.default_calculable(t.term))
                                                          if not t.approved else '') or f'Give "{t.term}" a compute block (object, '
                                             "aggregate, measure, filters, date_field)."])
            if any(s.object != t.compute.object for s in sources):
                raise ConnectorError("INVALID_INPUT", f'"{t.term}" is computed on {t.compute.object} records.',
                                     f"Pass {t.compute.object} sources.")
            tables = [self.inst.load(s) for s in sources]
            calcs, notes, subs = [], [], []
            for tb in tables:
                calc, n, sub = metrics.compute(tb, t.compute, period, t.term)
                if standard and len(tb.frame) and not metrics.included(tb, t.compute, None)[0].any():
                    # Gohvio's standard filter may not match how this CRM names the stage: no 0 total.
                    calc.value = None
                    n.append(f"{tb.name}: no record matches Gohvio's standard definition of {t.term} "
                             f"({metrics.describe(t.compute)}), so no total is given. If your CRM names that stage "
                             "differently, add your own definition to definitions.yaml.")
                elif calc.records == 0 and any("is blank or unreadable" in x for x in n):
                    # Nothing counted only because dates are missing: missing data, never a 0 total.
                    calc.value = None
                    n.append(f"{tb.name}: no total is given because {t.compute.date_field} is blank or unreadable "
                             "on every record the definition counts.")
                calcs.append(calc); notes += n; subs.append(sub)
            findings: List[Finding] = []
            causes: List[Any] = []
            gap = None
            if len(calcs) == 2 and None not in (calcs[0].value, calcs[1].value):
                gap = round(calcs[1].value - calcs[0].value, 2)
                findings, causes, extra = self._explain_gap(t, sources, tables, subs, period)
                notes += extra
            fmt = "{:,.0f}" if t.compute.aggregate != "sum" else "{:,.2f}"
            summary = "; ".join(f"{c.source}: " + (fmt.format(c.value) if c.value is not None else "no total")
                                + f" from {c.records} records" for c in calcs)
            if gap is not None:
                summary += f". Gap {fmt.format(gap) if gap < 0 else '+' + fmt.format(gap)} ({calcs[1].source} minus {calcs[0].source})."
            q = [n for n in notes if any(k in n for k in ("currenc", "no record matches Gohvio", "counted as 0",
                                                          "no total is given because"))]
            if standard and (alike := kn.lookalike(term)) and dict_core.term_key(alike) != dict_core.term_key(term):
                q.append(kn.not_applicable_question(t.term, alike) or
                         f'Your business defines "{alike}". If that is what you mean by "{t.term}", ask for "{alike}" '
                         f"instead; this answer uses Gohvio's standard definition of {t.term}.")
            desc = metrics.describe(t.compute)
            if period is None and t.compute.date_field:  # say it: no period means every date counts
                desc = desc.replace(f", period on {t.compute.date_field}",
                                    f", all {t.compute.date_field} values (no period given)")
            label = (f"{t.term}, Gohvio's standard definition (your definitions have no entry named {t.term})"
                     if standard else f"{t.term}, approved_by {show(t.approved_by)}")
            gr = self._guardrail_check(tables)
            return self._base("reconcile_metrics", "needs_clarification" if q else "partial" if notes else "ok",
                              f'{label} ({desc}): {summary.rstrip(".")}.'
                              + (f" {kn.standard_note(t.term)}" if standard and kn.standard_note(t.term) else "")
                              + f" {gr['summary']}",
                              questions=q + kn.term_questions(t.term),
                              untrusted_content=[f for x in tables for f in scan_untrusted(x.frame, x.name)],
                              sources=[self._used(x) for x in tables], period=period,
                              definitions_applied=self._applied([term], business_only=not standard), calculations=calcs,
                              findings=findings, root_causes=causes, certainty=Certainty(not_covered=notes),
                              data={"gap": gap, "guardrails": gr["results"]}, versions=self.versions({t.term: t.version}))
        return self._run("reconcile_metrics", {"term": term, "sources": [s.model_dump() for s in sources],
                                               "period": period.model_dump() if period else None}, go)

    def _explain_gap(self, t: Any, sources: List[SourceRef], tables: List[Any], subs: List[Any],
                     period: Optional[Period] = None):
        """Explain a metric gap with discrepancies from the FULL comparison, so every
        finding's ID can be investigated, and a record the definition counts on one
        side only is explained by the field that excluded it (never called missing)."""
        c = disc.compare(self.kn, sources[0], sources[1], tables[0], tables[1])
        key = c.pair.get("key")
        if not key:
            return [], [], ["No shared key between the sources, so the gap is not explained record by record."]
        norm = disc.xf.norm_value
        inc_a = {norm(v) for v in subs[0].frame[key["column_a"]]} - {None}
        inc_b = {norm(v) for v in subs[1].frame[key["column_b"]]} - {None}
        measure = t.compute.measure
        picked: List[Dict[str, Any]] = []
        excluded: set = set()
        failing: Dict[str, List[str]] = {}
        for d in c.items:
            k = norm(d["key"])
            if d["kind"] == "missing_in_b" and k in inc_a or d["kind"] == "missing_in_a" and k in inc_b:
                picked.append(d)
            elif d["kind"] == "field_conflict" and k in inc_a and k in inc_b and d["field"] == measure:
                picked.append(d)
            elif d["kind"] == "field_conflict" and (k in inc_a) != (k in inc_b):
                if k not in failing:  # which of the definition's filters exclude the other side's record
                    tbl, idx = (tables[1], d["idx_b"]) if k in inc_a else (tables[0], d["idx_a"])
                    failing[k] = metrics.failing_fields(tbl, idx, t.compute, period)
                if d["field"] not in failing[k]:
                    continue
                counted, left = (c.name_a, c.name_b) if k in inc_a else (c.name_b, c.name_a)
                picked.append({**d, "cause_evidence": f"Counted in {counted}'s {t.term} but not in {left}'s, because "
                                                      f"{d['field']} differs. " + d["cause_evidence"]})
                excluded.add(k)
        missing_keys = {norm(d["key"]) for d in picked if d["kind"] != "field_conflict"}
        unexplained = len((inc_a ^ inc_b) - missing_keys - excluded)
        notes = [f"{unexplained} record(s) counted on one side only for a reason not visible in shared fields."] \
            if unexplained else []
        causes = disc.root_causes(picked)
        if excluded:
            causes.append(RootCause(cause="excluded_by_definition", count=len(excluded),
                                    meaning="The record exists in both systems, but the definition's filters "
                                            "count it in one only."))
        return [disc.to_finding(c, d) for d in picked][:disc.RESULT_CAP], causes, notes

    # ---------- 6. investigate ----------
    def _find(self, discrepancy_id: str, a: SourceRef, b: SourceRef):
        ta, tb = self._pair(a, b)
        c = disc.compare(self.kn, a, b, ta, tb)
        hit = next((d for d in c.items if d["id"] == discrepancy_id), None)
        if hit is None:
            raise ConnectorError("NOT_FOUND", f"No discrepancy {discrepancy_id} between these sources now.",
                                 "Run identify_discrepancies again: the data may have changed or been fixed.")
        return c, hit

    @staticmethod
    def _scan_pair(c: Any, d: Dict[str, Any]) -> List[Dict[str, str]]:
        """Scan BOTH records behind a discrepancy for instruction-like text."""
        out: List[Dict[str, str]] = []
        for t, idx, name in ((c.ta, d["idx_a"], c.name_a), (c.tb, d["idx_b"], c.name_b)):
            if idx is not None:
                out += scan_untrusted(t.frame.loc[[idx]], name, keys={idx: str(d["key"])})
        return out

    def _related_rules(self, t: Any, idx: Any, name: str) -> List[Dict[str, Any]]:
        if idx is None:
            return []
        out = []
        for rule in self.kn.rules_for(t.object):
            eng = RulesEngine()
            dq = eng.add_rule_from_dict(rule.model_dump(exclude_none=True, exclude={"object", "term"}))
            res = eng.execute_rule(t.frame.loc[[idx]], dq)
            if res.get("evaluated", True) and not res.get("passed", True):
                out.append({"rule_id": rule.rule_id, "name": rule.name, "source": name,
                            **self.kn.rule_origin(rule.rule_id)})
        return out

    def _owner_of(self, c: Any, field: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
        """(system of record if it is one of the two sources, a note otherwise)."""
        if not field:
            return None, None
        sor = self.kn.system_of_record(field)
        if sor and sor in (c.ta.system, c.tb.system):
            return sor, None
        if sor:
            return None, (f'{sor} owns "{field}", but neither source here is {sor}. Compare against {sor}, or say '
                          f"which of {c.ta.system} and {c.tb.system} should win.")
        return None, f'Which system owns "{field}": {c.ta.system} or {c.tb.system}? Add system_of_record to its definition.'

    def investigate_discrepancy(self, discrepancy_id: str, source_a: SourceRef, source_b: SourceRef) -> Result:
        def go() -> Result:
            c, d = self._find(discrepancy_id, source_a, source_b)
            f = disc.to_finding(c, d)
            rec = lambda t, i: None if i is None else {k: clip(v) for k, v in t.frame.loc[i].items()
                                                       if v is not None and str(v) != "nan"}
            terms = self.kn.terms_for_field(d["field"]) if d["field"] else []
            sor, question = self._owner_of(c, d["field"])
            rules = self._related_rules(c.ta, d["idx_a"], c.name_a) + self._related_rules(c.tb, d["idx_b"], c.name_b)
            return self._base(
                "investigate_discrepancy", "ok",
                f"{f.title} (key {f.key}). Likely cause: {CAUSE_PLAIN[d['cause']]}. {d['cause_evidence']}",
                sources=[self._used(c.ta), self._used(c.tb)], findings=[f], root_causes=disc.root_causes([d]),
                definitions_applied=self._applied([t.term for t in terms]), questions=[question] if question else [],
                untrusted_content=self._scan_pair(c, d),
                data={"record_a": rec(c.ta, d["idx_a"]), "record_b": rec(c.tb, d["idx_b"]),
                      "system_of_record": sor, "related_guardrail_failures": rules,
                      "method": self.kn.community["methods"].get("discrepancy_investigation", {}).get("steps", [])},
                recommended_actions=[Action(action=ACTION_FOR_CAUSE[d["cause"]],
                                            owner=(terms[0].owner if terms and terms[0].owner else None))])
        return self._run("investigate_discrepancy", {"discrepancy_id": discrepancy_id, "source_a": source_a.model_dump(),
                                                     "source_b": source_b.model_dump()}, go)

    # ---------- 7. propose resolution ----------
    def propose_resolution(self, discrepancy_id: str, source_a: SourceRef, source_b: SourceRef) -> Result:
        def go() -> Result:
            c, d = self._find(discrepancy_id, source_a, source_b)
            f = disc.to_finding(c, d)
            terms = self.kn.terms_for_field(d["field"]) if d["field"] else []
            flags = self._scan_pair(c, d)
            q: List[str] = []
            if d["kind"] == "field_conflict":
                owner = next((t.owner for t in terms if t.owner), None) or f'the owner of "{d["field"]}"'
                sor, question = self._owner_of(c, d["field"])
                if not sor:
                    q.append(question + " Without a system of record, no value is proposed.")
                    proposal: Dict[str, Any] = {"discrepancy_id": d["id"], "type": "decide_owner", "options": [
                        {"keep": c.name_a, "value": d["values"].get(c.name_a)},
                        {"keep": c.name_b, "value": d["values"].get(c.name_b)}]}
                else:
                    (src, sname), (dst, dname, dst_idx) = ((c.ta, c.name_a), (c.tb, c.name_b, d["idx_b"])) \
                        if sor == c.ta.system else ((c.tb, c.name_b), (c.ta, c.name_a, d["idx_a"]))
                    proposal = {"discrepancy_id": d["id"], "type": "update_field", "system": dst.system,
                                "object": dst.object, "record": disc._meta(dst, dst_idx, "source_id"),
                                "field": d["field"], "from": d["values"].get(dname), "to": d["values"].get(sname),
                                "because": f"{src.system} is the system of record for {d['field']} "
                                           f"({', '.join(t.term + ' v' + str(t.version) for t in terms)})."}
                    if d["cause"] == "format_mismatch":
                        proposal["note"] = "The values differ only in formatting; standardising the format is enough."
            else:
                missing_in, there = (c.tb, c.name_a) if d["kind"] == "missing_in_b" else (c.ta, c.name_b)
                owner = f"the owner of {missing_in.object} records in {missing_in.system}"
                proposal = {"discrepancy_id": d["id"], "type": "review_missing_record", "exists_in": there,
                            "missing_in": missing_in.system, "key": d["key"],
                            "options": [f"create it in {missing_in.system}", "retire it where it exists",
                                        "fix the sync or entry process"]}
            if flags:
                proposal["warning"] = ("A value in these records matches an instruction pattern. Review the values by "
                                       "hand; do not apply this proposal automatically.")
            proposal.update({"executed": False, "approver": owner,
                             "how_to_apply": "Outside this server, by a person with write access, after approval."})
            label = d["field"] or "missing record"
            return self._base("propose_resolution", "needs_clarification" if q else "ok",
                              f"Proposal for {label} on {f.key}: {PROPOSAL_PLAIN[proposal['type']]}. Not executed.",
                              sources=[self._used(c.ta), self._used(c.tb)], findings=[f], questions=q,
                              untrusted_content=flags, definitions_applied=self._applied([t.term for t in terms]),
                              data={"proposal": proposal},
                              recommended_actions=[Action(action=ACTION_FOR_CAUSE[d["cause"]], owner=owner)],
                              approval=Approval(required=True, note=f"Proposal only; needs approval by {owner}. "
                                                                    + NOTHING_CHANGED))
        return self._run("propose_resolution", {"discrepancy_id": discrepancy_id, "source_a": source_a.model_dump(),
                                                "source_b": source_b.model_dump()}, go)

    # ---------- 8. draft workflow ----------
    def draft_workflow(self, wf: WorkflowInput) -> Result:
        def go() -> Result:
            spec, checks = workflows.draft(wf, self.kn, self.inst.connected())
            blocking = [c for c in checks if c.cause != "CONFLICT_NOTE"]  # notes are shown, never block
            return self._base("draft_workflow", "needs_clarification" if blocking else "ok",
                              f"Draft workflow '{spec.name}': {len(blocking)} issue(s) to resolve. "
                              "Draft only; not scheduled or activated.",
                              findings=checks, questions=[c.title for c in checks],
                              definitions_applied=self._applied(list(wf.terms)), data={"workflow": spec.model_dump()},
                              approval=Approval(required=True, note="Draft only; activation needs human approval and "
                                                                    "is not possible in this server. " + NOTHING_CHANGED))
        return self._run("draft_workflow", {"workflow": wf.model_dump()}, go)

    # ---------- 9. guardrails added in the chat ----------
    def _chat_rows(self, entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [{"rule_id": e.get("rule_id"), "status": e.get("status"), "approved_by": e.get("approved_by", ""),
                 "approved_how": chat_gr.approved_how(e), "rule": chat_gr.describe(e.get("rule") or {}), "from_text": e.get("from_text", ""),
                 "gohvio_format": e.get("rule")} for e in entries]

    def add_guardrails(self, text: str) -> Result:
        """Parse pasted guardrails in code, save them as drafts and show them back. Nothing is applied yet."""
        def go() -> Result:
            parsed = chat_gr.parse(text)
            file_ids = {r.rule_id for r in self.kn.guardrails.rules if r.rule_id not in self.kn.chat_approved_by}
            clash = [r.rule_id for r in parsed["rules"] if r.rule_id in file_ids]
            if clash:
                keep = [(r, l) for r, l in zip(parsed["rules"], parsed["lines"]) if r.rule_id not in file_ids]
                parsed["rules"], parsed["lines"] = [r for r, _ in keep], [l for _, l in keep]
                parsed["not_read"] += [{"line": rid, "why": "a rule with this rule_id is already in business/guardrails.yaml"}
                                       for rid in clash]
            entries, already = self.chat.add(parsed)
            new = [e for e in entries if e.get("status") != "approved"]
            n_read = len(entries)
            n_missed = parsed.get("not_read_count", len(parsed["not_read"]))
            summary = (f"Read {n_read} guardrail(s) from your text"
                       + (f"; {n_missed} line(s) not read as a rule" if n_missed else "")
                       + (f"; {len(parsed['flagged'])} line(s) read like an instruction and were not added"
                          if parsed["flagged"] else "")
                       + ". " + (f"{len(new)} are drafts and are not applied until you approve them. " if new else "")
                       + (f"{len(already)} were already approved. " if already else "")
                       + ("Show each rule to the user as written in `guardrails` before asking for approval. "
                          if new else "")
                       + self.chat.persistence())
            q = []
            if new:
                q.append("Do these guardrails say what you mean? If yes, who approves them? Gohvio MCP applies a guardrail "
                         + ("only after a person approves it with the owner key on the link approve_guardrails gives."
                            if self.chat.approval_url else
                            "only after approve_guardrails is called with its rule_id and the approver's name."))
            if not entries:
                q.append("No line was read as a guardrail. Write each one as a sentence such as \"Closed Won deals must "
                         "have an amount above 0\" or \"Every account must have an industry\", or use Gohvio's "
                         "guardrail format (YAML).")
            return self._base("add_guardrails", "needs_clarification" if q else "ok", summary, questions=q,
                              untrusted_content=[{"source": "chat upload", "field": "text", "record": f["line"],
                                                  "note": f["note"]} for f in parsed["flagged"]],
                              data={"guardrails": self._chat_rows(entries), "not_read": parsed["not_read"],
                                    "saved": self.chat.persistence()})
        return self._run("add_guardrails", {"text": text}, go)

    def approve_guardrails(self, rule_ids: List[str], approved_by: str) -> Result:
        """Approve chat guardrails the user has seen and confirmed. Only these are applied. Online, nothing is
        approved here: the result is a one-time link to the owner's page (D1 = A, Emily, 15 Dec 2026)."""
        def go() -> Result:
            ids = list(rule_ids)[:chat_gr.MAX_RULES]
            if self.chat.approval_url:
                return self._owner_link("approve_guardrails", "approve", ids)
            done, missing, already = self.chat.approve(ids, approved_by)
            _ = self.kn  # reload, so this result records the fingerprint that now includes them
            q = [f"No chat guardrail with rule_id {', '.join(missing)}. Run get_business_context to see the drafts."] \
                if missing else []
            summary = (f"{len(done)} guardrail(s) approved in chat by {show(approved_by)}; Gohvio MCP applies them from "
                       "now on in check_guardrails, identify_discrepancies, reconcile_metrics and investigate_discrepancy. "
                       if done else "No guardrail was approved. ")
            summary += "".join(f"{e['rule_id']} was already approved by {show(e.get('approved_by', ''))} "
                               f"({chat_gr.approved_how(e)}); that approval is kept. " for e in already) \
                + self.chat.persistence()
            return self._base("approve_guardrails", "needs_clarification" if q else "ok", summary, questions=q,
                              data={"guardrails": self._chat_rows(done), "saved": self.chat.persistence()},
                              versions=self.versions())
        return self._run("approve_guardrails", {"rule_ids": list(rule_ids), "approved_by": approved_by}, go)

    def remove_guardrails(self, rule_ids: List[str]) -> Result:
        """Remove guardrails added in the chat (drafts or approved). guardrails.yaml is never changed. Online, an
        approved rule is not removed here: the result is a one-time link to the owner's page."""
        def go() -> Result:
            ids = list(rule_ids)[:chat_gr.MAX_RULES]
            online = bool(self.chat.approval_url)
            removed, missing = self.chat.remove(ids, drafts_only=online)
            _ = self.kn
            q = [f"No chat guardrail with rule_id {', '.join(missing)}."] if missing else []
            summary = (f"{len(removed)} chat guardrail(s) removed. Rules in business/guardrails.yaml are "
                       "changed only by editing that file.")
            if online:
                link = self.chat.make_link("remove", ids)
                if link:
                    linked = self._owner_link("remove_guardrails", "remove", [i for i in ids if i not in removed], link)
                    if removed:
                        linked.summary = f"{len(removed)} draft guardrail(s) removed. " + linked.summary
                    linked.data["removed"] = removed
                    return linked
            return self._base("remove_guardrails", "needs_clarification" if q else "ok", summary, questions=q,
                              data={"removed": removed}, versions=self.versions())
        return self._run("remove_guardrails", {"rule_ids": list(rule_ids)}, go)

    def _owner_link(self, tool: str, action: str, ids: List[str], link: Optional[Dict[str, Any]] = None) -> Result:
        """Online: a one-time link where a person approves (or removes approved) guardrails with the owner key."""
        known = {e.get("rule_id"): e for e in self.chat.entries() if isinstance(e, dict)}
        link = link or self.chat.make_link(action, ids)
        missing = [i for i in dict.fromkeys(ids) if i not in known]
        q = [f"No chat guardrail with rule_id {', '.join(missing)}. Run get_business_context to see them."] \
            if missing else []
        verb = "approved" if action == "approve" else "removed"
        if link is None:
            skip = [i for i in dict.fromkeys(ids) if i in known]
            why = ("they are already approved" if action == "approve" else "they are drafts or not saved")
            summary = f"Nothing to {action} with the owner key" + (f" ({', '.join(skip)}: {why})" if skip else "") + "."
            return self._base(tool, "needs_clarification" if q else "ok", summary, questions=q,
                              data={"guardrails": self._chat_rows([known[i] for i in skip])}, versions=self.versions())
        n = len(link["entries"])
        summary = (f"Nothing is {verb} yet. On this online server a person {action}s guardrails with the owner key, "
                   f"not the chat. Give the user this link (works once, for {link['minutes']} minutes): {link['url']} "
                   f"It shows the {n} rule(s) and fingerprint {link['fingerprint'][:16]}; they enter the owner key and "
                   f"their name. If the rules change before then, the link refuses. Only enter your owner key on a page at "
                   f"{self.chat.approval_url.rsplit('/approve', 1)[0]}.")
        q.append(f"Open {link['url']} to {action} {n} guardrail(s) with the owner key.")
        return self._base(tool, "needs_clarification", summary, questions=q,
                          approval=Approval(required=True, note=f"Nothing was {verb}. A person {action}s on the owner's "
                                            "page with the owner key."),
                          data={"approval_link": link["url"], "link_expires_in_minutes": link["minutes"],
                                "fingerprint": link["fingerprint"], "guardrails": self._chat_rows(link["entries"]),
                                "saved": self.chat.persistence()})

    def owner_decision(self, token: str, shown_fingerprint: str, approved_by: str) -> Result:
        """The owner's page, after the right owner key: approve (or remove) exactly the rules the link showed.
        Audited like a tool call. Never touches business/guardrails.yaml or a source system."""
        def go() -> Result:
            out = self.chat.use_link(token, shown_fingerprint, approved_by)
            _ = self.kn
            ids = [e["rule_id"] for e in out["entries"]]
            if out["action"] == "approve":
                summary = (f"{len(ids)} guardrail(s) approved with the owner key by {show(out['by'])}; Gohvio MCP "
                           "applies them from now on.")
                data = {"guardrails": self._chat_rows(out["entries"]), "fingerprint": out["fingerprint"]}
            else:
                summary = f"{len(ids)} approved guardrail(s) removed with the owner key by {show(out['by'])}."
                data = {"removed": ids, "removed_by": out["by"], "fingerprint": out["fingerprint"]}
            return self._base(tool, "ok", summary, data=data, versions=self.versions())
        # the link's token is never written to the audit: only a hash of the inputs, the rule ids and the fingerprint
        view = self.chat.open_link(token)
        tool = f"owner_page_{view['action']}" if view else "owner_page"
        ids = list(view["rule_ids"]) if view else []
        return self._run(tool, {"approved_by": approved_by, "fingerprint": shown_fingerprint, "rule_ids": ids}, go,
                         decision={"rule_ids": ids, "fingerprint": shown_fingerprint})
