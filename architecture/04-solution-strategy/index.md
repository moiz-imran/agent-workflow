# Solution strategy

| Quality goal | Approach | Decisions |
|---|---|---|
| Review integrity | A PreToolUse hook in every agent blocks the push until the exact tree has a CLEAN receipt. Code identity is the working-tree hash, so an edit after review needs a new review. | [ADR-0001](../09-architecture-decisions/0001-enforce-review-with-hooks.md), [ADR-0002](../09-architecture-decisions/0002-receipts-keyed-by-tree-hash.md) |
| Independent review | A fresh, read-only reviewer each round, ideally on another model. A script, not an agent, validates the verdict and keeps every open finding visible until it is resolved with evidence. | [ADR-0003](../09-architecture-decisions/0003-roles-not-models.md), [ADR-0004](../09-architecture-decisions/0004-script-validates-verdicts.md) |
| Agent and host neutrality | The playbook names roles. `roles.toml` names agents and models. `host.toml` holds each host's start and send commands. | [ADR-0003](../09-architecture-decisions/0003-roles-not-models.md) |
| Small footprint | Standard library Python and Node built-ins. State is plain files in the ticket's scratch folder. One npm command installs it and keeps the owner's edits. | [ADR-0005](../09-architecture-decisions/0005-stdlib-and-plain-files.md), [ADR-0007](../09-architecture-decisions/0007-install-with-recorded-hashes.md) |
| Traceability for people | Numbered decisions and findings, a ledger per repo, one outcomes row per round and a review page that ties each file to its decisions. | [ADR-0004](../09-architecture-decisions/0004-script-validates-verdicts.md) |

## Decomposition

The system splits along who is trusted with what:

1. **Agents decide and write.** The orchestrator owns decisions. Builders own the code. Planners and reviewers read and report (ratified:delegation.md:13-16).
2. **Scripts hold state and say what runs next.** `pipeline.py` reads the scratch folder and decides the next phase, so the orchestrator never has to remember it (`ratified:bin/pipeline.py plan`).
3. **Hooks enforce.** `review-gate.py` refuses the few actions that matter most: publishing code, running the full suite and sending a review that isn't ready.

## Cost control

The orchestrator's thread re-reads its whole context every turn, so it reads results, not files, and hands work with many tool calls to a fresh child (ratified:ticket-workflow.md:25-28). Checks run only the tests that touch the change, and CI runs the rest (ratified:bin/checks.py:6-11). A repair gets a delta review only when it is large or repeats a file ([ADR-0006](../09-architecture-decisions/0006-delta-review-by-repair-size.md)). A finding that keeps coming back stops the loop for a decision instead of another round (`ratified:bin/ticket.py recurring`).
