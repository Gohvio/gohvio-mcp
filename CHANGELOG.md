# Changelog

## 0.2.2 (not yet tagged)

Security plan PR 3, honest operations (Emily, 15 Dec 2026).

**Changed:**
- The 120 s per-tool time limit now works: at the limit the AI app gets an `error` result with code `TIMEOUT`, and the audit log records it. The work itself cannot be stopped (Python threads cannot be killed), so it may finish in the background; it never writes to a source system, and if it finishes, its audit line carries `after_timeout`. Before 0.2.2 the AI app waited for the work however long it took. At most 8 calls are at work at once, abandoned ones included: the next call gets `BUSY` at once. Every audit line carries a `call_id`, the same on a call's `TIMEOUT` line and on the line of its work finishing later.
- Online, each audit line names the connected app that called: `caller` with its OAuth `client_id` and the name it registered with. Lines from a local (stdio) AI app have no `caller`; an online call no app could be found for has `client_id` null.
- With `GOHVIO_MCP_STATE_DIR` set (the old name still works), the audit log is written to `audit/` in that folder instead of the installation, so on a Railway volume it survives a redeploy. Without it, nothing changes. Earlier lines stay where they were.
- SECURITY.md: an online-mode section (owner key, connected apps and redirect hosts, tokens, approvals, volume, audit caller, what the AI app sees), and the timeout and audit lines now match the code.

**Not fixed in this release:**
- An `.xlsx` bomb in an allowed folder can still make a read take minutes and gigabytes of memory (a 644 KB file took 58 s and 1.07 GB). Only files already in an allowed folder are read, and online the AI app cannot upload one. SECURITY.md lists it as an open risk; a guard is being built separately.

## 0.2.1 (not yet tagged)

**Online sign-in is harder to misuse** (Hulk's review, 15 Dec 2026). Local (stdio) use is unchanged.

- Apps can only send you back to `chatgpt.com`, `claude.ai`, `localhost`, `127.0.0.1` or `::1` after sign-in. Before, any https site could register, so a link from a stranger could end with their site reading your data once you entered your key. An app on any other site is now refused when it registers (400).
- To connect an AI app on another site, set `GOHVIO_MCP_REDIRECT_HOSTS` to its exact hostnames, separated by commas (no wildcards, no `https://`). A value that is not a plain hostname stops the server with a message.
- The owner key must be at least 32 characters with at least 8 different characters, and not a shorter piece repeated. A key like `aaaa...`, `password` repeated or `12345678` repeated was accepted before; now the server will not start and shows how to make a good one. Random keys (`openssl rand -hex 32`, a UUID, the command below) pass.
- Return sites with a `#` part are refused, as OAuth requires.
- While a host is removed, apps on it cannot sign in and their tokens stop working; the server log names each refused app and the host to add back. Adding the host back lets their unexpired tokens work again. To sign every app out for good, change the owner key.

**If you already run Gohvio MCP online:**
- If the server does not start after upgrading, your owner key is too weak. Make a new one with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`, set it as `GOHVIO_MCP_OWNER_KEY` and redeploy. Every app is signed out, so connect each one again.
- ChatGPT and Claude keep working. An app connected from any other site stops signing in until you add its hostname to `GOHVIO_MCP_REDIRECT_HOSTS`.

## 0.2.0 (not yet tagged)

**Renamed: Lumi MCP is now Gohvio MCP** (Emily, 14 Dec 2026). The repository is `Gohvio/gohvio-mcp`, the package and command are `gohvio-mcp`, the MCP server is `gohvio-mcp`, and tool replies, the sign-in page and the docs say Gohvio MCP. Nothing you set up stops working:
- Settings are `GOHVIO_MCP_OWNER_KEY`, `GOHVIO_MCP_PUBLIC_URL`, `GOHVIO_MCP_STATE_DIR`, `GOHVIO_MCP_HTTP` and `GOHVIO_MCP_HOST`. The old `LUMI_*` names still work and print a one-line notice to rename them.
- The `gohvio-lumi-mcp` command still starts the server until 0.3.
- Chat guardrails are saved in `.gohvio`; an installation that already has a `.lumi` folder keeps using it.
- Connected apps stay signed in: the sign-in scope and key fingerprint are unchanged.
- Results record the version as `versions.gohvio_mcp` (was `lumi_mcp`). Audit log lines written before the rename carry `lumi_mcp`.
- CRM tokens saved in the OS keychain under `gohvio-lumi-mcp` are still found; new ones go under `gohvio-mcp`.
- Code: the `lumi` package is `gohvio_rules`, `LumiEngine` is `GohvioEngine`, and the verify skill is `verify-gohvio-mcp`. `src/gohvio_core` is a mirror of Gohvio's engine and is unchanged.

**Added:**
- `check_guardrails` checks one to four sources against every approved guardrail (`business/guardrails.yaml` and approved chat guardrails): failing records per rule and source, up to ten record IDs each, rules that could not run (missing columns) and the rules fingerprint. One source is enough, so a business with a single CRM or file can ask where its data breaks its guardrails. Read-only; drafts are never applied.
- Upload your guardrails in the chat. `add_guardrails` reads pasted rules or a pasted guardrail document in code (fixed sentence patterns, or Gohvio's guardrail YAML; no model) into Gohvio's guardrail format and shows them back as drafts, with the lines it could not read. A line that reads like an instruction is flagged and never becomes a rule. `approve_guardrails` approves drafts with the user's name in `approved_by`; drafts are never applied, and an upload's own `approved_by` is ignored. `remove_guardrails` removes them. Approved chat guardrails and `business/guardrails.yaml` are now checked in `identify_discrepancies` and `reconcile_metrics` (`data.guardrails`: failing records per rule and source, origin, approver, and a line in the summary) and in `investigate_discrepancy`, and they are part of the rules fingerprint every result records. They are saved in `GOHVIO_MCP_STATE_DIR` (or the installation's `.gohvio` folder); online without `GOHVIO_MCP_STATE_DIR` every answer warns they are lost at the next redeploy. Nothing is written to a CRM. These three tools are not read-only (they change Gohvio MCP's own saved guardrails), so AI apps may ask before running them; the other nine stay read-only.
- Online mode for one owner: `gohvio-mcp --http` (or `GOHVIO_MCP_HTTP=1`) serves streamable HTTP at `/mcp` so web apps such as ChatGPT can connect. Apps sign in with OAuth; only someone with the owner key (`GOHVIO_MCP_OWNER_KEY`, at least 32 characters) gets a token. Three wrong keys end that sign-in; nothing locks the owner out. The sign-in page names the site the app returns to. Registration is open, so the oldest apps nobody signed in with make room for new ones. Tokens are stored as hashes in `GOHVIO_MCP_STATE_DIR`; a new owner key signs out every app. Redirects must be HTTPS. A `Dockerfile` and `railway.json` deploy it; README "Run Gohvio MCP online".

**Breaking:**
- A definition is approved only when it is `active` and its `approved_by` is filled in. Before upgrading, add `approved_by` to every definition in `business/definitions.yaml` that you rely on; otherwise Gohvio MCP asks instead of calculating it. Gohvio MCP does not judge `approved_by`. It is in `definitions_applied` of every result, exactly as written, and in the summary of `get_data_dictionary` and `reconcile_metrics`.
- A tool call's text is the summary plus any questions, not a second copy of the structured result. Read the structured content for the full record.
- `get_connected_sources` returns a `read_check` object per CRM (`status` ready, not_ready or unverified; `checked`; `reachable`; `detail`) instead of reporting a credential as connected.
- Requires Python 3.10 to 3.14. pandas has no 3.15 wheels yet.
- A term name cannot contain double quotes or line breaks; such a file is refused at load with the entry named. In that message the name's double quotes are shown as single quotes.

**Changed:**
- Core safety rules > approved business definitions > Gohvio's standard definitions, enforced in code. `get_business_context` and `get_data_dictionary` list each conflict and the layer that won in `precedence_conflicts`; between two approved definitions nothing wins and Gohvio MCP asks.
- A term the business marks `not_applicable` or `removed` gets no Gohvio standard definition and nothing in `definitions_applied`.
- A Gohvio standard definition is used only for a term the business has not written at all, and Gohvio MCP says so ("Using Gohvio's standard definition of ..."). When the business has written a term but not approved it, `get_data_dictionary` and `get_business_context` return `needs_clarification`, apply nothing, list the entry under `not_applied` and show Gohvio's standard definition under `community_default` for reference only.
- A one-term `get_data_dictionary` lookup no longer returns an unapproved definition as the definition to use. The result is `needs_clarification`, `terms` is empty, and the draft is under `not_applied` with `approved: false`.
- Only `get_connected_sources` contacts the CRM, with a read-only ping. `draft_workflow` shows a configured CRM as unverified and points to that tool. A proxy or sign-in page answering instead of the API is reported as a source error.
- Text in files or records that reads like an instruction is flagged and treated as data.
- `scripts/bootstrap.sh` is the install step. It picks Python 3.14 down to 3.10. On Debian or Ubuntu, when `ensurepip` is missing, it prints the `apt-get` command; it installs the package itself only with `--install-deps` or in CI. The build requires setuptools 77 or newer so the SPDX licence field installs.
- The tool list no longer repeats the full Result schema on every tool. `scripts/measure_tokens.py` records the token cost and fails if it jumps.
- Gohvio's standard ARR and Customer can be calculated when the business has no entry for them (community release 2026.12.1, `standard_calculations.yaml`). ARR is the Sales definition, booked value (sum of Amount on Closed Won deals by close date); Customer counts Closed Won deals. Every answer says it uses Gohvio's standard definition because your definitions have no entry with that name, with a note on what it counts, and `definitions_applied` shows layer `community_default`, `approved: false`. A business entry, approved or not, always comes first. If no record matches the standard stage, no total is given.
- For every definition: an amount that is unreadable and counted as 0 now makes the result `needs_clarification` (was `partial`), and a source where every counted record has a blank date gives no total (was 0). With no period, the answer says "all close_date values (no period given)".
- When Gohvio MCP uses a standard definition and one of your entries names the same thing (a fixed alias list: ARR or "annual recurring revenue"; customer or client; any case, plural, punctuation or word order), it asks whether that is what you mean. "Recurring revenue" alone is not taken for ARR, since it could be monthly. Community release 2026.12.2, since the same input can now return a question.
- `get_business_context` on a topic that names ARR or Customer ("customer reconciliation", "Customers") shows your entry under an alias ("Clients") and asks you to confirm it, instead of reporting no definitions. It does not ask when you have an entry under the term itself.
- An alias entry you marked `removed` is no longer asked about, in all four tools. An active "Clients" entry is still asked about as Customer, and so is one marked `not_applicable`, so Gohvio's standard is never used silently for something you said does not apply.

## 0.1.0

First release: eight read-only tools over HubSpot, Salesforce and files.
