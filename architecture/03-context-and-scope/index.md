# Context and scope

ratified runs on the owner's machine, inside the agents it governs. It has no server and no network service of its own.

## Business context

```mermaid
flowchart LR
  user([Owner]) -- ticket, decisions --> orch[Orchestrator agent]
  orch -- briefs via host --> workers[Planner, builder and reviewer agents]
  orch -- tool calls --> hook{{review-gate.py hook}}
  workers -- tool calls --> hook
  hook -- allow or deny --> git[(Git remote and GitHub)]
  orch <--> scratch[("/tmp/&lt;ticket&gt; scratch folder")]
  workers <--> scratch
  scratch -- review.html, pr.md --> user
  team([Team reviewers]) -- PR review --> git
  npm[(npm registry)] -- npx ratified --> install[("~/.ratified")]
```

| Partner | Gives ratified | Gets from ratified |
|---|---|---|
| Owner | The ticket text, answers to `Ask` and `NEEDS_DECISION` items, approval for scope cuts and overrides | Questions in one place, the review page and `pr.md` |
| Orchestrator agent | Shell calls to the scripts, worker starts | The next phase, its brief and the command to run (`ratified:bin/pipeline.py main`) |
| Worker agents | Code, `map.md` and `spec.md`, verdict JSON files | Briefs written by `pipeline.py` |
| Host app | Worker processes, follow-ups, finish events | Command lines built from its `host.toml` (`ratified:bin/pipeline.py start`) |
| Git remote and GitHub | The origin URL, `origin/main`, PR reviews | Pushes and PRs, only after the gate allows them |
| Team reviewers | Their PR review verdict | A PR description with reading order and design notes |
| npm registry | The package that `npx ratified` installs | New versions, staged by the Release workflow ([section 7](../07-deployment-view/index.md)) |

## Technical context

| Interface | Direction | Format | Code |
|---|---|---|---|
| PreToolUse hook | Agent to `review-gate.py` | JSON on stdin. Claude sends `tool_input.command`, Codex sends `command` or `cmd` as a string or argv, Antigravity sends `toolCall.args.CommandLine`. | `ratified:bin/review-gate.py shell_call` |
| Hook answer | `review-gate.py` to agent | A deny with a reason, in the calling agent's format, or no output to allow | `ratified:bin/review-gate.py verdict` |
| Git | Scripts to the local repo | `git` subprocesses: tree hashes, diffs, merge bases, origin URL | `ratified:bin/review-gate.py git` |
| GitHub | `ticket.py` to `gh` | `gh pr view --json number,reviews`, to find human reviews with no outcomes row | `ratified:bin/ticket.py unrecorded_reviews` |
| Host CLI | `pipeline.py` prints, the orchestrator runs | `start` and `send` templates from `adapters/<host>/host.toml` | ratified:adapters/orca/host.toml:8-11, ratified:adapters/t3/host.toml:7-10 |
| Orca model catalog | `pipeline.py` to Orca | `orca agent models --agent <agent> --json`, with a 15 second timeout | `ratified:bin/pipeline.py orca_models` |
| Agent transcripts | Files to `usage.py` | Codex rollout files, Claude project logs and Antigravity transcripts under the home folder | ratified:bin/usage.py:7-12 |
| Agent config files | Installer to each agent | Skills folders, hooks JSON and instructions files of Claude Code, Codex and Antigravity | `ratified:cli/index.mjs findAgents` |

## Scope

In scope: the playbook and skills, the scripts in `bin/`, the host manifests in `adapters/`, the npm installer and demo in `cli/`, and the eval harness in `eval/`.

Out of scope:

- The Orca plugins (Workflow Guard, Ticket Board, Diff Tour). They live in their own repo and read files this repo writes (ratified:adapters/orca/README.md:15-22).
- The agents and host apps themselves.
- The repos that tickets change. ratified gates them but does not hold their code.
