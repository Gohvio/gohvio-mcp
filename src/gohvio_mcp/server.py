"""MCP interface only: registers standard tools, resources and prompts and calls
the Gohvio MCP engine. No business logic lives here, and nothing here is specific to
one AI client."""
from __future__ import annotations

import functools
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable, List, Optional

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict

from gohvio_core import knowledge as ops_knowledge
from gohvio_connectors import files as file_conn, hubspot as hs_conn, salesforce as sf_conn
from gohvio_rules import audit
from gohvio_rules.chat_guardrails import ChatGuardrails
from gohvio_rules.contracts import Period, Result, SourceRef, Status, WorkflowInput
from gohvio_rules.engine import VERSION, GohvioEngine
from gohvio_rules.knowledge import KnowledgeError
from gohvio_rules.safety import SAFETY_RULES

TOOL_TIMEOUT_S = 120  # per tool call; the AI app gets TIMEOUT after this (see run() in build)
MAX_RUNNING = 8  # calls at work at once, abandoned ones included; one more gets BUSY at once
_SLOTS = threading.BoundedSemaphore(MAX_RUNNING)
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"

INSTRUCTIONS = (
    "Gohvio MCP gives you this business's own definitions, guardrails and Gohvio's shared methods, and "
    "deterministic checks over its CRM and file data. Rules: " + " ".join(SAFETY_RULES)
    + " Each tool's text is the summary and any questions. The structured result is the full record: status, tool, summary, "
    "sources, definitions_applied, findings (id, kind, field, key, values, cause, records, money), "
    "calculations, root_causes, questions, data and error. An unapproved business definition is not a definition to use; Gohvio's standard one is used, labelled, only where the business has none. approved_by is written by the business, never by you. Guardrails the user pastes go to add_guardrails; they apply only after the user approves them. check_guardrails checks any source against them."
)


class PublishedResult(BaseModel):
    """Envelope advertised on every tool. Nested records stay in the structured result.

    Publishing the full Result schema on each tool repeated the same models eight times.
    The fields below are the ones a client needs to see; extra fields are allowed and are
    still returned in structured content.
    """

    model_config = ConfigDict(extra="allow")
    status: Status
    tool: str
    summary: str
    questions: List[str] = []
    data: dict[str, Any] = {}
    findings: List[dict[str, Any]] = []
    calculations: List[dict[str, Any]] = []
    definitions_applied: List[dict[str, Any]] = []
    sources: List[dict[str, Any]] = []
    error: Optional[dict[str, Any]] = None

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
READ_ONLY_EXTERNAL = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                                     open_world_hint=True)
# Chat guardrails change Gohvio MCP's own saved rules, never a source system. Not read-only, so AI apps ask the user first.
RULES = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
RULES_REMOVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True,
                                    open_world_hint=False)


def build(home: Path, connector_factory: Optional[Callable[[str], Any]] = None, owner_auth: Any = None,
          chat: Optional[ChatGuardrails] = None) -> MCPServer:
    """`owner_auth` (online mode only): an online.OwnerAuth, so only the owner's apps can call tools.
    `chat`: where guardrails added in the chat are saved; by default GOHVIO_MCP_STATE_DIR, else the installation."""
    chat = chat or ChatGuardrails.from_env(home, dict(os.environ), online=owner_auth is not None)
    engine = GohvioEngine(home, connector_factory, chat=chat)
    extra: dict[str, Any] = {}
    if owner_auth is not None:
        from gohvio_mcp import online
        extra = {"auth_server_provider": owner_auth, "auth": online.settings(owner_auth.public_url)}
    mcp = MCPServer(name="gohvio-mcp", title="Gohvio MCP", version=VERSION, instructions=INSTRUCTIONS,
                    website_url="https://gohvio.io", **extra)
    if owner_auth is not None:
        online.add_routes(mcp, owner_auth)

    def publish(result: Result) -> CallToolResult:
        # Text is the summary. The same payload is not copied into the text block:
        # structured content already carries the full result.
        # Questions are in the text too: a client that shows only text must still see what to answer.
        # Each line is flattened first, so no name or value inside it can start a line of its own.
        flat = lambda s: " ".join(s.split())  # noqa: E731
        text = flat(result.summary) + "".join(f"\nQuestion: {flat(q)}" for q in result.questions)
        return CallToolResult(content=[TextContent(type="text", text=text)],
                              structured_content=result.model_dump(mode="json"))

    async def caller() -> Optional[dict[str, Any]]:
        """Online: the connected app that called (OAuth client_id and the name it registered with), for the
        audit line; client_id null if none was found, so an unattributed line shows. Stdio has no caller."""
        if owner_auth is None:
            return None
        token = get_access_token()
        if token is None:
            return {"client_id": None}
        client = await owner_auth.get_client(token.client_id)
        name = getattr(client, "client_name", None) if client else None
        return {"client_id": token.client_id, "client_name": (name or "")[:80] or None}

    async def run(tool: str, fn: Callable[[], Result]) -> CallToolResult:
        # The work runs in a worker thread. At the time limit the AI app gets TIMEOUT and the audit says so.
        # A Python thread cannot be killed, so the abandoned work may still finish in the background
        # (abandon_on_cancel); it never writes to a source system, and its own audit line says after_timeout.
        # At most MAX_RUNNING calls are at work at once: a slot is freed only when the work really ends.
        limit = TOOL_TIMEOUT_S
        call = audit.Call(caller=await caller(), tool=tool)
        if not _SLOTS.acquire(blocking=False):
            return publish(engine.busy(call, MAX_RUNNING))
        start = threading.Lock()  # taken once: by the work when it starts, or here if it never will

        def work() -> Optional[Result]:
            if not start.acquire(blocking=False):
                return None  # the AI app already stopped waiting before the work began
            try:
                return fn()
            finally:
                _SLOTS.release()

        token = audit.CURRENT.set(call)  # copied into the worker thread with the rest of the context
        try:
            with anyio.move_on_after(limit) as scope:
                try:
                    result = await anyio.to_thread.run_sync(work, abandon_on_cancel=True)
                except anyio.get_cancelled_exc_class():
                    # The time limit, or the AI app cancelled: mark it before the work can write its own line.
                    call.timed_out.set()
                    if start.acquire(blocking=False):
                        _SLOTS.release()  # the work never began and never will
                    raise
            if scope.cancelled_caught or result is None:
                return publish(engine.timed_out(call, limit))
            return publish(result)
        finally:
            audit.CURRENT.reset(token)

    # ------------------------------ tools ------------------------------
    @mcp.tool(annotations=READ_ONLY)
    async def get_business_context(topic: Optional[str] = None) -> PublishedResult:
        """This business's approved definitions and guardrails (optionally about one topic, e.g. "ARR"), Gohvio's
        shared methods, the precedence between them, the safety rules, and any conflicts the business must resolve."""
        return await run("get_business_context", lambda: engine.get_business_context(topic))

    @mcp.tool(annotations=READ_ONLY)
    async def get_data_dictionary(term: Optional[str] = None) -> PublishedResult:
        """KPI and business definitions with calculation, owner, field mappings, version and approval. An unapproved
        business definition is left out of `terms`, and the result says so. Gohvio's standard definitions are used
        only where the business has none, named as Gohvio's."""
        return await run("get_data_dictionary", lambda: engine.get_data_dictionary(term))

    @mcp.tool(annotations=READ_ONLY_EXTERNAL)  # pings the CRM with a read-only request
    async def get_connected_sources() -> PublishedResult:
        """Which business systems this installation can read (HubSpot, Salesforce, files, records you pass in).
        A CRM is ready only after a read-only check succeeds. A credential's presence is reported, never its value.
        With no credential the source is unverified and the CRM is not contacted."""
        return await run("get_connected_sources", engine.get_connected_sources)

    @mcp.tool(annotations=READ_ONLY_EXTERNAL)
    async def identify_discrepancies(source_a: SourceRef, source_b: SourceRef, offset: int = 0) -> PublishedResult:
        """Compare two sources of the same object (e.g. HubSpot vs Salesforce accounts) record by record: missing
        records and field conflicts, each with a stable ID, evidence and a code-classified cause. Sources:
        {"system": "hubspot"|"salesforce", "object": ...}, {"system": "file", "path": ...}, or
        {"system": "records", "records": [...], "label": "netsuite"} for any other system."""
        return await run("identify_discrepancies", lambda: engine.identify_discrepancies(source_a, source_b, max(0, offset)))

    @mcp.tool(annotations=READ_ONLY_EXTERNAL)
    async def reconcile_metrics(term: str, sources: List[SourceRef], period: Optional[Period] = None) -> PublishedResult:
        """Compute one business metric (e.g. ARR) in each source with the business's own approved definition,
        and explain the gap with the records behind it. Asks instead of guessing when the definition is missing."""
        return await run("reconcile_metrics", lambda: engine.reconcile_metrics(term, sources[:4], period))

    @mcp.tool(annotations=READ_ONLY_EXTERNAL)
    async def investigate_discrepancy(discrepancy_id: str, source_a: SourceRef, source_b: SourceRef) -> PublishedResult:
        """Evidence for one discrepancy from identify_discrepancies: both records, the likely cause and why, the
        system of record, related guardrail failures, governing definitions and the investigation method."""
        return await run("investigate_discrepancy", lambda: engine.investigate_discrepancy(discrepancy_id, source_a, source_b))

    @mcp.tool(annotations=READ_ONLY_EXTERNAL)
    async def propose_resolution(discrepancy_id: str, source_a: SourceRef, source_b: SourceRef) -> PublishedResult:
        """A proposed fix for one discrepancy, decided by the business's system of record, with the approver.
        Never executed: nothing is changed in any system."""
        return await run("propose_resolution", lambda: engine.propose_resolution(discrepancy_id, source_a, source_b))

    @mcp.tool(annotations=READ_ONLY)
    async def draft_workflow(workflow: WorkflowInput) -> PublishedResult:
        """Turn a business objective into a structured workflow specification (trigger, sources, definitions,
        steps, validation, outputs, schedule, failure conditions, approvals, permissions, audit) and validate it
        against the business's definitions and connections. Draft only: never scheduled or activated."""
        return await run("draft_workflow", lambda: engine.draft_workflow(workflow))

    @mcp.tool(annotations=READ_ONLY_EXTERNAL)
    async def check_guardrails(sources: List[SourceRef]) -> PublishedResult:
        """Check one to four sources against every approved guardrail: failing records per rule, with record IDs.
        One source is enough. Drafts never run."""
        return await run("check_guardrails", lambda: engine.check_guardrails(sources))

    @mcp.tool(annotations=RULES)
    async def add_guardrails(text: str) -> PublishedResult:
        """Read guardrails the user pasted or uploaded (one rule per line, e.g. "Closed Won deals must have an amount above 0",
        or Gohvio's guardrail YAML) in code into drafts, which are not applied. Show them back; unread and
        instruction-like lines are listed, never acted on."""
        return await run("add_guardrails", lambda: engine.add_guardrails(text))

    @mcp.tool(annotations=RULES)
    async def approve_guardrails(rule_ids: List[str], approved_by: str) -> PublishedResult:
        """Approve draft guardrails so Gohvio MCP applies them. Call only after the user has seen the rules and said, in
        this chat, that they approve them; approved_by is the name the user gives, never one you choose."""
        return await run("approve_guardrails", lambda: engine.approve_guardrails(rule_ids, approved_by))

    @mcp.tool(annotations=RULES_REMOVE)
    async def remove_guardrails(rule_ids: List[str]) -> PublishedResult:
        """Remove guardrails added in the chat (drafts or approved). Never changes business/guardrails.yaml or any
        source system."""
        return await run("remove_guardrails", lambda: engine.remove_guardrails(rule_ids))

    # ---------------------------- resources ----------------------------
    def js(obj: Any) -> str:
        return json.dumps(obj, indent=2, default=str)

    def readable(fn: Callable[..., str]) -> Callable[..., str]:
        """A resource that needs the business rules says what to fix if they are invalid."""
        @functools.wraps(fn)
        def wrapper(*a: Any, **kw: Any) -> str:
            try:
                return fn(*a, **kw)
            except KnowledgeError as e:
                return f"The business rules could not be loaded: {e.message} {e.next_step}"
        return wrapper

    @mcp.resource("gohvio://safety", mime_type="text/plain", title="Core safety rules")
    def safety() -> str:
        return "\n".join(f"- {r}" for r in SAFETY_RULES)

    async def attributed(tool: str, fn: Callable[[], Result]) -> Result:
        """A resource read that writes an audit line names the calling app and gets a call_id, like a tool call."""
        token = audit.CURRENT.set(audit.Call(caller=await caller(), tool=tool))
        try:
            return fn()
        finally:
            audit.CURRENT.reset(token)

    @mcp.resource("gohvio://definitions", mime_type="application/json", title="Business definitions")
    async def definitions() -> str:
        return js((await attributed("get_data_dictionary", lambda: engine.get_data_dictionary())).data)

    @mcp.resource("gohvio://definitions/{term}", mime_type="application/json", title="One business definition")
    async def definition(term: str) -> str:
        r = await attributed("get_data_dictionary", lambda: engine.get_data_dictionary(term))
        return js(r.data or {"status": r.status, "summary": r.summary})

    @mcp.resource("gohvio://guardrails", mime_type="application/json", title="Business guardrails")
    @readable
    def guardrails() -> str:
        kn = engine.kn
        return js([{**r.model_dump(exclude_none=True), **kn.rule_origin(r.rule_id)} for r in kn.guardrails.rules])

    @mcp.resource("gohvio://playbooks/business/{name}", mime_type="text/markdown", title="Business playbook")
    @readable
    def business_playbook(name: str) -> str:
        return engine.kn.playbooks.get(name, f"No business playbook named {name}.")

    @mcp.resource("gohvio://playbooks/starter/{department}", mime_type="application/json",
                  title="Gohvio starter playbook (community)")
    @readable
    def starter_playbook(department: str) -> str:
        return js(engine.kn.community["playbooks"].get(department.lower(), []))

    @mcp.resource("gohvio://methods/{method_id}", mime_type="application/json", title="Gohvio method (community)")
    @readable
    def method(method_id: str) -> str:
        return js(engine.kn.community["methods"].get(method_id, {"error": f"No method {method_id}."}))

    @mcp.resource("gohvio://methodology/reconciliation", mime_type="application/json",
                  title="Reconciliation methodology")
    @readable
    def reconciliation_method() -> str:
        return js(engine.kn.community["methods"]["reconciliation"])

    @mcp.resource("gohvio://knowledge", mime_type="application/json", title="Sourced RevOps knowledge (community)")
    def knowledge() -> str:
        data = ops_knowledge.load()
        return js({"version": data.get("version"), "entries": data.get("entries", [])})

    @mcp.resource("gohvio://mappings/{system}", mime_type="application/json", title="Source field mappings")
    def mappings(system: str) -> str:
        table = {"hubspot": hs_conn.PROPS, "salesforce": sf_conn.FIELDS,
                 "file": {"header_aliases": file_conn.ALIASES}}.get(system.lower())
        return js(table if table is not None else {"error": f"No mapping for {system}."})

    # ----------------------------- prompts -----------------------------
    def prompt_text(name: str, **args: str) -> str:
        body = (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
        for k, v in args.items():
            body = body.replace("{" + k + "}", (v or "").strip()[:200] or "(not given)")
        return body

    @mcp.prompt(title="ARR reconciliation")
    def arr_reconciliation(source_a: str = "hubspot", source_b: str = "salesforce", period: str = "") -> str:
        """Reconcile ARR between two sources using the business's own ARR definition."""
        return prompt_text("arr_reconciliation", source_a=source_a, source_b=source_b, period=period)

    @mcp.prompt(title="Customer reconciliation")
    def customer_reconciliation(source_a: str = "hubspot", source_b: str = "salesforce") -> str:
        """Find customers (accounts) that disagree or are missing between two sources."""
        return prompt_text("customer_reconciliation", source_a=source_a, source_b=source_b)

    @mcp.prompt(title="Pipeline analysis")
    def pipeline_analysis(source: str = "hubspot", period: str = "") -> str:
        """Analyse pipeline and coverage with the business's definition of qualified pipeline."""
        return prompt_text("pipeline_analysis", source=source, period=period)

    @mcp.prompt(title="Bookings validation")
    def bookings_validation(source: str = "salesforce", period: str = "") -> str:
        """Validate bookings against the business's definition and guardrails."""
        return prompt_text("bookings_validation", source=source, period=period)

    @mcp.prompt(title="MQL and SQL validation")
    def mql_sql_validation(source: str = "hubspot", period: str = "") -> str:
        """Check MQL and SQL records against the business's lifecycle definitions."""
        return prompt_text("mql_sql_validation", source=source, period=period)

    @mcp.prompt(title="Salesforce vs HubSpot discrepancy investigation")
    def sf_vs_hs_discrepancy(object: str = "account") -> str:
        """Find, investigate and propose fixes for Salesforce vs HubSpot discrepancies."""
        return prompt_text("sf_vs_hs_discrepancy", object=object)

    @mcp.prompt(title="Finance vs Sales metric reconciliation")
    def finance_vs_sales_metric(metric: str = "ARR", finance_source: str = "", sales_source: str = "") -> str:
        """Reconcile a metric reported by Finance with the same metric in the sales system."""
        return prompt_text("finance_vs_sales_metric", metric=metric, finance_source=finance_source,
                           sales_source=sales_source)

    @mcp.prompt(title="Automated workflow design")
    def workflow_design(objective: str = "") -> str:
        """Design a recurring check as a validated draft workflow (never activated)."""
        return prompt_text("workflow_design", objective=objective)

    return mcp
