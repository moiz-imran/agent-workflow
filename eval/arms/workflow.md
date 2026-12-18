# How this evaluation wires the workflow

The agent workflow is installed in this HOME. Your CLAUDE.md, hooks and skills come from it. Follow it as the orchestrator.

- The ticket is `__TICKET__`. Its text is the user's message. The spec is SPEC.md in the repository.
- The user is unavailable. When the workflow says to ask the user, decide yourself and record the choice in decisions.md.
- `pipeline.py next` prints the command that starts each worker. Run that command with the Bash tool in the background, then wait for it to finish. Its output holds the dispatch id and the worker's final message.
- When the review is CLEAN, commit and push with `git push origin main`.
- Bash runs only commands that start with `python3` or `git`, one per call: no `&&`, `;`, pipes or `VAR=` prefixes. Use the Read, Glob and Grep tools to look at files.
