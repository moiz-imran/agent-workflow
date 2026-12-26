# Why this design

Anthropic's article [Building multi-agent systems: when and how to use them](https://claude.com/resources/articles/building-multi-agent-systems-when-and-how-to-use-them) gives a short list of rules for splitting work across agents. This page lines ratified up with each one and says where the code enforces it.

The article in five lines:

1. Start with one agent. Add more only when a real limit calls for it.
2. Split work by the context it needs, not by the type of work. Each handoff loses detail.
3. A verifier is a good boundary: it needs the artifact and the success criteria, not the build history.
4. The main failure of a verifier is "early victory": it runs a few checks, sees them pass and calls the work done.
5. Expect multi-agent systems to use 3 to 10 times the tokens of one agent for the same task.

## At a glance

| The article says | ratified does | Where |
|---|---|---|
| Start with one agent | Use the workflow only when the work justifies the handoffs. A small ticket skips the planner's map and spec. | [README](../README.md#the-idea), [`ticket-workflow.md`](../ticket-workflow.md) Scratch files |
| Split by context | Each role is a context boundary: the planner explores, the builder owns a phase's code, tests and repairs, the reviewer sees only the snapshot and the criteria. | [Roles follow context](#roles-follow-context) |
| Handoffs lose detail | Agents hand off through files that keep the source text, not through summaries. | [Handoffs are files](#handoffs-are-files) |
| A verifier needs the artifact and criteria | A fresh read-only reviewer each round reviews the pinned snapshot against the rubric, standards and decisions. | [`skills/review-loop/SKILL.md`](../skills/review-loop/SKILL.md) |
| Guard against early victory | Scripts, not prompts, refuse a CLEAN that skips earlier findings, a CLEAN from a delta review and a push of code nobody reviewed. | [Early victory is refused in code](#early-victory-is-refused-in-code) |
| The verifier must run the full test suite | Local checks run the tests that touch the change. The full suite runs in CI after the push. | [The full suite runs in CI](#the-full-suite-runs-in-ci) |
| Expect 3 to 10 times the tokens | Rules in the scripts decide how much review a repair gets, and late rounds can't grow without a Blocking finding. | [Cost](#cost) |

## Roles follow context

ratified names a planner, a builder and a reviewer, which looks like the split by type of work that the article warns about. Each role is placed where the context changes, not where the job title changes:

- **Planner.** Exploring a codebase reads far more than it keeps. The planner does that exploration read-only, in one pass, and hands back `map.md` and `spec.md`, each kept under 15 KB with `path:line` evidence. The noise stays in the planner's context.
- **Builder.** One builder owns a phase: its code, its tests, its failure-modes file and every repair the reviewer asks for. Repairs go back to the same builder as a follow-up, so it never rebuilds context it already had. This is the article's "the agent that builds a feature should also write its tests".
- **Reviewer.** The article's verification agent. It gets the pinned snapshot, the rubric, the decisions and the open findings. It reads the source and callers itself and doesn't see how the code was built.
- **Orchestrator.** It reads results, not files, and hands anything with many tool calls to a fresh child. That keeps the one long-lived thread small.

## Handoffs are files

The article's "telephone game" happens when each agent passes on a summary of what the last one said. ratified hands off through files that every agent reads directly:

- `ticket.md` holds the ticket text as the user gave it. Every brief points to it as the requirements.
- `decisions.md` holds numbered decisions (`D1`, `D2`…) with their history. Briefs cite the number and never restate the decision.
- `map.md` and `spec.md` carry `path:line` evidence, so the builder checks the code, not the planner's memory of it.
- The review ledger keeps every finding (`F1`, `F2`…) and the evidence that closed it.

Each agent reads the source of a fact, not a summary of a summary. [`docs/scratch-files.md`](scratch-files.md) lists every file, who writes it and who reads it.

## Early victory is refused in code

A prompt that says "be thorough" is a request. ratified turns the important parts into checks that refuse the verdict:

- `pipeline.py record-review` refuses CLEAN or DELTA_PASS when any earlier required finding is missing from `prior_findings`, or is marked resolved or withdrawn without evidence.
- It refuses CLEAN while any Blocking or Should-fix finding is open.
- A delta review checks only the repair, so it can return DELTA_PASS but never CLEAN. A full review on the final snapshot always decides CLEAN ([ADR-0006](../architecture/09-architecture-decisions/0006-delta-review-by-repair-size.md)).
- The CLEAN receipt is named after the working-tree hash, and the push gate compares the pushed tree with it. An edit after review needs a new review ([ADR-0002](../architecture/09-architecture-decisions/0002-receipts-keyed-by-tree-hash.md)).
- When a finding is one case of a kind of bug, the reviewer searches the whole scope for that kind and lists every location. One instance per round is not accepted.
- No independent reviewer means INCOMPLETE, not CLEAN.
- `ticket.py ready` refuses the final review without a record of one real run (`real-run.md`), or a decision that says why none is possible.

The reviewer is also held to the other side: a Blocking or Should-fix finding needs a trigger from real data, a contract or a normal run, so the loop doesn't grow on made-up inputs.

## The full suite runs in CI

The article's example verifier "MUST run the complete test suite". ratified's local checks don't. `checks.py` runs lint, type checks and the unit tests that touch the change, compares failures against the base commit so old failures show as `BASELINE`, and writes a receipt for the exact tree. A hook blocks full `pytest` runs in gated repos unless the user gives a reason. The full suite runs in CI after the push.

Why:

- The loop runs a check before every review round, often several per ticket. A full suite on a laptop each round costs time and memory that CI already spends.
- The reviewer's job is the code against the rubric, the decisions and the open findings. It confirms the checks receipt matches the snapshot it reviews instead of running the checks again.
- Coverage of the change doesn't drop. Tests that touch the change run before each round, the builder writes a test for each failure mode and each repaired bug, and one real run happens before the final review.

**Next step:** the push gate decides what goes up, not what merges. Requiring the CI checks in the repo's branch protection closes the loop, so a red full suite blocks the merge.

## Cost

The article expects 3 to 10 times the tokens of one agent. ratified spends that budget on purpose and limits it with rules in the scripts rather than leaving it to the agents:

- A small ticket skips the planner's map and spec.
- A repair gets a delta review first only when it changes more than 50 lines or 3 files, or a file an earlier repair changed. Any other repair goes straight to the final full review ([ADR-0006](../architecture/09-architecture-decisions/0006-delta-review-by-repair-size.md)).
- From round 4, a new finding in code no repair touched is required only when it is Blocking.
- A finding that keeps coming back stops the loop for a decision instead of another round.
- The reviewer reuses the checks receipt rather than running the checks again.
- `usage.py` saves each ticket's token use, so you can see what the workflow cost you.

These are controls, not measured savings.

## Why a separate reviewer at all

The article notes that a capable orchestrator can sometimes check a subagent's work itself. ratified keeps review in its own agent for two reasons. A reviewer on a different model from the builder doesn't share its blind spots. And the orchestrator stays small: it reads the verdict, not the code. [`bin/roles.toml`](../bin/roles.toml) decides which agent takes each role, so any model can fill any of them.
