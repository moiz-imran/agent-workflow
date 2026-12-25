---
id: ADR-0004
status: accepted
---

# ADR-0004: Validate the reviewer's verdict with a script, not an LLM controller

## Context

A reviewer agent returns findings and a status. Something must decide whether the round is CLEAN, update the ledger and write the receipt. If an agent does that, it can misread the verdict or let an open finding drop.

## Options considered

| Option | What it means | For | Against |
|---|---|---|---|
| LLM review controller | An agent reads the reviewer's report and records the result | Flexible with free-text reports | Another agent to trust, and another place for findings to get lost |
| Script with a JSON verdict (chosen) | The reviewer writes JSON in a fixed shape. `pipeline.py record-review` validates and records it. | Same input gives the same result. Rules such as "a delta cannot be CLEAN" are code. | The reviewer must follow a strict format |

## Decision

The reviewer writes a structured verdict, and `record-review` validates it and records it with no separate LLM controller (ratified:ticket-workflow.md:24, `ratified:bin/pipeline.py record_review`). It checks the snapshot, the dispatched identity, the status rules and that every previously open finding has a disposition with evidence ([review round](../06-runtime-view/review-round.md)).

## Consequences

- A finding cannot vanish between rounds: a CLEAN verdict that leaves one out is refused (`ratified:bin/pipeline.py _reconcile_prior`).
- The orchestrator's judgment still has a place, as a triage file with evidence and a reason for each change, kept beside the verdict (`ratified:bin/pipeline.py apply_triage`).
- A verdict for an older round, or for code that has moved, is refused (`ratified:bin/pipeline.py _check_expected`).
