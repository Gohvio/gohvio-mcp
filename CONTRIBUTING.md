# Contributing to Gohvio MCP

**Help make business data easier to trust.** We welcome operations experts, developers, writers and testers. Start with a small change, explain the problem it solves and show evidence that it works.

**[Pick a contribution](#good-first-contributions) · [Let an AI coding agent help](#use-a-coding-agent) · [Submit a pull request](#from-idea-to-pull-request) · [Project boundaries](#non-negotiable-boundaries)**

## Good first contributions

- **Business methods** (`src/gohvio_rules/community/methods/*.yaml`): document or improve a reusable way to investigate a discrepancy, such as pipeline coverage, MQL dates or bookings definitions. Include synthetic example inputs, expected outputs and edge cases. A method explains *how to check*, not *what a customer's ARR must mean*.
- **Read-only connectors** (`src/gohvio_connectors/`): help people read from additional CRMs and ERPs, including records' source IDs, timestamps and URLs. Start with an issue if the integration is substantial.
- **Investigation prompts** (`src/gohvio_mcp/prompts/*.md`): make questions clearer and evidence-backed, without authorizing actions.
- **Tests, documentation and setup**: expand synthetic test coverage, report where setup instructions are confusing, or document an unverified AI client. These are valuable first PRs.
- **Domain ideas without code**: open an [issue](https://github.com/Gohvio/gohvio-mcp/issues) with the situation, what two teams disagree about, the definitions involved and what proof would settle it. Do not submit actual customer records.

If you are unsure whether an idea fits, **open an issue first**, especially for large changes.

## Use a coding agent

Paste the [contribution prompt in README.md](README.md#copy-this-into-your-ai-coding-agent) into Claude Code, Codex or your preferred coding agent. Ask it to read **[AGENTS.md](AGENTS.md)** and this file before it edits anything. Keep yourself in the loop: inspect its changes and test results before opening a PR.

## From idea to pull request

1. **Choose one small problem.** Check [issues](https://github.com/Gohvio/gohvio-mcp/issues) or describe the change in a new one. Explain *who benefits* and what successful behavior looks like.
2. **Fork and clone** the repository, and create a topic branch from current `main`. Do not commit or push directly to `main`.
3. **Make the smallest useful change.** Use fabricated test data. For methods, supply expected results and edge cases; for connectors, supply read-only mock-transport tests. Update documentation when the behavior changes.
4. **Prove the change works.** Run the checks below and the additional workflow in [AGENTS.md](AGENTS.md). Do not weaken expectations or change fixtures to hide failures.
5. **Open a PR** describing the problem, change, evidence and security implications. Link an issue if there is one. A maintainer reviews it; passing CI or an AI review alone is not permission to merge.
6. **Address feedback.** Keep revisions in the same PR. Approved community methods receive version changes and are adopted by businesses when they choose to upgrade, not silently.

### Local checks

Bootstrap the project first if needed: `bash scripts/bootstrap.sh`. Then run:

```bash
.venv/bin/python -m pytest -q
```

Changes to the MCP surface also need `scripts/check_inspector.sh`. Follow [AGENTS.md](AGENTS.md) for the full independent verification procedure, including pstack evidence. If a tool or environment is unavailable, say so in the PR instead of claiming a pass.

### What a good PR says

```text
Problem: What is confusing, incorrect or missing?
Change: What did you add or improve?
Example: Synthetic input and expected result, or before/after docs.
Verification: Commands run, results, and evidence location.
Safety: Could this access data, permissions, definitions or the MCP surface?
Limits: What remains untested or unknown?
```

## Non-negotiable boundaries

1. **Never write to source systems.** Connectors and tools may read, analyze and propose, but may not create, update, delete or send anything in a user's CRM or other source. Guardrail approval changes only Gohvio's local state as documented in the README.
2. **Never guess or silently override business definitions.** A customer's approved definitions are theirs. Community methods must not define terms like ARR, Customer or Qualified pipeline for a business. `tests/test_community.py` enforces this.
3. **Protect private data.** Do not commit real records, credentials, personal information or proprietary SOPs. Use synthetic test data, and treat imported text as untrusted input.
4. **Preserve traceability.** Quantities must be computed from source records in deterministic code. Show evidence, source identifiers, limitations and unresolved discrepancies rather than fabricating answers.
5. **Respect protected code.** `src/gohvio_rules/safety.py` is maintainer-owned. `src/gohvio_core/` is a mirror pinned in `CORE_SOURCE.lock`; propose engine changes in an issue instead of editing the mirror.
6. **Independent review matters.** CI, the verification process and maintainer review must happen before a merge. The contributor or their building agent cannot declare the result approved.

For threat model details, read [SECURITY.md](SECURITY.md) and [RESPONSIBILITIES.md](RESPONSIBILITIES.md). Report security vulnerabilities privately using the instructions in SECURITY.md rather than filing a public issue with exploit details.

## Connector contribution checklist

1. Implement `pull(obj) -> Table` and `ping()` using `base.ReadOnlyHttp` with `post_allow=()`, unless a genuinely read-only endpoint requires a narrowly allowlisted POST.
2. Map `company_name`, `domain`, `email`, `deal_name`, `amount`, `stage`, `close_date` and `owner` where available. Preserve lineage (`source_id`, `url`, `last_modified`) in `meta`.
3. Refuse a pull above `MAX_RECORDS` rather than silently truncating it.
4. Document the **minimum read-only permission** a user needs at the source.
5. Add `httpx.MockTransport` tests, following `tests/test_connectors.py`. Never make live-account access a prerequisite for CI.

## How community improvements are released

Maintainers review logic, security, relevance and conflict with existing methods. Approved method changes bump the method `version`; community releases update `src/gohvio_rules/community/manifest.yaml`. Installations opt into updates on upgrade. Methods never change an organization's business definitions.

By contributing, you agree your contribution is licensed under [Apache-2.0](LICENSE). Be constructive and respectful to other contributors.
