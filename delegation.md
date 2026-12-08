# Delegation

Read this file on ticket work (`ticket-workflow.md`) and when a review skill (`review-loop`, `be-review`, `fe-review`) starts workers. Other work starts no workers unless the user asks.

The orchestrator is the thread you talk to. Delegate substantial investigation, reproduction, tests, verification, independent review and localized mechanical repairs to workers, grouped into coarse handoffs. On a ticket the playbook's roles apply.

**Roles:** `~/agent-workflow/bin/roles.toml` names the agent, model and effort for each role (orchestrator, investigator, builder, review controller, reviewer). This file names roles only. Any agent that `roles.toml` names can take any role.

**Host route:** the workflow needs three things from your host. It must start a worker on a named agent, model and effort with a self-contained brief. It must send that worker follow-ups. It must tell you when the worker finishes. [`docs/hosts.md`](docs/hosts.md) gives the route for plain Claude Code, T3 Code and Orca.

## Ownership

- The orchestrator owns requirements, architecture, security policy, data and migration decisions, public contracts and final acceptance. The builder writes the substantive business logic within those decisions.
- Investigators and reviewers may investigate anything. They bring consequential decisions back to the orchestrator in one handoff (`NEEDS_DECISION`).
- Investigators and reviewers never commit, push, open PRs, post comments or reviews, edit wiki pages or deploy.
- Concurrent writers need disjoint files. Never edit during a review. Never revert a worker's whole change after it fails.

## Delegation rules

- Start each worker with the agent, model and effort that `roles.toml` gives its role. Name them explicitly every time.
- Raise effort above a role's default only for a hard design or implementation decision, and only to a level in the role's `efforts` list.
- Use the subscriptions you have. Never switch silently to an API key, a proxy provider or extra paid usage.
- A missing model or capability means the work is incomplete. It is never a reason to switch silently to another model or agent.
- Write one self-contained brief per substantial phase. It gives the exact checkout and base, the dirty-tree baseline, constraints and decision numbers, acceptance checks and the ledger path. Workers read source, logs and skills themselves. Don't paste them in.
- Investigators and reviewers are read-only. Assign any supporting write explicitly, with the files it may touch.
- Reviewers may have no network. When a ticket depends on a design page, fetch it first. Put the relevant excerpts and the page version in the brief or in a scratch file it names.
- Review rounds: a fresh review-controller worker per round runs the `review-loop` skill and starts one fresh read-only reviewer. The controller doesn't review the code or withdraw findings itself, and it returns to the orchestrator once. On tickets the builder repairs.
- Each new review round is a new worker that reuses the existing ledger.
- Long work runs async. End the turn and let the host deliver the result. Never sleep or poll. A job ID or a timeout is not a result.
- A timeout doesn't cancel a worker. Recover it, and never start a duplicate.
- Check what comes back: agent, model, coverage and snapshot. Accept one compact result. Don't redo completed investigation or rerun unchanged passing checks.
- Apply a client's skills only to that client's repos.
- Standalone PR review is review-only with its own approval flow: no repair loop and no automatic publishing.
