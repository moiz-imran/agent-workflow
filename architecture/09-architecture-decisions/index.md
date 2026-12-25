# Architecture decisions

These ADRs were written after the fact, from the code at the pin. Each one records a decision the code already makes and the reasons the repo gives for it. Where the repo does not state a reason, the ADR says so. The options tables are reconstructed too: the repo does not record which options were weighed at the time.

| ID | Decision | Status |
|---|---|---|
| [ADR-0001](0001-enforce-review-with-hooks.md) | Enforce the review with PreToolUse hooks, not instructions alone | Accepted |
| [ADR-0002](0002-receipts-keyed-by-tree-hash.md) | Key receipts and rounds on the working-tree hash | Accepted |
| [ADR-0003](0003-roles-not-models.md) | Name roles, not models, and keep host commands in a manifest | Accepted |
| [ADR-0004](0004-script-validates-verdicts.md) | Validate the reviewer's verdict with a script, not an LLM controller | Accepted |
| [ADR-0005](0005-stdlib-and-plain-files.md) | Standard library only, with plain files for all state | Accepted |
| [ADR-0006](0006-delta-review-by-repair-size.md) | Pick a delta or full review from the repair's size and overlap | Accepted |
| [ADR-0007](0007-install-with-recorded-hashes.md) | Install with npm into one folder, and track every written file by hash | Accepted |
