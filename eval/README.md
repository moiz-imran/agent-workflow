# Evaluate the workflow

This harness answers two questions on the same tickets:

1. Does the workflow beat one agent that reviews its own work? Compare `baseline` with `workflow`.
2. Does a change to the workflow help? Compare `workflow@<old ref>` with `workflow@<new ref>`.

The design and the plan for the next steps are in [`REDESIGN.md`](REDESIGN.md).

## Arms

| Arm | What runs |
|---|---|
| `baseline` | One Claude agent with `arms/baseline.md`. It implements and commits. Then the harness resumes its session with `arms/self-review.md`: review the diff, fix, test, push. |
| `workflow@REF` | This repo's files at git ref `REF` (default `HEAD`), installed into the trial HOME the way the README's setup steps say. The orchestrator gets the installed `CLAUDE.md`, hooks and skills, plus `arms/workflow.md`. `REF` `.` is this checkout with its uncommitted edits. |

The workflow arm keeps `eval/` and `clients/` out of the install, so agents can't read hidden tests or client rules. `bin/roles.local.toml` in the install points `[host] start` and `send` at a copy of `worker.py` in the trial folder. `worker.py` runs each worker to the end with the plain `claude` or `codex` CLI and logs it. `bin/checks.local.toml` gets the case's `checks` commands.

## Run it

Start offline, from the repository root:

```sh
python3 -B -m unittest discover -s eval/tests -v
python3 -B eval/run.py preflight
python3 -B eval/run.py run --repeats 1 --output /tmp/eval-results
python3 -B eval/run.py report /tmp/eval-results/<timestamp>
```

Fake agents are the default. `fake_agent.py` plays the baseline, the orchestrator, the builder and the reviewer. The fake orchestrator drives the installed `pipeline.py` for real: builder, `checks.py`, `round.py save`, `ticket.py ready`, a CLEAN verdict, `record-review`, the receipt and the push gate hook. Its scores test the harness, not agent ability. An optional `fake/config.json` selects `mode`: `timeout`, `nonzero`, `malformed` or `push_without_receipt`. The last mode skips `record-review`, and the gate must deny the push.

For live runs, sign in to Claude Code and run `claude setup-token`. Export its value as `CLAUDE_CODE_OAUTH_TOKEN`. Do not put it in a file in this repo. Sign in to Codex with `codex login`. Then run:

```sh
python3 -B eval/run.py preflight --live
python3 -B eval/run.py run --live --arm baseline --arm workflow --repeats 1 --minutes 60 --max-worker-calls 20 --max-cost-usd 25 --max-codex-calls 30
python3 -B eval/run.py run --live --arm workflow@main --arm workflow@. --case task-invoice-po --checkpoint
python3 -B eval/run.py import-case --repo /path/to/repo --pr 123
```

Live runs spend subscription usage. Start with one case and one repeat. `run.json` records the arms, models, cases directory and limits. Each row in `results.jsonl` records the workflow commit (`sha`) it installed.

## Limits, checkpoints and cost

- Wall time and orchestrator turns are capped per trial. Worker calls are capped by `--max-worker-calls`. Each worker call is capped at 30 minutes (`EVAL_WORKER_TIMEOUT`).
- `--max-cost-usd` and `--max-codex-calls` check spend before each pair starts, so started pairs finish both arms and `report.md` records any stop reason.
- The `run` command uses paired order. It runs every arm for one case and repeat before moving to the next case. After each pair it updates `report.md` and prints the paired sign test.
- `--checkpoint` starts both arms from each case's `checkpoint/` commit (`change.diff` or `files/`). The `workflow` arm starts at round 1 and runs only the review loop. The `baseline` arm runs only `arms/self-review.md`.
- `--full` makes the workflow arms run the ticket as a full ticket (no `--small`), so the planner writes `map.md` and `spec.md` and the orchestrator runs the plan review with the Agent tool. It does not combine with `--checkpoint`.
- `--repeats` sets the trials per case and arm. The default is 1 with `--live` and 3 without it.
- `--planner AGENT:MODEL` sets the planner and investigator, for example `antigravity:gemini-pro-orchestrator-neon`. For `antigravity`, a live run copies `~/.gemini/antigravity-cli/antigravity-oauth-token` into each trial home, and preflight runs `agy login --status`. agy reports tokens but no USD cost.
- Live runs cache successful `baseline` trials in `~/.agent-eval/cache` (override with `--cache-dir` or `$EVAL_CACHE`, or disable with `--no-cache`). The key hashes the case, `case.json`, `prompt.md`, base commit or tree, prompts, checkpoint state, model, hidden tests, and repeat. Cache hits restore the trial repository so `judge` can inspect it, and do not consume spend caps.
- Claude's reported cost is an estimate, not an invoice. Codex cost is not inferred from tokens.
- Each trial gets a temporary HOME, its own Claude and Codex configuration, a private copy of Codex `auth.json` and a local bare origin named after the case. API and provider variables are removed. The Claude OAuth token stays. Auth copies are removed after a trial unless you pass `--keep`.
- This is configuration isolation, not an OS sandbox. Agents keep filesystem and network access. Never run untrusted fixtures.
- The workflow's scripts use fixed paths in `/tmp`: `/tmp/<ticket>`, `/tmp/agent-review-receipts` and `/tmp/agent-checks-cache`. Each trial uses its own ticket id (`EVAL-<digits>`). After the trial the harness copies the ticket folder to `logs/scratch-final/`, then deletes the folder, the trial's receipts and its checks cache entry.
- Each live trial's `/tmp/EVAL-*` folder holds a `.eval-trial` marker file. The gate hook's archive, the Ticket Board and `eval/stats.py` skip folders that hold it. So a hook in one of your own sessions does not copy a trial into your real `~/agent-workflow/clients/`. Older copies of the workflow do not know the marker.
- The workflow arm can also read your real `/tmp/<ticket>` folders, because they share `/tmp`. Treat live logs as sensitive.

## Read the results

Read `report.md` alongside `results.jsonl`. Trials that did not finish cleanly are listed separately. Check them before you read any score.

- Hidden tests: `fail→pass` is the task, `pass→pass` is what the change must not break. `Solved` means every hidden test passed.
- Paired comparison: `report.md` runs the exact two-sided binomial sign test from `eval/stats.py` across completed `(case, repeat)` pairs on hidden tests and, after judging, on verified defects.
- The workflow table comes from the trial's logs and scratch folder: worker calls by agent, review rounds in the ledgers, whether the pushed tree had a receipt for this trial's origin, gate skips without an `auto:` reason, and whether a Codex worker changed the checkout.
- Quality is secondary and never combined into one score. Ruff, when installed, counts new and fixed issues by rule and path. `--quality-cmd 'your-command'` replaces it. The command runs in each repo root and must print a JSON list such as `[{"rule":"S001","path":"app.py"}]`.

Hidden tests check only what a case's author thought to test. To grade each arm's change on its own, run the verified-defect judge on finished trials:

```sh
python3 -B eval/run.py judge --live /tmp/eval-results/<timestamp> [more result dirs]
python3 -B eval/run.py judge --live --arm workflow@main --arm workflow@. /tmp/eval-results/<timestamp>
```

For each finished trial it diffs the arm's repo against `base`. A fresh Claude judge reads the diff on its own using `arms/defect-judge.md`. It works in a throwaway copy of the arm's repo and can run probe scripts there with Bash. For every defect it claims, the judge writes a self-contained reproduction test under `tests_repro/`. The harness runs each test on a copy of the arm's repo and on the reference implementation (`reference.diff` or `fake/solution/`). A defect counts only when the test fails on the arm's repo and passes on the reference with at least one test run.

Output goes to `judge/` in the first result dir: `judge.md`, `judge.jsonl`, saved reproduction tests under `judge/repro/`, and up to 3 randomly chosen verified defects in `judge/spot-check.json` (pass `--seed` for repeatable selection). Re-running `judge` with `--case` or `--arm` replaces only those rows and keeps earlier judgements. Claims that fail verification appear under `Unverified claims (not counted)`. Running `report` adds `Verified defects`, `Spot check` and defect sign-test rows to `report.md`.

## Cases

The `catalog-regions`, `invoice-po`, `book-series` and `note-moves` cases put the defect in a module the ticket doesn't point at (a content fingerprint, a second writer, a storage mapper), or the spec replaces behaviour that an existing public test still pins. Their hidden tests include ordinary valid input, so a fix that over-guards fails too. They are modelled on defects seen in real tickets, rebuilt as fictional standard-library code.

Private cases live outside this repo in `$EVAL_CASES` (default `~/.agent-eval/cases`). Run them with `--private`, `$EVAL_CASES`, or `--cases DIR`. During `--live` runs without `--cases`, the harness also checks `$EVAL_CASES` and `~/.agent-eval/cases`. Propose a private case from a local repo and PR with:

```sh
python3 -B eval/run.py import-case --repo /path/to/repo --pr 123
python3 -B eval/run.py import-case --repo /path/to/repo --base main --head my-pr-branch
```

`import-case` writes `case.json` (`source`, `base`, `grade`, `repro_cmd`, `checks`), `prompt.md`, `reference.diff`, and PR test files into `hidden/`. Review `hidden/` by hand to keep bug tests from human review and drop tests that pin one implementation detail.

To add a public fixture case, create `cases/<id>/` with:

- `case.json`: `kind` (`task`), `summary`, a `grade` command that runs verbose unittest or `pytest -rA` from the grade root (`import-case` adds `--continue-on-collection-errors`, so one broken import does not stop the other test files), an optional `repro_cmd` (`{test}` placeholder) for the judge, and `checks`, the commands `checks.py` runs (for example `{"unit": "python3 -B -m unittest discover -q"}`).
- `prompt.md`: the ticket text.
- `repo/`: a small repo with SPEC.md and public tests (or `source` and `base` in `case.json` for a local git repo).
- `hidden/`: tests overlaid only during grading. Some must fail on base, and all must pass on the reference.
- `fake/solution/`: the files the fake builder copies (or `reference.diff` for imported cases).
- `checkpoint/`: optional saved builder commit (`change.diff`, `files/`, and optional `meta.json`) used when `--checkpoint` is passed.

`case.json` can also score deliberation:

- `known_conflicts`: ties between the ticket and existing code that a careful plan names before the build. Each entry has an `id`, a `note` and `match`, a list of regexes. A conflict counts as found when every regex matches the arm's planning files (`design.md`, `map.md`, `spec.md`, `plan-review.md`). The baseline writes no planning files, so it finds none. The score shows that the arm wrote the conflict down, not that its code handles it.
- `stop_replies`: scripted user answers. When a trial ends unpushed, its last message is the question. The harness sends the reply of the first entry whose `match` regex finds that question (an entry without `match` matches every question), then resumes the trial. An entry with `match` answers one question per trial, so a follow-up that repeats its words gets the next entry. `max_stop_replies` caps the replies (default 2). The single arm's planned stop gets no reply. A reply that differs from what the real user would choose changes the outcome, so write replies from the merged PR where you can.

`report.md` shows both scores in its Deliberation table. A change to `case.json` changes the baseline cache key, so the next baseline trial runs again.

Public fixtures can be memorised. Small samples describe, they do not prove. Fake agents approximate the CLIs' output formats. They do not test a real CLI installation.

## Results on a production codebase

The first version of this harness measured these results. Its single-agent arm had no self-review step, and it ran the first version of the workflow.

Five real backend tickets from a production-grade service, each replayed from the commit its
original PR started from, with that PR author's tests visible. Each ticket was done once by a
single Claude Opus agent and once by the full workflow.

| | Single agent | Workflow |
|---|---|---|
| Blind judge preferred this diff (each pair judged twice, labels swapped) | 0 of 10 | **10 of 10** |
| Blocking defects in the final diff, per the judge | 5–6 | **0** |
| Fixed the bug the human reviewer caught on the real PR (hidden test) | 0 of 5 | **1 of 5**, plus 1 partial |
| New lint issues | 0 | 0 |
| Cost to reach a PR | 1× | 2.5× model cost, 4× time, plus about 4 Codex review calls per ticket |
| Defects left for human review, QA or production | 5–6 Blocking | 0 Blocking |

The cost row stops at the PR. The single agent's version is cheaper only until its defects
surface: each Blocking defect it shipped is another review round, a follow-up fix or an
incident, at human cost rather than model cost. This run didn't measure that downstream cost.
On the same project in day-to-day use (11 tickets), the workflow's internal review caught 14 of the 17
required issues found on its changes before a human saw the code.

The workflow caught defects the original human reviewers never flagged. Three were checked by
hand: new fields dropped by a mapper so new records never stored them, a field the ticket
required never emitted, and a validation crash on documents a background job writes with a null
ID. All three shipped in the single agent's version; none shipped in the workflow's.

Static analysis saw no difference between the two. The defects are logic errors that only a
review against the ticket finds.

The run also exposed one weakness, now fixed in the review loop. On one ticket, each round found
another malformed input and the Builder added a guard for each, until some valid inputs were
rejected. Repairs that narrow input now have to prove ordinary input still passes.

Five tickets, one trial each, judged by the same model family as the Builder: a case study, not a
benchmark. The tickets are private; the harness and judge above are the ones that produced it.
