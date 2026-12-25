# Architecture constraints

## Technical constraints

| Constraint | Why it holds | Evidence |
|---|---|---|
| Python 3.11 or newer, standard library only | `tomllib` arrived in 3.11. No requirements file, so the scripts run wherever the agents run. | ratified:AGENTS.md:33, ratified:AGENTS.md:55 |
| Node 20 or newer, built-in modules only, for the installer | `npx ratified` must work with no install step of its own. | ratified:package.json:49-51 |
| macOS and Linux. Windows only through WSL. | The installer stops on Windows. | ratified:cli/index.mjs:466 |
| The install lives at `~/.ratified` | The playbook, skills and hooks name this path. | ratified:cli/index.mjs:30, ratified:bin/review-gate.py:47 |
| Ticket state lives under `/tmp` | Codex sandboxes can write there. Receipts and the checks cache sit beside the ticket folders. | ratified:bin/outcomes.py:11, ratified:bin/review-gate.py:48-49, ratified:bin/checks.py:33 |
| Hooks can only allow or deny a tool call | The gate cannot rewrite a command, so a missing flag is refused, not added. | ratified:bin/review-gate.py:332 |
| Hooks see the literal command only | A push inside a script, alias or make target is invisible. This is documented as a known limit. | ratified:bin/review-gate.py:27-29, ratified:README.md:161 |
| A hook call has a 60 second budget | Set in the shipped hook templates. The brief check gives `ticket.py ready` 50 seconds. | ratified:templates/settings.json:10, ratified:bin/review-gate.py:387 |

## Organizational constraints

| Constraint | Evidence |
|---|---|
| Private data never enters the repo: ticket folders, evidence, real client names, `outcomes.csv` and local overrides stay on the machine. `.gitignore` excludes them, and an optional pre-commit hook blocks strings listed in `.leak-patterns`. | ratified:.gitignore:5-20, ratified:.githooks/pre-commit:2, ratified:AGENTS.md:67 |
| The shipped `gates.toml` and `checks.toml` stay generic examples. | ratified:AGENTS.md:68 |
| release-please owns the version in `package.json`, the manifest and `CHANGELOG.md`. | ratified:AGENTS.md:71 |
| A release reaches npm only after the maintainer approves the staged version with 2FA. | ratified:.github/workflows/release.yml:59-60 |
| Live eval runs spend subscription usage and run only when the owner asks. | ratified:AGENTS.md:48 |
| The workflow uses the owner's configured subscriptions. It never switches silently to an API key or paid usage. | ratified:delegation.md:20 |

## Conventions

- Scripts are single files in `bin/` with a usage docstring, run as `python3 -I <script>` (ratified:AGENTS.md:54-56).
- A comment that starts with `shortcut:` records a known limit (ratified:AGENTS.md:58). These docs quote several in [section 11](../11-risks-and-technical-debt/index.md).
- Commits and PR titles follow Conventional Commits (ratified:AGENTS.md:60).
- Every config file has a gitignored `.local.toml` sibling. Tables merge, and list values extend the defaults (`ratified:bin/checks.py merge_toml`).
- Docs, briefs and findings use plain technical English: one instruction per sentence, active voice, one name for one thing (ratified:templates/CLAUDE.md:21-30).
