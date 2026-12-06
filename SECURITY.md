# Security policy

## Supported versions

Only the `main` branch is supported. There are no releases.

## Report a vulnerability

Report it privately through GitHub: open the Security tab and choose "Report a vulnerability", or go to <https://github.com/moiz-imran/agent-workflow/security/advisories/new>.

Do not open a public issue for a security problem.

The maintainer replies within 7 days.

## Scope

These count:

- A way to make a script in `bin/` or `adapters/` run a command or write a file that its input did not ask for. For example, shell injection through a ticket name, branch name or path.
- A way to leak private data into a tracked file or a published page: ticket folders, evidence archives, transcripts that `usage.py` reads, or client add-ons.
- A hook in `templates/` that runs more than the documented script, or with more access than it needs.

These do not count:

- The gate limits that [README.md](README.md#what-the-gates-do-and-dont-do) states. The gates match literal commands, receipts are local files, and the gates are not tamper-proof.
- The planted bugs in `eval/cases/`. They are test fixtures.
- Problems in Claude Code, Codex or other agents. Report those to their vendors.
