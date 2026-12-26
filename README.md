# ratified

How I run ticket work with AI agents: an orchestrator that decides, builders that write the code, fresh reviewers that check it, and scripts that refuse to let anything move on until the evidence is there. I use it on real client tickets.

[![CI](https://github.com/moiz-imran/ratified/actions/workflows/ci.yml/badge.svg)](https://github.com/moiz-imran/ratified/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/moiz-imran/ratified/badge)](https://scorecard.dev/viewer/?uri=github.com/moiz-imran/ratified)

[![The workflow: orchestrator, planner, builder, review round, self review and gates](stack/stack.gif)](https://moiz-imran.github.io/ratified/stack/)

It isn't a framework. It's a playbook, a few skills, standards files, templates and some standard-library Python scripts wired in as hooks.

## The idea

The workflow names roles, not models. [`bin/roles.toml`](bin/roles.toml) says which agent, model and effort takes each role, so any model can take any role. My defaults are in the second column.

| Role | My default | Does |
|---|---|---|
| **Orchestrator** | Claude Opus, the thread you talk to | Owns `decisions.md`, every question to you, the gates and the dispatching. Doesn't explore product code, and writes only small repairs. |
| **Planner** | Codex, read-only | Maps the code (`path:line` evidence, and every writer and reader of the data the ticket touches) and writes the spec in one pass. Returns the open questions (`NEEDS_DECISION`). |
| **Builder** | a Claude Opus child per phase | Writes the code for one phase and makes every repair in it. Never decides product questions; returns them. |
| **Reviewer** | a fresh Codex child per round, read-only | Reviews the exact snapshot against the rubrics, standards and decisions, and returns a JSON verdict. `pipeline.py record-review` checks it and writes the ledger, `outcomes.csv` and the receipt. |

- **Review is independent.** Give the reviewer a different model from the builder, so it doesn't share the builder's blind spots.
- **Decisions** are numbered (`D1`, `D2`…) and keep their history, so every agent works from the same answers. Cutting scope needs your explicit approval.
- **Review is a loop.** Findings (`F1`…) go back to the builder, and a final full review on the final snapshot decides `CLEAN`. A larger or repeated repair gets a delta review first, which checks only the repair.
- **Scripts hold the line.** Checks run on the exact tree, rounds are saved with their snapshot, a review can't be sent until `ticket.py ready` passes, and `git push` / `gh pr create` are blocked until the code has a CLEAN receipt. These are PreToolUse hooks in both Claude Code and Codex, so they don't depend on the agent remembering.
- **You read it first.** A generated review page shows the diff in reading order with the decisions and where review pushed back. A repeated human review comment becomes a new rubric rule.
- **The orchestrator stays small.** Every turn re-reads the whole thread, so it reads results instead of files and hands anything with many tool calls to a fresh child. One orchestrator thread per ticket.

Use it when the work is big enough to justify the handoffs: real decisions, several repos, several review rounds. Small edits don't need any of it. [`docs/why-this-design.md`](docs/why-this-design.md) explains how the split follows Anthropic's [guide to multi-agent systems](https://claude.com/resources/articles/building-multi-agent-systems-when-and-how-to-use-them).

## What's here

| Path | What it is |
|---|---|
| [`ticket-workflow.md`](ticket-workflow.md) | The playbook: roles, scratch files, plan review, the review cycle, repairs and shipping. |
| [`templates/CLAUDE.md`](templates/CLAUDE.md) | Standing instructions for the orchestrator and builders: ownership and how to delegate. |
| [`templates/AGENTS.md`](templates/AGENTS.md) | Standing instructions for planners and reviewers. |
| [`skills/review-loop/`](skills/review-loop/SKILL.md) | The review cycle: full review, delta reviews of larger repairs, final review, and the verdict `pipeline.py record-review` records. |
| [`skills/be-review/`](skills/be-review/SKILL.md), [`skills/fe-review/`](skills/fe-review/SKILL.md) | Backend and frontend rubrics, for internal rounds and approval-gated PR reviews. |
| [`skills/review-rubric/`](skills/review-rubric/SKILL.md) | A generic quality rubric, used when no client add-on names one. |
| [`standards/`](standards/) | Baseline backend and frontend standards. A repo's own docs and a client's rules win over them. |
| [`clients/example/review.md`](clients/example/review.md) | A client add-on: which rubric per kind of change, severity mapping, standards, related repos, design docs. |
| [`bin/roles.toml`](bin/roles.toml) | Which agent, model and effort takes each role. |
| [`bin/`](bin/) | The scripts, below. Python 3.11+, standard library only. |
| [`templates/`](templates/) | `map.md`, `decisions.md`, review ledger, review guide and the hook snippets. |
| [`cli/`](cli/index.mjs) | The `ratified` npm command that installs and updates all of this. |
| [`docs/scratch-files.md`](docs/scratch-files.md) | Each scratch file, who writes it and what it holds. |
| [`delegation.md`](delegation.md) | The delegation rules: what each role owns, how to brief a worker, and how review rounds start. |
| [`docs/hosts.md`](docs/hosts.md) | Running it in plain Claude Code, with T3 Code and Orca as examples of adapting it to an orchestrator app. |
| [`docs/why-this-design.md`](docs/why-this-design.md) | Why the workflow is split the way it is, lined up with Anthropic's guide to multi-agent systems. |
| [`adapters/orca/`](adapters/orca/README.md) | The Orca manifest and prechecks for the automations. The [Orca plugins](https://github.com/moiz-imran/ratified-orca-plugins) have their own repo: a guard that enforces `roles.toml`, a Diff Tour editor for your read and a ticket board. |
| [`adapters/t3/`](adapters/t3/README.md) | The T3 Code manifest: the `t3 thread` lines `pipeline.py` prints for T3. |
| [`examples/document-followers/`](examples/document-followers/) | One small ticket worked end to end, with the file each step writes: moving a document shouldn't lose its followers. |
| [`eval/`](eval/README.md) | The evaluation harness: the workflow against one agent with a self-review, and one workflow version against another. |
| [`stack/`](https://moiz-imran.github.io/ratified/stack/) | The diagram above as a page. |
| [`deck/`](https://moiz-imran.github.io/ratified/deck/) | Slides from my talk *Building Agent Workflows for Better Code*, which presents this workflow. |

### Scripts

| Script | What it does |
|---|---|
| `review-gate.py` | The PreToolUse hook: blocks pushes and PR creation without a CLEAN receipt, full test-suite runs, and review briefs until `ticket.py ready` passes. Also writes receipts, the review page (`guide`) and the evidence archive. |
| `checks.py` | Runs a repo's lint, type check and the unit tests that touch the change (from `checks.toml`), marks each failure NEW or BASELINE against the base, and writes the receipt. |
| `round.py` | Saves a review round's snapshot, baseline diff and repair diff; verifies a later tree still matches. |
| `ticket.py` | `status` (where the ticket is, from files rather than memory), `ready` (the gate before a review), `recurring` (findings that survive repairs, and files cited by Blocking findings in two rounds in a row). |
| `pipeline.py` | `next` decides a ticket's next phase from its scratch folder, writes the brief and prints the command that starts it, with the agent and model from `roles.toml`. `status` prints every open ticket's phase as JSON. |
| `outcomes.py` | Appends validated per-round rows and summarises rounds, findings and human review across tickets. |
| `usage.py` | Adds up a ticket's Claude and Codex token use from the local transcripts. `--save` appends it to `usage.csv` before the transcripts go. |
| `probe.py` | Replays one read-only review on past snapshots where a human later found a bug, to test whether a rubric or skill change would have caught it. |
| `fieldrefs.py` | Lists every writer and reader of a stored field across repos, as a checklist for the investigation. |
| `raises.py` | Drafts the outcomes an external-service call can return, for the decision that says how each is handled. |
| `corpus-diff.py` | Runs a parser or matcher over a fixed set of real inputs before and after a repair, so silent behaviour changes show up. |

## Watch the gate first

One command shows the push gate at work in a throwaway repo, before you set anything up:

```sh
npx ratified demo
```

![The demo in a terminal: a push blocked before review, allowed after a CLEAN review, and blocked again after a later edit](stack/demo.gif)

A scripted builder and reviewer stand in for the agents, so it makes no model calls and spends no tokens. The gate, the checks, the saved rounds and the review records are the real scripts from this package. You see, in order:

1. The builder's change pass its checks and get saved as round 1.
2. `git push` blocked, because that tree has no CLEAN receipt.
3. A fresh reviewer return a Blocking finding.
4. The repair, a second review that comes back CLEAN, and a receipt for that exact tree.
5. The push allowed.
6. A one-line edit after the review, and the push blocked again.

It needs Git and Python 3.11 or newer. It runs in a temporary folder with its own `HOME`, so your setup is never touched, and it deletes what it made when it ends. `--keep` leaves the repo and ticket folder for you to look at, and `--fast` drops the pauses.

## Set it up

You need the agents your `roles.toml` names, Git, and Python 3.11 or newer. My defaults use [Claude Code](https://code.claude.com/docs/en/setup) and the [Codex CLI](https://github.com/openai/codex), signed in. macOS and Linux are tested; on Windows, use WSL.

```sh
npx ratified init --dry-run   # prints every change and writes nothing
npx ratified init             # add --host t3 if you use T3 Code instead of Orca
npx ratified doctor           # checks the install
```

`init` needs Node 20 or newer. It does these steps for Claude Code, Codex and Antigravity, when it finds them:

- It copies the playbook, scripts, skills and standards to `~/.ratified`.
- It copies the skills to each agent's skills folder.
- It adds the instructions as a marked block in each agent's instructions file, and leaves the rest of the file alone.
- It adds the gate hook to each agent's hooks file, and saves a copy of the file first.

Then finish by hand:

1. **Trust the hook in Codex.** Codex skips a new hook until you open `/hooks` and trust it.
2. **Choose the gated repos.** Every repo with an origin is gated from now on. See step 6 below.
3. **Describe your repos and roles**, as steps 2, 7, 8 and 9 below say. Put your changes in `bin/*.local.toml` files, which an update never touches.

To move to a newer version, run `npx ratified@latest update`. It keeps any file you edited and tells you about it. `--force` replaces those files after it saves a copy of each.

If you set this workflow up by hand in `~/agent-workflow` before, move that folder to `~/.ratified`. Then change the old path in your hooks and instructions files. `init` reports the files that still name it.

### Set it up by hand

Use this route to work from a Git checkout. `ratified` refuses to write into one.

1. **Get this repo** where the scripts and skills expect it:
   ```sh
   git clone https://github.com/moiz-imran/ratified ~/.ratified
   ```
2. **Choose who takes each role.** [`bin/roles.toml`](bin/roles.toml) has the defaults: an agent, a model and an effort per role. Put your own in `bin/roles.local.toml`.
3. **Add the instructions.** Merge [`templates/CLAUDE.md`](templates/CLAUDE.md) into the instructions file of the agent you talk to (`~/.claude/CLAUDE.md` for Claude Code). Merge [`templates/AGENTS.md`](templates/AGENTS.md) into the file of each agent that investigates or reviews (`~/.codex/AGENTS.md` for Codex). Then edit them.
4. **Install the skills** for each agent you use. Claude Code reads `~/.claude/skills`, and Codex reads `~/.agents/skills`:
   ```sh
   for d in ~/.claude/skills ~/.agents/skills; do mkdir -p $d && cp -R ~/.ratified/skills/* $d/; done
   ```
5. **Add the hooks.** Merge the `hooks` block from [`templates/settings.json`](templates/settings.json) into `~/.claude/settings.json` and [`templates/codex-hooks.json`](templates/codex-hooks.json) into `~/.codex/hooks.json`. For Antigravity, merge [`templates/agy-hooks.json`](templates/agy-hooks.json) into `~/.gemini/config/hooks.json`. Don't replace your files. Another agent needs `review-gate.py` as its own pre-tool hook, or its pushes aren't gated. Then check the gate:
   ```sh
   python3 -I ~/.ratified/bin/review-gate.py test
   ```
6. **Choose the gated repos** in `bin/gates.local.toml`, which extends [`bin/gates.toml`](bin/gates.toml). Every repo with an origin is gated by default. Add personal repos to `ignore_origins` or `ignore_paths`, or set `gate_origins` to gate only your organisations (`github.com/your-org/*`).
7. **Describe each repo's checks** in `bin/checks.local.toml`, in the format of [`bin/checks.toml`](bin/checks.toml): lint, type check and a unit-test command that takes `{tests}` or `{changed}`.
8. **Pick a route for child agents** from [`docs/hosts.md`](docs/hosts.md): the Codex plugin or `codex exec` in plain Claude Code, or your orchestrator app's own delegation.
9. **Optional, per client:** copy [`clients/example/review.md`](clients/example/review.md) to `clients/<origin owner>/review.md`. Without one, reviews use the generic rubric and the baselines in `standards/`.

## Try it

Ask your orchestrator for something real in a gated repo, for example: *"ABC-12: moving a document shouldn't lose its followers. Investigate first, then fix it."* Then watch for:

1. A planner brief that says read-only, then `map.md` and `spec.md` in `/tmp/ABC-12/`, with any open questions marked `NEEDS_DECISION`.
2. The orchestrator asking you, or recording, `D1` in `decisions.md`, and a plan review before coding.
3. A builder child writing the code, and `checks.py` passing on that tree.
4. `ticket.py ready` returning `READY`, then a reviewer and its verdict, recorded by `pipeline.py record-review` in the ledger with a status.
5. Findings going back to the builder, a delta review if a repair is large, and a final full review returning `CLEAN`.
6. `git push` refused until then; `review-gate.py guide --ticket ABC-12` opening the review page.

## What the gates do and don't do

- They block the literal commands `git push` and `gh pr create`, full `pytest` runs (no test file named), and review briefs that name `review-loop`, in gated repos only. They follow `cd`, `git -C` and leading `VAR=value`.
- The push gate compares the tree of the code being pushed against a CLEAN receipt for the same repository. Commit exactly what was reviewed, or the push is blocked. Two cases pass without a new review: a rebase or port whose change on the default branch (`origin/HEAD`, else `origin/main` or `origin/master`) matches a receipt's change, and an ancestor of a branch tip that has a receipt. A receipt written before this check has no recorded change, so only the second case works for it.
- They don't see a push or test run inside a script, alias, make target or another tool.
- Receipts are local files under `/tmp/agent-review-receipts`. The gates keep agents honest about the process; they don't prove the review was good, and they aren't tamper-proof.
- Each gate has an override that's logged: `REVIEW_GATE_SKIP="<reason>"` for a push, `PYTEST_GATE_SKIP="<reason>"` for a full test run, and a `Gate skip: <reason>` line in a review brief. The instructions say to use them only when you've approved.

## How it compares

ratified is the only tool here that blocks `git push` and `gh pr create` until a reviewer has passed the exact code being pushed. Each row comes from that project's own docs as of Dec 2026.

| Tool | Blocks push and PR | Tied to the exact code | Enforced by a hook or script | Any reviewer model | Repair loop |
|---|---|---|---|---|---|
| **ratified** | ✓ | ✓ | ✓ | ✓ | ✓ |
| [AWS AI-DLC](https://github.com/awslabs/aidlc-workflows) |  | ✓ | ✓ |  | ✓ (2 rounds, then you decide) |
| [BMAD Method](https://github.com/bmad-code-org/BMAD-METHOD) with [bmad-loop](https://github.com/bmad-code-org/bmad-loop) |  |  | ✓ | ✓ | ✓ (3 rounds) |
| [cc-sdd](https://github.com/gotalab/cc-sdd) |  |  |  |  | ✓ |
| [codex-review-loop](https://github.com/dheerg/codex-review-loop) |  | ✓ |  | ✓ | ✓ |
| [claude-review-loop](https://github.com/hamelsmu/claude-review-loop) |  |  | ✓ | Codex only |  |
| [CrossCheck](https://github.com/sburl/CrossCheck) |  |  |  | ✓ | ✓ |
| [OpenHands](https://github.com/OpenHands/OpenHands) |  |  |  | ✓ |  |
| [Superpowers](https://github.com/obra/superpowers) |  |  |  |  |  |

A blank cell means that tool's own docs don't describe it, not that it can't be done.

Several tools run a second reviewer, and a few tie its verdict to the code it saw. ratified puts that verdict on the push itself, as a PreToolUse hook in Claude Code, Codex and Antigravity, so the agent can't skip it. The hook only catches the literal commands, and [What the gates do and don't do](#what-the-gates-do-and-dont-do) lists what it misses.

## Keep private things private

Ticket folders, evidence archives, client add-ons with real names, and `outcomes.csv` stay on your machine. Put private config overrides in `bin/gates.local.toml`, `bin/checks.local.toml`, and `bin/roles.local.toml`. The `.gitignore` file excludes those overrides, runtime state, and `clients/*` except `clients/example/`.

To block private strings before a commit, enable `.githooks` and list one regex or literal per line in `.leak-patterns`:

```sh
git config core.hooksPath .githooks
```

## Development

There is no build step. From the repository root, with Python 3.11 or newer and ruff 0.17.6 (`pip install ruff==0.17.6`):

```sh
ruff check .
python3 -I bin/test_tools.py
python3 -I bin/review-gate.py test
python3 -B -m unittest discover -s eval/tests
npm test
```

To record the demo as a GIF, install [VHS](https://github.com/charmbracelet/vhs) and run `sh cli/record-demo.sh`. It packs this checkout, plays [`cli/demo.tape`](cli/demo.tape) and writes `stack/demo.gif`.

[CONTRIBUTING.md](CONTRIBUTING.md) lists every check that CI runs, and [TESTING.md](TESTING.md) says what each one covers and how to add a test. Agents that change this repo should read [`AGENTS.md`](AGENTS.md). It is not one of the templates you install.

## Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md). Report vulnerabilities privately, as [SECURITY.md](SECURITY.md) describes.

## Related

- [talk-deck](https://github.com/moiz-imran/fieldkit/tree/main/skills/talk-deck): the skill I used to build the slides.

## License

[MIT](LICENSE)
