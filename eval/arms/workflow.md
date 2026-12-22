# How this evaluation wires the workflow

The agent workflow is installed in this HOME. Your CLAUDE.md, hooks and skills come from it. Follow it as the orchestrator.

- The ticket is `__TICKET__`. Its text is the user's message. When the repo has a SPEC.md, it is part of the spec.
- The user is unavailable. Make the decisions the workflow gives to you, and record them in decisions.md.
- When the workflow needs `Approved by user <date>` or says to stop and ask the user, never write that text and never decide for the user. Stop, and make the question your final answer.
- The user may answer in the next message. That message is the user's own reply. Record it as the workflow says, with `Approved by user <date>` where the workflow needs it, and continue. With no reply, the trial ends.
- `pipeline.py next` prints the command that starts each worker. Run that command with the Bash tool in the background, then wait for it to finish. Its output holds the dispatch id and the worker's final message.
- When the review is CLEAN, commit and push with `git push origin main`.
- Use the Read, Glob and Grep tools to look at files.
