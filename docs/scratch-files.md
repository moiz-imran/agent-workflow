# Scratch files

Each ticket gets one folder outside every repo: `/tmp/<ticket>/`. Every agent on the ticket reads and writes it, so a new session (or a new thread for the next phase) picks up where the last one stopped. Nothing in it is committed, and nothing links to it from a ticket or PR. `<repo>` is always the repository's directory name.

| File | Written by | What it holds | Template |
|---|---|---|---|
| `ticket.md` | Orchestrator | The ticket text as the user gave it, with any later changes the user makes. Every brief points to it as the requirements. `pipeline.py next` prints `STOP` until it exists. | — |
| `design.md` | Orchestrator | The design check for a small ticket. For each new step the ticket ties to existing code, it names that code (`path:line`), the form of its output, and whether the step can work on it. It lists how each new step combines with existing steps on the same input, quotes the ticket sentence that settles each one, and writes `- Ask <n>:` for each combination that no quote settles. `pipeline.py next` stops before the first build until it exists and every `- Ask <n>:` has an approved answer in `decisions.md`. | — |
| `map.md` | Planner | The investigation handoff: pinned base, `path:line` evidence, current behaviour, a summary of the writers and readers of stored data the ticket changes, options with a recommendation, check commands, and a closing `NEEDS_DECISION` list. Kept under 15 KB, because every builder turn re-reads it. Skipped for a small ticket. | [map.md](../templates/map.md) |
| `map-fieldrefs.md` | Planner | The full `fieldrefs.py` checklist: every writer and reader of each stored field the ticket changes, `path:line` each, every row marked writer, reader or not relevant. `ticket.py ready` refuses while a row is unmarked. Builders grep it and don't read it whole. | — |
| `spec.md` | Planner | The target-state contract, written before coding: target behaviour, frozen contracts, how each new step combines with existing steps, and an ordered slice plan when the change is large. Kept under 15 KB. Skipped for a small ticket. | — |
| `decisions.md` | Orchestrator | Binding decisions `D1`, `D2`…, one per `NEEDS_DECISION` item. Briefs cite them by number. Dropping or deferring a requirement needs the user's `Approved by user <date>`. | [decisions.md](../templates/decisions.md) |
| `plan-review.md` | Plan reviewer (fresh subagent of the orchestrator's host) | Missed writers and readers, unhandled failure modes and gaps between the decisions and the ticket's intent, before coding starts. | — |
| `<repo>-failure-modes.md` | Builder | The builder's self-check before the first review: each new input, write path and event, how the code handles malformed input, a partial failure and a replay, and the test for each. `ticket.py ready` refuses without it. | — |
| `checks/<repo>-result.json` | `checks.py` | The checks receipt: the tree it ran on, pass or fail, NEW vs BASELINE failures. `round.py save` and `ticket.py ready` refuse without a passing one for the current tree. | — |
| `<repo>-baseline.diff` | `round.py save` | `git diff --binary <base> -- .`, saved before each review round. | — |
| `<repo>-round-<n>.diff` | `round.py save` / builder | The repair since the last reviewed snapshot: all a delta review reads besides the findings and the callers it touches. | — |
| `<repo>-integrity.md` | `round.py save` | Leads for the reviewer when the baseline diff adds test skips or lint and type suppressions, removes tests or changes check config. Not findings. | — |
| `briefs/` | `pipeline.py next` | The brief for each phase it starts, for example `review-<repo>-r3.md`. Add ticket-specific context below its header. | — |
| `<repo>-review-ledger.md` | `pipeline.py record-review` | One section per round: full or delta, snapshot, status, summary, findings `F1`, `F2`…, the orchestrator's `triage:` lines and the findings the round closed. | [review-ledger.md](../templates/review-ledger.md) |
| `outcomes.csv` | `pipeline.py record-review`, then orchestrator | One row per round, no header, written with `outcomes.py add`. The orchestrator adds a `human` row after PR review. | below |
| `human-changes.csv` | `outcomes.py add --round human` | One row per change a human reviewer requested, no header: `date,ticket,repo,category,change`. | — |
| `real-run.md` | Builder | The one real run before the final review (dev deploy, job run or smoke call): link and result. | — |
| `review-guide.json` | Final reviewer | Reading order, decisions per file, checks and pushback for the self-review page. | [review-guide.json](../templates/review-guide.json) |
| `review.html`, `pr.md` | `review-gate.py guide` | The self-review page and a PR description draft. | — |
| `<checkout>/.orca/difftour/<ticket>.difftour.json` | `review-gate.py guide` | The same guide with every file's diff, for the Diff Tour plugin. Your line comments and verdict are saved back into it. It lives in the checkout, and git ignores it. | — |

## Decisions keep their history

A decision is never edited in place. When the answer changes, mark the old entry `SUPERSEDED` and put the current answer directly below it, with the same id:

```md
- D2. SUPERSEDED: Notify followers on every save.
- D2. Formatting-only edits don't notify. Changed after review found notification noise.
```

Everyone works from the current answer, and anyone can see how it got there. Briefs cite `D2`; they never restate or override it.

## outcomes.csv

```
date,ticket,repo,round,snapshot,blocking,should_fix,accepted,rejected,repair_regressions,status,human_changes_requested,human_bugs_found,pr_lines,workflow
```

`status` is one of `CLEAN`, `FINDINGS`, `NEEDS_DECISION`, `DELTA_PASS` or `INCOMPLETE`; `outcomes.py add` rejects anything else. `outcomes.py add` fills in `workflow`, a hash of the playbook, tools, standards, client rubrics and review skills, so you can compare results before and after a workflow change. Internal rounds leave the three human columns empty. After the PR's human review, the orchestrator appends a row with `round` set to `human`, `status` set to `APPROVED`, `CHANGES_REQUESTED` or `NO_REVIEW`, and those three filled in. Each requested change also gets a `--change "<category>: <what the reviewer asked>"`, which goes to `human-changes.csv`. `pr_lines` is the PR's added plus deleted lines. `usage.py --ticket <ticket> --save` then records the ticket's token use in `usage.csv`. When the same kind of human comment appears twice, that's a rule missing from your standards. `outcomes.py stats --since <date>` summarises rounds, findings and human results across tickets.

## Keeping evidence

`/tmp` gets wiped. After a CLEAN review, `review-gate.py guide` copies the ledgers, decisions, guide, `outcomes.csv` and receipt to `~/.ratified/clients/<origin owner>/evidence/<ticket>/<checkout>-<tree>/`, and `review-gate.py archive` copies whole ticket folders under `clients/<owner>/tickets/`. Those folders are yours: they hold private code context, so never commit or publish them. The repo's `.gitignore` excludes them.
