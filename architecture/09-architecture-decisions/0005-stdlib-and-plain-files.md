---
id: ADR-0005
status: accepted
---

# ADR-0005: Standard library only, with plain files for all state

## Context

The scripts run inside agent sandboxes and hooks, on any machine the owner or an adopter uses. A dependency means an install step, a version conflict or a sandbox that cannot reach a package index.

## Options considered

| Option | What it means | For | Against |
|---|---|---|---|
| Libraries and a database | A CLI framework, a TOML or YAML library, SQLite for state | Less code | An install step in every environment, and state an agent cannot read with `cat` |
| Standard library and plain files (chosen) | `tomllib`, `argparse`, `json`, `csv`, `subprocess`. Markdown, JSON and CSV in the scratch folder. | Nothing to install. Agents and people read the same files. | More parsing code, such as regex reads of free-text ledgers |

## Decision

Python uses only the standard library and needs 3.11 for `tomllib`. The installer uses only Node built-ins (ratified:AGENTS.md:33, ratified:AGENTS.md:55). All ticket state is files in `/tmp/<ticket>/` ([section 5](../05-building-block-view/index.md)).

## Consequences

- `npx ratified init` is the whole install, and CI needs no dependency step beyond ruff (ratified:.github/workflows/ci.yml:27-28).
- The ledger is free text, so `ticket.py` reads findings by regex and can under-count a ledger written another way (ratified:bin/ticket.py:25-27). See [RISK-13](../11-risks-and-technical-debt/index.md).
- `/tmp` paths are fixed, so concurrent tickets share one receipts folder and one checks cache ([RISK-11](../11-risks-and-technical-debt/index.md)).
