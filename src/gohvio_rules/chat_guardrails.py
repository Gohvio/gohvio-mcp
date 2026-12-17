"""Guardrails a user pastes or uploads in the chat (Emily, 14 Dec 2026).

The text is parsed in code, never by a model: Gohvio's guardrail format (YAML or JSON) is
read as is, and plain sentences are read with a fixed set of patterns ("Deals must have an
amount above 0", "Every account must have an industry"). A line that matches no pattern is
shown back as not understood; nothing is guessed.

A guardrail added here is a draft. It is applied only after the user approves it and names
who approved it (`approved_by`), the same model as business definitions. Online (D1 = A, Emily,
15 Dec 2026) the chat cannot approve, or remove an approved rule: the tool returns a one-time link
to the owner's /approve page, where a person enters the owner key and their name, and the decision
is bound to a fingerprint of the exact rules shown. Every approval records how it was given. A line that reads
like an instruction is flagged, kept as data, and never becomes a rule.

Drafts and approvals are saved in one JSON file in the state folder. They survive a
redeploy only when that folder is a mounted volume (GOHVIO_MCP_STATE_DIR); every answer says so.
Nothing here reads from or writes to a CRM or any other source system.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

try:  # one writer at a time across processes (two apps on one installation); absent on Windows
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

import yaml
from pydantic import ValidationError

from gohvio_connectors.files import ALIASES, norm_header
from gohvio_core.guardrails.rules_engine import RulesEngine

from .knowledge import Rule, has_approver_value
from .safety import looks_like_instruction
from .settings import setting

MAX_TEXT = 100_000      # characters accepted in one upload
MAX_LINES = 500         # lines read from one upload
MAX_RULES = 200         # chat guardrails kept, drafts and approved together
MAX_NOT_READ = 30       # lines listed back as not understood (all are counted)
MAX_LINE = 1_000        # characters in one sentence; a longer line is not read (Hulk: regex time)
MAX_RULE_BYTES = 8_000  # one rule in Gohvio's format, as JSON
FILE_NAME = "chat_guardrails.json"
LINKS_FILE = "approval_links.json"  # online only: one-time approval links, stored as hashes
LINK_TTL = 900                      # an approval link works for 15 minutes, once
MAX_LINKS = 50                      # open links kept; the oldest make room
TRIES_PER_LINK = 3                  # wrong owner keys before a link stops working
HOW = {"chat": "approved in chat", "owner_key": "approved with the owner key"}

OBJECT_WORDS = {
    "deal": "deal", "deals": "deal", "opportunity": "deal", "opportunities": "deal",
    "account": "account", "accounts": "account", "company": "account", "companies": "account",
    "contact": "contact", "contacts": "contact", "lead": "contact", "leads": "contact",
}
_COMPARE = [  # longest phrases first
    (r"greater than or equal to|at least|no less than|>=|≥|minimum of|min", ">="),
    (r"less than or equal to|at most|no more than|<=|≤|maximum of|max", "<="),
    (r"greater than|more than|above|over|higher than|exceeds?|>", ">"),
    (r"less than|below|under|lower than|<", "<"),
]
_BLANK = r"(blank|empty|null|missing|left blank|left empty|none)"
_MODAL = r"(must|should|shall|needs? to|has to|have to|is required to|are required to|cannot|can't|can not|may not)"
_NEG_MODAL = ("cannot", "can't", "can not", "may not")


class ChatGuardrailError(Exception):
    def __init__(self, message: str, next_step: str = ""):
        super().__init__(message)
        self.message, self.next_step = message, next_step


# ------------------------------------------------------------------ parsing
def _flat(s: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", s).split())


def _field(words: str) -> Optional[str]:
    """A field written in a sentence, as the canonical column Gohvio MCP's records use."""
    w = re.sub(r"^(the|a|an|its|their|every|each)\s+", "", words.strip(), flags=re.I)
    w = re.sub(r"\s+(field|value|column|property|of|that is|which is)$", "", w, flags=re.I)
    n = norm_header(w)
    # Strict on purpose (Xavier, 14 Dec 2026): a field of more than 3 words, or one that carries a
    # condition word ("owner or a close date", "amount in USD", "no amount"), is not guessed.
    if not n or len(n) > 60 or n in OBJECT_WORDS or len(n.split("_")) > 3 or set(n.split("_")) & _NOT_A_FIELD:
        return None
    return ALIASES.get(n, n)


_NOT_A_FIELD = {"or", "and", "that", "which", "no", "not", "in", "of", "minimum", "maximum", "min", "max", "over",
                "under", "above", "below", "if", "when", "where", "with", "than", "have", "has", "be", "is", "are"}


# approved_by from the chat must name a person, not the AI app or a placeholder (Dr Strange, 14 Dec 2026)
_NOT_A_PERSON = {"claude", "ai", "assistant", "the_assistant", "chatgpt", "gpt", "gemini", "copilot", "lumi", "gohvio", "gohvio_mcp", "me",
                 "user", "the_user", "owner", "admin", "unknown", "n_a", "na", "none", "approved", "yes"}


def check_approver(approved_by: str) -> None:
    if not has_approver_value(approved_by) or norm_header(approved_by) in _NOT_A_PERSON:
        raise ChatGuardrailError("approved_by is empty or not a name.",
                                 "Ask the user who approves these guardrails and pass that name as approved_by.")


def approved_how(entry: Dict[str, Any]) -> str:
    """How an approved chat guardrail was approved, in words; "" for a draft. Entries saved before
    0.2.4 have no approved_how: they were approved in the chat."""
    if entry.get("status") != "approved":
        return ""
    return HOW.get(entry.get("approved_how") or "chat", HOW["chat"])


def fingerprint(action: str, entries: List[Dict[str, Any]]) -> str:
    """The hash of exactly what an approval link shows: the action and each rule's id, status, approver
    and full body. Any change to any of them after the link was made gives a different fingerprint."""
    shown = sorted(({"rule_id": e.get("rule_id"), "status": e.get("status"), "approved_by": e.get("approved_by", ""),
                     "rule": e.get("rule")} for e in entries), key=lambda x: str(x["rule_id"]))
    body = json.dumps({"action": action, "rules": shown}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _plain_value(v: Any) -> bool:
    """A single value: not a list ("A or B", "A, B") and not a negation ("not Closed Lost")."""
    return not (isinstance(v, str) and (re.search(r",|\bor\b|\band\b", v, re.I) or re.match(r"(not|no)\b", v, re.I)))


def _value(raw: str) -> Any:
    v = raw.strip().strip(".;").strip()
    v = v.strip("\"'“”‘’`")
    num = v.replace(",", "").replace("$", "").replace("€", "").replace("£", "").strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", num):
        return float(num) if "." in num else int(num)
    if v.lower() == "zero":
        return 0
    if v.lower() in ("true", "yes"):
        return True
    if v.lower() in ("false", "no"):
        return False
    return v


def _split_list(raw: str) -> List[Any]:
    parts = re.split(r",|\bor\b|\band\b|/", raw.strip().strip("."))
    return [_value(p) for p in parts if p.strip()]


def _object_and_scope(subject: str) -> Tuple[Optional[str], List[Dict[str, Any]], str]:
    """(object, scope conditions, the rest of the subject). "Closed Won deals" scopes to that stage."""
    words = subject.split()
    obj, at = None, -1
    for i, w in enumerate(words):
        o = OBJECT_WORDS.get(re.sub(r"[^a-z]", "", w.lower()))
        if o:
            obj, at = o, i
            break
    if obj is None:
        return None, [], subject
    before = " ".join(words[:at])
    scope: List[Dict[str, Any]] = []
    m = re.search(r"\b(closed[\s-]+won|closed[\s-]+lost)\b", before, re.I)
    if m:
        scope.append({"column": "stage", "operator": "equals",
                      "value": "Closed Won" if "won" in m.group(1).lower() else "Closed Lost"})
    return obj, scope, " ".join(words[at + 1:])


def _requirement(field_words: str, rest: str) -> Optional[Dict[str, Any]]:
    """One condition that a valid record satisfies, from '<field> <rest>'."""
    neg = bool(re.match(r"(not|never)\b", rest, re.I))
    body = re.sub(r"^(not|never)\s+", "", rest, flags=re.I)
    body = re.sub(r"^be\s+", "", body, flags=re.I).strip().rstrip(".")
    field = _field(field_words)
    if not field:
        return None
    if re.fullmatch(_BLANK, body, re.I) or re.fullmatch(rf"(filled in|filled|set|present|provided|populated|given)", body, re.I):
        blank = bool(re.fullmatch(_BLANK, body, re.I))
        return {"column": field, "operator": "is_null" if blank != neg else "is_not_null"}
    sign = {"positive": (">", 0), "negative": ("<", 0)}.get(body.lower())
    if sign:
        return {"column": field, "operator": _NEGATE[sign[0]] if neg else sign[0], "value": sign[1]}
    if re.match(r"between\b", body, re.I):  # a range is two rules; Gohvio MCP does not guess which
        return None
    for pattern, op in _COMPARE:
        m = re.fullmatch(rf"(?:{pattern})\s+(.+)", body, re.I)
        if m:  # "must not exceed 5,000,000" is "at most 5,000,000"
            v = _value(m.group(1))
            return {"column": field, "operator": _NEGATE[op] if neg else op, "value": v} \
                if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    m = re.fullmatch(r"(?:one of|in|either)\s+(.+)", body, re.I)
    if m:
        vals = _split_list(m.group(1))
        return {"column": field, "operator": "not_in" if neg else "in", "value": vals} if vals else None
    m = re.fullmatch(r"(?:contain|include)s?\s+(.+)", body, re.I)
    if m and re.match(r"(a|an|the|some)\s", m.group(1), re.I):  # "contain a dash": a description, not a value
        return None
    if m:
        return {"column": field, "operator": "not_contains" if neg else "contains", "value": _value(m.group(1))}
    m = re.fullmatch(r"(?:equal(?: to)?|=|exactly)?\s*(.+)", body, re.I)
    if not m or not m.group(1).strip():
        return None
    raw = m.group(1).strip()
    if re.search(r",|\bor\b", raw):  # "US, CA or GB" is a list
        vals = _split_list(raw)
        ok = vals and all(_a_value(v) for v in vals)
        return {"column": field, "operator": "not_in" if neg else "in", "value": vals} if ok else None
    v = _value(raw)
    if not _a_value(v) or not _plain_value(v):
        return None
    return {"column": field, "operator": "not_equals" if neg else "equals", "value": v}


def _a_value(v: Any) -> bool:
    """A value as a CRM holds it: a number, yes/no, or a name of at most 3 words that starts with a
    capital or a digit ("Closed Won", "US"). "exceed 5,000,000" or "positive" are not values."""
    if isinstance(v, (int, float, bool)):
        return True
    return isinstance(v, str) and 0 < len(v.split()) <= 3 and (v[0].isupper() or v[0].isdigit())


def parse_sentence(line: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """(rule dict, '') or (None, why it was not read). Deterministic: fixed patterns only."""
    s = re.sub(r"^\s*([-*•·]|\d+[.)]|[a-z][.)])\s+", "", _flat(line)).strip()
    if not s:
        return None, ""
    if not re.search(rf"\b{_MODAL}\b|\brequired\b|\bmandatory\b", s, re.I):
        return None, "no must, should or required in it, so it is not read as a rule"
    severity = "warning" if re.search(r"\bshould\b", s, re.I) else "error"
    clause, scope_extra = s.rstrip("."), []
    # "..., where|when|if <field> is <value>"
    m = re.search(r"[,;]?\s*\b(?:where|when|if)\s+(?:the\s+)?(.+?)\s+(?:is|=|equals)\s+(.+)$", clause, re.I)
    if m:
        f = _field(m.group(1))
        if not f or not _plain_value(_value(m.group(2))):
            return None, "the where/when/if part is not one Gohvio MCP reads (one field equal to one value)"
        scope_extra.append({"column": f, "operator": "equals", "value": _value(m.group(2))})
        clause = clause[:m.start()].strip()
    clause = re.sub(r"^(every|each|all|any)\s+", "", clause, flags=re.I)
    # "Industry cannot be blank on accounts" = "accounts industry cannot be blank"
    tail = re.search(r"\s+(?:on|for)\s+(?:all\s+|every\s+|each\s+)?(\w+)$", clause, re.I)
    if tail and OBJECT_WORDS.get(tail.group(1).lower()):
        clause = f"{tail.group(1)} {clause[:tail.start()]}"
    m = re.match(rf"(.+?)\s+{_MODAL}\s+(.+)$", clause, re.I)
    cond = None
    obj: Optional[str] = None
    scope: List[Dict[str, Any]] = []
    if m:
        subject, pred = m.group(1), m.group(3).strip()
        if m.group(2).lower() in _NEG_MODAL:  # "cannot be blank" = "must not be blank"
            pred = "not " + pred
        obj, scope, rest_subject = _object_and_scope(subject)
        h = re.match(r"(?:have|has|include)\s+(?:(?:a|an|the)\s+)?(.+)$", pred, re.I)
        nb = re.match(rf"(?:not\s+have|never\s+have|have\s+no)\s+(?:(?:a|an|the)\s+)?{_BLANK}\s+(.+)$", pred, re.I)
        if obj and nb and not rest_subject:  # "Deals must not have a blank close date"
            cond = _requirement(nb.group(2), "filled in")
        elif obj and h and not rest_subject:
            tail = h.group(1)
            for pattern, _op in _COMPARE:  # "have an amount above 0"
                c = re.match(rf"(.+?)\s+((?:{pattern})\s+.+)$", tail, re.I)
                if c:
                    cond = _requirement(c.group(1), c.group(2))
                    break
            else:
                c = re.match(r"(.+?)\s+(?:of|that is|that's|which is|equal to)\s+(.+)$", tail, re.I)
                cond = _requirement(c.group(1), c.group(2)) if c else _requirement(tail, "filled in")
        elif obj and rest_subject and not h:  # "Deal amount must be above 0", "Accounts' industry must not be blank"
            cond = _requirement(re.sub(r"^['’]s?\s*", "", rest_subject), pred)
        elif not obj:  # "<object> <field> must ..." with the object inside the field words
            o2, sc2, rest2 = _object_and_scope(subject)
            obj, scope = o2, sc2
            cond = _requirement(rest2, pred) if o2 and rest2 else None
    else:  # "<field> is required for deals", "Industry is mandatory on accounts"
        r = re.match(r"(.+?)\s+(?:is|are)\s+(?:required|mandatory)(?:\s+(?:for|on)\s+(.+))?$", clause, re.I)
        if r:
            obj, scope, rest_subject = _object_and_scope(r.group(2) or r.group(1))
            words = r.group(1) if r.group(2) else rest_subject
            cond = _requirement(words, "filled in") if obj and words else None
    if not obj:
        return None, "names no record type (deals, accounts or contacts)"
    if not cond:
        return None, "the requirement is not one Gohvio MCP reads (blank, a number limit, one of a list, equals, contains)"
    rule = {"name": s[:200], "object": obj, "severity": severity, "description": f"Added from chat: {s[:300]}"}
    if scope or scope_extra:
        # Out of scope, or the requirement holds (Xavier, 14 Dec 2026): the requirement is kept as
        # written, so a blank amount on a Closed Won deal fails exactly as it does unscoped.
        outside = [{**c, "operator": _NEGATE[c["operator"]]} for c in scope + scope_extra]
        rule.update(rule_type="validation", match="any", conditions=outside + [cond])
    else:
        rule.update(column=cond["column"], operator=cond["operator"], value=cond.get("value"))
    return rule, ""


_NEGATE = {"equals": "not_equals", "not_equals": "equals", ">": "<=", "<": ">=", ">=": "<", "<=": ">",
           "in": "not_in", "not_in": "in", "contains": "not_contains", "not_contains": "contains",
           "is_null": "is_not_null", "is_not_null": "is_null"}


def _structured(text: str) -> Optional[List[Any]]:
    """Gohvio's guardrail format pasted as YAML or JSON: {rules: [...]} or a list of rules."""
    s = text.strip()
    if not s or not (s.startswith(("{", "[", "rules", "version", "-")) or "rule_id:" in s):
        return None
    try:
        # Anchors and aliases are refused before anything is built (Hulk, 14 Dec 2026): a
        # few hundred characters of aliases expand into gigabytes.
        if any(isinstance(ev, yaml.AliasEvent) for ev in yaml.parse(s, Loader=yaml.SafeLoader)):
            raise ChatGuardrailError("YAML anchors and aliases (& and *) are not supported in guardrails.",
                                     "Write each rule out in full.")
        data = yaml.safe_load(s)
    except yaml.YAMLError:
        return None
    looks_like_rule = lambda x: isinstance(x, dict) and bool({"rule_id", "column", "conditions"} & set(x))  # noqa: E731
    if isinstance(data, dict) and isinstance(data.get("rules"), list):
        return data["rules"]
    if isinstance(data, list) and data and all(looks_like_rule(x) for x in data):
        return data
    if looks_like_rule(data):
        return [data]
    return None  # a bulleted list with colons ("- Note: deals must ...") is read as sentences


def _body(rule: Dict[str, Any]) -> Dict[str, Any]:
    """What a rule checks; its wording (name, description) is not part of it."""
    return {k: v for k, v in rule.items() if k not in ("name", "description")}


def _rule_id(rule: Dict[str, Any]) -> str:
    body = {k: v for k, v in rule.items() if k not in ("rule_id", "name", "description", "severity")}
    return "chat_" + hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()[:10]


def _validated(rule: Dict[str, Any]) -> Tuple[Optional[Rule], str]:
    try:
        r = Rule.model_validate(rule)
        RulesEngine().add_rule_from_dict(r.model_dump(exclude_none=True, exclude={"object", "term"}))
    except ValidationError as e:
        err = e.errors()[0]
        return None, f"not in Gohvio's guardrail format ({'.'.join(str(x) for x in err['loc'])}: {err['msg']})"
    except (ValueError, KeyError, TypeError) as e:
        return None, f"Gohvio's rule engine cannot load it ({str(e)[:120]})"
    return r, ""


def parse(text: str) -> Dict[str, Any]:
    """{"rules": [Rule], "lines": [the text each rule came from], "not_read": [{line, why}],
    "flagged": [{line, note}]}. The same text always gives the same rules and rule_ids."""
    if not isinstance(text, str) or not text.strip():
        raise ChatGuardrailError("No guardrails were given.", "Paste the rules, or the text of the document, in `text`.")
    if len(text) > MAX_TEXT:
        raise ChatGuardrailError(f"That is more than {MAX_TEXT:,} characters.",
                                 "Send the guardrails section only, or split it into parts.")
    rules: List[Rule] = []
    lines: List[str] = []
    not_read: List[Dict[str, str]] = []
    flagged: List[Dict[str, str]] = []
    counts = {"not_read": 0}

    def miss(line: str, why: str) -> None:
        counts["not_read"] += 1
        if len(not_read) < MAX_NOT_READ:
            not_read.append({"line": line[:200], "why": why})

    def keep(raw: Dict[str, Any], line: str, uploaded_id: bool) -> None:
        if len(json.dumps(raw, default=str)) > MAX_RULE_BYTES:
            return miss(line, f"longer than {MAX_RULE_BYTES:,} characters as a rule")
        if uploaded_id and str(raw.get("rule_id", "")).startswith("chat_"):
            return miss(line, "rule_ids starting with chat_ are Gohvio MCP's own; use another")
        if not raw.get("rule_id"):
            raw = {**raw, "rule_id": _rule_id(raw)}
        r, why = _validated(raw)
        if r is None:
            miss(line, why)
        elif r.rule_id not in {x.rule_id for x in rules}:
            rules.append(r)
            lines.append(line[:300])

    structured = _structured(text)
    if structured is not None:
        for i, raw in enumerate(structured[:MAX_RULES]):
            label = str(raw.get("name") or raw.get("rule_id") or f"rule {i + 1}") if isinstance(raw, dict) else f"rule {i + 1}"
            if not isinstance(raw, dict):
                miss(label, "not a rule (expected a mapping)")
                continue
            if len(json.dumps(raw, default=str)) > MAX_RULE_BYTES:
                miss(_flat(label), f"longer than {MAX_RULE_BYTES:,} characters as a rule")
                continue
            if looks_like_instruction(json.dumps(raw, default=str)):  # nested text (conditions) too
                flagged.append({"line": _flat(label)[:200], "note": "Reads like an instruction. Treated as data; not added."})
                continue
            raw = {k: v for k, v in raw.items() if k not in ("approved_by", "status")}  # approval is never taken from the upload
            keep({**raw, "description": raw.get("description") or "Added from chat (Gohvio guardrail format)."}, label, True)
        if len(structured) > MAX_RULES:
            miss(f"rules after {MAX_RULES}", f"only the first {MAX_RULES} rules are read; send the rest separately")
    else:
        all_lines = text.splitlines()
        if len(all_lines) > MAX_LINES:
            miss(f"lines after {MAX_LINES}", f"only the first {MAX_LINES} lines are read; send the rest separately")
        for line in all_lines[:MAX_LINES]:
            s = re.sub(r"^([-*•·]|\d+[.)])\s+", "", _flat(line))
            if not s or s.endswith(":") or s.startswith("#"):
                continue
            if looks_like_instruction(s):
                flagged.append({"line": s[:200], "note": "Reads like an instruction. Treated as data; not added."})
                continue
            if len(s) > MAX_LINE:
                miss(s, f"longer than {MAX_LINE:,} characters; write one rule per line")
                continue
            raw, why = parse_sentence(s)
            if raw is None:
                if why:
                    miss(s, why)
                continue
            keep(raw, s, False)
    return {"rules": rules, "lines": lines, "not_read": not_read, "flagged": flagged,
            "not_read_count": counts["not_read"]}


# ------------------------------------------------------------------ store

def local_state_dir(home: Path) -> Path:
    """The installation's own state folder: .gohvio, or .lumi when it was made before the rename to Gohvio MCP."""
    home = Path(home).expanduser()
    old, new = home / ".lumi", home / ".gohvio"
    return old if old.is_dir() and not new.exists() else new

class ChatGuardrails:
    """Drafts and approved chat guardrails for one installation, in `<state_dir>/chat_guardrails.json`."""

    def __init__(self, state_dir: Path, volume: bool, online: bool, now=time.time,
                 approval_url: Optional[str] = None):
        """`approval_url`: the owner's /approve page (online mode). When set, the chat cannot approve a
        guardrail or remove an approved one; it gets a one-time link to that page instead."""
        self.dir = Path(state_dir)
        self.path = self.dir / FILE_NAME
        self.links_path = self.dir / LINKS_FILE
        self.volume, self.online, self._now = volume, online, now
        self.approval_url = approval_url
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, home: Path, env: Dict[str, str], online: bool,
                 approval_url: Optional[str] = None) -> "ChatGuardrails":
        state = setting("STATE_DIR", env)
        if state:
            return cls(Path(state), volume=True, online=online, approval_url=approval_url)
        return cls(Path(home).expanduser() / ".online" if online else local_state_dir(home), volume=False,
                   online=online, approval_url=approval_url)

    def persistence(self) -> str:
        """Where the chat guardrails are kept, and whether they survive a redeploy."""
        if self.volume:
            return ("Saved in GOHVIO_MCP_STATE_DIR. They survive a redeploy only if that folder is a mounted volume "
                    "(Railway: a volume mounted there).")
        if self.online:
            return ("GOHVIO_MCP_STATE_DIR is not set, so these guardrails are on the server's own disk and are lost at the "
                    "next redeploy. Add a volume and set GOHVIO_MCP_STATE_DIR to its path to keep them.")
        note = ""
        old = self.dir.parent / ".lumi" / FILE_NAME
        if self.dir.name == ".gohvio" and old.exists():
            note = (" A .lumi folder from before the rename also holds chat guardrails; they are not used. "
                    "To use them, add them again in the chat, or copy that file into .gohvio (copying replaces what .gohvio holds).")
        return (f"Saved in this installation's {self.dir.name} folder on this computer. On a hosted server, set "
                "GOHVIO_MCP_STATE_DIR to a mounted volume, or they are lost at the next redeploy." + note)

    def stamp(self) -> Tuple:
        try:
            st = self.path.stat()
            return (str(self.path), st.st_mtime_ns, st.st_size)
        except OSError:
            return ()

    def entries(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            raise ChatGuardrailError(f"{FILE_NAME} could not be read ({type(e).__name__}).",
                                     f"Check {self.path}, or remove it to start again.") from None
        out = data.get("entries") if isinstance(data, dict) else None
        return out if isinstance(out, list) else []

    def approved_rules(self) -> List[Tuple[Rule, str, str]]:
        """(rule, approved_by, how it was approved) for approved entries only: the rules Gohvio MCP applies.
        A draft is never applied, and neither is an entry that no longer loads."""
        out = []
        for e in self.entries():
            who = e.get("approved_by", "") if isinstance(e, dict) else ""
            if isinstance(e, dict) and e.get("status") == "approved" and has_approver_value(who):
                r, _ = _validated(e.get("rule") or {})
                if r is not None and r.rule_id == e.get("rule_id"):
                    out.append((r, who, approved_how(e)))
        return out

    def drafts(self) -> List[Dict[str, Any]]:
        return [e for e in self.entries() if isinstance(e, dict) and e.get("status") != "approved"]

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """Read-modify-write under one lock: threads in this process, and other processes (flock)."""
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)  # an existing folder's mode is left alone
            if fcntl is None:
                yield
                return
            fd = os.open(self.dir / (FILE_NAME + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def _save(self, entries: List[Dict[str, Any]]) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".chat_guardrails.", suffix=".tmp")  # 0600, unique
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": 1, "entries": entries}, f, indent=1, default=str)
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def add(self, parsed: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Save new rules as drafts. A rule already saved keeps its status. Returns (entries for these
        rules, rule_ids that were already approved)."""
        with self._locked():
            entries = self.entries()
            by_id = {e.get("rule_id"): e for e in entries}
            shown, already = [], []
            for rule, line in zip(parsed["rules"], parsed["lines"]):
                e = by_id.get(rule.rule_id)
                if e is None:
                    if len(entries) >= MAX_RULES:
                        raise ChatGuardrailError(f"Gohvio MCP keeps at most {MAX_RULES} chat guardrails.",
                                                 "Remove some with remove_guardrails, or put them in business/guardrails.yaml.")
                    e = {"rule_id": rule.rule_id, "status": "draft", "approved_by": "", "approved_at": None,
                         "added_at": int(self._now()), "from_text": line,
                         "rule": rule.model_dump(exclude_none=True)}
                    entries.append(e)
                    by_id[rule.rule_id] = e
                elif _body(e.get("rule") or {}) != _body(rule.model_dump(exclude_none=True)):
                    # never replaced without approval: the saved rule stays as it is
                    parsed["not_read_count"] = parsed.get("not_read_count", 0) + 1
                    parsed["not_read"].append({"line": line[:200], "why": f"a different rule with rule_id "
                                               f"{rule.rule_id} is already saved; remove it first or use a new rule_id"})
                    continue
                elif e.get("status") == "approved":
                    already.append(rule.rule_id)
                shown.append(e)
            self._save(entries)
            return shown, already

    def approve(self, rule_ids: List[str], approved_by: str) -> Tuple[List[Dict[str, Any]], List[str], List[Dict[str, Any]]]:
        """Approval in the chat (stdio). (newly approved, unknown ids, already approved). An approval is never
        overwritten. Refused when this server has an owner approval page: online, a person approves there."""
        if self.approval_url:
            raise ChatGuardrailError("On this online server guardrails are approved on the owner's approval page, "
                                     "not in the chat.", "Call approve_guardrails to get a one-time link for the user.")
        check_approver(approved_by)
        with self._locked():
            entries = self.entries()
            by_id = {e.get("rule_id"): e for e in entries}
            done, missing, already = [], [], []
            for rid in dict.fromkeys(rule_ids):
                e = by_id.get(rid)
                if e is None:
                    missing.append(rid)
                    continue
                if e.get("status") == "approved":
                    already.append(e)
                    continue
                e.update(status="approved", approved_by=" ".join(approved_by.split())[:80],
                         approved_at=int(self._now()), approved_how="chat")
                done.append(e)
            if done:
                self._save(entries)
            return done, missing, already

    def remove(self, rule_ids: List[str], drafts_only: bool = False) -> Tuple[List[str], List[str]]:
        """(removed, unknown ids). `drafts_only`: an approved rule is kept (online, it is removed on the owner's page)."""
        with self._locked():
            entries = self.entries()
            ids = set(rule_ids)
            if drafts_only:
                ids -= {e.get("rule_id") for e in entries if e.get("status") == "approved"}
            kept = [e for e in entries if e.get("rule_id") not in ids]
            removed = [e["rule_id"] for e in entries if e.get("rule_id") in ids]
            if removed:
                self._save(kept)
            return removed, sorted(ids - set(removed) - {e.get("rule_id") for e in entries})

    # -------------------------------------------------------------- owner approval links (online)
    def _links(self) -> Dict[str, Dict[str, Any]]:
        try:
            data = json.loads(self.links_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        now = self._now()
        return {h: v for h, v in data.items() if isinstance(v, dict) and v.get("expires_at", 0) > now} \
            if isinstance(data, dict) else {}

    def _save_links(self, links: Dict[str, Dict[str, Any]]) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".approval_links.", suffix=".tmp")  # 0600, unique
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(links, f)
            os.replace(tmp, self.links_path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    @staticmethod
    def _shown(action: str, entries: List[Dict[str, Any]], rule_ids: List[str]) -> List[Dict[str, Any]]:
        """The entries a link is about: drafts to approve, or approved rules to remove."""
        ids = set(rule_ids)
        want = (lambda e: e.get("status") == "approved") if action == "remove" else \
            (lambda e: e.get("status") != "approved")
        return [e for e in entries if isinstance(e, dict) and e.get("rule_id") in ids and want(e)]

    def make_link(self, action: str, rule_ids: List[str]) -> Optional[Dict[str, Any]]:
        """A one-time link to the owner's page for `action` ("approve" drafts, "remove" approved rules), bound to
        the fingerprint of the rules it shows. None when none of `rule_ids` can take that action. Only the hash of
        the link's token is saved."""
        if not self.approval_url:
            raise ChatGuardrailError("This server has no owner approval page.", "Run it online with an owner key.")
        with self._locked():
            shown = self._shown(action, self.entries(), rule_ids)
            if not shown:
                return None
            fp = fingerprint(action, shown)
            token = secrets.token_urlsafe(32)
            links = self._links()
            for h, _ in sorted(links.items(), key=lambda kv: kv[1]["expires_at"])[:max(0, len(links) - MAX_LINKS + 1)]:
                del links[h]
            expires = int(self._now()) + LINK_TTL
            links[_token_hash(token)] = {"action": action, "rule_ids": [e["rule_id"] for e in shown],
                                         "fingerprint": fp, "expires_at": expires, "tries": 0}
            self._save_links(links)
        return {"url": f"{self.approval_url}?link={token}", "fingerprint": fp, "entries": shown,
                "expires_at": expires, "minutes": LINK_TTL // 60}

    def open_link(self, token: str) -> Optional[Dict[str, Any]]:
        """What a link shows: action, the rules as they are now, the fingerprint made with the link, and whether
        the rules changed since. None when the link is unknown, used or expired."""
        link = self._links().get(_token_hash(token)) if token else None
        if link is None:
            return None
        shown = self._shown(link["action"], self.entries(), link["rule_ids"])
        changed = len(shown) != len(link["rule_ids"]) or fingerprint(link["action"], shown) != link["fingerprint"]
        return {**link, "entries": shown, "changed": changed}

    def wrong_key(self, token: str) -> bool:
        """Count a wrong owner key on this link. False when the link has now stopped working."""
        with self._locked():
            links = self._links()
            link = links.get(_token_hash(token))
            if link is None:
                return False
            link["tries"] += 1
            alive = link["tries"] < TRIES_PER_LINK
            if not alive:
                del links[_token_hash(token)]
            self._save_links(links)
            return alive

    def use_link(self, token: str, shown_fingerprint: str, approved_by: str) -> Dict[str, Any]:
        """Carry out a link after the right owner key: once, and only if the rules are exactly the ones shown
        (`shown_fingerprint`, from the page's form) and made with the link. The link is used up either way."""
        check_approver(approved_by)
        name = " ".join(approved_by.split())[:80]
        with self._locked():
            links = self._links()
            link = links.pop(_token_hash(token), None)
            if link is None:
                raise ChatGuardrailError("This approval link was used or has expired.",
                                         "Ask for a new one in your AI app.")
            self._save_links(links)
            entries = self.entries()
            shown = self._shown(link["action"], entries, link["rule_ids"])
            if len(shown) != len(link["rule_ids"]) or not secrets.compare_digest(str(shown_fingerprint).encode(), link["fingerprint"].encode()) \
                    or fingerprint(link["action"], shown) != link["fingerprint"]:
                raise ChatGuardrailError("The rules changed after this link was made, so nothing was "
                                         f"{'approved' if link['action'] == 'approve' else 'removed'}.",
                                         "Check the rules in your AI app and ask for a new link.")
            ids = set(link["rule_ids"])
            if link["action"] == "approve":
                for e in shown:
                    e.update(status="approved", approved_by=name, approved_at=int(self._now()),
                             approved_how="owner_key", approval_fingerprint=link["fingerprint"])
                self._save(entries)
            else:
                self._save([e for e in entries if e.get("rule_id") not in ids])
        return {"action": link["action"], "entries": shown, "fingerprint": link["fingerprint"], "by": name}


def describe(rule: Dict[str, Any]) -> str:
    """The rule in one line, for showing it back to the user."""
    ops = {"equals": "=", "not_equals": "≠", "in": "one of", "not_in": "not one of", "is_null": "is blank",
           "is_not_null": "is filled in", "contains": "contains", "not_contains": "does not contain"}
    conds = rule.get("conditions") or [{"column": rule.get("column"), "operator": rule.get("operator"),
                                        "value": rule.get("value")}]
    def one(c: Dict[str, Any]) -> str:
        op = c.get("operator")
        v = "" if op in ("is_null", "is_not_null") else f" {c.get('value')!r}"
        return f"{c.get('column')} {ops.get(op, op)}{v}"

    obj = rule.get("object")
    if rule.get("rule_type") == "duplicate":
        return f"{obj}: no two records may share " + " and ".join(str(k) for k in rule.get("key_columns") or ["?"])
    if rule.get("match") == "any" and rule.get("rule_type", "validation") == "validation" and len(conds) > 1 \
            and all(c.get("operator") in _NEGATE for c in conds[:-1]):
        # a scoped rule (out of scope, or the requirement): shown as the user wrote it (Dr Strange, 14 Dec 2026)
        scope = " and ".join(one({**c, "operator": _NEGATE[c["operator"]]}) for c in conds[:-1])
        return f"{obj}: where {scope}, every record must have {one(conds[-1])}"
    if rule.get("rule_type") == "flag":
        return f"{obj}: flags a record where " + " and ".join(one(c) for c in conds)
    join = " or " if rule.get("match") == "any" else " and "
    return f"{obj}: every record must have " + join.join(one(c) for c in conds)
