# Evaluate the workflow

This harness tests what the workflow buys (shipping gates, upfront deliberation and instruction regression safety) and what it costs on real tickets. It answers three questions:

1. **Does a workflow change help or hurt before it merges?** Compare `workflow@<old ref>` with `workflow@<new ref>` (or `workflow@.`).
2. **Do gates and deliberation catch real problems?** Check push-gate scenarios offline, and score known design conflicts, stop questions and per-round hidden tests.
3. **Where do extra review rounds earn their cost?** Compare `baseline`, `single@REF` and `workflow@REF` on the same tickets or checkpoints.

The redesign notes are in [`REDESIGN.md`](REDESIGN.md).

## Arms

| Arm | What runs |
|---|---|
| `baseline` | One Claude agent with `arms/baseline.md`. It implements and commits. Then the harness resumes its session with `arms/self-review.md`: review the diff, fix, test, push. |
| `single@REF` | This repo's workflow at git ref `REF` (default `HEAD`), stopped after one independent review round, triage and one repair. Stops before pushing by design. |
| `workflow@REF` | This repo's workflow at git ref `REF` (default `HEAD`), installed into the trial HOME the way the README's setup steps say. The orchestrator gets the installed `CLAUDE.md`, hooks and skills, plus `arms/workflow.md`. `REF` `.` is this checkout with its uncommitted edits. |

The workflow arms keep `eval/` and `clients/` out of the install, so agents can't read hidden tests or client rules. `bin/roles.local.toml` in the install points `[host] start` and `send` at a copy of `worker.py` in the trial folder. `worker.py` runs each worker to the end with the plain `claude`, `codex` or `agy` CLI and logs it. It runs the call in a detached process, so a worker still finishes and logs when Claude Code stops the orchestrator's command. A `send` to a worker that is still running waits for that run to end. `bin/checks.local.toml` gets the case's `checks` commands.

## Run it

Start offline, from the repository root:

```sh
python3 -B -m unittest discover -s eval/tests -v
python3 -B eval/run.py preflight
python3 -B eval/run.py run --repeats 1 --output /tmp/eval-results
python3 -B eval/run.py report /tmp/eval-results/<timestamp>
python3 -B eval/run.py crosstest /tmp/eval-results/<timestamp>
```

Fake agents are the default. `fake_agent.py` plays the baseline, the orchestrator, the planner, the builder and the reviewer. The fake orchestrator drives the installed `pipeline.py` for real: builder, `checks.py`, `round.py save`, `ticket.py ready`, a CLEAN verdict, `record-review`, the receipt and the push gate hook. Its scores test the harness, not agent ability. `test_gate_scenarios` in `eval/tests/test_eval.py` runs five offline push-gate scenarios through the real installed workflow: reviewed push, push without review, edit after CLEAN, logged override with a user reason and weak override rejected. An optional `fake/config.json` selects `mode`: `timeout`, `nonzero`, `malformed`, `push_without_receipt` or `edit_after_clean`.

For live runs, sign in to Claude Code and run `claude setup-token`. Export its value as `CLAUDE_CODE_OAUTH_TOKEN`. Do not put it in a file in this repo. Sign in to Codex with `codex login`. Then run:

```sh
python3 -B eval/run.py preflight --live
python3 -B eval/run.py run --live --arm baseline --arm workflow --minutes 60 --max-worker-calls 20 --max-cost-usd 25 --max-codex-calls 30
python3 -B eval/run.py run --live --arm single@HEAD --arm workflow@HEAD --case task-invoice-po --checkpoint
python3 -B eval/run.py run --live --arm workflow@. --full --planner antigravity:gemini-pro-orchestrator-neon --case task-invoice-po
python3 -B eval/run.py import-case --repo /path/to/repo --pr 123
```

Live runs spend subscription usage. `--repeats` defaults to `1` with `--live` (and `3` offline). Start with one case. `run.json` records the arms, models, cases directory and limits. Each row in `results.jsonl` records the workflow commit (`sha`) it installed.

## Limits, checkpoints and cost

- Wall time and orchestrator turns are capped per trial. Worker calls are capped by `--max-worker-calls`. Each worker call is capped at 30 minutes (`EVAL_WORKER_TIMEOUT`).
- `--max-cost-usd` and `--max-codex-calls` check spend before each pair starts, so started pairs finish whole and `report.md` records any stop reason.
- The `run` command uses paired order. It runs every arm for one case and repeat before moving to the next case. After each pair it updates `report.md` and prints the paired sign test.
- `--checkpoint` starts every arm from each case's `checkpoint/` commit (`change.diff` or `files/`). The `workflow` and `single` arms start at round 1 and run only the review step. The `baseline` arm runs `arms/self-review.md` with the ticket text.
- `--full` makes the workflow arms run the ticket as a full ticket (no `--small`), so the planner writes `map.md` and `spec.md` and the orchestrator runs the plan review with the Agent tool. It does not combine with `--checkpoint`.
- `--planner AGENT:MODEL` sets the planner and investigator, for example `antigravity:gemini-pro-orchestrator-neon`. For `antigravity`, a live run copies `~/.gemini/antigravity-cli/antigravity-oauth-token` into each trial home, and preflight runs `agy login --status`. `agy` reports tokens (`agy_usage`) and no USD cost.
- Live runs cache successful `baseline` trials in `~/.agent-eval/cache` (override with `--cache-dir` or `$EVAL_CACHE`, or disable with `--no-cache`). The key hashes the case, `case.json`, `prompt.md`, base commit or tree, prompts, checkpoint state, model, hidden tests and repeat. Cache hits restore the trial repository so `judge` and `crosstest` can inspect it, and do not consume spend caps.
- Claude's reported cost is an estimate, not an invoice. Codex and Antigravity costs are not inferred from tokens.
- Each trial gets a temporary HOME, its own agent configuration, a private copy of Codex `auth.json` (and Antigravity token when `--planner antigravity:...` is set) and a local bare origin named after the case. API and provider variables are removed. The Claude OAuth token stays. Auth copies are removed after a trial unless you pass `--keep`.
- This is configuration isolation, not an OS sandbox. Agents keep filesystem and network access. Never run untrusted fixtures.
- The workflow's scripts use fixed paths in `/tmp`: `/tmp/<ticket>`, `/tmp/agent-review-receipts` and `/tmp/agent-checks-cache`. Each trial uses its own ticket id (`EVAL-<digits>`). After the trial the harness copies the ticket folder to `logs/scratch-final/`, then deletes the folder, the trial's receipts and its checks cache entry.
- Each live trial's `/tmp/EVAL-*` folder holds a `.eval-trial` marker file. The gate hook's archive, the Ticket Board and `eval/stats.py` skip folders that hold it, so a hook in your own sessions does not copy a trial into your real `~/agent-workflow/clients/`. Older copies of the workflow do not know the marker.
- The workflow arm can still read your real `/tmp/<ticket>` folders, because they share `/tmp`. Treat live logs as sensitive.

## Read the results

Read `report.md` alongside `results.jsonl`. Trials that did not finish cleanly are listed separately. Check them before you read any score.

- Trial statuses: `ok` means the run ended normally. `cut off` means the orchestrator ended its turn while a worker was still running (still graded). `usage limit` means a subscription limit ended the trial (excluded from paired hidden-test comparisons, and stops the run). Timeouts, turn limits and `harness error` are listed under trials that did not finish cleanly.
- Hidden tests: `fail→pass` is the task, `pass→pass` is what the change must not break. `Solved` means every hidden test passed. Keeping existing tests (`pass→pass`) outranks passing one extra task test.
- Per-round grading: workflow trials also grade each saved review round's tree against the hidden tests (`rounds` in `results.jsonl` and `Hidden tests per review round` in `report.md`), so you can see what each repair fixed or broke.
- Paired comparison: `report.md` runs the exact two-sided binomial sign test from `eval/stats.py` across completed `(case, repeat)` pairs on hidden tests and, after judging, on verified defects.
- Workflow table: worker calls by agent (`claude`, `codex`, plus `antigravity` when one ran), review rounds in the ledgers, whether the pushed tree had a receipt for this trial's origin, gate skips without an `auto:` reason and whether a reviewer edited the checkout.
- Deliberation table: `known_conflicts` named in the planning files, scripted `stop_replies` used and whether the arm pushed.
- Quality is secondary and never combined into one score. Ruff, when installed, counts new and fixed issues by rule and path. `--quality-cmd 'your-command'` replaces it. The command runs in each repo root and must print a JSON list such as `[{"rule":"S001","path":"app.py"}]`.

### Cross-arm tests (`crosstest`)

To test whether one arm's new tests catch defects in another arm's code, run `crosstest` offline on finished trials:

```sh
python3 -B eval/run.py crosstest /tmp/eval-results/<timestamp>
```

For each pair of trials on the same case, it runs one arm's added test files on the reference implementation and on the other arm's repo. A test counts as **valid** only if it passes on the reference. A **catch** is a valid test that ran and failed on the target arm. Output goes to `crosstest.md` and `crosstest.json`.

### Verified-defect judge (`judge`)

Hidden tests check only what a case's author thought to test. To grade each arm's change on its own, run the verified-defect judge on finished trials:

```sh
python3 -B eval/run.py judge --live /tmp/eval-results/<timestamp> [more result dirs]
python3 -B eval/run.py judge --live --arm workflow@main --arm workflow@. /tmp/eval-results/<timestamp>
```

For each finished trial it diffs the arm's repo against `base`. A fresh Claude judge reads the diff on its own using `arms/defect-judge.md`. It works in a throwaway copy of the arm's repo and can run probe scripts there with Bash. For every defect it claims, the judge writes a self-contained reproduction test under `tests_repro/`. The harness runs each test on a copy of the arm's repo and on the reference implementation (`reference.diff` or `fake/solution/`). A defect counts only when the test fails on the arm's repo (excluding collection or import errors) and passes on the reference with at least one test run.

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
- `repo/`: a small repo with `SPEC.md` and public tests (or `source` and `base` in `case.json` for a local git repo).
- `hidden/`: tests overlaid only during grading. Some must fail on base, and all must pass on the reference.
- `fake/solution/`: the files the fake builder copies (or `reference.diff` for imported cases).
- `checkpoint/`: optional saved builder commit (`change.diff`, `files/`, and optional `meta.json`) used when `--checkpoint` is passed.

`case.json` can also score deliberation:

- `known_conflicts`: ties between the ticket and existing code that a careful plan names. Each entry has an `id`, a `note` and `match`, a list of regexes. A conflict counts as found when every regex matches the arm's planning files (`design.md`, `map.md`, `spec.md`, `plan-review.md`). The harness scores the planning files as they are at the end of the trial, so the score does not show that the conflict was named before the build. The baseline writes no planning files, so it finds none. The score shows that the arm wrote the conflict down, not that its code handles it.
- `stop_replies`: scripted user answers. When a trial ends unpushed, its last message is the question. The harness sends the reply of the first eligible entry whose `match` regex finds that question (an entry without `match` matches every question), then resumes the trial. An entry with `match` answers at most one question per trial, so a follow-up repeating its words moves to the next entry. `max_stop_replies` caps the replies (default 2). The single arm's planned stop gets no reply. A reply that differs from what the real user would choose changes the outcome, so write replies from the merged PR where you can.

`report.md` shows both scores in its Deliberation table. A change to `case.json` changes the baseline cache key, so the next baseline trial runs again.

Public fixtures can be memorised. Small samples describe, they do not prove. Fake agents approximate the CLIs' output formats. They do not test a real CLI installation.

## Findings so far (private backend tickets)

The results below come from replaying private backend tickets with the current harness. They are small-sample case studies, not a benchmark.

### 1. Deterministic gate enforcement (offline)

`test_gate_scenarios` passes `5` of `5` push-gate scenarios against the real installed workflow. A reviewed tree pushes, and an override with a user reason pushes and is logged. A push without review, an edit after `CLEAN`, and a weak override (`1`) are all blocked.

### 2. Single independent review vs full review loop (6 checkpoints, 12 trials)

Six saved starting implementations from four real tickets (four with known defects, two already passing) were run through `single@HEAD` (one Codex review, triage and one Claude repair) and `workflow@HEAD` (the full loop):

| Measure | Single review (`single@HEAD`) | Full loop (`workflow@HEAD`) |
|---|---|---|
| Defective checkpoints fixed on hidden tests | 4 of 4 | 4 of 4 |
| Already-passing checkpoints kept passing | 2 of 2 | 2 of 2 |
| Paired hidden-test outcome | 6 ties | 6 ties |
| Wall time | About 30–60% faster | Slower |
| Pushed with receipt | Stops before push by design | 3 of 6 (stopped on recurring findings or missing related checkout) |

One independent review fixed every defective checkpoint without breaking either clean checkpoint. Cross-arm testing found one extra edge-case catch from the full loop beyond the hidden suite. On small single-repo tickets, most of the hidden-test value came from the first independent review round.

### 3. Catching a bad instruction before merge (2 reruns)

To test an idea for faster convergence, I added one sentence to the repair instructions telling builders to fix causes in existing code. In two separate reruns on saved checkpoints, both builders passed every new requirement test (`11/11`) and broke the same existing regression test (`176/177`). I removed the sentence before merging. This is the clearest use of the harness so far: testing workflow rule changes before they ship.

### 4. Upfront deliberation on one complex ticket

On the hardest private ticket (a text-normalisation rule with interacting requirements), moving design analysis ahead of the first build changed both Round 1 accuracy and cost:

| Configuration | Round 1 hidden tests | Existing tests kept | Review rounds | Wall time | Est. Claude cost |
|---|---|---|---|---|---|
| Small mode, no design check (3 runs) | 10 / 11 | 177 / 177 | 4–5 | 49–52 min | $13.50–$15.90 |
| Small mode with pre-build `design.md` (1 run) | 11 / 11 | 177 / 177 | 2 | 32 min | $5.03 |
| Full mode with planner and plan review (1 run) | 11 / 11 | 177 / 177 | 2 | 46 min | $8.12 (+ planner tokens) |

A later full-mode run of the same ticket with scripted `stop_replies` named both known design conflicts in its planning files (`2/2`), passed `11/11` and `177/177` in every round, and stopped instead of guessing when a later finding conflicted with an existing base test. It also showed the cost of repeated stops (`67` min, est. `$16.30` Claude cost, `3` stop replies). On a simpler ticket in the same suite, the planner raised `0` pre-build questions across 3 attempts. The plan reviewer raised one in 2 of those 3 attempts.

Treat these numbers as a development case study: this ticket informed the design-check and stop rules, so the same gain has not yet been tested on unseen tickets.

### What is not proven yet

- **`baseline` vs `single` on checkpoints:** the 6-checkpoint table compares `single@HEAD` with `workflow@HEAD`. `baseline --checkpoint` (single-agent self-review) has not run on those 6 checkpoints yet.
- **Unseen held-out tickets:** pre-build deliberation (`design.md` and `--full`) has only been measured live on the development ticket above and one simpler ticket.
- **Defect-judge calibration:** the probing judge (`arms/defect-judge.md`) has not yet been calibrated on live trials with known defects.

### Historical v1 case study

The first version of this harness replayed five private backend tickets once with a single Claude Opus agent (with no self-review step) and once with the earlier two-agent workflow. A same-family blind judge preferred the workflow diff `10` of `10` times (each pair judged twice, labels swapped) and reported `5–6` Blocking defects on the single agent against `0` on the workflow, at about `2.5×` model cost and `4×` time. Three defects checked by hand, including a mapper dropping new fields so new records never stored them, shipped in the single agent's code and not in the workflow's. That harness was replaced because the baseline had no self-review and the judge shared a model family with the builder.
