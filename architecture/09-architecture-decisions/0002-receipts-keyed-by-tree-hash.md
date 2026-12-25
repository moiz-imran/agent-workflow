---
id: ADR-0002
status: accepted
---

# ADR-0002: Key receipts and rounds on the working-tree hash

## Context

A review is worth something only for the code it saw. A commit hash changes on every rebase, amend or squash, and does not cover uncommitted work. A file list or diff is hard to compare across checkouts.

## Options considered

| Option | What it means | For | Against |
|---|---|---|---|
| Commit hash | Receipt names the reviewed commit | Simple | Uncommitted work has none. A squash or amend breaks it. |
| Diff hash | Receipt names a hash of the change | Survives a rebase | Depends on the base, and misses untracked files unless added |
| Working-tree hash (chosen) | `git write-tree` over tracked and untracked files, on a temporary index | One value for exactly what the reviewer saw, committed or not. The pushed commit's tree compares directly. | Any edit, even a comment, is a new identity |

## Decision

Every script names code by its working-tree hash, computed on a temporary index (`ratified:bin/review-gate.py working_tree`). The CLEAN receipt is a file named after the tree (ratified:bin/review-gate.py:594-596). The push gate compares the pushed ref's tree with the receipts (ratified:bin/review-gate.py:605, `ratified:bin/review-gate.py has_receipt`).

## Consequences

- "Commit exactly what was reviewed" becomes a rule the gate can check (ratified:README.md:160).
- An edit after CLEAN needs a new review. To keep that from blocking harmless changes, the gate also accepts a rebase whose change hash matches a receipt, an ancestor of a reviewed branch tip, and a trivial delta such as formatting or comments (`ratified:bin/review-gate.py already_reviewed`, `ratified:bin/ticket.py trivial_delta`).
- The receipt also stores a change hash, so a rebase or port can pass later (ratified:bin/review-gate.py:590-593).
