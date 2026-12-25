# Building block view

## Level 1: the parts of ratified

```mermaid
flowchart TB
  subgraph instr[Instruction layer]
    tpl["templates/CLAUDE.md and AGENTS.md"]
    play[ticket-workflow.md and delegation.md]
    skills["skills/: review-loop, be-review, fe-review, review-rubric"]
    std["standards/ and clients/"]
  end
  subgraph cfg[Configuration]
    roles[roles.toml]
    gates[gates.toml]
    checkscfg[checks.toml]
    host["adapters/&lt;host&gt;/host.toml"]
  end
  subgraph pipe[Pipeline scripts]
    pipeline[pipeline.py]
    ticket[ticket.py]
    round[round.py]
    checks[checks.py]
    outcomes[outcomes.py]
  end
  gate[review-gate.py]
  helpers["Investigation helpers: fieldrefs, raises, corpus-diff, probe, usage"]
  cli["cli/ installer and demo"]
  eval["eval/ harness"]
  pipeline --> ticket
  pipeline --> outcomes
  pipeline --> gate
  gate --> ticket
  gate --> round
  ticket --> round
  roles --> pipeline
  host --> pipeline
  gates --> gate
  checkscfg --> checks
  cli -. installs .-> instr
  cli -. installs .-> pipe
  eval -. runs .-> pipe
```

| Block | Responsibility | Code |
|---|---|---|
| Instruction layer | Tells each agent its role. The templates go into each agent's instructions file. The playbook and delegation rules hold the roles, scratch files, review cycle and shipping. The skills hold the review cycle and the rubrics. | ratified:templates/CLAUDE.md:6-12, ratified:templates/AGENTS.md:7-17, ratified:ticket-workflow.md:7-33, ratified:skills/review-loop/SKILL.md:27-56 |
| Configuration | Says which agent takes each role, which repos are gated, which checks each repo runs and how the host starts workers. | ratified:bin/roles.toml:16-38, ratified:bin/gates.toml:5-16, ratified:bin/checks.toml:11-20, ratified:adapters/orca/host.toml:8-15 |
| `pipeline.py` | The ticket pipeline as code: decides the next phase, writes its brief, prints the start command, records review verdicts, advances slices and reports status for the board. | ratified:bin/pipeline.py:2-24 |
| `ticket.py` | The orchestrator's read of a ticket from its scratch folder: `status`, the `ready` gate before a review and `recurring` findings. | ratified:bin/ticket.py:2-23 |
| `round.py` | Saves each review round as a tree hash, the baseline diff and the repair diff, and flags integrity concerns such as added test skips. | ratified:bin/round.py:2-17 |
| `checks.py` | Runs a repo's lint, type check and selected unit tests, compares failures with the base commit and writes the checks receipt. | ratified:bin/checks.py:2-15 |
| `outcomes.py` | Appends one validated row per review round or human review, and reports across tickets. | ratified:bin/outcomes.py:2-18 |
| `review-gate.py` | The PreToolUse hook (push, full-pytest and review-brief gates) plus the `receipt`, `archive` and `guide` commands. | ratified:bin/review-gate.py:2-29 |
| Investigation helpers | Tools the planner and builder run: writers and readers of a stored field, failure modes of an external call, before and after runs over fixed inputs, rubric probes on past snapshots and token use per ticket. | ratified:bin/fieldrefs.py:2-11, ratified:bin/raises.py:2-10, ratified:bin/corpus-diff.py:2-11, ratified:bin/probe.py:2-12, ratified:bin/usage.py:2-5 |
| Host adapters | One folder per host app. `host.toml` holds the start and send templates and the install steps. Orca also gets automation prechecks and hook scripts. | ratified:adapters/orca/README.md:6-11, ratified:adapters/t3/host.toml:1-10 |
| `cli/` | The `ratified` npm command: `init`, `update`, `doctor` and `demo`. | ratified:cli/index.mjs:436-446 |
| `eval/` | The evaluation harness: arms, cases, a fake agent for offline runs and a worker host for live runs. | ratified:eval/README.md:11-19 |
| Static pages | The talk deck and the workflow diagram, served by GitHub Pages. | ratified:AGENTS.md:28-29 |

## Level 2: the pipeline scripts

### pipeline.py

| Command | What it does | Code |
|---|---|---|
| `init` | Writes `pipeline.json`: base, repos, related repos and whether the ticket is small. | ratified:bin/pipeline.py:934-941 |
| `next` | Runs `plan`, checks the role's model on Orca, writes the brief and prints the host command plus the follow-up `set` or `record-review` line. Exit 0 means run, 2 means stop, 3 means done. | ratified:bin/pipeline.py:962-990 |
| `set` | Records a builder's worker id, the slice plan or the last task id. | ratified:bin/pipeline.py:943-961 |
| `record-review` | Validates the verdict under a file lock and records it. See [the review round](../06-runtime-view/review-round.md). | `ratified:bin/pipeline.py record_review` |
| `advance-slice` | Moves a sliced repo to its next slice after the current one is CLEAN and committed. | `ratified:bin/pipeline.py advance_slice` |
| `status` | Prints every open ticket's phase as JSON for the Ticket Board. | `ratified:bin/pipeline.py board` |
| `check-models` | Checks every role's model and effort against Orca's catalog. | `ratified:bin/pipeline.py check_models` |

`plan` is the heart of the pipeline. It reads only files, in a fixed order, and returns the first thing that is missing. [Next phase](../06-runtime-view/next-phase.md) walks through it.

### review-gate.py

| Part | What it does | Code |
|---|---|---|
| Command parsing | Splits a shell line into simple commands and follows `cd`, `git -C` and leading `VAR=value`. | `ratified:bin/review-gate.py commands`, `ratified:bin/review-gate.py gated_operations` |
| Push gate | Allows a push when each pushed tree has a CLEAN receipt, or already passed review in another form. | `ratified:bin/review-gate.py problem` |
| Already reviewed | Accepts a rebase or port with the same change, an ancestor of a reviewed branch tip, or a trivial delta from a reviewed tree. | `ratified:bin/review-gate.py already_reviewed` |
| Test gate | Blocks a pytest call that names no test file in a gated repo. | `ratified:bin/review-gate.py pytest_problem` |
| Brief gate | Blocks a review brief unless `ticket.py ready` passes for every `Checkout:` line. | `ratified:bin/review-gate.py dispatch_problem` |
| Role guard for T3 | Enforces `roles.toml` models and efforts on `t3 thread start`. | `ratified:bin/review-gate.py t3_role_problem` |
| `receipt` | Writes the CLEAN receipt after it checks the ledger and outcomes. | `ratified:bin/review-gate.py receipt` |
| `archive` | Copies ticket folders into `~/.ratified/clients/<owner>/tickets/` and rebuilds the outcomes files. | `ratified:bin/review-gate.py archive` |
| `guide` | Renders `review.html`, `pr.md` and the Diff Tour file, and keeps an evidence copy. | `ratified:bin/review-gate.py guide` |

The HTML of the review page is embedded in the script (ratified:bin/review-gate.py:832). That keeps the install to plain files but makes this the largest file in the repo ([RISK-10](../11-risks-and-technical-debt/index.md)).

## The scratch folder

All ticket state is files in `/tmp/<ticket>/`. The table lists the files the scripts write or gate on.

| File | Written by | Read by |
|---|---|---|
| `pipeline.json` | `pipeline.py init`, `set`, `advance-slice`; `plan` adds every `Ask` it sees | `pipeline.py` |
| `ticket.md` | The orchestrator, with the ticket text as given | Every brief; `plan` stops without it (ratified:bin/pipeline.py:382-383) |
| `map.md`, `map-fieldrefs.md`, `spec.md` | The planner | Builders, the plan review, `ticket.py ready` (unmarked rows) |
| `plan-review.md` | A fresh subagent of the orchestrator | `plan`, `ticket.py ready` |
| `design.md` | The orchestrator, for a small ticket | `plan` (ratified:bin/pipeline.py:408-412) |
| `decisions.md` | The orchestrator | `plan` (Ask answers, `Resolved`, `Repeat`), `ticket.py` (round cap, real run), `guide` |
| `checks/<repo>-result.json` | `checks.py` | `round.py save`, `ticket.py` |
| `<repo>-round-<n>.tree`, `<repo>-baseline.diff`, `<repo>-round-<n>.diff`, `<repo>-integrity.md` | `round.py save` | `pipeline.py`, `ticket.py`, reviewers |
| `<repo>-failure-modes.md`, `real-run.md` | The builder | `ticket.py ready` |
| `briefs/*.md`, `<repo>-round-<n>-expected.json` | `pipeline.py next` | Workers; `record-review` checks the verdict against the expected identity |
| `<repo>-round-<n>-verdict.json`, `review-guide.json` | The reviewer | `record-review`, `guide` |
| `<repo>-round-<n>-triage.json` | `record-review --triage` | `record-review` on a retry |
| `<repo>-review-ledger.md` | `record-review` | `ticket.py`, `receipt`, reviewers |
| `outcomes.csv`, `human-changes.csv` | `outcomes.py add` | `round.py save`, `receipt`, `pipeline.py`, `outcomes.py stats` |
| `review.html`, `pr.md` | `review-gate.py guide` | The owner and the PR |

Outside the ticket folder:

| Path | Holds | Code |
|---|---|---|
| `/tmp/agent-review-receipts/<tree>` | One CLEAN receipt per tree: ticket, origin, scope, change hash and time | ratified:bin/review-gate.py:594-596 |
| `/tmp/agent-checks-cache/` | Base-commit check results, per repo and commit | ratified:bin/checks.py:256-271 |
| `~/.ratified/gate-overrides.log` | Every approved skip and every `auto:` pass | ratified:bin/review-gate.py:625-627 |
| `~/.ratified/clients/<owner>/` | Archived tickets, evidence per reviewed snapshot and per-client outcomes | ratified:bin/review-gate.py:491-506, ratified:bin/review-gate.py:798-804 |
| `~/.ratified/.install.json` | The installed version and the hash of every file the installer wrote | ratified:cli/index.mjs:31, ratified:cli/index.mjs:346-351 |
