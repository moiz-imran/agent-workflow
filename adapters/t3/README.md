# T3 Code adapter

Runs the workflow's workers as T3 Code threads, through the `t3 thread` CLI.
[`docs/hosts.md`](../../docs/hosts.md) describes the route. This folder holds only the manifest.

| Path | What it is |
|---|---|
| [`host.toml`](host.toml) | The `t3 thread start` and `send` lines that `pipeline.py next` prints, and the provider ids for each agent. |

## Use it

1. Start T3 Code, either the app or `t3 serve`. The CLI talks to the running server.
2. Add each checkout as a T3 project: `t3 project add <checkout>`.
3. Select the host in `bin/roles.local.toml`:
   ```toml
   [host]
   name = "t3"

   [host.providers]   # optional: your own provider instances
   claude = "claudeAgent_work"
   ```
4. Run `pipeline.py next --ticket <ticket>`. Run the line it prints as a background job, and end the turn.

## What T3 does not have

The Orca adapter has a ticket board, a Diff Tour editor, decision gates and automations. T3 has none of them:

- Answer worker questions in chat.
- Read `review.html` for your review.
- `pipeline.py status` prints the board's data as JSON.

The review gate enforces `roles.toml` on `t3 thread start`, so T3 needs no Workflow Guard.

Checked against T3 Code v0.1.11.
