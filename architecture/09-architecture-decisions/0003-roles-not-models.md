---
id: ADR-0003
status: accepted
---

# ADR-0003: Name roles, not models, and keep host commands in a manifest

## Context

The owner's defaults are Claude for deciding and building and Codex for planning and reviewing (ratified:bin/roles.toml:13-14). Models change often, other people use other agents, and each host app starts workers with its own CLI.

## Options considered

| Option | What it means | For | Against |
|---|---|---|---|
| Name models in the playbook | "Codex reviews" | Simple to read | Every model change edits the product docs |
| Role config only | `roles.toml` maps role to agent, model and effort | One place to change | Each host still needs its own start command |
| Role config plus host manifest (chosen) | `roles.toml` for who, `adapters/<host>/host.toml` for how to start and message them | The playbook stays stable across models and hosts | Two files to keep in step |

## Decision

The playbook and skills name roles only (ratified:ticket-workflow.md:9). `roles.toml` gives each role an agent, model and effort (ratified:bin/roles.toml:16-38). `pipeline.py` builds every worker command from the role and the host manifest (`ratified:bin/pipeline.py role`, `ratified:bin/pipeline.py start`). Orca is the default host, and `[host] name` picks another (ratified:bin/pipeline.py:60-69).

## Consequences

- Any agent can take any role, including one model for every role (ratified:README.md:15).
- A new host needs a `host.toml` and, if it carries briefs in a new tool, a change to the hook (ratified:docs/hosts.md:72-74).
- The policy can be enforced: the T3 path in the hook and the Orca Workflow Guard allow only the models `roles.toml` lists (ratified:bin/roles.toml:12, `ratified:bin/review-gate.py t3_role_problem`).
- The reviewer should run on a different model from the builder, but nothing enforces that. It is advice in the config comments (ratified:bin/roles.toml:14).
