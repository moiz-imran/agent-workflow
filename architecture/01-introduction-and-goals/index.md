# Introduction and goals

ratified is a workflow for ticket work with AI coding agents. One agent decides, other agents write and review the code, and scripts refuse to let a change move on until the evidence for that step exists (ratified:README.md:3). It is not a framework. It is a playbook, a few skills, standards files, templates and standard-library Python scripts that run as agent hooks (ratified:README.md:11).

These docs describe the code at the pinned commit. Every claim about behaviour cites the file and line it comes from.

## What it does

| Capability | Where |
|---|---|
| Splits a ticket into four roles: orchestrator, planner, builder and reviewer. A config file, not the playbook, says which agent and model takes each role. | ratified:README.md:17-22, ratified:bin/roles.toml:16-38 |
| Decides the next phase of a ticket from the files in its scratch folder, writes the brief and prints the command that starts the worker. | `ratified:bin/pipeline.py plan` |
| Runs a repo's lint, type check and the unit tests that touch the change, and marks each failure NEW or BASELINE against the base commit. | `ratified:bin/checks.py main` |
| Saves each review round as a git tree hash, with its baseline diff and repair diff. | `ratified:bin/round.py main` |
| Validates the reviewer's JSON verdict with a script, writes the ledger and the outcomes row, and writes a CLEAN receipt for the exact tree. | `ratified:bin/pipeline.py _record_review_locked` |
| Blocks `git push` and `gh pr create` in gated repos until the code being pushed has a CLEAN receipt. | `ratified:bin/review-gate.py problem` |
| Renders a review page for the human reader: the diff in reading order, the decisions and where review pushed back. | `ratified:bin/review-gate.py guide` |
| Installs, updates and checks all of the above with one npm command. | `ratified:cli/index.mjs sync`, `ratified:cli/index.mjs doctor` |
| Shows the push gate at work with scripted agents and no model calls. | `ratified:cli/demo.mjs demo` |
| Measures whether a workflow change helps, against older versions and a single-agent baseline. | ratified:eval/README.md:3-7 |

Use it when a ticket is big enough for the handoffs to pay: real decisions, several repos, several review rounds. Small edits don't need it (ratified:README.md:31).

## Quality goals

| Priority | Goal | What it means here |
|---|---|---|
| 1 | Review integrity | Code leaves the machine only when a reviewer passed that exact tree. An edit after review blocks the push again. See [ADR-0001](../09-architecture-decisions/0001-enforce-review-with-hooks.md) and [ADR-0002](../09-architecture-decisions/0002-receipts-keyed-by-tree-hash.md). |
| 2 | Independent review | The reviewer is a fresh, read-only agent, ideally on a different model from the builder (ratified:README.md:24). |
| 3 | Agent and host neutrality | Any agent can take any role. The commands that start workers come from a host manifest. See [ADR-0003](../09-architecture-decisions/0003-roles-not-models.md). |
| 4 | Small footprint | Python 3.11 standard library and Node built-ins only, no dependencies, plain files for state (ratified:AGENTS.md:33). See [ADR-0005](../09-architecture-decisions/0005-stdlib-and-plain-files.md). |
| 5 | Traceability for people | Decisions, findings and receipts are files a person can read. The review page ties each changed file to the decisions behind it. |

[Section 10](../10-quality-requirements/index.md) turns these into testable scenarios.

## Stakeholders

| Stakeholder | Expects |
|---|---|
| The owner (the engineer who runs the tickets) | Decides product, contract and scope questions. Wants every question to come to them once, and a review page they can read before the team does. |
| The orchestrator agent | A playbook and scripts that say what runs next, so it does not hold the ticket state in its own context (ratified:ticket-workflow.md:25-28). |
| Worker agents (planner, builder, reviewer) | A self-contained brief with the checkout, base, decisions in force and the scratch folder (ratified:delegation.md:24). |
| Human PR reviewers on the team | A PR description and a reading order built from what review found (`ratified:bin/review-gate.py guide`). |
| People who adopt it | An install that never overwrites their edits silently and leaves their own instructions alone (ratified:README.md:106-111). |
| Host apps (Orca, T3 Code, plain Claude Code) | Three things only: start a worker, send it a follow-up, report when it finishes (ratified:docs/hosts.md:3-7). |
