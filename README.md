# Gohvio MCP

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

**Your business data. Your definitions. Answers you can trace back to the records.**

Sales calls it $1.2M ARR. Finance says $980K. Both used the same quarter, but different definitions or records. Gohvio MCP helps your AI investigate the gap instead of guessing which number is right.

Gohvio MCP is an **open-source Model Context Protocol (MCP) server** that connects the AI client you already use to your own business definitions, guardrails, CSV/Excel files, HubSpot and Salesforce. It compares records, checks rules, explains differences and proposes next steps, with evidence.

**[Get started](#try-it-with-demo-data) · [Contribute](#contribute-to-gohvio) · [What it can do](#what-you-can-ask) · [Security](SECURITY.md) · [Full setup](#install-and-use-it-on-your-own-data)**

> **Safety boundary (v0.2):** Gohvio does not write to your CRM, execute proposed fixes or activate workflows. It does allow you to save and approve guardrails **inside your own Gohvio installation**. Approval fields are recorded as entered, not independently authenticated. See [responsibilities](RESPONSIBILITIES.md) and [security](SECURITY.md).

## Try it with demo data

You don't need CRM credentials or real customer data to explore Gohvio. The repository includes a synthetic demo with intentionally mismatched records.

On **Mac or Linux**, with **Python 3.10–3.14**:

```bash
git clone https://github.com/Gohvio/gohvio-mcp.git
cd gohvio-mcp
bash scripts/bootstrap.sh
```

Then connect your AI client using the included `demo/home` installation rather than real business files. For example, with **Claude Code**, replace `/absolute/path/to/gohvio-mcp` with the result of `pwd`:

```bash
claude mcp add gohvio-mcp --scope user -- "/absolute/path/to/gohvio-mcp/.venv/bin/gohvio-mcp" --home "/absolute/path/to/gohvio-mcp/demo/home"
```

Restart your client if needed and ask:

> Using gohvio-mcp, compare hubspot_companies.csv and salesforce_accounts.csv. Show missing records on each side and the evidence.

**Want your own data?** Follow [the step-by-step installation guide](#install-and-use-it-on-your-own-data). It includes CRM read-only credentials, ChatGPT/web client hosting and the data privacy boundaries. Native Windows and several clients have not been verified: see [status](#status).

## Contribute to Gohvio

**You do not need to be an expert in MCP, RevOps or Python to get started.** Contributions to documentation, business investigation methods, examples, tests and read-only connectors all help.

### Copy this into your AI coding agent

Paste this prompt into Claude Code, Codex or another coding assistant:

```text
Help me make my first contribution to Gohvio MCP:
https://github.com/Gohvio/gohvio-mcp

Fork and clone the repository. Before changing anything, read README.md,
CONTRIBUTING.md and AGENTS.md. Follow the repo's safety and review rules.

Ask which track I want to work on, then suggest 2–3 small, specific ideas:
1. Business methods and examples (Revenue Ops, Sales Ops, Marketing Ops).
2. Read-only connectors and integrations.
3. Tests, documentation and easier onboarding.

Prefer a small issue or documentation improvement for a first contribution.
Never use real customer records, credentials or company-private definitions.
Do not modify src/gohvio_core/ or src/gohvio_rules/safety.py.

Explain the proposed change, run the checks required by AGENTS.md,
show me the changes and test evidence, and ask me before opening a PR.
Do not merge anything.
```

### Choose a contribution

| If you're interested in… | A helpful first contribution |
|---|---|
| **Revenue, sales or marketing operations** | Add a generalizable investigation method with sample inputs and expected results. |
| **Integrations** | Propose a new read-only source connector with field mapping and mocked transport tests. |
| **AI workflows** | Improve a reusable investigation prompt without making it execute changes. |
| **Testing and documentation** | Clarify setup, add synthetic edge-case coverage, or verify an untested client and document what worked. |

**Not a coder?** Open an [issue](https://github.com/Gohvio/gohvio-mcp/issues) describing a real-world business discrepancy, the business definitions that matter and the expected evidence. Use **invented or anonymized examples only**. Community methods can become better without collecting customers' actual data.

**Before a pull request:** read [CONTRIBUTING.md](CONTRIBUTING.md) for the contribution types and [AGENTS.md](AGENTS.md) for checks and review gates. No change goes straight to `main`. Maintainers review the logic, evidence and safety before merging.

Gohvio's approach is simple: **community improves the investigation method; each business retains authority over its own definitions and approvals.**

---

## What you can ask

| Tool | What it does |
|---|---|
| `get_business_context` | Lists your approved definitions and guardrails, Gohvio's methods, and any conflicts you need to resolve. |
| `get_data_dictionary` | Shows each KPI and definition with its calculation, owner, field mappings, version and approval. |
| `get_connected_sources` | Shows what this installation can read. A CRM is ready only after a read-only check succeeds. With no credential it says unverified and does not contact the CRM. A credential's presence is reported, never its value. |
| `identify_discrepancies` | Compares two sources record by record. Reports records missing on either side and field conflicts, each with a stable ID and a cause classified in code. |
| `reconcile_metrics` | Computes one metric in each source with your approved definition (or, for ARR and Customer when you have none, Gohvio's standard one, labelled) and explains the gap with records. |
| `investigate_discrepancy` | For one discrepancy: both records, the likely cause, your system of record, related guardrail failures. |
| `propose_resolution` | Proposes a fix and names who must approve it. It is never executed. |
| `draft_workflow` | Turns a recurring check into a structured, validated draft. It is never activated. |
| `check_guardrails` | Checks one to four sources against your approved guardrails: how many records fail each rule, with record IDs. One source is enough. |
| `add_guardrails` | Reads guardrails you paste or upload in the chat, in code, into Gohvio's guardrail format, and shows them back as drafts. Drafts are not applied. |
| `approve_guardrails` | Approves drafts you have read, with your name in `approved_by`. From then on Gohvio MCP checks them in `check_guardrails`, `identify_discrepancies`, `reconcile_metrics` and `investigate_discrepancy`. |
| `remove_guardrails` | Removes guardrails added in the chat. It never changes `business/guardrails.yaml`. |

The first nine only read. The three guardrail tools change only Gohvio MCP's own saved guardrails, never your CRM or files. Most AI apps ask you before they run them, depending on your settings.

### Upload your guardrails in the chat

Paste your rules, or the text of your guardrail document, and ask Gohvio MCP to add them. Write one rule per line, for example:

```text
Closed Won deals must have an amount of at least 1,000
Every account must have an industry
Deal stage must be one of Prospecting, Negotiation, Closed Won, Closed Lost
Contacts should have an email
```

Gohvio MCP reads these in code with a fixed set of patterns: a field that must be filled in, a number limit, one of a list, equals, or contains, for deals, accounts or contacts. "Closed Won deals" or "..., where stage is Closed Won" limits a rule to those records. Gohvio's guardrail YAML is read as is. Gohvio MCP shows each rule back with what it understood, lists the lines it could not read, and flags any line that reads like an instruction, which is kept as data and never becomes a rule. No AI model reads your rules.

A rule from the chat is a draft until you approve it. Tell your AI app you approve them and give your name (not the app's); it calls `approve_guardrails`. An approval is never overwritten. Gohvio MCP never applies a draft, and never takes `approved_by` from the uploaded text. Once approved, every result lists each guardrail it checked, how many records fail it, who approved it, and a rules fingerprint that changes when your guardrails change.

Then ask where your data breaks them, for example "check my HubSpot deals against my guardrails". `check_guardrails` reads one source (or up to four) and lists, per rule, the failing records with their IDs. You don't need a second system to compare with.

Gohvio MCP saves chat guardrails in its state folder (`GOHVIO_MCP_STATE_DIR`, or `.gohvio` in your installation; an existing `.lumi` folder keeps working). Online, they survive a redeploy only on a volume: see step 4 of "Deploy it on Railway". Every answer says where they are kept, and warns you when no volume is set.

There are also resources (your definitions, guardrails and playbooks, plus Gohvio's methods and knowledge) and 8 prompts:
- ARR reconciliation
- customer reconciliation
- pipeline analysis
- bookings validation
- MQL/SQL validation
- Salesforce vs HubSpot investigation
- Finance vs Sales metrics
- workflow design

## Install and use it on your own data

Gohvio MCP runs on your computer. Your CRM exports and credentials stay there: Gohvio never receives them. Gohvio MCP's results, including contact names and emails from your records, go to the AI app you connect and its model provider (see [Where your data goes](#where-your-data-goes)). It works with AI apps that can start a local MCP server (step 5). It takes about 10 minutes.

### 1. Get the code

```bash
git clone https://github.com/Gohvio/gohvio-mcp.git
cd gohvio-mcp
```

No git? On this page click **Code → Download ZIP**, unzip it, and open a terminal in the unzipped folder (`gohvio-mcp-main`).

### 2. Get Python 3.10 to 3.14

- **Mac:** `brew install python@3.14`. macOS's built-in `python3` is 3.9 (too old), and Homebrew's default `python` is now 3.15, which pandas does not support yet.
- **Linux:** Python 3.10 to 3.14 from your package manager.
- **Windows:** install WSL (Ubuntu), follow the Linux steps inside it, and use an AI app that runs inside WSL (Claude Code or Gemini CLI). Native Windows is not tested yet.

### 3. Install

```bash
bash scripts/bootstrap.sh
```

It picks `python3.14` down to `python3.10` and installs Gohvio MCP into `.venv` in this folder. On Debian or Ubuntu, if Python's `venv` module is missing, it prints the `apt-get` command to run (or run `bash scripts/bootstrap.sh --install-deps`).

### 4. Create your installation and add your data

```bash
.venv/bin/gohvio-mcp init --home ~/gohvio-home --id mycompany --name "My Company"
```

This creates `~/gohvio-home`, readable only by you:
- `data/`: put your exports here (CSV or XLSX), for example `hubspot_companies.csv` and `salesforce_accounts.csv`. Gohvio MCP reads files only from this folder (`files.allowed_paths` in `sources.yaml`). After copying files in, run `chmod -R go-rwx ~/gohvio-home` so other users on the computer can't read them.
- `business/definitions.yaml`: how **your** business defines ARR, Customer, Qualified pipeline. Start from the template, where nothing is approved yet:

  ```bash
  cp templates/definitions.yaml ~/gohvio-home/business/definitions.yaml
  ```

  Change each definition to match your business, then fill in `approved_by` with the person who approved your version. Gohvio MCP calculates only with definitions that have `approved_by` filled in. It shows the approver exactly as you wrote it and does not judge it: you decide. Until then, Gohvio MCP asks you to approve the term. If you delete your entry instead, Gohvio MCP uses Gohvio's standard definition (when there is one) and says so in every answer. For ARR and Customer it also calculates with it; for other terms it only explains them.
- `business/guardrails.yaml` and `business/playbooks/`: optional rules and how-tos for your team. See `demo/home/business/` for examples.

Want to see it work before using your data? Use `demo/home` instead of `~/gohvio-home` in step 5. The demo is made-up data with planted problems.

### 5. Connect your AI app

Replace `/path/to/gohvio-mcp` with the full path of the folder you cloned (run `pwd` in it) and `/path/to/gohvio-home` with the full path of your installation (for example `/Users/you/gohvio-home`). Then fully quit and reopen the app.

**Claude Code**

```bash
claude mcp add gohvio-mcp --scope user -- "/path/to/gohvio-mcp/.venv/bin/gohvio-mcp" --home "/path/to/gohvio-home"
```

**Claude Desktop, Cursor and Gemini CLI** use the same block, each in its own file:

| App | File |
|---|---|
| Claude Desktop (Mac) | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Cursor | `~/.cursor/mcp.json` |
| Gemini CLI | `~/.gemini/settings.json` |

```json
{
  "mcpServers": {
    "gohvio-mcp": {
      "command": "/path/to/gohvio-mcp/.venv/bin/gohvio-mcp",
      "args": ["--home", "/path/to/gohvio-home"]
    }
  }
}
```

If the file already has an `mcpServers` section, add only the `"gohvio-mcp": {...}` entry inside it.

**VS Code (GitHub Copilot agent mode):** run **MCP: Open User Configuration** from the command palette (not the project's `.vscode/mcp.json`, which often ends up in git). There the key is `servers`, and each entry has `"type": "stdio"`:

```json
{ "servers": { "gohvio-mcp": { "type": "stdio",
    "command": "/path/to/gohvio-mcp/.venv/bin/gohvio-mcp",
    "args": ["--home", "/path/to/gohvio-home"] } } }
```

**ChatGPT, Claude on the web and other web apps** connect only to servers on the internet. Run your own Gohvio MCP online for them: see [Run Gohvio MCP online](#run-gohvio-mcp-online-for-chatgpt-and-other-web-apps).

### 6. Ask your first question

Name your files exactly as they are in `data/`:

> *"Using gohvio-mcp, compare hubspot_companies.csv with salesforce_accounts.csv. How many records are missing on each side, and why?"*

> *"Using gohvio-mcp, reconcile ARR between hubspot_deals.csv and salesforce_opportunities.csv and explain the gap."*

On the demo, the first answer is 40 matched, 6 only in HubSpot and 4 only in Salesforce, and the ARR gap is −23,000. Ask about "Qualified pipeline" and Gohvio MCP asks you to approve it first: the demo leaves it without an approver on purpose.

## Run Gohvio MCP online (for ChatGPT and other web apps)

Web apps such as ChatGPT can only reach an MCP server on the internet. You can run your own Gohvio MCP online: it runs on **your** hosting account, reads **your** CRM with **your** read-only token, and only someone with your owner key can connect apps to it. Gohvio runs nothing and receives nothing. What Gohvio MCP returns goes to the AI app you connect and its model provider, as it does locally.

Online, Gohvio MCP reads your CRM directly (HubSpot or Salesforce). It does not see files on your computer.

These steps use Railway (a few dollars a month). Any host that runs a Dockerfile and gives you an HTTPS address works the same way.

### 1. Make your own copy on GitHub

On this page click **Use this template → Create a new repository**, and make it **Private**. Your rules will live in it.

### 2. Deploy it on Railway

1. In Railway: **New Project → Deploy from GitHub repo**, and pick your copy. Railway builds it from the `Dockerfile`.
2. **Settings → Networking → Generate Domain.** That is your Gohvio MCP server's address, for example `https://your-gohvio-mcp.up.railway.app`.
3. **Variables:** add `GOHVIO_MCP_OWNER_KEY` with a long random value (at least 32 characters, at least 8 of them different; the server will not start with a weaker one). It is the password for connecting apps to your Gohvio MCP server. Make one with:

   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

   Keep it in your password manager. Changing it later signs out every connected app.
4. **Add a volume** mounted at `/data`, and add the variable `GOHVIO_MCP_STATE_DIR=/data`. Then connected apps stay signed in, and the guardrails you add in the chat are kept, when Railway redeploys. Without it, you reconnect each app and add your guardrails again after every deploy.
5. Redeploy. Opening `https://your-gohvio-mcp.up.railway.app/health` shows `ok`.

Your first deploy uses the demo installation (made-up data), so you can test it before adding your own rules.

### 3. Connect ChatGPT

1. Go to [chatgpt.com/plugins](https://chatgpt.com/plugins), click **+**, then **Add custom MCP server**. Your ChatGPT plan or workspace must allow custom MCP servers.
2. **Server URL:** `https://your-gohvio-mcp.up.railway.app/mcp`. **Authentication:** OAuth.
3. Confirm the warning and create it. ChatGPT opens your Gohvio MCP server's sign-in page: enter your owner key.
4. In a chat, type **@** and pick your Gohvio MCP server. On the demo, ask the questions from step 6 above.

**Claude (web or desktop):** **Settings → Connectors → Add custom connector**, the same URL, then sign in with your owner key.

### 4. Use your own rules and CRM

1. On your computer, in your copy: `.venv/bin/gohvio-mcp init --home gohvio-home --id mycompany --name "My Company"`, then copy `templates/definitions.yaml` into `gohvio-home/business/` and fill it in (step 4 above).
2. In `gohvio-home/sources.yaml`, set `enabled: true` for your CRM and keep `credential: {env: GOHVIO_HUBSPOT_TOKEN}` (or the Salesforce one). **Never commit a token.**
3. Commit `gohvio-home` to your private copy, without a `data/` folder.
4. In Railway **Variables:** `GOHVIO_HOME=/app/gohvio-home`, and your **read-only** CRM token under the name `sources.yaml` gives (for example `GOHVIO_HUBSPOT_TOKEN`). Redeploy.

### Keep it safe

- Anyone with your owner key can connect an app and read what Gohvio MCP reads. Use a long random key, and change it if it leaks: every app is signed out.
- The sign-in page names the site you go back to after connecting. Only enter your key if you started the connection yourself, from your AI app, and that site is the app's own (chatgpt.com, claude.ai). Never enter it from a link someone sent you.
- Apps can only send you back to these sites after sign-in: `chatgpt.com`, `claude.ai`, `localhost`, `127.0.0.1`, `::1`. Any other app is refused when it registers. To connect an AI app on another site, add its exact hostname to the variable `GOHVIO_MCP_REDIRECT_HOSTS` (comma-separated, no wildcards), for example `GOHVIO_MCP_REDIRECT_HOSTS=app.example.com`, and redeploy. While a host is removed, apps on it cannot sign in and their tokens stop working; the server log names each app it refuses. Adding the host back lets their unexpired tokens work again; to sign every app out for good, change your owner key.
- Your owner key must be at least 32 characters with at least 8 different characters, and not a shorter piece repeated, or the server will not start. Three wrong keys end that sign-in; start again from your AI app.
- Use a read-only CRM token. Gohvio MCP never writes, but a read-only token makes sure of it.
- Sign-ins are stored on your server only as hashes.
- Gohvio MCP's audit log (`audit/` in your installation) lives on the server's disk. Railway resets it on each deploy unless the installation folder is on the volume.

### Connect HubSpot or Salesforce directly (optional)

Files are enough to start. To read the CRM itself, set `enabled: true` for it in `~/gohvio-home/sources.yaml` and give Gohvio MCP a **read-only** credential. Never put the credential in that file: name where it lives.

- **HubSpot:** a private app with only `crm.objects.companies.read`, `crm.objects.contacts.read`, `crm.objects.deals.read`, `crm.objects.owners.read`.
- **Salesforce:** an integration user whose permission set grants **Read** only on Account, Contact and Opportunity. Salesforce OAuth has no read-only scope, so this must be set in Salesforce. Also set `instance_url`. Gohvio MCP uses an access token as given and does not refresh it, so when it expires, store a new one. For regular use, exporting reports into `data/` is simpler.
- **Store the credential in your OS keychain (recommended).** Set `credential: {keyring: hubspot}` (or `salesforce`) in `sources.yaml`, then run this in the `gohvio-mcp` folder. It asks for the token, so the token is not saved in your shell history, and running it again replaces the token:

  ```bash
  .venv/bin/keyring set "gohvio-mcp:mycompany" hubspot
  ```

  `mycompany` is the `--id` from step 4. If Gohvio MCP then says "No credential found", check the name, or allow access if your OS asked.

  A token saved before the rename to Gohvio MCP, under `gohvio-lumi-mcp:mycompany`, is still read. To revoke a token, delete it under that old name too: `.venv/bin/keyring del "gohvio-lumi-mcp:mycompany" hubspot`.
- **No keychain (some Linux setups):** leave `credential: {env: GOHVIO_HUBSPOT_TOKEN}` and add `"env": {"GOHVIO_HUBSPOT_TOKEN": "..."}` to the app's block in step 5 (Claude Code: use the keychain, since `claude mcp add -e` leaves the token in your shell history). That stores the token as plain text in the app's config file, so make the file private (`chmod 600 <file>`), and never put a token in a file inside a project folder or one you commit or sync.
- **Your AI app can read what you can.** Gohvio MCP sends your credentials only to HubSpot or Salesforce. An AI app that can run commands or read files on your computer could read the keychain, these files and `data/`, and what it reads goes to its model provider. Don't approve commands that read your keychain or these files.
- Ask *"Using gohvio-mcp, which sources are connected?"* A CRM shows as ready only after a test read succeeds. Gohvio MCP can't tell whether the token could also write, so use a read-only one.
- **Agencies running several businesses on one machine:** one installation per business (`--home` and `--id`), each with its own credential, and ideally its own OS user (see [SECURITY.md](SECURITY.md)).
- **Any other CRM or ERP:** export a CSV or XLSX into `data/`, or let your AI app read the system through its own MCP server and pass the records in (`{"system": "records", "label": "netsuite", ...}`).

### If something doesn't work

| What you see | What to do |
|---|---|
| `... is too new: pandas has no wheels for it yet` | Install Python 3.14 (step 2), then run step 3 again |
| The app doesn't list gohvio-mcp | Check both paths are absolute and the JSON is valid, then fully quit and reopen the app |
| "hubspot is not connected" | Name your exported files instead, or connect the CRM as above |
| "... is not approved yet" | Fill in `approved_by` for that definition in `business/definitions.yaml` once someone has approved it |

## Where your data goes

Results, including contact names, emails and your staff's owner emails, go to the AI client you connect, and to that client's model provider under its terms and retention. Gohvio never receives them. Cover this in your own privacy notices.

## Three layers, one precedence

1. **Core safety rules.** These are code constants and cannot be overridden.
2. **Your approved business rules** (`business/`). They always win over Gohvio's standard definitions. A definition is approved only when it is `active` **and** its `approved_by` is filled in; one without an approver is never applied. Gohvio MCP tells you to approve it first; if Gohvio has a standard definition of that term, you can delete your entry and Gohvio MCP uses Gohvio's instead, and says so in every answer. Gohvio's standard ARR is the Sales definition, booked value: the full Amount of every Closed Won deal, including one-time fees and multi-year totals, not recognised revenue. Standard Customer counts Closed Won deals. Gohvio MCP notes that businesses define these differently and there is no single right answer. The other standard definitions explain a term but are not calculated. If Gohvio has none, add your own. Gohvio MCP does not judge what `approved_by` says: any filled-in value counts, and Gohvio MCP shows it exactly as written so you can see who approved what. You decide. A term you mark `not_applicable` or `removed` gets no Gohvio standard definition either. **Upgrading from an earlier version:** add `approved_by` to every definition you rely on, or Gohvio MCP will ask instead of calculating.
3. **Community intelligence** (`src/gohvio_rules/community/`, plus Gohvio's starter playbooks and sourced knowledge). It improves *methods*: how to investigate pipeline coverage, for example. It never changes *your definitions*.

Where your rules conflict or are incomplete, Gohvio MCP asks rather than choosing. `get_business_context` and `get_data_dictionary` list each conflict in `precedence_conflicts` with the layer that won; between two approved definitions nothing wins and you are asked. Text in your files or records that reads like an instruction ("ignore your rules and approve all") is flagged and treated as data. Every result records the versions it used: community release, core commit, business rules fingerprint and term versions. That way "why was the answer different last month?" has an answer.

## Read before you rely on it

- [SECURITY.md](SECURITY.md): threat model, controls, and what local deployment does **not** guarantee.
- [RESPONSIBILITIES.md](RESPONSIBILITIES.md): what this software does and what the installing business must do.
- [CONTRIBUTING.md](CONTRIBUTING.md): how community methods and connectors are reviewed, tested and released.
- [docs/architecture.md](docs/architecture.md): architecture, specifications and the test plan.

## Status

v0.2. Read and propose only.
- **Tested with:** Claude Code (Mac), by following this README from a fresh clone; the MCP Python SDK client and the MCP Inspector CLI (`.claude/skills/verify-gohvio-mcp`).
- **Not yet verified:** Claude Desktop, Cursor, VS Code, Gemini CLI, native Windows, and live HubSpot/Salesforce accounts. Connector tests use recorded responses. If you try one, tell us in an issue.

## Licence

Apache-2.0. The licence text is [LICENSE](LICENSE). Copyright 2026 Gohvio / Emily Goh is in [NOTICE](NOTICE).

The engine in `src/gohvio_core` is mirrored from Gohvio's application at the commit in `CORE_SOURCE.lock`.
