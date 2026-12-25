# Next phase

The orchestrator runs `pipeline.py next --ticket <ticket>` after every step. `plan` reads the scratch folder and returns the first thing that is missing. It never asks an agent what state the ticket is in.

```mermaid
sequenceDiagram
  participant O as Orchestrator
  participant P as pipeline.py next
  participant F as Scratch folder
  participant H as Host
  O->>P: next --ticket T
  P->>F: read pipeline.json, ticket.md, map/spec, plan-review, decisions, ledgers, outcomes, rounds
  P->>P: plan(): first missing step
  alt a person must act
    P-->>O: STOP and what to do (exit 2)
  else every repo CLEAN
    P-->>O: DONE (exit 3)
  else a worker must act
    P->>F: write brief (and expected.json for a review)
    P-->>O: NEXT, the host start or send line, the follow-up command (exit 0)
    O->>H: run the line
  end
```

`plan` checks these in order (`ratified:bin/pipeline.py plan`):

| Order | Condition | Result | Code |
|---|---|---|---|
| 1 | No `ticket.md` | STOP: save the ticket text first | ratified:bin/pipeline.py:382-383 |
| 2 | Not small, and no `spec.md` and no `plan-review.md` | NEXT: start the planner with its brief | ratified:bin/pipeline.py:386-396 |
| 3 | Unmarked fieldrefs rows | STOP: send them back to the planner | ratified:bin/pipeline.py:398-399 |
| 4 | `spec.md` or `map.md` but no `plan-review.md` | STOP: run the plan review | ratified:bin/pipeline.py:400-406 |
| 5 | Small ticket, no builder yet and no `design.md` | STOP: write the design check | ratified:bin/pipeline.py:408-412 |
| 6 | An `Ask <n>` line anywhere that `decisions.md` doesn't answer with "Approved by user" | STOP: ask the user each question | ratified:bin/pipeline.py:414-430 |
| 7 | Every repo CLEAN on its current tree | DONE: accept, or human review once pushed | ratified:bin/pipeline.py:431-436 |
| 8 | The current slice is CLEAN | STOP: commit it and run `advance-slice` | ratified:bin/pipeline.py:445-448 |
| 9 | No builder for the first unfinished repo | NEXT: start a builder in that repo's checkout | ratified:bin/pipeline.py:457-477 |
| 10 | A finding repeats | STOP: find the missing decision and ask the user | ratified:bin/pipeline.py:479-483 |
| 11 | Last round is `NEEDS_DECISION` or `INCOMPLETE` | STOP, unless `decisions.md` has `Resolved r<n>`, which reruns the review in full | ratified:bin/pipeline.py:484-491 |
| 12 | Last round is `FINDINGS` and the repair isn't saved | NEXT: send the repair brief to the same builder | ratified:bin/pipeline.py:494-514 |
| 13 | Checks or the saved round don't match the code | STOP: the builder hasn't finished | ratified:bin/pipeline.py:515-517 |
| 14 | Otherwise | NEXT: start a fresh reviewer, full or delta | ratified:bin/pipeline.py:518-572 |

Some details shape later steps:

- Every `Ask` that `plan` sees goes into `pipeline.json`. Renaming or deleting the line does not clear it. Only an approved answer does (ratified:bin/pipeline.py:416-424).
- Repos go one at a time, in `--repo` order. The next repo's builder starts only after the previous repo is CLEAN, so it builds against reviewed code (ratified:bin/pipeline.py:437-440).
- A repair goes to a delta review first when it changes more than 50 lines or 3 files, or touches a file an earlier repair changed (`ratified:bin/pipeline.py needs_delta`, ratified:bin/pipeline.py:184). A clean delta leads to the final full review (ratified:bin/pipeline.py:520-521).
- A repo stays done after a trivial post-CLEAN edit, a receipt for the new tree, or a push of that tree under an approved skip (`ratified:bin/pipeline.py clean_now`).
- When the host is Orca, `next` checks the role's model and effort against Orca's catalog before it prints the command, and stops on a mismatch (ratified:bin/pipeline.py:963-970).
- `plan` prints commands and does not run them, because host ids are not a stable contract. The orchestrator runs the line and records the worker with `set` (ratified:bin/pipeline.py:38-39).
