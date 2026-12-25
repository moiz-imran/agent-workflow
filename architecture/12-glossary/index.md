# Glossary

| Term | Meaning |
|---|---|
| Orchestrator | The agent thread the owner talks to. It owns decisions, questions to the owner, the gates and dispatching. |
| Planner | A read-only worker that maps the code and writes `map.md`, `map-fieldrefs.md` and `spec.md` in one pass. |
| Builder | A worker that writes the code for one phase and makes every repair in it. One per repo. |
| Reviewer | A fresh, read-only worker that reviews one snapshot and returns a JSON verdict. |
| Role | One of orchestrator, planner, builder and reviewer. `roles.toml` maps each to an agent, model and effort. |
| Host | The app that starts and messages workers, such as Orca, T3 Code or plain Claude Code. |
| Host manifest | `adapters/<host>/host.toml`: the start and send command templates for one host. |
| Ticket | One unit of work, named like `ABC-123`, with its own scratch folder. |
| Scratch folder | `/tmp/<ticket>/`, which holds every file of the ticket's state. |
| Gated repo | A repo with an origin that `gates.toml` does not ignore. The hook applies there. |
| Snapshot | The git tree hash of the working copy, tracked and untracked files together. Every gate keys on it. |
| Round | One review of one snapshot, numbered per repo. |
| Full review | A review of the whole change against the base. Only a full review can return CLEAN. |
| Delta review | A review of a repair diff alone. It returns DELTA_PASS at best. |
| CLEAN | A full review with no Blocking or Should-fix finding on the final snapshot. |
| DELTA_PASS | A delta review whose fixes hold with no regressions. The final full review comes next. |
| FINDINGS | A round with required findings. The builder repairs them. |
| NEEDS_DECISION | A question only the orchestrator or the owner can answer. |
| INCOMPLETE | A round that could not finish, for example because a related repo's contract was not available. |
| Blocking, Should-fix | The two required severities. Minor and Nit are optional. |
| Finding | A review result, numbered `F1`, `F2` and so on. |
| Decision | A binding answer in `decisions.md`, numbered `D1`, `D2` and so on. |
| Ask | A question for the owner, written `- Ask <n>:`. The first build waits until each one has an approved answer. |
| Triage | The orchestrator's keep, downgrade or drop of each required finding, with evidence and a reason. |
| Ledger | `<repo>-review-ledger.md`: one entry per round with the snapshot, status and findings. |
| Checks receipt | `checks/<repo>-result.json`: the result of `checks.py` for one tree. |
| CLEAN receipt | `/tmp/agent-review-receipts/<tree>`: proof that a tree passed review. The push gate reads it. |
| Scope | Ticket, slice or integration. A slice receipt allows the next slice only, never a push. |
| Slice | One ordered part of a large change, reviewed to CLEAN before the next starts. |
| Integration review | The final full review of all slices together against the original base. |
| Trivial delta | A post-CLEAN edit that keeps CLEAN: formatting, comments, imports and annotations, or up to 15 test or doc lines, with passing checks and no integrity flags. |
| Release pick | A commit that makes the same change as one already on `origin/main`. |
| Integrity observations | `round.py` notes on changes that can make checks pass without the code being right, such as an added test skip. |
| Failure modes file | `<repo>-failure-modes.md`: the builder's list of new inputs and write paths, and how each handles bad input, partial failure and replays. |
| Real run | `real-run.md`: the record of one run where the change really runs, before the final review. |
| Override | A logged skip of a gate with the owner's reason: `REVIEW_GATE_SKIP`, `PYTEST_GATE_SKIP` or `Gate skip:`. |
| Review guide | `review-guide.json`: the reviewer's reading order and notes, which `guide` turns into `review.html` and `pr.md`. |
| Evidence archive | `~/.ratified/clients/<owner>/evidence/`: a lasting copy of what was reviewed and approved, per snapshot. |
| Workflow version | An 8-character hash of the workflow files, stored in each outcomes row. |
