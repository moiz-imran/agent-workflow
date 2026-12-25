# Quality requirements

## Quality tree

```mermaid
flowchart LR
  q[Quality] --> integ[Review integrity]
  q --> indep[Independent review]
  q --> neutral[Agent and host neutrality]
  q --> foot[Small footprint]
  q --> trace[Traceability]
  integ --> s1[QS-1, QS-2, QS-3]
  indep --> s4[QS-4, QS-5]
  neutral --> s6[QS-6]
  foot --> s7[QS-7, QS-8]
  trace --> s9[QS-9]
```

## Quality scenarios

| ID | Scenario | Expected response | Checked by |
|---|---|---|---|
| QS-1 | An agent pushes a tree with no CLEAN receipt in a gated repo. | The hook denies the push and names the tree. | ratified:bin/review-gate.py:644-648, ratified:eval/tests/test_eval.py:331 |
| QS-2 | A one-line edit lands after a CLEAN review, and the agent pushes. | The tree hash changes, so the push is denied. A formatting or comment-only change passes as a trivial delta and is logged. | `ratified:bin/review-gate.py already_reviewed`, ratified:README.md:92 |
| QS-3 | The agent sets `REVIEW_GATE_SKIP=1`. | Refused: the reason must say why in at least three words. | `ratified:bin/review-gate.py weak_reason` |
| QS-4 | A reviewer returns CLEAN and leaves out a finding that was open. | `record-review` refuses the verdict. | `ratified:bin/pipeline.py _reconcile_prior` |
| QS-5 | A delta review returns CLEAN. | Refused: only a full review can establish CLEAN. | ratified:bin/pipeline.py:786-787 |
| QS-6 | The owner moves the reviewer to another model. | One edit in `roles.local.toml`. Every later brief and start command uses it. On Orca, `next` stops if the model is not in the catalog. | `ratified:bin/pipeline.py role`, ratified:bin/pipeline.py:963-968 |
| QS-7 | The owner edited an installed file, then runs `update`. | The file stays, and a CHECK line reports it. `--force` replaces it after a backup. | ratified:cli/index.mjs:170-178 |
| QS-8 | A fresh machine with Python 3.11 and Node 20, no packages installed. | `npx ratified init` and the scripts run with nothing else to install. | ratified:AGENTS.md:33 |
| QS-9 | A team reviewer asks why a file changed. | `review.html` and `pr.md` give the reading order, the decisions behind each file and where review pushed back. An evidence copy is kept per reviewed tree. | `ratified:bin/review-gate.py guide` |
| QS-10 | A repair loop keeps finding problems in the same file. | `pipeline.py next` stops and asks for a decision. Past round 10, `ticket.py ready` refuses without approval. | `ratified:bin/ticket.py recurring`, ratified:bin/ticket.py:478-483 |
