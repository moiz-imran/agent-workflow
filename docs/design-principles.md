# Design principles

ratified splits ticket work across several agents. That costs more tokens than one agent and adds handoffs, so each split has to earn its place. These are the principles behind the splits, and where the code holds each one.

The design lines up with Anthropic's guide [Building multi-agent systems: when and how to use them](https://claude.com/resources/articles/building-multi-agent-systems-when-and-how-to-use-them): split by context, keep verification separate, and don't trust a verifier that stops early.

| Principle | In short | Where it's held |
|---|---|---|
| [Use it when the work earns it](#use-it-when-the-work-earns-it) | Small edits don't need the workflow. Small tickets skip the planner. | [README](../README.md#the-idea), [`ticket-workflow.md`](../ticket-workflow.md) Scratch files |
| [Split by context, not by job title](#split-by-context-not-by-job-title) | Each role starts where the context changes. | [`delegation.md`](../delegation.md) |
| [Hand off through files, not summaries](#hand-off-through-files-not-summaries) | Agents read the source of a fact, not a retelling. | [`docs/scratch-files.md`](scratch-files.md) |
| [The reviewer sees only the snapshot](#the-reviewer-sees-only-the-snapshot) | A fresh read-only reviewer each round, on the pinned code and the criteria. | [`skills/review-loop/SKILL.md`](../skills/review-loop/SKILL.md) |
| [CLEAN is enforced in code](#clean-is-enforced-in-code) | Scripts refuse a verdict that skips earlier findings or covers other code. | `bin/pipeline.py`, `bin/review-gate.py` |
| [Touched tests locally, the full suite in CI](#touched-tests-locally-the-full-suite-in-ci) | Every round runs the tests the change touches. CI runs everything. | `bin/checks.py` |
| [Cost is capped by rules](#cost-is-capped-by-rules) | Scripts decide how much review a repair gets. | [ADR-0006](../architecture/09-architecture-decisions/0006-delta-review-by-repair-size.md) |

## Use it when the work earns it

One agent is the right tool for most changes. ratified is for tickets with real decisions, several repos or several review rounds. Even then, a small ticket (one repo, files and checks known up front, no open question) skips the planner's `map.md` and `spec.md`, and the orchestrator writes a short `design.md` instead.

## Split by context, not by job title

ratified names a planner, a builder and a reviewer, but each role sits where the context changes, not where the type of work changes:

- **Planner.** Exploring a codebase reads far more than it keeps. The planner explores read-only in one pass and hands back `map.md` and `spec.md`, each under 15 KB with `path:line` evidence. The noise stays in its context.
- **Builder.** One builder owns a phase: its code, its tests, its failure-modes file and every repair the reviewer asks for. Repairs go back to the same builder as a follow-up, so it never rebuilds context it already has.
- **Reviewer.** It gets the pinned snapshot, the rubric, the decisions and the open findings, and reads the source and callers itself. It doesn't see how the code was built.
- **Orchestrator.** It reads results, not files, and hands anything with many tool calls to a fresh child. The one long-lived thread stays small.

## Hand off through files, not summaries

Every handoff loses detail when each agent passes on a summary of the last one. ratified hands off through files every agent reads directly:

- `ticket.md` holds the ticket as the user gave it. Every brief points to it as the requirements.
- `decisions.md` holds numbered decisions (`D1`, `D2`…) with their history. Briefs cite the number and never restate the decision.
- `map.md` and `spec.md` carry `path:line` evidence, so the builder checks the code, not the planner's memory of it.
- The review ledger keeps every finding (`F1`, `F2`…) and the evidence that closed it.

## The reviewer sees only the snapshot

A review is worth something only if the reviewer judges the code, not the story of how it was written. So each round starts a fresh, read-only reviewer on the pinned snapshot, ideally on a different model from the builder so it doesn't share the builder's blind spots. [`bin/roles.toml`](../bin/roles.toml) decides which agent takes the role.

The orchestrator could check the code itself, but then it would carry the whole diff in its thread and share whatever it assumed while dispatching the work.

## CLEAN is enforced in code

The common failure of any checker is calling the work done too early. A prompt that says "be thorough" is a request, so ratified turns the important parts into checks that refuse the verdict:

- `pipeline.py record-review` refuses CLEAN or DELTA_PASS when any earlier required finding is missing from `prior_findings`, or is marked resolved or withdrawn without evidence.
- It refuses CLEAN while any Blocking or Should-fix finding is open.
- A delta review checks only the repair, so it can return DELTA_PASS but never CLEAN. A full review on the final snapshot always decides CLEAN ([ADR-0006](../architecture/09-architecture-decisions/0006-delta-review-by-repair-size.md)).
- The CLEAN receipt is named after the working-tree hash, and the push gate compares the pushed tree with it. An edit after review needs a new review ([ADR-0002](../architecture/09-architecture-decisions/0002-receipts-keyed-by-tree-hash.md)).
- When a finding is one case of a kind of bug, the reviewer searches the whole scope for that kind and lists every location. One instance per round is not accepted.
- No independent reviewer means INCOMPLETE, not CLEAN.
- `ticket.py ready` refuses the final review without a record of one real run (`real-run.md`), or a decision that says why none is possible.

The reviewer is held to the other side too: a Blocking or Should-fix finding needs a trigger from real data, a contract or a normal run, so the loop doesn't grow on made-up inputs.

## Touched tests locally, the full suite in CI

`checks.py` runs lint, type checks and the unit tests that touch the change. It compares failures with the base commit, so old failures show as `BASELINE`, and it writes a receipt for the exact tree. A hook blocks full `pytest` runs in gated repos unless the user gives a reason. The full suite runs in CI after the push.

Why:

- The loop runs checks before every review round, often several per ticket. A full suite on a laptop each round costs time and memory that CI already spends.
- The reviewer's job is the code against the rubric, the decisions and the open findings. It confirms the checks receipt matches the snapshot instead of running the checks again.
- Coverage of the change doesn't drop. The touched tests run every round, the builder writes a test for each failure mode and each repaired bug, and one real run happens before the final review.

**Next step:** the push gate decides what goes up, not what merges. Making CI a required check in the repo's branch protection closes the loop, so a red full suite blocks the merge.

## Cost is capped by rules

Several agents cost more than one. ratified spends that budget on purpose and limits it with rules in the scripts, not with agent judgment:

- A repair gets a delta review first only when it changes more than 50 lines or 3 files, or a file an earlier repair changed. Any other repair goes straight to the final full review.
- From round 4, a new finding in code no repair touched is required only when it is Blocking.
- A finding that keeps coming back stops the loop for a decision instead of another round.
- The reviewer reuses the checks receipt rather than running the checks again.
- `usage.py` saves each ticket's token use, so you can see what the workflow cost.

These are controls, not measured savings.
