# Changelog

## 0.2.0 (not yet tagged)

**Added:**
- Online mode for one owner: `gohvio-lumi-mcp --http` (or `LUMI_HTTP=1`) serves streamable HTTP at `/mcp` so web apps such as ChatGPT can connect. Apps sign in with OAuth; only someone with the owner key (`LUMI_OWNER_KEY`, at least 32 characters) gets a token. Three wrong keys end that sign-in; nothing locks the owner out. The sign-in page names the site the app returns to. Registration is open, so the oldest apps nobody signed in with make room for new ones. Tokens are stored as hashes in `LUMI_STATE_DIR`; a new owner key signs out every app. Redirects must be HTTPS. A `Dockerfile` and `railway.json` deploy it; README "Run Lumi online".

**Breaking:**
- A definition is approved only when it is `active` and its `approved_by` is filled in. Before upgrading, add `approved_by` to every definition in `business/definitions.yaml` that you rely on; otherwise Lumi asks instead of calculating it. Lumi does not judge `approved_by`. It is in `definitions_applied` of every result, exactly as written, and in the summary of `get_data_dictionary` and `reconcile_metrics`.
- A tool call's text is the summary plus any questions, not a second copy of the structured result. Read the structured content for the full record.
- `get_connected_sources` returns a `read_check` object per CRM (`status` ready, not_ready or unverified; `checked`; `reachable`; `detail`) instead of reporting a credential as connected.
- Requires Python 3.10 to 3.14. pandas has no 3.15 wheels yet.
- A term name cannot contain double quotes or line breaks; such a file is refused at load with the entry named. In that message the name's double quotes are shown as single quotes.

**Changed:**
- Core safety rules > approved business definitions > Gohvio's standard definitions, enforced in code. `get_business_context` and `get_data_dictionary` list each conflict and the layer that won in `precedence_conflicts`; between two approved definitions nothing wins and Lumi asks.
- A term the business marks `not_applicable` or `removed` gets no Gohvio standard definition and nothing in `definitions_applied`.
- A Gohvio standard definition is used only for a term the business has not written at all, and Lumi says so ("Using Gohvio's standard definition of ..."). When the business has written a term but not approved it, `get_data_dictionary` and `get_business_context` return `needs_clarification`, apply nothing, list the entry under `not_applied` and show Gohvio's standard definition under `community_default` for reference only.
- A one-term `get_data_dictionary` lookup no longer returns an unapproved definition as the definition to use. The result is `needs_clarification`, `terms` is empty, and the draft is under `not_applied` with `approved: false`.
- Only `get_connected_sources` contacts the CRM, with a read-only ping. `draft_workflow` shows a configured CRM as unverified and points to that tool. A proxy or sign-in page answering instead of the API is reported as a source error.
- Text in files or records that reads like an instruction is flagged and treated as data.
- `scripts/bootstrap.sh` is the install step. It picks Python 3.14 down to 3.10. On Debian or Ubuntu, when `ensurepip` is missing, it prints the `apt-get` command; it installs the package itself only with `--install-deps` or in CI. The build requires setuptools 77 or newer so the SPDX licence field installs.
- The tool list no longer repeats the full Result schema on every tool. `scripts/measure_tokens.py` records the token cost and fails if it jumps.
- Gohvio's standard ARR and Customer can be calculated when the business has no entry for them (community release 2026.12.1, `standard_calculations.yaml`). ARR is the Sales definition, booked value (sum of Amount on Closed Won deals by close date); Customer counts Closed Won deals. Every answer says it uses Gohvio's standard definition because your definitions have no entry with that name, with a note on what it counts, and `definitions_applied` shows layer `community_default`, `approved: false`. A business entry, approved or not, always comes first. If no record matches the standard stage, no total is given.
- For every definition: an amount that is unreadable and counted as 0 now makes the result `needs_clarification` (was `partial`), and a source where every counted record has a blank date gives no total (was 0). With no period, the answer says "all close_date values (no period given)".
- When Lumi uses a standard definition and one of your entries names the same thing (a fixed alias list: ARR or "annual recurring revenue"; customer or client; any case, plural, punctuation or word order), it asks whether that is what you mean. "Recurring revenue" alone is not taken for ARR, since it could be monthly. Community release 2026.12.2, since the same input can now return a question.
- `get_business_context` on a topic that names ARR or Customer ("customer reconciliation", "Customers") shows your entry under an alias ("Clients") and asks you to confirm it, instead of reporting no definitions. It does not ask when you have an entry under the term itself.
- An alias entry you marked `removed` is no longer asked about, in all four tools. An active "Clients" entry is still asked about as Customer, and so is one marked `not_applicable`, so Gohvio's standard is never used silently for something you said does not apply.

## 0.1.0

First release: eight read-only tools over HubSpot, Salesforce and files.
