# Changelog

## Unreleased

- A one-term `get_data_dictionary` lookup no longer returns an unapproved definition as the definition to use. The result is `needs_clarification`, `terms` is empty, and the draft is under `not_applied` with `approved: false`.
- `get_connected_sources` calls the CRM with a read-only ping before saying a connection is ready. With no credential it says the source is unverified and that the CRM was not contacted.
- `scripts/bootstrap.sh` is the install step. It finds Python 3.10 or newer and, on Debian or Ubuntu, installs the `venv` package when `ensurepip` is missing. The build requires setuptools 77 or newer so the SPDX licence field installs.
- The tool list no longer repeats the full Result schema on every tool, and a tool call's text is the summary rather than a second copy of the structured result. `scripts/measure_tokens.py` records the token cost and fails if it jumps.

## 0.2.0 (4 Dec 2026)

**Breaking:** a definition is approved only when it is `active` and `approved_by` names someone. Before upgrading, add `approved_by` to every definition in `business/definitions.yaml` that you rely on; otherwise Lumi asks instead of calculating it.

- Core safety rules > approved business definitions > Gohvio defaults, enforced in code.
- `get_business_context` and `get_data_dictionary` list each conflict and the layer that won in `precedence_conflicts`; between two approved definitions nothing wins and Lumi asks.
- Text in files or records that reads like an instruction is flagged and treated as data.

## 0.1.0

First release: eight read-only tools over HubSpot, Salesforce and files.
