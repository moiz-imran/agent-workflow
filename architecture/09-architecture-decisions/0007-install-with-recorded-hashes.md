---
id: ADR-0007
status: accepted
---

# ADR-0007: Install with npm into one folder, and track every written file by hash

## Context

The workflow touches the owner's own files: agent instructions, hooks and skills folders. Before the package existed, people set it up by hand in `~/agent-workflow` (ratified:cli/index.mjs:35-38). An update must not overwrite their edits, and an install must not break a setup that is half done.

## Options considered

| Option | What it means | For | Against |
|---|---|---|---|
| Clone and copy by hand | `git clone` into the home folder, merge files by hand | Full control | Easy to get wrong, hard to update |
| Overwrite on install | Copy the package over the old files | Simple | Loses the owner's edits |
| Hash-tracked install (chosen) | Record the hash of every file written. On update, change only files that still match the record. | Edits are kept and reported. Updates are safe. | A record file to keep correct |

## Decision

`npx ratified init` copies the payload to `~/.ratified` and records each file's hash in `.install.json` (ratified:cli/index.mjs:30-33). On every run, `decide` updates only untouched files, leaves edited ones with a CHECK line, and replaces them only with `--force` after a backup (ratified:cli/index.mjs:170-178). Instructions go in a marked block, and text outside it stays the owner's (ratified:cli/index.mjs:39-40). A Git checkout at `~/.ratified` is left to `git pull` (ratified:cli/index.mjs:335).

## Consequences

- Owners keep their own settings in `bin/*.local.toml`, which no update touches (ratified:README.md:117).
- `doctor` can tell a missing file from an edited one, and report a run that stopped halfway (ratified:cli/index.mjs:398-403).
- The scripts hard-code `~/.ratified`, so the install location cannot move ([section 2](../02-architecture-constraints/index.md)).
