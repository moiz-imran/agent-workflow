# Review round

A builder has a change ready. The round ends with a verdict in the ledger and, when it is CLEAN, a receipt for the exact tree.

```mermaid
sequenceDiagram
  participant B as Builder
  participant C as checks.py
  participant S as round.py
  participant T as ticket.py
  participant O as Orchestrator
  participant P as pipeline.py
  participant V as Reviewer
  participant G as review-gate.py
  B->>C: run --base
  C-->>B: checks receipt for the current tree
  B->>S: save --round n
  S-->>B: tree file, baseline diff, repair diff, integrity notes
  B->>T: ready
  T-->>B: READY
  O->>P: next
  P-->>O: reviewer brief, expected.json, start command
  O->>V: start (host command)
  V->>V: read-only review of the snapshot
  V-->>O: verdict JSON
  O->>P: record-review [--triage]
  P->>P: validate verdict, apply triage
  P->>P: append ledger round, add outcomes row
  P->>G: receipt (only on CLEAN)
  G-->>P: receipt for the tree
```

1. **Checks.** `checks.py run` loads the repo's commands from `checks.toml`, keyed by the origin's repo name (ratified:bin/checks.py:224-230). It picks the test files that touch the change by import (`ratified:bin/checks.py select_tests`), runs the commands on the working copy, then once on an export of the base commit, cached per commit (ratified:bin/checks.py:251-272). A failure whose signature also fails on the base is BASELINE. Any other failure is NEW (ratified:bin/checks.py:288-293). If the tree changed while the checks ran, the result is FAIL (ratified:bin/checks.py:297-303). The receipt records the tree and whether it passed (ratified:bin/checks.py:304-310).
2. **Save the round.** `round.py save` refuses while the previous round has no outcomes row (ratified:bin/round.py:125-136) and while the checks receipt is missing, failed or for other code (ratified:bin/round.py:138-144). It writes the tree, the origin, the baseline diff and, after round 1, the repair diff since the previous round (ratified:bin/round.py:146-173). It writes integrity notes when the diff adds test skips or lint suppressions, removes tests or changes check config (`ratified:bin/round.py integrity`).
3. **Ready.** `ticket.py ready` lists every problem: the checks receipt and saved round must match the current tree, fieldrefs rows must be marked, `plan-review.md` must exist when `map.md` does, the failure-modes file must exist, human PR reviews must have rows, and the round must not be past the cap. A final review also needs `real-run.md` or a waiver (`ratified:bin/ticket.py ready`). The brief gate runs the same check on any brief that names `review-loop` ([push gate](push-gate.md) explains the hook).
4. **Dispatch.** `pipeline.py next` picks a full or delta review (`ratified:bin/pipeline.py needs_delta`), writes the reviewer brief with the snapshot, diff, ledger and open findings, and writes `expected.json` with the review's identity (ratified:bin/pipeline.py:536-541). From round 4, a new finding in code no repair touched is required only when Blocking (ratified:bin/pipeline.py:553-554).
5. **Verdict.** The reviewer writes JSON with the status, counts, findings and a disposition for every previously open finding (ratified:bin/pipeline.py:559-570).
6. **Record.** `record-review` takes a file lock (ratified:bin/pipeline.py:760-763), then refuses a verdict when:
   - the current code is not the saved round (ratified:bin/pipeline.py:767-769);
   - the type or status is unknown, or the snapshot is not the current tree (ratified:bin/pipeline.py:771-781);
   - a delta claims CLEAN, or CLEAN still has required findings (ratified:bin/pipeline.py:786-789);
   - it conflicts with a verdict or triage already recorded for that round (ratified:bin/pipeline.py:792-807);
   - a later round was already dispatched, or the type, tree or scope differ from `expected.json` (`ratified:bin/pipeline.py _check_expected`);
   - a CLEAN or DELTA_PASS leaves a previously open finding without a resolved or withdrawn entry and evidence (`ratified:bin/pipeline.py _reconcile_prior`).
7. **Triage.** The orchestrator may keep, downgrade or drop each required finding of this round. A drop or downgrade needs evidence and a reason, and a requirement finding needs "Approved by user" with a date. When nothing required remains, the status becomes CLEAN for a full review or DELTA_PASS for a delta (`ratified:bin/pipeline.py apply_triage`).
8. **Write.** The verdict and triage are saved as immutable files, the round goes into the ledger and `outcomes.py add` writes the row (ratified:bin/pipeline.py:838-872).
9. **Receipt.** On CLEAN, `record-review` checks the tree did not move during recording, then runs `review-gate.py receipt` with the scope (ratified:bin/pipeline.py:885-891). `receipt` checks again that the ledger's last round is a full review of this tree, that the latest outcomes row is CLEAN for it, and that no required finding is open. Then it writes the receipt with a hash of the change, so a later rebase can pass the push gate (`ratified:bin/review-gate.py receipt`).

A retry with the same verdict is safe. It finds the round already recorded and writes nothing twice (ratified:bin/pipeline.py:818-822).
