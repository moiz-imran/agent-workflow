---
id: ADR-0006
status: accepted
---

# ADR-0006: Pick a delta or full review from the repair's size and overlap

## Context

After a repair, a full review of the whole change costs a reviewer turn and tends to raise new findings in code nobody touched. A review of the repair alone is cheaper but cannot prove the whole change is sound.

## Options considered

| Option | What it means | For | Against |
|---|---|---|---|
| Full review every round | The reviewer re-reads the whole change | Simple | Expensive, and keeps finding new things |
| The agent picks | The orchestrator decides each time | Flexible | Inconsistent, and easy to skip |
| A rule in the script (chosen) | `pipeline.py` picks from the saved repair diff | Same rule every time | Size is a rough signal |

## Decision

A repair that changes more than 50 lines or 3 files, or a file an earlier repair changed, gets a delta review first. Any other repair goes straight to the final full review (ratified:bin/pipeline.py:184, `ratified:bin/pipeline.py needs_delta`). A delta can return DELTA_PASS but never CLEAN, so a full review on the final snapshot always decides CLEAN (ratified:bin/pipeline.py:786-787). `next --final` forces the full review when a repair changes scope, a contract or a decision (ratified:ticket-workflow.md:138).

## Consequences

- From round 4, a new finding in code no repair touched is required only when Blocking, which keeps late rounds from growing (ratified:bin/pipeline.py:182).
- The rule cannot see a small repair that narrows input or changes a parser. The code says so, and such a repair goes to the full review (ratified:bin/pipeline.py:244-245).
- A repeated finding or a file cited by Blocking findings in two rounds in a row stops the loop for a decision (`ratified:bin/ticket.py recurring`). Past round 10, `ticket.py ready` refuses without approval (ratified:bin/ticket.py:59).
