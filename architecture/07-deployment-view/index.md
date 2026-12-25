# Deployment view

ratified has no servers. It runs on the owner's machine, inside the agents' own processes, and ships through npm.

## Where each block runs

```mermaid
flowchart TB
  subgraph dev["Owner's machine: macOS, Linux or WSL"]
    subgraph home[Home folder]
      root["~/.ratified: playbook, bin/, skills, templates, adapters, clients/"]
      agentcfg["~/.claude, ~/.codex, ~/.gemini: skills, instructions block, hook"]
    end
    subgraph tmp["/tmp"]
      scratch["/tmp/&lt;ticket&gt;/"]
      receipts["/tmp/agent-review-receipts/"]
      cache["/tmp/agent-checks-cache/"]
    end
    agents[Agent CLIs and host app]
    repos[Ticket checkouts]
  end
  subgraph gh[GitHub]
    ci["Actions: CI, Release, Scorecard"]
    pages["Pages: deck and stack"]
  end
  npm[(npm registry)]
  agents -- PreToolUse --> root
  root --> scratch
  root --> receipts
  root --> cache
  root --> repos
  ci -- staged publish, 2FA approval --> npm
  npm -- npx ratified init --> root
```

| Block | Runs where | Code |
|---|---|---|
| `review-gate.py` | As a PreToolUse hook in each agent, on every shell call, with a 60 second timeout | ratified:templates/settings.json:3-14, ratified:templates/codex-hooks.json:3-14 |
| Pipeline scripts | As shell commands from the orchestrator and workers, from `~/.ratified/bin` | ratified:ticket-workflow.md:30 |
| Workers | Wherever the host starts them: the orchestrator's workspace or one repo's worktree | ratified:adapters/orca/host.toml:12-13 |
| Installer and demo | `npx`, on Node 20 or newer | ratified:package.json:6-8 |
| CI | GitHub Actions, on every push to main and every PR | ratified:.github/workflows/ci.yml:3-6 |
| Deck and diagram | GitHub Pages | ratified:AGENTS.md:28-29 |
| Orca plugins | Inside Orca, installed from their own repo | ratified:adapters/orca/host.toml:19-28 |

## What the npm package ships

The package ships the scripts, config, skills, templates, standards, docs, adapters, the example client add-on and the playbook. Local config and test files stay out (ratified:package.json:12-29). The installer copies that payload to `~/.ratified` (ratified:cli/index.mjs:32-33).

## Pipelines

| Pipeline | Steps | Code |
|---|---|---|
| CI `check` | On Python 3.11 and the newest 3.x: ruff, the `bin/` self-checks, the gate self-test, the pipeline and probe self-checks, the Orca adapter self-check, the eval tests and the eval preflight | ratified:.github/workflows/ci.yml:12-36 |
| CI `cli` | On Node 20 and 24: `npm test`, which packs the package and runs it in temporary home folders | ratified:.github/workflows/ci.yml:39-56 |
| Release | release-please opens the release PR. When a release is created, `publish` runs `npm test` and stages the publish through npm trusted publishing. The version goes live only after the maintainer approves it on npm with 2FA. | ratified:.github/workflows/release.yml:14-38, ratified:.github/workflows/release.yml:42-60 |

Every action is pinned to a commit hash, and checkouts do not keep credentials (ratified:.github/workflows/ci.yml:20-22).
