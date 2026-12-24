# Document followers: one ticket, end to end

This is the example ticket from the talk. The app is small and made up, and no customer data appears here.

The scripts are real: the ticket ran through `pipeline.py`, `checks.py`, `round.py`, `ticket.py`, `outcomes.py` and `review-gate.py` in a throwaway repo. No model ran. The user's answers and the text of the planner, reviewers and builder were written by hand.

Read the files in this order:

1. The orchestrator saves the [ticket](ticket.md) as the user gave it.
2. The planner writes the [map](map.md), the [list of writers and readers](map-fieldrefs.md) and the [spec](spec.md) in one pass. It finds two questions that the ticket doesn't settle, `Ask 1` and `Ask 2`.
3. The orchestrator asks the user and records the answers in [decisions](decisions.md). A move doesn't notify followers (D1).
4. A fresh subagent does the [plan review](plan-review.md). It finds that the first D2 works against the ticket. The user changes the answer, and the old one stays in the file as `SUPERSEDED`.
5. The builder writes the code and the [failure modes](app-failure-modes.md), runs the checks and saves round 1.
6. A fresh reviewer reads the whole change and finds F1: a copy keeps the original's followers. The orchestrator keeps the finding. See the [ledger](app-review-ledger.md).
7. The builder repairs F1. The repair is small, so the next review is the final full review, by another fresh reviewer. The result is `CLEAN`, and the push gate accepts this exact code.
8. The final reviewer writes the [guide](review-guide.json). `review-gate.py guide` turns it into a page for the user's own review and a [PR description](pr.md).
9. `record-review` adds a row to [outcomes.csv](outcomes.csv) for each round. The orchestrator adds the `human` row after the PR review.

[app-baseline.diff](app-baseline.diff) is the final change that round 2 reviewed. The app itself isn't in this repo, so the commit and tree ids in these files don't resolve here.

A real ticket folder holds more files, such as the briefs, the check results and each reviewer's verdict. [Scratch files](../../docs/scratch-files.md) lists them all.
