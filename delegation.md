# Delegation

Read this file on ticket work (`ticket-workflow.md`) and when a review skill (`review-loop`, `be-review`, `fe-review`) starts workers. Other work starts no workers unless the user asks.

The orchestrator is the thread you talk to. Delegate substantial investigation, reproduction, tests, verification, independent review and localized mechanical, standards or simplicity repairs to workers, grouped into coarse handoffs. On a ticket the playbook's roles apply.

**Roles:** `~/agent-workflow/bin/roles.toml` (plus optional `roles.local.toml`) is the single source of truth for which agent, model and effort takes each role (`orchestrator`, `planner`, `builder`, `reviewer`). This file names roles only. Any agent that `roles.toml` names can take any role.

**Host route:** the workflow needs three things from your host. It must start a worker on a named agent, model and effort with a self-contained brief. It must send that worker follow-ups. It must tell you when the worker finishes. [`docs/hosts.md`](docs/hosts.md) gives the route for plain Claude Code, T3 Code and Orca.

## Ownership

- The orchestrator owns requirements, architecture, security policy, data and migration decisions, public contracts and final acceptance. The builder writes the substantive business logic within those decisions.
- Planners are read-only on repos. In one pass they investigate the codebase, write `map.md`, `map-fieldrefs.md` and `spec.md` (with slice splits when large), and return consequential `NEEDS_DECISION` items to the orchestrator in one handoff.
- Planners and reviewers never commit, push, open PRs, post comments, reviews or messages, edit wiki pages or deploy.
- Concurrent writers need disjoint ownership. Never edit during review or revert a worker's whole change after a failure.

## Delegation rules

- Use your configured subscription providers. Never switch silently to an API key, proxy provider or extra paid usage.
- Start each worker with the agent, model and effort that `roles.toml` gives its role. Raise effort above a role's default only for a hard design or implementation decision, and only to a level in the role's `efforts` list. Add no routing layer that sends work to smaller models.
- A missing model or capability means the work is incomplete. It is never a reason to switch silently to another model or agent.
- When a worker fails to start, stop and ask the user. A sign-in error is one example. Report the command and its error, then end the turn. Do not do the role's work yourself or in an in-process subagent, such as the Claude Code `Agent` tool. An in-process subagent dies when your turn ends and can leave half-done work.
- Write one self-contained brief per substantial phase. It gives the exact checkout and base, the dirty-tree baseline, constraints and decision numbers, acceptance checks and the ledger path. Workers read source, logs and skills themselves. Do not preload them into the orchestrator.
- Investigators, planners and reviewers are read-only on repos. Assign any supporting write explicitly, with the files it may touch.
- Reviewers may have no network. When a ticket depends on a design page, fetch it first and put the relevant excerpts and the page version in the brief or a scratch file it names.
- Review rounds: `pipeline.py next` writes the reviewer brief and starts one fresh read-only reviewer directly (no separate LLM review controller). After the reviewer finishes, run `pipeline.py record-review` to validate its structured JSON verdict, update the ledger, record `outcomes.csv` and mint the CLEAN receipt. On tickets the builder repairs.
- Each new review round is a new task that reuses the existing ledger.
- Long work runs async. End the turn and let the host deliver the result. Never sleep or poll. A job ID or a timeout is not a result.
- A timeout doesn't cancel a child. Recover its task, and never start a duplicate.
- Verify the returned model, options, coverage and snapshot. Accept one compact result. Do not redo completed investigation or rerun unchanged passing checks.
- Apply a client's skills only to that client's repos.
- Standalone PR review is review-only with its own approval flow: no repair loop and no automatic publishing.
