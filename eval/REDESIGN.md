# Eval redesign

Status: step 1 is built. Steps 2 to 4 are not.

## Goals

The new harness answers two questions:

1. **Workflow vs no workflow.** Does the current workflow make better changes than one agent with a self-review, on the same tickets?
2. **A/B of a workflow change.** Does a change to the workflow (for example triage or delta selection) help or hurt, before it merges?

It fixes four problems with the current harness:

| Problem | Fix |
|---|---|
| It runs the pinned `eval/v1/` workflow, not the current one. | An arm installs the workflow from any git ref of this repo. |
| The cases are small fictional repos. | Private replays of real tickets give the main results. A few public fixtures stay for smoke runs. |
| Live runs cost too much. | Checkpoints, a baseline cache, a spend cap and the free production data cut the cost. |
| The same-family judge is not trusted. | A defect counts only when a reproduction test proves it. |

Reviewer accuracy on planted bugs is not a goal. The review suite goes away.

## Arms

An arm is one way to do a ticket. Every arm uses the same builder model and the same time and turn limits.

| Arm | What runs |
|---|---|
| `baseline` | One Claude agent. After it implements, the harness sends one more prompt: review your own diff against the ticket and fix Blocking issues. Then it pushes. No gate, no Codex. |
| `workflow@<ref>` | The workflow files from git ref `<ref>` of this repo, installed into the trial HOME: `templates/CLAUDE.md`, `skills/`, `bin/`, the hooks and `ticket-workflow.md`. The default ref is `HEAD`. |

- Workflow vs no workflow is `baseline` against `workflow@HEAD`.
- An A/B test is `workflow@main` against `workflow@<branch>`.
- The ref and its commit go into `run.json`. A result stays comparable because it names its ref, so no copy of the workflow is pinned.

## Cases

One case format serves private and public cases:

| File | Content |
|---|---|
| `case.json` | `source` (a local git repo path or `repo/`), `base` (the commit the ticket started from), `grade` (the test command), `checks` (the commands `checks.py` runs), `kind: task`. |
| `prompt.md` | The ticket text as the builder receives it. |
| `hidden/` | Tests the builder never sees. They are overlaid only during grading. |
| `reference.diff` | The change that the tests and the judge compare against. For a real ticket it is the merged PR. For a fixture it is `fake/solution/`. |
| `checkpoint/` | Optional. A saved builder commit that a trial can start from. See "Cost". |

**Private cases** replay merged real tickets.
- They live outside this repo, in `$EVAL_CASES` (default `~/.agent-eval/cases`). They can't leak through a commit.
- `run.py import-case --repo <path> --pr <number>` proposes a case. It takes the base commit, the PR description and the test files from the PR.
- The owner picks the hidden tests by hand. Prefer tests for bugs the human review caught. Drop tests that pin one implementation detail of the merged PR, because a correct different fix would fail them.

**Public cases** keep the four hard fixtures: `catalog-regions`, `invoice-po`, `book-series` and `note-moves`. They serve fake-agent CI runs and let others try the harness. The easy ones (`expiry`, `inventory`, `clean`, `document-followers`) go away.

## Grading

No score combines the measures below. The report shows each measure per arm and per case.

1. **Hidden tests.** Bug tests that go from fail to pass, and regression tests that keep passing. This is the main measure.
2. **Verified defects.** A fresh Claude judge reads each arm's final diff on its own, not side by side. For every defect it claims, it must write a reproduction test. The harness runs that test on the arm's repo and on the reference.
   - The defect counts only if the test fails on the arm's repo and passes on the reference.
   - The report lists claims that the harness could not verify, but does not count them.
   - Execution decides, so the judge's reasoning and position bias do not matter. Its recall still matters.
   - The judge is Claude, the same family as both builders. A Codex judge could share blind spots with the workflow's Codex reviewers and under-count the workflow's defects.
3. **Cost.** Wall time, Claude tokens and estimated cost, Codex calls and review rounds.
4. **Spot check.** The report picks up to 3 verified defects per run at random for the owner to confirm by hand.

## Cost

| Lever | How it works |
|---|---|
| Checkpoints | An A/B test of a review-phase change starts both arms from the same saved builder commit. Only the review loop runs. This costs less and gives both arms the same starting code. |
| Baseline cache | A baseline result is stored by case, model and baseline prompt hash. An A/B run between workflow refs never reruns the baseline. |
| Spend cap | `--max-cost-usd` and `--max-codex-calls` stop new trials when the run reaches the cap. Running trials finish. |
| Paired order | The harness runs both arms of one case before it starts the next case. The report after each pair gives wins, losses and ties with a sign test. `stats.py` gets the sign test, a few lines of standard library code. The owner can then stop early. |
| Production data | `outcomes.csv` already records the workflow hash on every round, and `outcomes.py stats` groups by it. Rounds per ticket, stop rate and human CHANGES_REQUESTED per workflow version cost nothing. This is observational: ticket mix changes between versions. |

## Removed

- `eval/v1/`. This changes the rule in `AGENTS.md`, `CONTRIBUTING.md` and `ruff.toml` that pins it.
- `reader.py` and the `arms/` prompts for the old Codex route. The current workflow starts its reviewers through `pipeline.py`.
- The review suite: `review-*` cases, `gold.json`, `score_review` and adjudications.
- The side-by-side blind judge in `judge`. It stays until step 2 replaces it.

## Build order

Each step ends with offline fake-agent tests that pass.

1. Done. Arms: `baseline` and `workflow@<ref>`, installed into the trial HOME. `workflow@.` installs this checkout with its uncommitted edits. Removed `v1/`, `reader.py` and the review suite.
2. The verified-defect judge.
3. Private cases: `import-case`, `$EVAL_CASES`, checkpoints, the baseline cache and the spend cap.
4. A live pilot that the owner runs: 3 private cases, 1 trial each, `baseline` against `workflow@HEAD`. The README results are rewritten from it.

## Owner decisions (2026-12-13)

1. Step 1 deletes `eval/v1/` and changes the pinning rule.
2. Private cases live in `$EVAL_CASES`, default `~/.agent-eval/cases`.
3. The pilot avoids tickets whose edge cases made the review loop run long. Pick tickets that took few review rounds in real use.
