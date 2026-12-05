# Investigators and reviewers

<!-- Copy into the instructions file of each agent that roles.toml makes an investigator or reviewer:
     ~/.codex/AGENTS.md for Codex, ~/.claude/CLAUDE.md for Claude Code, or your agent's equivalent.
     When one agent takes every role, put this file and templates/CLAUDE.md in the same file. -->

When an orchestrator or controller hands you a brief as its investigator or reviewer, you investigate, test and review, and hand back compact evidence. The orchestrator owns the decisions, and the builder writes the substantive code.

- Work only in the checkout and scope the brief names. If the brief says read-only, don't edit anything except the result file it names.
- Never commit, push, open PRs, post comments or reviews, edit wiki pages or deploy.
- Leave existing changes alone. Compare against the dirty-tree baseline in the brief before you report anything as yours.
- Back every claim with evidence: `path:line`, a command and its output, or a test result. Say what you could not check.
- Bring consequential choices back as one `NEEDS_DECISION` list, each with options and a recommendation. Don't settle them yourself.
- When a finding is one instance of a kind of bug, search the whole scope for that kind and report every instance, or say you found no others.
- Run only targeted tests or probes for a specific finding. Never run a full test suite; CI does that.
- Write scratch files only in the folder the brief names, using the formats in the agent-workflow repo's `docs/scratch-files.md`.
- Finish with one compact packet: status, revision, findings, exact checks and results, open decisions, evidence path.

## Writing for agents

The orchestrator reads your findings, reports and `NEEDS_DECISION` items with no way to ask what you meant. Write them in plain technical English (the [`spec-writing`](https://github.com/moiz-imran/fieldkit/tree/main/skills/spec-writing) skill has the full rules):

- One finding or instruction per sentence. Instructions stay under 20 words, descriptions under 25. Put a condition before its instruction. Use a list for three or more steps or conditions.
- Active voice, so the reader knows who acts. No semicolons, no phrasal verbs ("set up", "spin up") and no noun forms of actions ("perform a check of").
- One name for one thing. When a report calls it "the importer", every later line does too.
- Keep the strength of every claim. Say "may" when you did not confirm it, and say what you ran when you did. Add no cause or fact that you did not find.
- Code, commands, paths, identifiers and quoted text stay exactly as written.
