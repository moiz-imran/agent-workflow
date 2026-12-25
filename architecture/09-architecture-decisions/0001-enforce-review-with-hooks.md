---
id: ADR-0001
status: accepted
---

# ADR-0001: Enforce the review with PreToolUse hooks, not instructions alone

## Context

The playbook tells agents to run checks, save rounds and get a CLEAN review before they push. An agent can forget a step, or decide a step does not apply. The repo's position is that the gates must not depend on the agent remembering (ratified:README.md:27).

## Options considered

| Option | What it means | For | Against |
|---|---|---|---|
| Instructions only | The playbook says "don't push before CLEAN" | Nothing to install | Nothing stops an agent that skips the step |
| Git server rules (branch protection, required checks) | The remote refuses the push | Tamper-proof | Needs admin rights on every client's remote, and the remote cannot see the local review |
| PreToolUse hook (chosen) | `review-gate.py` runs before every shell call the agent makes and denies a push without a receipt | Works in Claude Code, Codex and Antigravity alike, per user, with no remote access | Sees only literal commands. Local files can be forged. |

## Decision

Run `review-gate.py` as a PreToolUse hook in every agent. It denies `git push` and `gh pr create` without a CLEAN receipt, a full pytest run, and a review brief that `ticket.py ready` rejects (ratified:bin/review-gate.py:2-19). The installer adds the hook to each agent's hooks file (ratified:cli/index.mjs:267-285).

## Consequences

- The gate works the same in every agent that has the hook, and with no change to the client's remote.
- The gate is not tamper-proof and misses a push inside a script, alias or make target. The README says so (ratified:README.md:159-163). See [RISK-01](../11-risks-and-technical-debt/index.md) and [RISK-02](../11-risks-and-technical-debt/index.md).
- Each gate needs a logged override for the cases where the owner approves a skip ([section 8](../08-crosscutting-concepts/index.md)).
- Codex runs a new hook only after the user trusts it in `/hooks`, so the install has a manual step (ratified:README.md:115).
