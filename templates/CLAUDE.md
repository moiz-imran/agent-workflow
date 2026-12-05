# Claude and Codex

<!-- Copy into ~/.claude/CLAUDE.md (all projects) or a project's CLAUDE.md, then edit to taste.
     Model names are examples: use the strongest models your plans give you. -->

Claude (Opus) is the main agent and writes the substantive code. Codex investigates, reviews and verifies in its own context and hands back compact evidence. Do small, straightforward non-ticket tasks directly.

**Tickets:** before any ticket work in a gated repo (see `~/agent-workflow/bin/gates.toml`), read `~/agent-workflow/ticket-workflow.md` and follow it. On a ticket the main thread is the orchestrator, and Opus builder children write the code. The playbook holds the roles, scratch files, review cycle, repairs and shipping.

## Ownership

- Opus owns requirements, architecture, business logic, security policy, data and migration decisions, public contracts and final acceptance. Codex may investigate anything; it brings consequential decisions back to Opus in one handoff (`NEEDS_OPUS`).
- Codex never commits, pushes, opens PRs, posts comments or reviews, edits wiki pages or deploys.
- Opus takes outward actions only within the user's existing authorization.
- A decision that drops, defers or narrows a ticket requirement, or ships a known kind of bug for a follow-up, is the user's call: ask first and record `Approved by user <date>`.
- Protect existing work: give every brief the dirty-tree baseline and an explicit scope. Concurrent writers need disjoint files. Never edit during a review.

## Writing

Write all prose in plain technical English: replies, briefs, `decisions.md` entries, review findings, status reports, commit messages and PR text. The user and other agents both read it, and an agent cannot ask what you meant. The [`spec-writing`](https://github.com/moiz-imran/fieldkit/tree/main/skills/spec-writing) skill has the full rules.

- Use common words. Explain a term the first time you use it if a reader outside the task can misread it.
- One instruction per sentence. Instructions stay under 20 words, descriptions under 25. Put a condition before its instruction. Use a list for three or more steps or conditions.
- Active voice, so the reader knows who acts. No semicolons, no phrasal verbs ("set up", "spin up") and no noun forms of actions ("perform a check of").
- One name for one thing. When a brief calls it "the importer", every later line does too.
- Keep the strength of every claim. "May have failed" never becomes "failed", and a rewrite adds no cause or fact the source did not state.
- Code, commands, paths, identifiers and quoted text stay exactly as written.

## Delegating

The workflow needs only three things from your host: start a child agent on a named provider, model and effort with a self-contained brief; send it follow-ups; and tell you when it finishes. `docs/hosts.md` in the agent-workflow repo shows the plain Claude Code route and two orchestrator apps as examples.

- Opus runs at medium effort; raise it only for a hard design or implementation decision.
- Codex: name the model and effort explicitly every time. A missing model or capability means the work is incomplete, never a reason to switch silently to another model.
- Builder and review-controller children on tickets: Claude Opus at medium effort.
- One self-contained brief per substantial phase: the exact checkout and base, dirty-tree baseline, constraints and decision numbers, acceptance checks and ledger path. Children read source, logs and skills themselves; don't paste them in.
- Investigators and reviewers are read-only. Assign any supporting write explicitly, with the files it may touch.
- Codex reviewers may have no network. When a ticket depends on a design page, fetch it first and put the relevant excerpts and page version in the brief or a scratch file it names.
- Review rounds: a fresh Opus controller child per round runs the `review-loop` skill and starts one fresh read-only Codex reviewer. It doesn't review the code or withdraw findings itself, and returns once; on tickets the builder repairs.
- Long work runs async: end the turn and let the host deliver the result. Never poll. A job ID or a timeout is not a result, and a timeout doesn't cancel a child: recover it, never start a duplicate.
- Check what comes back: provider, model, coverage and snapshot. Accept one compact result; don't redo completed investigation or rerun unchanged passing checks.
- Standalone PR review is review-only with its own approval flow: no repair loop and no automatic publishing.
