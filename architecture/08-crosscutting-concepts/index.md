# Crosscutting concepts

## Code identity: the working-tree hash

Every gate keys on one value: the git tree hash of the working copy, tracked and untracked files together. The scripts compute it on a temporary index, so the real index is never touched.

| Script | Code |
|---|---|
| `review-gate.py` | `ratified:bin/review-gate.py working_tree` |
| `checks.py` | `ratified:bin/checks.py working_tree` |
| `round.py` | `ratified:bin/round.py working_tree` |
| `ticket.py` | `ratified:bin/ticket.py working_tree` |

Checks receipts, saved rounds, verdicts, CLEAN receipts and the push gate all compare this hash. Any edit, even one line, gives a new hash and a new identity ([ADR-0002](../09-architecture-decisions/0002-receipts-keyed-by-tree-hash.md)). The four copies are not identical ([RISK-09](../11-risks-and-technical-debt/index.md)).

## Evidence, not claims

A step moves on only when a file proves the step before it.

| Claim | Proof the scripts ask for | Code |
|---|---|---|
| "Checks pass" | `checks/<repo>-result.json` with the current tree and `ok: true` | `ratified:bin/ticket.py receipt_state` |
| "The round is saved" | `<repo>-round-<n>.tree` equal to the current tree | `ratified:bin/ticket.py code_state` |
| "Ready for review" | `ticket.py ready` passes | `ratified:bin/review-gate.py dispatch_problem` |
| "The finding is fixed" | A `prior_findings` entry with a disposition and evidence | `ratified:bin/pipeline.py _reconcile_prior` |
| "The code is CLEAN" | Ledger, outcomes row and open findings all agree on the tree | `ratified:bin/review-gate.py receipt` |

## Configuration layering

Each config file has a gitignored `.local.toml` sibling. `load_toml` merges it in: tables merge recursively and lists extend without duplicates, so a local file cannot remove a default list item (`ratified:bin/checks.py merge_toml`, ratified:bin/roles.toml:2-3). The host manifest works the same way: keys in `[host]` in `roles.local.toml` override `adapters/<host>/host.toml` (`ratified:bin/pipeline.py load_host`).

## Overrides and the audit log

Each gate has one override, and each override needs a reason in words.

| Gate | Override | Code |
|---|---|---|
| Push and PR | `REVIEW_GATE_SKIP="<reason>"` | ratified:bin/review-gate.py:637-643 |
| Full pytest run | `PYTEST_GATE_SKIP="<reason>"` | ratified:bin/review-gate.py:235-240 |
| Review brief | A `Gate skip: <reason>` line | ratified:bin/review-gate.py:371-376 |

`weak_reason` rejects a reason with fewer than three words, and a "standing rule" with no date or decision number (`ratified:bin/review-gate.py weak_reason`). Every accepted skip and every automatic pass goes to `~/.ratified/gate-overrides.log`. The Orca digest automation reports new entries (ratified:adapters/orca/README.md:32).

## Concurrency and idempotency

- `record-review` holds an exclusive file lock per repo while it records (ratified:bin/pipeline.py:760-763).
- A recorded verdict and triage are immutable. A retry with the same content passes; different content is refused (ratified:bin/pipeline.py:792-807).
- `outcomes.py add` refuses a second row for the same repo and round (ratified:bin/outcomes.py:92-97).
- `checks.py` and `record-review` fail when the tree moves while they run (ratified:bin/checks.py:297-300, ratified:bin/pipeline.py:885-887).
- The installer records pending hashes before it writes, and writes each file by rename (ratified:cli/index.mjs:346-351, `ratified:cli/index.mjs write`).

## Ownership enforced by files and hooks

Planners and reviewers are read-only, and only the orchestrator decides (ratified:delegation.md:13-16). The scripts back this up where they can: a builder's brief says to return `NEEDS_DECISION` instead of deciding (ratified:bin/pipeline.py:469-477), triage of a requirement finding needs the user's approval with a date (ratified:bin/pipeline.py:669-671), and the T3 guard refuses a model or effort that `roles.toml` does not list (`ratified:bin/review-gate.py t3_role_problem`). Read-only access itself depends on the host's sandbox or on the brief ([RISK-04](../11-risks-and-technical-debt/index.md)).

## Privacy

Ticket folders, evidence, client add-ons with real names and outcome files stay on the machine. `.gitignore` excludes them, and the optional pre-commit hook blocks any staged line or file name that matches `.leak-patterns` (ratified:.gitignore:5-20, ratified:.githooks/pre-commit:2). The archive files each ticket under its client, from the origin `round.py` recorded (`ratified:bin/review-gate.py ticket_owner`). Eval trials carry a marker file so the archive skips them (ratified:bin/review-gate.py:495).

## Error handling

Scripts refuse with `sys.exit` and a message that says what is wrong and what to run next, for example `round.py` without a checks receipt (ratified:bin/round.py:140-144). The hook is the exception. When git cannot answer, it lets the command through instead of blocking the agent's work (ratified:bin/review-gate.py:602-607, [RISK-03](../11-risks-and-technical-debt/index.md)).

## Measuring the workflow

Every outcomes row ends with a short hash of the workflow files, so stats can group rounds by the workflow version that ran them (`ratified:bin/outcomes.py workflow_version`). `probe.py` replays a review on past snapshots where a human later found a bug, to test whether a rubric change would have caught it (ratified:bin/probe.py:2-12). The eval harness compares workflow versions and a single-agent baseline on the same tickets (ratified:eval/README.md:3-7).

## Testing

Each `bin/` script has a self-check that prints `ok`. The eval tests run five push-gate scenarios through the real installed workflow with fake agents: reviewed push, push without review, edit after CLEAN, logged override and rejected weak override (ratified:eval/README.md:33, ratified:eval/tests/test_eval.py:331). CI runs all of them ([section 7](../07-deployment-view/index.md)).
