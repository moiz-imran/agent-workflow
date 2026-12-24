# Running it on your host

The workflow doesn't depend on the app you run agents in. It needs three things from the host:

1. **Start a child** on a named agent, model and effort, with a self-contained brief.
2. **Send a follow-up** to a child that is still around (repair rounds go to the same builder).
3. **Tell you when a child finishes**, so nobody polls.

Everything else (the playbook, skills, scripts and gates) is plain files and PreToolUse hooks in Claude Code and Codex, so it behaves the same everywhere. Below is the default route, then two orchestrator apps as examples of adapting it.

Which agent takes which role is not a host matter: [`bin/roles.toml`](../bin/roles.toml) decides it. The routes below show Claude and Codex because those are my defaults. Use the same route for any role whose agent it can start.

## Default: Claude Code with Codex

- **Codex children** (any role `roles.toml` gives to `codex`): the Codex plugin for Claude Code. Start `codex:codex-rescue` as an agent (not the slash command) with the brief, and say read-only explicitly: the agent can write by default.
  ```
  /plugin marketplace add openai/codex-plugin-cc
  /plugin install codex@openai-codex
  /reload-plugins
  /codex:setup
  ```
  Leave the plugin's stop-time review gate off (`/codex:setup --disable-review-gate`); the review loop replaces it.
- **Or plain `codex exec`**, anywhere Codex is installed. Write the brief to a file, then run it in the background and read the result:
  ```sh
  codex exec -m <model> -c 'model_reasoning_effort="<effort>"' \
    -s read-only -C /abs/path/to/checkout \
    -o /tmp/<ticket>/result.md - < /tmp/<ticket>/brief.md
  ```
  Use `-s workspace-write` only for an assigned write.
- **Claude children** (any role `roles.toml` gives to `claude`): the `Agent` tool with a fresh general-purpose agent on the role's model.
- **Hooks:** `templates/settings.json` into `~/.claude/settings.json` and `templates/codex-hooks.json` into `~/.codex/hooks.json`. For Antigravity (`agy`), merge `templates/agy-hooks.json` into `~/.gemini/config/hooks.json`. Its `run_command` matcher sends shell commands to the same gate. The `Bash` matcher covers pushes, test runs and any CLI that starts workers.

## Example: T3 Code

T3 Code starts threads on several providers through its `t3 thread` CLI. [`adapters/t3/`](../adapters/t3/README.md) maps that onto the three needs:

- **Select it:** add `[host]` with `name = "t3"` to `bin/roles.local.toml`. `pipeline.py next` then prints `t3 thread` lines from [`adapters/t3/host.toml`](../adapters/t3/host.toml).
- **Projects:** T3 starts a thread only in a T3 project. Run `t3 project add <checkout>` once for each checkout.
- **Start:** `t3 thread start <checkout> - --title "<title>" --provider <id> --model <model> --option effort=<effort> --wait --json < <brief>`. Run it as a background job.
- **Finish:** the job exits when the worker finishes, and the host wakes you. End the turn and never poll. The JSON has `threadId`, `status`, `reply` and `error`. Exit 1 means the run failed, which is incomplete and not a result. Exit 2 means the worker waits for an answer.
- **Follow up:** `t3 thread send <threadId> - --wait --json < <brief>`, also as a background job. Record each builder's `threadId` with `pipeline.py set --builder <threadId> --repo <checkout>`.
- **Providers:** the manifest maps `claude` to `claudeAgent` and `codex` to `codex`. To use your own T3 provider instance, add it under `[host.providers]` in `roles.local.toml`, for example `claude = "claudeAgent_work"`.
- **Hooks:** the `Bash` matcher already sees `t3` commands. `review-gate.py` reads the brief from the message argument or from a `- < <file>` redirect, and denies a pipe or heredoc. It also enforces `roles.toml` on `t3 thread start`, as Workflow Guard does on Orca.
- **Sandbox:** Codex threads take their sandbox from `~/.codex/config.toml` (see the Orca section). `t3 thread start` has no per-thread sandbox flag, so a reviewer stays read-only by its brief.
- **MCP route:** if the orchestrator uses T3's `delegate_task` and `t3_thread_send` tools instead, add them to the Claude matcher so the gate sees those briefs: `"matcher": "Bash|mcp__t3-code__delegate_task|mcp__t3-code__t3_thread_send"`.

## Example: Orca

Orca runs agents as supervised workers in terminals and chats, with its own `orchestration` CLI:

- **Start:** write the brief to a file, then `orca orchestration worker-start --agent <agent> --model <model> [--effort <effort>] --worktree current --spec-file <brief>`, with the role's values from `roles.toml` (plus `roles.local.toml`; omit `--effort` when the role has none). On Orca 1.4.288+, `pipeline.py next` checks the role's model and effort against `orca agent models` before printing the command, and `pipeline.py check-models` checks every role at once. On older Orcas, a missing model shows up as an `agent_readiness` timeout, which is incomplete, not a reason to switch model.
- **Follow up:** `orca orchestration send --to dispatch:<id> --subject <topic> --body-file <file>`; read output with `worker-read`.
- **Questions from a worker:** a builder's `NEEDS_DECISION` question may come as an Orca `ask`. Answer it with `reply` only when the answer follows from `decisions.md` or the user's instructions. Otherwise ask the user first.
- **Workspaces:** `--worktree current` shares the dirty tree. Use `new-child` only for disjoint work. On a cross-repo ticket, each builder starts in its own repo's workspace (`--worktree path:<checkout>`, made with `orca worktree create`), never all in the orchestrator's.
- **Finish:** Orca wakes the coordinator; end the turn and never poll.
- **Hooks:** the `Bash` matcher already sees `orca` commands; `review-gate.py` reads a brief from `--spec`, `--body` or `--prompt` and from `--spec-file` or `--body-file`.
- **Next step:** `pipeline.py next --ticket <ticket>` prints the `worker-start` or `send` line from [`adapters/orca/host.toml`](../adapters/orca/host.toml) for the next phase, with `--task-title` and `--deps` on the previous phase's task. Run it, record the ids with the `pipeline.py set` command it prints, and end the turn. After a reviewer finishes, run the `pipeline.py record-review` command it prints.
- **Decision gates:** when the user must decide, open a gate on the blocked task with `orca orchestration gate-create --task <id> --question "<question>" --options '["<option>", …]'`. The user answers in Orca or in chat. Close a chat answer with `gate-resolve --id <gate> --resolution "<answer>"`, and record it in `decisions.md`.
- **Board:** move each ticket's workspace as it goes with `orca worktree set --worktree path:<checkout> --workspace-status <status>`: `in-progress` when the builder starts, `in-review` at the first review round, `completed` after the human review's `APPROVED` row. Link the ticket and PR with `orca reference add <ticket URL> <PR URL> --worktree path:<checkout>`.
- **Earlier threads:** before you ask the user what an earlier thread decided, search it with `orca search "<words>" --scope conversation`.
- **Your read:** `review-gate.py guide` writes `review.html`, `pr.md` and the Diff Tour file, and opens `review.html` in the browser on macOS. `orca file open-changed --worktree path:<checkout>` opens the changed files as diff tabs beside the tour.
- **Plugins and automations:** [`ratified-orca-plugins`](https://github.com/moiz-imran/ratified-orca-plugins) has Workflow Guard (enforces `roles.toml` on every launch), Diff Tour and Ticket Board. [`adapters/orca/`](../adapters/orca/README.md) has the precheck script for three automations. A launch that Workflow Guard refuses comes back as `agent_session_operation_unknown`. Check `orca plugin logs moiz-imran.workflow-guard` for `denied` before you retry, then fix the flags.
- **Sandbox:** Orca starts Codex with approvals and sandbox bypassed unless Codex's permissions are set to use its own settings. Set that, and give Codex a workspace-write sandbox in `~/.codex/config.toml` so workers can write to the checkout and `/tmp` without prompts:
  ```toml
  sandbox_mode = "workspace-write"
  approval_policy = "never"

  [sandbox_workspace_write]
  network_access = true
  ```

## Adapting to another host

Map the three needs to its features. If the host has a shell CLI, copy `adapters/orca/host.toml` to `adapters/<host>/host.toml` and fill in its command lines. Add any tool that carries a brief to the Claude hook matcher (and teach `review-gate.py` where the brief text is, as it does for the examples above), and keep the rules from [`delegation.md`](../delegation.md): the role's agent, model and effort named explicitly, no polling, and a timeout is never a result.
