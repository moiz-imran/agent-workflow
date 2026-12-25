# Install

`npx ratified init` copies the workflow to `~/.ratified` and wires it into each agent it finds. `update` does the same for a newer version. Both keep the owner's edits.

```mermaid
sequenceDiagram
  participant U as Owner
  participant C as cli/index.mjs
  participant R as Install folder
  participant A as Agent config
  U->>C: npx ratified init [--dry-run]
  C->>C: python3 >= 3.11? ~/.ratified a git checkout? newer version installed?
  C->>R: read .install.json (recorded hashes)
  C->>C: plan every change: create, update, replace or leave
  alt dry run
    C-->>U: print the plan, write nothing
  else
    C->>R: record the pending hashes
    C->>R: write payload files
    C->>A: write skills, the instructions block, then the hook
    C->>R: record the new hashes
    C-->>U: changes, notes, CHECK lines and next steps
  end
```

1. **Preconditions.** `sync` needs Python 3.11 (`ratified:cli/index.mjs requirePython`). It refuses to write into a Git checkout at `~/.ratified`, refuses `update` before `init`, and refuses to go back to an older version without `--force` (ratified:cli/index.mjs:334-340).
2. **Find agents.** Claude Code, Codex and Antigravity count when their config folder exists or their command is on the PATH. For Codex, the installer uses the old `~/.codex/skills` folder only when it already holds the skills, so no skill shows twice (`ratified:cli/index.mjs findAgents`).
3. **Plan.** For every file, `decide` compares the file on disk with what this version ships and with the hash the last install recorded. An untouched file is updated. An edited file is left alone with a CHECK line, unless `--force` replaces it after a backup (ratified:cli/index.mjs:170-178). Files an earlier version installed and this one dropped are removed only when unedited (ratified:cli/index.mjs:224-238).
4. **Instructions.** The templates go into each agent's instructions file as one marked block. Text outside the block is the owner's and stays. A file with broken markers or the old folder name is left alone with a note (ratified:cli/index.mjs:247-265).
5. **Hooks last.** The gate hook is added after every other file, so a hook never points at a script that is not there yet. An existing gate entry is not added twice (ratified:cli/index.mjs:267-285).
6. **Write.** The pending hashes are recorded before any write, so an interrupted run still knows which files are its own. Each file is written to a temporary name and renamed into place (ratified:cli/index.mjs:346-351, `ratified:cli/index.mjs write`).
7. **Next steps.** The installer prints what is left for the owner: trust the hook in Codex, choose the gated repos, set roles and checks, and the host's own steps (ratified:cli/index.mjs:366-379).

`npx ratified doctor` checks the install afterwards: Python and Git, the recorded files, the gate self-test, that `pipeline.py` loads, the host, each agent's hook, skills and instructions, and that every agent `roles.toml` names is on the PATH (`ratified:cli/index.mjs doctor`).
