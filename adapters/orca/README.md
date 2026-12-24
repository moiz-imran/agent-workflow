# Orca adapters

Three Orca plugins and helper scripts for Orca hooks and automations.
They show one way to adapt the workflow to an orchestrator app. [`docs/hosts.md`](../../docs/hosts.md) describes the Orca route itself.

| Path | What it is |
|---|---|
| [`difftour/`](difftour/README.md) | A custom editor for the review guide that `review-gate.py guide` writes. It shows one stop per file, and saves line comments and a verdict back to the file. |
| [`workflow-guard/`](workflow-guard/) | Hooks every agent launch and enforces [`bin/roles.toml`](../../bin/roles.toml) (plus optional `roles.local.toml`). It refuses a model or effort no role allows, and the Codex Fast tier. It adds a missing model or effort, and adds `--settings bin/worker-settings.json` to Claude launches when that file exists. It runs `antigravity` launches as `agy`. It logs agent status changes. |
| [`ticket-board/`](ticket-board/) | Visual sidebar panel and full-width Ticket View custom editor (`.ticket.json`). Shows live SVG role-to-artifact flow, open `Ask` questions, decisions, round-by-round findings, slice progress, and live Orca worker status from `pipeline.py status` and `/tmp/<ticket>/`. |
| [`due.py`](due.py) | Prechecks for the automations below. It exits 0 when there is work and 1 when there is none. |
| [`pr-review-tab.py`](pr-review-tab.py) | `UserPromptSubmit` hook that renames standalone PR review chats in Orca to `PR Review #<n>`. |
| [`worker-settings.py`](worker-settings.py) | Generates gitignored `bin/worker-settings.json` to keep unused skills off for worker launches. |

## Install a plugin

Each plugin is a folder with an `orca-plugin.json`. From that folder:

```sh
orca plugin types .        # generates .orca/types, which stays out of git
orca plugin test .         # runs the *.test.ts files
orca plugin check .
orca plugin install .
```

Orca asks you to approve the plugin's fingerprint on install.
`orca plugin dev watch .` reloads a plugin while you edit it.

## Paths the plugins assume

The plugins expect this repo at `~/agent-workflow`.

- Workflow Guard appends status changes to `~/agent-workflow/agent-status.ndjson`. Change `STATUS_LOG` in `src/worker.ts` to log elsewhere.
- Workflow Guard reads `~/agent-workflow/bin/roles.toml` (and optional `roles.local.toml`) at each launch. Change the roles there, not in the plugin. It leaves alone an agent with no role. It can read and add effort only for `claude` and `codex`, so for another agent it checks the model only. Without the file it lets every launch through.
- Ticket Board runs `pipeline.py status`, `git`, `gh` and `orca`. It reads these environment variables, with the defaults shown:

| Variable | Default |
|---|---|
| `TICKET_BOARD_PIPELINE` | `~/agent-workflow/bin/pipeline.py` |
| `TICKET_BOARD_PYTHON` | `python3` |
| `TICKET_BOARD_GIT` | `git` |
| `TICKET_BOARD_GH` | `gh` |
| `TICKET_BOARD_ORCA` | `orca` |
| `TICKET_BOARD_PATH` | Homebrew, system and Orca app `bin` folders |

Orca starts plugin workers with a short `PATH`. Set the variables in the environment Orca starts from when a tool lives somewhere else.

## Automations

Each automation runs `due.py` as its precheck, so the agent starts only when there is work.
`due.py` keeps its last-run times in `~/agent-workflow/.state/`.
Create each one with `orca automations create`, or in the Orca app.

| Automation | Schedule | Precheck | What the agent does |
|---|---|---|---|
| Workflow digest | weekday mornings | `python3 -I ~/agent-workflow/adapters/orca/due.py digest` | Runs `outcomes.py stats` and reads `gate-overrides.log`. Reports new findings patterns and gate overrides. Then runs `due.py digest --mark`. |
| PR bot comments | every hour in working hours | `python3 -I ~/agent-workflow/adapters/orca/due.py pr-comments` | Runs `due.py pr-comments --list`. Reads each new bot comment or review and says which ones need a change. Posts nothing. Then runs `due.py pr-comments --mark`. |
| Human review rows | weekday evenings | `python3 -I ~/agent-workflow/adapters/orca/due.py human-rows` | Runs `due.py human-rows --list`. Adds one `human` row per event with `outcomes.py add`, with one `--change` per requested change from the PR's review comments, as the playbook's human review step describes. |

The human-rows check needs no `--mark`. The rows it adds close it.
`due.py` maps short repo names to long ones through `REPO_ALIASES` or `[repo_aliases]` in `bin/gates.local.toml`. Both are empty by default. Add entries to `bin/gates.local.toml` when `outcomes.csv` and GitHub name a repo differently.

```sh
python3 -I due.py test     # self-check
```
