# AGENTS.md: working on the ratified repo itself

This file is for agents that change this repository. It is not part of the workflow that users install. The installable instruction files are `templates/AGENTS.md` and `templates/CLAUDE.md`.

## What this is

A published playbook for ticket work across Claude and Codex: an orchestrator, Claude builders, fresh Codex reviewers, and scripts that act as gates. Other people copy it. It holds Markdown docs, agent skills, templates, standard-library Python scripts, an npm installer, an evaluation harness and two static web pages.

## Layout

| Path | What it is |
|---|---|
| `README.md` | Public overview, setup steps and the gate limits. |
| `ticket-workflow.md` | The playbook: roles, scratch files, review cycle, repairs, shipping. |
| `delegation.md` | The delegation rules every orchestrator reads before it starts a worker. |
| `templates/` | Files users copy into their own setup: `CLAUDE.md`, `AGENTS.md`, hook snippets, scratch-file templates. |
| `skills/` | Installable skills: `review-loop`, `be-review`, `fe-review`, `review-rubric`. |
| `standards/` | Baseline backend and frontend standards used by the review skills. |
| `clients/example/review.md` | Example client add-on. Real client folders are git-ignored. |
| `bin/` | The scripts (`review-gate.py`, `checks.py`, `round.py`, `ticket.py`, `outcomes.py`, `fieldrefs.py`, `raises.py`, `corpus-diff.py`) and their config (`gates.toml`, `checks.toml`). |
| `bin/test_tools.py`, `bin/test_fieldrefs.py`, `bin/test_pipeline.py` | Self-check scripts for `bin/`. `TESTING.md` maps every check to what it covers. |
| `cli/` | The `ratified` npm command (`index.mjs`: `init`, `update`, `doctor`, `demo`), the demo (`demo.mjs`, with its scripted agents), its tests (`test.mjs`) and the demo recording (`demo.tape`, `record-demo.sh`). `package.json` `files` lists what the package ships. |
| `docs/` | `scratch-files.md` (scratch file formats), `hosts.md` (Claude Code, T3 Code, Orca) and `why-this-design.md` (the design lined up with Anthropic's multi-agent guide). |
| `adapters/` | One folder per host. `pipeline.py` reads each one's `host.toml`. `orca/` also holds scripts for Orca hooks and automations. |
| `examples/document-followers/` | One ticket worked end to end. The scripts wrote the ledger, `outcomes.csv`, `app-baseline.diff` and `pr.md`; the rest is written by hand. |
| `eval/` | Evaluation harness (`run.py`, `worker.py`, `stats.py`, `fake_agent.py`), its tests in `eval/tests/`, and its cases in `eval/cases/`. |
| `eval/cases/*/repo/`, `fake/`, `hidden/` | Fixture code for eval cases. It contains planted bugs on purpose. |
| `deck/` | Static talk slides (`index.html`, `app.js`, `style.css`), served by GitHub Pages. |
| `stack/` | Static diagram page and `stack.gif`, served by GitHub Pages. |

## Commands

There is no install or build step. The Python code uses only the standard library and needs Python 3.11 or newer (`tomllib`). The installer in `cli/` uses only Node's built-in modules and needs Node 20 or newer. Run every command from the repository root.

| Purpose | Command |
|---|---|
| Self-check `checks.py`, `round.py`, `outcomes.py`, `corpus-diff.py`, `raises.py`, `ticket.py` and the hooks | `python3 -I bin/test_tools.py` (prints `ok`) |
| Self-check `fieldrefs.py` | `python3 -I bin/test_fieldrefs.py` (prints `ok`) |
| Self-check the gate hook | `python3 -I bin/review-gate.py test` (prints `ok`) |
| Self-check `pipeline.py` | `python3 -I bin/test_pipeline.py` (prints `ok`) |
| Self-check `probe.py` | `python3 -I bin/probe.py test` (prints `probe.py: ok`) |
| Self-check the Orca `due.py` adapter | `python3 -I adapters/orca/due.py test` (prints `ok`) |
| Lint (ruff 0.17.6, rules in `ruff.toml`) | `ruff check .` (prints `All checks passed!`) |
| Installer tests (packs the package, runs it in temporary home folders) | `npm test` (ends with `fail 0`) |
| Eval harness tests (offline, fake agents, about 90 s) | `python3 -B -m unittest discover -s eval/tests` |
| Eval preflight (offline) | `python3 -B eval/run.py preflight` |

Live eval commands (`preflight --live`, `run --live`, `judge --live`) need Claude Code and Codex sign-in and spend subscription usage. Do not run them unless the owner asks. See `eval/README.md`.

Install the linter with `pip install ruff==0.17.6`. The version must match `required-version` in `ruff.toml`. There is no type check or formatter configuration. CI (`.github/workflows/ci.yml`) runs the lint and every offline command above.

## Conventions

- Python scripts are single files in `bin/` with a `#!/usr/bin/env python3` line and a module docstring that shows usage. They take subcommands through `argparse` or `sys.argv`.
- Standard library only, in Python and in Node. Do not add third-party dependencies or a requirements file.
- Scripts are run as `python3 -I <script>`. Eval scripts are run as `python3 -B`.
- Tests for `bin/` are plain scripts with `assert` that print `ok`. `review-gate.py` keeps its own checks under its `test` subcommand. Eval tests use `unittest` in `eval/tests/`.
- A comment that starts with `shortcut:` records a known limit of a shortcut.
- Docs are plain technical English Markdown. Tables for maps, numbered lists for steps.
- Commit messages use Conventional Commits with an optional scope, for example `feat(eval): ...`, `fix: ...`, `docs: ...`. The body explains why in short lines or bullets.

## Rules

- `templates/`, `skills/`, `standards/`, `ticket-workflow.md`, `delegation.md` and `docs/` are the product. Change them only when the task is about the workflow itself. Do not confuse `templates/AGENTS.md` or `templates/CLAUDE.md` with this file.
- Do not "fix" the code under `eval/cases/`. The bugs there are planted, and `fake/` and `hidden/` depend on them.
- Do not change the `?v=` cache-busting numbers in `deck/index.html` unless you change `deck/app.js` or `deck/style.css`.
- Keep private data out. Never commit ticket folders, evidence archives, `outcomes.csv`, real client names or anything the `.gitignore` excludes.
- Keep `bin/gates.toml` and `bin/checks.toml` as generic examples (`your-org`, `billing-service`). Do not put real repos or origins in them.
- Some scripts read or write `~/.ratified` (`review-gate.py` `ROOT`, `outcomes.py` `COMBINED`). That path may point to a different checkout. Do not run `review-gate.py archive` or `outcomes.py` against it unless the owner asks.
- Never run `cli/index.mjs init` or `update` against your real home folder to test it. Set `HOME` to a temporary folder, as `cli/test.mjs` does.
- release-please owns the version in `package.json`, `.release-please-manifest.json` and `CHANGELOG.md`. Do not change them by hand.
- The owner commits, pushes and publishes. Do not push, open PRs or change GitHub Pages unless asked.

## Verify a change

Run these from the repository root. Each must succeed:

1. `python3 -I bin/test_tools.py` prints `ok`.
2. `python3 -I bin/test_fieldrefs.py` prints `ok`.
3. `python3 -I bin/review-gate.py test` prints `ok`.
4. `ruff check .` passes.
5. If you changed `eval/`: `python3 -B -m unittest discover -s eval/tests` ends with `OK`, and `python3 -B eval/run.py preflight` exits 0.
6. If you changed `cli/`, `package.json` or a file the package ships: `npm test` passes.
7. If you changed a doc: check that every path and command it names exists in this checkout.
8. `git status --short` shows only the files you meant to change.

## More docs

- `README.md`: overview, setup and gate limits.
- `TESTING.md`: what each check covers, how tests are isolated, and how to add one.
- `ticket-workflow.md`: the playbook.
- `delegation.md`: the delegation rules.
- `docs/scratch-files.md`, `docs/hosts.md`, `docs/why-this-design.md`.
- `eval/README.md`: how to run and read the evaluation.
- `examples/document-followers/README.md`: a worked ticket.
