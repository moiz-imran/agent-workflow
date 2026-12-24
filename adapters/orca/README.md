# Orca adapters

The Orca manifest and helper scripts for Orca hooks and automations.
They show one way to adapt the workflow to an orchestrator app. [`docs/hosts.md`](../../docs/hosts.md) describes the Orca route itself.

| Path | What it is |
|---|---|
| [`host.toml`](host.toml) | The command lines `pipeline.py` prints for Orca, and the install steps `npx ratified` prints. |
| [`due.py`](due.py) | Prechecks for the automations below. It exits 0 when there is work and 1 when there is none. |
| [`pr-review-tab.py`](pr-review-tab.py) | `UserPromptSubmit` hook that renames standalone PR review chats in Orca to `PR Review #<n>`. |
| [`worker-settings.py`](worker-settings.py) | Generates gitignored `bin/worker-settings.json` to keep unused skills off for worker launches. |

## Plugins

Three Orca plugins live in their own repo, [`ratified-orca-plugins`](https://github.com/moiz-imran/ratified-orca-plugins): Workflow Guard, Ticket Board and Diff Tour.
Its README has the install steps, the paths they assume and their environment variables.

They read files this repo writes, so a change to one of these formats needs a matching plugin change:

- Workflow Guard reads `bin/roles.toml`, `bin/roles.local.toml` and `bin/worker-settings.json`.
- Ticket Board reads the JSON from `pipeline.py status` and the files in `/tmp/<ticket>/`.
- Diff Tour reads and writes the `.difftour.json` file from `review-gate.py guide`.

## Automations

Each automation runs `due.py` as its precheck, so the agent starts only when there is work.
`due.py` keeps its last-run times in `~/.ratified/.state/`.
Create each one with `orca automations create`, or in the Orca app.

| Automation | Schedule | Precheck | What the agent does |
|---|---|---|---|
| Workflow digest | weekday mornings | `python3 -I ~/.ratified/adapters/orca/due.py digest` | Runs `outcomes.py stats` and reads `gate-overrides.log`. Reports new findings patterns and gate overrides. Then runs `due.py digest --mark`. |
| PR bot comments | every hour in working hours | `python3 -I ~/.ratified/adapters/orca/due.py pr-comments` | Runs `due.py pr-comments --list`. Reads each new bot comment or review and says which ones need a change. Posts nothing. Then runs `due.py pr-comments --mark`. |
| Human review rows | weekday evenings | `python3 -I ~/.ratified/adapters/orca/due.py human-rows` | Runs `due.py human-rows --list`. Adds one `human` row per event with `outcomes.py add`, with one `--change` per requested change from the PR's review comments, as the playbook's human review step describes. |

The human-rows check needs no `--mark`. The rows it adds close it.
`due.py` maps short repo names to long ones through `REPO_ALIASES` or `[repo_aliases]` in `bin/gates.local.toml`. Both are empty by default. Add entries to `bin/gates.local.toml` when `outcomes.csv` and GitHub name a repo differently.

```sh
python3 -I due.py test     # self-check
```
