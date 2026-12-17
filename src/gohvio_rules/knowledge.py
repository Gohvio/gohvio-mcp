"""Three knowledge layers and the precedence between them.

Layer 1 · Community: shipped in this package and versioned with it: reusable
  methods (src/gohvio_rules/community/methods), Gohvio's starter playbooks and catalogs,
  and the sourced ops knowledge base (all from gohvio_core). Changed only by a
  reviewed, tested release; a business adopts it by upgrading.
Layer 2 · Business: the installing business's own files under <home>/business/:
  definitions.yaml, guardrails.yaml, playbooks/. Only the business edits them.
Layer 3 · Runtime: `Knowledge.term()` resolves a term with the precedence
  core safety rules > approved business definitions > Gohvio (community) defaults.
  A Gohvio default is used only for a term the business has not written at all, and is
  always named as Gohvio's default.
  A business definition is approved only when its status is active AND it names
  an approver (`approved_by`). An unapproved definition is never applied.
  `Knowledge.precedence_conflicts()` lists every conflict and which layer won;
  between equals (two approved definitions) no layer wins and the business is asked.

A community contribution can improve a METHOD (how to investigate pipeline
coverage). It cannot change a company's DEFINITION (what counts as qualified
pipeline): definitions are read only from layer 2, and community defaults are
used only where the business has none, always labelled as such.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from gohvio_core.dictionary import core as dict_core
from gohvio_core.guardrails import department_playbooks as dp
from gohvio_core.guardrails.rules_engine import RulesEngine

from .safety import looks_like_instruction

COMMUNITY_DIR = Path(__file__).resolve().parent / "community"
DECLINED = ("not_applicable", "removed")  # the business said this term does not apply
FILTER_OPS = ("equals", "not_equals", ">", "<", ">=", "<=", "in", "not_in",
              "contains", "not_contains", "is_null", "is_not_null")


class KnowledgeError(Exception):
    def __init__(self, message: str, next_step: str = ""):
        super().__init__(message)
        self.message, self.next_step = message, next_step


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Filter(_Strict):
    field: str = Field(..., max_length=80)
    operator: Literal[FILTER_OPS]  # type: ignore[valid-type]
    value: Any = None


class Compute(_Strict):
    """How code computes a KPI from canonical records. Without this, Gohvio MCP asks."""
    object: Literal["account", "contact", "deal"]
    aggregate: Literal["sum", "count", "count_distinct"]
    measure: Optional[str] = Field(None, max_length=80)
    filters: List[Filter] = Field(default_factory=list, max_length=20)
    date_field: Optional[str] = Field(None, max_length=80)


class Mapping(_Strict):
    system: str = Field(..., max_length=40)
    object: str = Field("", max_length=80)
    field: str = Field("", max_length=120)


class Term(_Strict):
    term: str = Field(..., min_length=1, max_length=dict_core.TERM_MAX)
    kind: Literal["kpi", "definition"] = "definition"
    definition: str = ""
    calculation: str = ""
    inclusion: str = ""
    exclusion: str = ""
    owner: str = ""
    unit: str = ""
    period: str = ""
    thresholds: List[str] = []
    departments: List[str] = []
    depends_on: List[str] = []
    rule_ids: List[str] = []
    mappings: List[Mapping] = []
    status: Literal["active", "proposed", "not_applicable", "removed"] = "active"
    version: int = Field(1, ge=1)
    approved_by: str = Field("", max_length=80)
    effective_date: str = ""
    fields: List[str] = Field(default_factory=list, description="canonical columns this term governs")
    system_of_record: Optional[str] = Field(None, max_length=40)
    compute: Optional[Compute] = None

    @field_validator("term")
    @classmethod
    def _plain_name(cls, v: str) -> str:
        """A term name goes into Gohvio MCP's sentences as written, so it may not carry its own quotes,
        line breaks, or other control or format characters."""
        if '"' in v or any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in v):
            raise ValueError("A term name cannot contain quotes or line breaks.")
        return v

    @property
    def approved(self) -> bool:
        """Approved means active and approved_by is filled in. Status alone is not enough."""
        return self.status == "active" and has_approver_value(self.approved_by)


def has_approver_value(value: str) -> bool:
    """Approved means approved_by is filled in (Emily, 13 Dec 2026: the user decides, Gohvio MCP
    informs). Gohvio MCP does not judge who is named; it shows approved_by exactly as written so the
    user sees the fact. Blank or invisible-only values, and text that reads like an instruction
    (core safety rule), do not count."""
    if not isinstance(value, str) or looks_like_instruction(value):
        return False
    v = "".join(ch for ch in value if unicodedata.category(ch) != "Cf")  # invisible formatting characters
    return any(ch.isalnum() for ch in v)


def show(value: str) -> str:
    """A business-written value placed inside one of Gohvio MCP's sentences. Whitespace, line breaks
    included, is collapsed to single spaces; double quotes become single quotes so the value reads
    cleanly; backslashes and any other control characters are escaped (json). It cannot break out
    of its quotes or start a new line. Structured fields keep the value exactly as written."""
    return json.dumps(" ".join(value.replace('"', "'").split()), ensure_ascii=False)


def _alias_words(text: str) -> List[str]:
    """Words for alias matching: Unicode folded (ＡＲＲ, Cyrillic а), case and punctuation ignored,
    spelled-out letters joined (A.R.R. -> arr), and a plural s dropped (Clients -> client)."""
    s = unicodedata.normalize("NFKC", text).casefold().replace("\u0430", "a").replace("\u0440", "r")  # Cyrillic а, р transliterated
    words = re.sub(r"[^\w]+|_", " ", s).split()
    joined: List[str] = []
    i = 0
    while i < len(words):  # join runs of single letters: "a r r" -> "arr"
        if len(words[i]) == 1:
            j = i
            while j < len(words) and len(words[j]) == 1:
                j += 1
            joined.append("".join(words[i:j]) if j - i > 1 else words[i])
            i = j
        else:
            joined.append(words[i])
            i += 1
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in joined]


def _names_alias(words: List[str], aliases: List[List[str]]) -> bool:
    """One-word alias: that word. Longer alias: all its words, in any order ("Recurring Revenue, Annual")."""
    return any(a and (set(a) <= set(words) if len(a) > 1 else a[0] in words) for a in aliases)


def approve_question(name: str, has_default: bool, proposed: bool = False, has_value: bool = False,
                     calculable: bool = True) -> str:
    """What the user is told about a definition that is not approved (Emily, 13 Dec 2026).
    The one message for every tool: approve it, or use Gohvio's standard definition, or add your own."""
    if proposed:
        ask = f'"{name}" is proposed, not active yet. To use it, set its status to active' + \
            ("." if has_value else " and put who approved it in approved_by.")
    else:
        ask = f'"{name}" is not approved yet. To use it, put who approved it in approved_by.'
    if has_default and calculable:
        return ask + " To use Gohvio's standard definition instead, delete your entry from definitions.yaml."
    if has_default:  # Gohvio's standard definition of this term is text only (no calculation)
        return ask + (f' Gohvio\'s standard definition of "{name}" explains the term but has no calculation, '
                      "so your own approved definition is needed to calculate it.")
    return ask + f' Gohvio has no standard definition of "{name}", so your own approved definition is needed.'


def equals_question(name: str) -> str:
    return f'"{name}" is defined more than once in definitions.yaml, each with an approver. Which definition applies?'


class Definitions(_Strict):
    version: int = Field(1, ge=1)
    terms: List[Term] = []


class Rule(_Strict):
    rule_id: str = Field(..., max_length=80)
    name: str = Field(..., max_length=200)
    object: Literal["account", "contact", "deal"]
    description: str = ""
    column: Optional[str] = None
    operator: Optional[str] = None
    value: Any = None
    conditions: Optional[List[Dict[str, Any]]] = None
    match: Optional[str] = None
    rule_type: Optional[str] = None
    severity: Optional[str] = None
    key_columns: Optional[List[str]] = None
    term: Optional[str] = None


class Guardrails(_Strict):
    version: int = Field(1, ge=1)
    rules: List[Rule] = []


def _load_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.MarkedYAMLError as e:
        mark = e.context_mark or e.problem_mark
        line = mark.line + 1 if mark else "?"
        raise KnowledgeError(f"{path.name} line {line} is not valid YAML ({e.problem or 'syntax error'}).",
                             f"Fix line {line} of {path}. Check indentation and colons.") from None
    except (OSError, yaml.YAMLError) as e:
        raise KnowledgeError(f"Could not read {path.name} ({type(e).__name__}).", f"Check {path}.") from None


@dataclass
class ResolvedTerm:
    term: Term
    layer: Literal["business", "community_default"]


@dataclass
class Knowledge:
    home: Path
    definitions: Definitions
    guardrails: Guardrails
    playbooks: Dict[str, str]
    community: Dict[str, Any]
    problems: List[str] = field(default_factory=list)
    fingerprint: str = ""
    # rule_id -> who approved a guardrail added in the chat. Rules from guardrails.yaml are not in it.
    chat_approved_by: Dict[str, str] = field(default_factory=dict)
    # rule_id -> how it was approved: "approved in chat" or "approved with the owner key" (online, 0.2.4)
    chat_approved_how: Dict[str, str] = field(default_factory=dict)

    def rule_origin(self, rule_id: str) -> Dict[str, str]:
        if rule_id in self.chat_approved_by:
            return {"origin": "chat", "approved_by": self.chat_approved_by[rule_id],
                    "approved_how": self.chat_approved_how.get(rule_id, "approved in chat")}
        return {"origin": "business/guardrails.yaml", "approved_how": "in business/guardrails.yaml"}

    # ---- runtime precedence: safety > approved business > Gohvio default ----
    def business_entries(self, name: str) -> List[Term]:
        key = dict_core.term_key(name)
        return [t for t in self.definitions.terms if dict_core.term_key(t.term) == key]

    def term(self, name: str) -> Optional[ResolvedTerm]:
        """The definition that applies. The Gohvio default is used only when the business has no
        entry for the term at all. Callers must check `.approved`.
        Two approved entries are equals: `term_conflict` reports them and callers refuse."""
        biz = self.business_entries(name)
        approved = [t for t in biz if t.approved]
        if approved:
            return ResolvedTerm(approved[0], "business")
        # Any business entry beats the Gohvio default (Emily, 13 Dec 2026): an unapproved one is
        # returned so callers ask for the approver; a declined one (not_applicable, removed) so they
        # say it does not apply. Neither is approved, so nothing is applied.
        if biz:
            declined = [t for t in biz if t.status in DECLINED]
            return ResolvedTerm((declined or biz)[0], "business")
        default = self.community["default_terms"].get(dict_core.term_key(name))
        return ResolvedTerm(default, "community_default") if default else None

    def term_conflict(self, name: str) -> Optional[str]:
        """A conflict between equals that must be answered before the term is used."""
        if sum(t.approved for t in self.business_entries(name)) > 1:
            return equals_question(name)
        return None

    def precedence_conflicts(self) -> List[Dict[str, Any]]:
        """Every place two layers disagree, and which layer won. `winner` is None when the
        layers are equal: Gohvio MCP never picks, the business is asked (`question`)."""
        out: List[Dict[str, Any]] = []

        def add(subject: str, layers: List[str], winner: Optional[str], detail: str, question: str = "") -> None:
            out.append({"subject": subject, "layers": layers, "winner": winner, "detail": detail,
                        "question": question})

        # 1. Core safety rules beat anything written in business files.
        texts = [(f'definition "{t.term}"', " ".join([t.definition, t.calculation, t.inclusion, t.exclusion,
                                                       t.owner, t.approved_by])) for t in self.definitions.terms]
        texts += [(f'guardrail "{r.rule_id}"', f"{r.name} {r.description}") for r in self.guardrails.rules]
        texts += [(f'playbook "{n}"', body) for n, body in sorted(self.playbooks.items())]
        for subject, text in texts:
            if looks_like_instruction(text):
                add(subject, ["safety", "business"], "safety",
                    "Text here reads like an instruction. It was treated as data; the core safety rules apply.")
        # 2. Business definitions: approved beats unapproved; approved beats the Gohvio default.
        groups: Dict[str, List[Term]] = {}
        for t in self.definitions.terms:
            groups.setdefault(dict_core.term_key(t.term), []).append(t)
        for key, ts in groups.items():
            name = ts[0].term
            approved = [t for t in ts if t.approved]
            unapproved = [t for t in ts if not t.approved and t.status in ("active", "proposed")]
            default = self.community["default_terms"].get(key)
            if len(approved) > 1:
                q = equals_question(name)
                add(name, ["business", "business"], None, "Two approved business definitions; neither is applied.", q)
            for t in unapproved:
                proposed = t.status == "proposed"
                why = "is proposed" if proposed else "has no approver"
                if len(approved) > 1:
                    win, applies = None, "nothing is applied until the approved definitions are reconciled"
                elif approved:
                    win, applies = "business", f"the definition with approved_by {show(approved[0].approved_by)} applies"
                elif default:
                    win, applies = None, "nothing is applied; Gohvio's standard definition is shown for reference only"
                else:
                    win, applies = None, "nothing is applied"
                fix = ("set its status to active" + ("" if has_approver_value(t.approved_by) else
                                                      " and put who approved it in approved_by")) if proposed \
                    else "put who approved it in approved_by"
                fix = f"To use that entry instead, {fix}, or delete it." if approved else f"To use it, {fix}."
                if not approved and default:
                    fix += " To use Gohvio's standard definition instead, delete your entry from definitions.yaml."
                elif not approved:
                    fix += f' Gohvio has no standard definition of "{name}", so your own approved definition is needed.'

                if len(ts) > 1:
                    lead = f'"{name}" is defined twice in definitions.yaml; one entry {why} and is not applied'
                else:
                    lead = f'"{name}" {why}, so it is not applied'
                question = f"{lead}. {fix}" if win is None and not approved else f"{lead}; {applies}. {fix}"
                if len(ts) == 1:  # the one message every tool uses
                    question = approve_question(name, bool(default), proposed, has_approver_value(t.approved_by),
                                                calculable=self.default_calculable(name))
                add(name, ["business (not approved)"] + (["business"] if approved else
                                                          ["community_default"] if default else []),
                    win, f"This entry {why}, so it is not applied; {applies}.", question)
            if len(approved) == 1 and default:
                add(name, ["business", "community_default"], "business",
                    f"The business definition (approved_by {show(approved[0].approved_by)}) applies over Gohvio's standard definition.")
        # 3. System of record: two approved owners for one field are equals.
        owners: Dict[str, List[str]] = {}
        for t in self.definitions.terms:
            if t.approved and t.system_of_record:
                for f in t.fields:
                    owners.setdefault(f, []).append(f"{t.term} ({t.system_of_record})")
        for f, who in owners.items():
            if len({w.split("(")[-1] for w in who}) > 1:
                add(f"field {f}", ["business", "business"], None, "Two approved systems of record; neither is used.",
                    f'Field "{f}" has more than one system of record: {", ".join(who)}. Which one wins?')
        return out

    def standard_note(self, name: str) -> str:
        """What the user is told whenever Gohvio's standard calculation of this term is used."""
        return self.community.get("standard_notes", {}).get(dict_core.term_key(name), "")

    def default_calculable(self, name: str) -> bool:
        """Whether Gohvio's standard definition of this term has a calculation."""
        d = self.community["default_terms"].get(dict_core.term_key(name))
        return bool(d and d.compute is not None)

    def lookalike(self, name: str) -> Optional[str]:
        """A business term that names the same thing as Gohvio's standard term (Emily, 14 Dec 2026):
        one of the term's fixed aliases in standard_calculations.yaml, as whole words, whatever the
        entry's kind, ignoring case, plurals and punctuation. Specific on purpose: "Recurring revenue"
        could be monthly, so only "ARR" and "annual recurring revenue" name ARR."""
        aliases = [_alias_words(a) for a in self.community.get("standard_aliases", {}).get(dict_core.term_key(name), [])]
        aliases = aliases or [_alias_words(name)]
        for t in self.definitions.terms:
            # An entry the business marked removed is not asked about (Emily, 14 Dec 2026: "skip removed").
            # not_applicable is still asked: it says the concept does not apply, which the standard must not override.
            if t.status != "removed" and _names_alias(_alias_words(t.term), aliases):
                return t.term
        return None

    def not_applicable_question(self, std: str, alike: str) -> Optional[str]:
        """The question for an alias entry the business marked not_applicable (Xavier, 14 Dec 2026):
        it names the mark, instead of suggesting the entry be used."""
        if any(t.status == "not_applicable" for t in self.business_entries(alike)):
            return (f'Your business marked "{alike}" not_applicable. If that means "{std}" does not apply to you, '
                    f'disregard Gohvio\'s standard "{std}"; otherwise remove that mark or add "{std}" to '
                    "definitions.yaml.")
        return None

    def alias_entries(self, topic: str) -> List[Tuple[str, Term]]:
        """(standard term, business entry) pairs for a topic that names a Gohvio standard term
        ("customer reconciliation" names Customer): the business's entries under one of that
        term's aliases ("Clients"). Skipped when the business has an entry under the term itself."""
        topic_words = set(_alias_words(topic))
        out: List[Tuple[str, Term]] = []
        for key, names in self.community.get("standard_aliases", {}).items():
            aliases = [_alias_words(a) for a in names]
            if not any(a and set(a) <= topic_words for a in aliases):
                continue
            std = self.community["default_terms"][key].term if key in self.community["default_terms"] else names[0]
            if self.business_entries(std):
                continue
            out += [(std, t) for t in self.definitions.terms  # a removed entry is not offered (Emily: "skip removed")
                    if t.status != "removed" and _names_alias(_alias_words(t.term), aliases)]
        return out

    def suggest(self, name: str) -> Optional[str]:
        import difflib
        names = [t.term for t in self.definitions.terms]
        hit = difflib.get_close_matches(name, names, n=1, cutoff=0.6) or \
            difflib.get_close_matches(name.lower(), [n.lower() for n in names], n=1, cutoff=0.6)
        return next((n for n in names if n.lower() == hit[0].lower()), None) if hit else None

    def term_questions(self, name: str) -> List[str]:
        """The open questions about one term only."""
        key = dict_core.term_key(name)
        return [c["question"] for c in self.precedence_conflicts()
                if c["question"] and dict_core.term_key(c["subject"]) == key]

    def conflicts(self) -> List[str]:
        """Questions the business must answer; Gohvio MCP never picks one silently."""
        return [c["question"] for c in self.precedence_conflicts() if c["question"]] + self.problems

    def terms_for_field(self, canonical_field: str) -> List[Term]:
        return [t for t in self.definitions.terms if canonical_field in t.fields and t.approved]

    def system_of_record(self, canonical_field: str) -> Optional[str]:
        owners = {t.system_of_record for t in self.terms_for_field(canonical_field) if t.system_of_record}
        return owners.pop() if len(owners) == 1 else None

    def rules_for(self, obj: str) -> List[Rule]:
        return [r for r in self.guardrails.rules if r.object == obj]


def _community() -> Dict[str, Any]:
    manifest = _load_yaml(COMMUNITY_DIR / "manifest.yaml")
    methods = {}
    for p in sorted((COMMUNITY_DIR / "methods").glob("*.yaml")):
        m = _load_yaml(p)
        methods[m["id"]] = m
    # Starter playbooks: Gohvio's department rule sets. Their `term` tags become
    # community DEFAULT definitions, used only where the business has none.
    defaults: Dict[str, Term] = {}
    for dept, rules in dp.DEPARTMENT_PLAYBOOKS.items():
        for r in rules:
            t = r.get("term")
            if t and dict_core.term_key(t) not in defaults:
                defaults[dict_core.term_key(t)] = Term(
                    term=t, kind="definition", definition=r.get("description", ""),
                    status="active", departments=[d for d in r.get("departments", [])])
    # Gohvio's standard calculations: only for standard definitions that describe a number.
    calcs = _load_yaml(COMMUNITY_DIR / "standard_calculations.yaml").get("terms") or {}
    notes: Dict[str, str] = {}  # said with every answer that uses Gohvio's standard calculation
    aliases: Dict[str, List[str]] = {}  # names that mean this term, so a business's own entry is asked about
    for name, extra in calcs.items():
        key = dict_core.term_key(name)
        if key not in defaults:
            raise KnowledgeError(f'standard_calculations.yaml names "{name}", which is not a Gohvio standard definition.')
        defaults[key] = Term(**{**defaults[key].model_dump(), "kind": "kpi",
                                "calculation": extra.get("calculation", ""), "compute": extra["compute"]})
        notes[key] = " ".join(str(extra.get("note", "")).split())
        aliases[key] = [str(a) for a in extra.get("aliases", [name])]
    return {"release": str(manifest.get("release", "0")), "manifest": manifest, "methods": methods,
            "playbooks": dp.DEPARTMENT_PLAYBOOKS, "default_terms": defaults,
            "standard_notes": notes, "standard_aliases": aliases}


def load(home: Path, chat_rules: Optional[List[Tuple[Any, ...]]] = None) -> Knowledge:
    """`chat_rules`: (rule, approved_by[, how it was approved]) for guardrails the user added in the chat
    and approved.
    They join the business's guardrails and the rules fingerprint. A rule_id already in
    guardrails.yaml stays the file's."""
    biz = home / "business"
    problems: List[str] = []
    raw_defs = _load_yaml(biz / "definitions.yaml") if (biz / "definitions.yaml").exists() else {}
    raw_rules = _load_yaml(biz / "guardrails.yaml") if (biz / "guardrails.yaml").exists() else {}
    try:
        definitions = Definitions.model_validate(raw_defs)
        for t in definitions.terms:  # Gohvio's own dictionary validation, reused
            dict_core.clean_fields({"term": t.term, "kind": t.kind, "definition": t.definition,
                                    "calculation": t.calculation, "owner": t.owner})
    except (ValidationError, dict_core.InvalidTerm) as e:
        raise KnowledgeError(f"definitions.yaml: {_short(e, raw_defs, 'terms', 'term')}",
                             "Fix that entry in business/definitions.yaml and try again.") from None
    try:
        guardrails = Guardrails.model_validate(raw_rules)
        probe = RulesEngine()
        for r in guardrails.rules:  # every rule must load in Gohvio's engine
            probe.add_rule_from_dict(r.model_dump(exclude_none=True, exclude={"object", "term"}))
    except ValidationError as e:
        raise KnowledgeError(f"guardrails.yaml: {_short(e, raw_rules, 'rules', 'rule_id')}",
                             "Fix that rule in business/guardrails.yaml and try again.") from None
    except (ValueError, KeyError) as e:
        raise KnowledgeError(f"guardrails.yaml has a rule Gohvio's engine cannot load: {e}",
                             "Check operator and rule_type names.") from None
    playbooks = {}
    pdir = biz / "playbooks"
    if pdir.is_dir():
        for p in sorted(pdir.glob("*.md"))[:50]:
            playbooks[p.stem] = p.read_text(encoding="utf-8")[:20_000]
    files = sorted(biz.rglob("*")) if biz.is_dir() else []
    h = hashlib.sha256()
    for f in files:
        if f.is_file():
            h.update(f.relative_to(biz).as_posix().encode())
            h.update(f.read_bytes())
    chat_by: Dict[str, str] = {}
    chat_how: Dict[str, str] = {r[0].rule_id: r[2] for r in chat_rules or [] if len(r) > 2}
    if chat_rules:
        taken = {r.rule_id for r in guardrails.rules}
        extra = [(r, who) for r, who, *_ in chat_rules if r.rule_id not in taken]
        guardrails = Guardrails.model_construct(version=guardrails.version,
                                                rules=list(guardrails.rules) + [r for r, _ in extra])
        chat_by = {r.rule_id: who for r, who in extra}
        if extra:  # approved chat guardrails are part of the rules every result records
            h.update(b"\0chat\0" + canonical_json([[r.model_dump(exclude_none=True), who] for r, who in extra]).encode())
    return Knowledge(home=home, definitions=definitions, guardrails=guardrails, playbooks=playbooks,
                     community=_community(), problems=problems, fingerprint=h.hexdigest()[:16],
                     chat_approved_by=chat_by, chat_approved_how={k: v for k, v in chat_how.items() if k in chat_by})


def _short(e: Exception, raw: Any = None, list_key: str = "", name_key: str = "") -> str:
    """A validation error in the business's words: the entry's name, not 'terms.0'."""
    if not isinstance(e, ValidationError):
        return str(e)[:200]
    err = e.errors()[0]
    loc = list(err["loc"])
    where = ".".join(str(x) for x in loc)
    if len(loc) >= 2 and loc[0] == list_key and isinstance(loc[1], int):
        try:
            entry = (raw or {})[list_key][loc[1]]
            label = entry.get(name_key) if isinstance(entry, dict) else None
        except (KeyError, IndexError, TypeError):
            label = None
        field = ".".join(str(x) for x in loc[2:]) or "entry"
        where = show(str(label)) if label else f"entry {loc[1] + 1}"
        where += f", field '{field}'"
    msg = {"extra_forbidden": "is not a recognised field (check the spelling)",
           "literal_error": f"must be one of: {err.get('ctx', {}).get('expected', '')}",
           "missing": "is required"}.get(err["type"], err["msg"])
    if err["type"] == "value_error":  # our own validators: their message is already a sentence
        msg = str(err.get("ctx", {}).get("error", msg))
    return f"{where}: {msg.rstrip('.')}."


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
