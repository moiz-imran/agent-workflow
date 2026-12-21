# Ticket workflow

Read this before any ticket work in a gated repo: every repo with an origin, except those `~/agent-workflow/bin/gates.toml` (and optional `gates.local.toml`) ignores. The review cycle itself is defined in the `review-loop` skill; this file covers the orchestrator's side. Client conventions live in `~/agent-workflow/clients/<owner>/` (`<owner>` is the origin URL's owner in lower case): `review.md` for the review add-on, plus any notes there. Read them at the start of a ticket.

A new repo needs a `checks.toml` section (`~/agent-workflow/bin/checks.toml` or `checks.local.toml`) before its first round: `round.py save` needs a checks receipt. A new client needs `clients/<owner>/review.md` naming its rubrics, repo standards and related repos; without it the review uses the generic skills and the baseline in `~/agent-workflow/standards/`.

## Roles

This file names roles, never models. `~/agent-workflow/bin/roles.toml` (and optional `roles.local.toml`) says which agent, model and effort takes each role, and `pipeline.py` starts workers from it. Any agent can take any role. Give the reviewer a different model from the builder, so review doesn't share the builder's blind spots.

- **Orchestrator:** the thread the user talks to. It owns `decisions.md`, every question to the user, the gates in this file and dispatching. It writes product code only for the small repairs below, and it doesn't explore code. A question about the code goes to the phase's builder (before there is one, the planner) and comes back as `file:line` evidence; the orchestrator reads only those cited lines to check a claim.
- **Planner:** read-only on repos. In one pass it explores the codebase and writes `map.md` (under 15 KB), `map-fieldrefs.md` and `spec.md` (under 15 KB) from any downloaded design doc and `decisions.md`, proposing ordered dependent slices when the change is large. When the planner's agent is out of quota, a builder or the orchestrator does it instead.
- **Builder:** one child per phase, started and messaged through your host's route (`docs/hosts.md`). The phases are implementation with all its repair rounds, then rollout (dev run, PR, release pick). Every repair round of a phase goes to that phase's builder; a new phase gets a new builder. The brief gives the checkout, base, the phase's goal, the decision numbers in force and the scratch folder, and says to read this playbook.
- **Cross-repo tickets:** one builder per repo, started in that repo's own checkout. Its brief has one `Checkout:` line. The other repos are `Related:`, read but never edited. Record the contract between the repos in `spec.md` and `decisions.md` before the first builder starts. Do one repo at a time. Start with the repo whose contract the others consume (backend before frontend). That repo goes through its build and review rounds to CLEAN before the next repo's builder starts. The next builder builds against the CLEAN code. If it finds the contract wrong, it stops with `NEEDS_DECISION`. `pipeline.py` does this in `--repo` order.
- **Small repairs:** a builder turn costs more than a small fix. So the orchestrator may repair a Blocking or Should-fix finding itself when all of these are true:
  - the fix changes one file and fewer than 10 lines;
  - the fix changes no decision, contract or public interface;
  - the fix needs no code reading beyond the lines the finding cites.

  It then follows Repairing findings, as a builder would. Before the next repair, it tells the phase's builder which files it changed. Every other finding goes to the phase's builder. On a ticket this rule replaces CLAUDE.md's "do small tasks directly".
- A builder never makes a consequential product, contract, security, migration or scope decision, cuts scope or asks the user anything. It stops and returns those questions as `NEEDS_DECISION` items. For minor reversible UI wording, labels and layout not stated in the spec, it follows existing codebase conventions.
- A builder keeps what a shared helper returns to its existing callers. When the change needs new behaviour, it adds new code next to the helper.
- Code never cites workflow IDs (`D12`, `F47`, round numbers, scratch files) in comments, docstrings or test names. It states the reason in plain words. Reviewers flag any such reference as a Nit.
- **Reviewer:** fresh and read-only, started directly by `pipeline.py next`. It returns a structured JSON verdict validated and recorded deterministically by `pipeline.py record-review` (no separate LLM review controller).
- **Context budget:** every turn in a thread re-reads its whole context, so the orchestrator's thread stays small.
  - One orchestrator thread per ticket. A new ticket starts a new thread; `ticket.py status`, `decisions.md`, `spec.md` and the ledgers carry the state.
  - Read results, not files: act on the acceptance packet or builder report, and open a ledger or report only at the lines a decision needs.
  - Work that takes many tool calls (exploring code, probes, log or data digging) goes to a fresh child, never the orchestrator.
- **Ticket text:** after `pipeline.py init`, save the ticket text as the user gave it to `/tmp/<ticket>/ticket.md`. Every brief points workers to it. `pipeline.py next` stops until it exists.
- **Next step:** `python3 -I ~/agent-workflow/bin/pipeline.py next --ticket <ticket>` decides the next phase from the scratch folder. It writes the phase's brief to `/tmp/<ticket>/briefs/` and prints the command that starts it (`docs/hosts.md` gives the host route). Use it instead of writing briefs by hand. Add ticket-specific context below the header it writes. `STOP` means a decision is yours or the user's.
  - `DONE human review` means every repo is CLEAN and pushed, so the PR waits on the team's review. A tree pushed under an approved `REVIEW_GATE_SKIP` counts as CLEAN. The orchestrator records the reviewers' verdict as its human row (`outcomes.csv` under Scratch files).
- **Status:** answer "where are we" from `python3 -I ~/agent-workflow/bin/ticket.py status --ticket <ticket> --repo <checkout>`, not from memory. Where the host has a board (`docs/hosts.md`), keep the ticket's column in step with its phase.
- **Accepting a builder result:** check it against evidence, not its summary. That means the `checks.py` receipt (`/tmp/<ticket>/checks/<repo>-result.json`) for the current tree (`python3 -I ~/agent-workflow/bin/round.py verify --ticket <ticket> --round <n> --repo <checkout>`), the saved round and the ledger. A claim without evidence is unfinished.

## Scratch files

One scratch directory per ticket, outside every repo: `/tmp/<ticket>/`. Never commit it or cite its paths in tickets, wiki pages or PRs. `<repo>` is always the repository's directory name (for example `billing-service`).

- **`map.md`**: the read-only investigation handoff from the planner.
  - Skip it for a small ticket: one repo, the orchestrator can name the files to change and the check commands from the ticket and a quick read, and there is no open question. Put base, scope and checks straight into the briefs instead.
- **`design.md`**: the design check for a small ticket, written by the orchestrator before the first build. `pipeline.py next` stops until it exists.
  - A ticket can tie a new step to existing code with words such as "after", "on top of" or "the same as". For each such step, name that code (`path:line`) and the form of its output.
  - Say whether the new step can work on that output. An example of a failure: the step needs line starts, but the existing code returns a flat list of words.
  - List each existing step that works on the same input as the new step, such as an existing strip or normalisation. Say whether the ticket settles how the two combine: which runs first, and whether both apply. An example: a new label strip and the existing citation strip both remove text at a line start.
  - For each combination the ticket settles, quote the ticket sentence. A quote settles it only when it names that existing step or its output. A general word such as "normalisation" does not say whether an existing strip is part of it.
  - When no quote settles how they combine, write `- Ask <n>: <question>` with options and a recommendation. Do not choose for the user: each review round would find new bugs where the two steps meet.
  - When the step can't work on it, record the plan in `decisions.md` or return a `NEEDS_DECISION` item. Do not leave the choice to the builder.
  - Write `No ties to existing code` when the ticket has none.
  - Otherwise it holds: pinned base SHAs; `path:line` evidence; current behaviour; a summary of the writers and readers of any stored data the ticket changes; options with a recommendation; exact check commands. It ends with the `NEEDS_DECISION` list.
  - `map.md` stays under 15 KB: every builder turn re-reads it.
  - **`map-fieldrefs.md`** holds the full writers and readers list (`path:line` each). It starts from `python3 -I ~/agent-workflow/bin/fieldrefs.py --field <camelName> --field <snake_name> <repo> [<repo> …]`, run for each stored field the ticket changes (both the camelCase and snake_case spellings) across every affected repo. The planner brief asks for it. Every row is marked writer, reader or not relevant, with a reason. A row listed as "too common" is checked by hand. Builders grep this file and don't read it whole.
- **`spec.md`**: the target-state contract written by the planner before coding.
  - Skip it for a small ticket that skips `map.md`.
  - When a ticket depends on an external design doc (such as an RFC or design page), download it locally into the scratch folder (`design-page-v<n>.md`) as input. Reconcile it against `map.md` into `spec.md`; never treat an unreconciled external doc as the spec.
  - The planner lists in `spec.md` how each new step combines with existing steps on the same input, with the quote rule `design.md` uses. A combination that no quote settles gets a `- Ask <n>:` line.
  - Before the first build, `pipeline.py next` stops while an `Ask <n>` line (with or without the leading `- `) in `design.md`, `map.md`, `spec.md` or `plan-review.md` has no answer. Ask the user each question. Record each answer in `decisions.md` as `- Ask <n>: <answer>. Approved by user <date>`.
  - Record an answer only for an Ask the user's reply names. A general "Approved" does not answer an Ask it doesn't name: ask that one again.
  - `pipeline.json` keeps every Ask once `pipeline.py next` sees it. Renaming or deleting the line does not clear it. Only an approved answer does.
  - `spec.md` stays under 15 KB. It holds: target behaviour; frozen data, API and event contracts; error, retry and idempotency handling; and, when the change is large, an ordered slice plan.
  - **Slice split rule:** propose ordered dependent slices when one repo's planned change is large (more than ~10 files or ~500 lines, or mixing distinct layers such as schema/migration, core logic and feature-flag/config rollout). After `plan-review` confirms the slices, register them with `python3 -I ~/agent-workflow/bin/pipeline.py set --ticket <ticket> --repo <checkout> --slices <s1,s2,…>`. `pipeline.py` then runs each slice through its own build and review cycle against the previous slice's committed `CLEAN` SHA (`pipeline.py advance-slice --ticket <ticket> --repo <checkout>` after committing each `CLEAN` slice), followed by one final integration review against the original ticket base. Never build multiple slices before reviewing the first. All slices share the parent ticket's `map.md`, `decisions.md` and `spec.md`.
  - If a mid-ticket decision changes a contract, the orchestrator updates `spec.md` (and records why in `decisions.md`) before the next build or review round.
- **`decisions.md`**: the orchestrator's binding decisions, `D1`, `D2`…, one per `NEEDS_DECISION` item. Review findings keep `F` numbers; briefs cite decisions by number.
  - Scope cuts and known bugs left for a follow-up need `Approved by user <date>` (see CLAUDE.md). Where the host has decision gates (`docs/hosts.md`), ask through one, so the blocked task waits visibly until the user answers.
  - A decision that rests on something the user said is checked against the code first. If the code disagrees, show the user the evidence before recording it.
  - Before writing code that calls an external service or sorts its errors, run `python3 -I ~/agent-workflow/bin/raises.py <client module or package>` for a first draft, then record one entry listing every outcome the call can return (success, not found, validation refusal, auth failure, timeout or transient error, malformed response, and any service-specific codes) and what the code does for each. Tests cover each row, and the review brief cites the entry.
  - When a decision changes, mark the old entry `SUPERSEDED` and put the current answer directly below it.
- **`outcomes.csv`**: one row per review round, no header: `date,ticket,repo,round,snapshot,blocking,should_fix,accepted,rejected,repair_regressions,status,human_changes_requested,human_bugs_found,pr_lines,workflow`. `date` is `YYYY-MM-DD`. `outcomes.py` fills in `workflow`: a hash of the playbook, tools, standards, client rubrics and review skills. On tickets, `pipeline.py record-review` writes each review round's row from the reviewer's JSON verdict. Outside `pipeline.py`, whoever runs a review round writes its row with `python3 -I ~/agent-workflow/bin/outcomes.py add --ticket <ticket> --repo <checkout> --round <n> --snapshot <tree> --status <status> --blocking <n> --should-fix <n>`. Both leave the three human columns blank. `round.py save` refuses the next round until the previous one has a row.
  - After a PR's human review, the orchestrator appends one row (`python3 -I ~/agent-workflow/bin/outcomes.py add --ticket <ticket> --repo <checkout> --round human --status <status> --human-changes <n> --human-bugs <n> --pr-lines <n> --change "<category>: <what the reviewer asked>"`) with `round` = `human`, `status` = `APPROVED`, `CHANGES_REQUESTED` or `NO_REVIEW`, and the last three columns filled in. Give one `--change` per requested change. `outcomes.py add` refuses the row when the count differs from `--human-changes`. Use a short category such as `bug`, `test`, `design`, `contract`, `naming`, `docs`, `style` or `scope`. The changes go to `/tmp/<ticket>/human-changes.csv`, and `outcomes.py stats` lists them by category. `--pr-lines` is the PR's added plus deleted lines: `gh pr view <n> --json additions,deletions -q '.additions+.deletions'`. Then run `python3 -I ~/agent-workflow/bin/usage.py --ticket <ticket> --save`. It saves the ticket's token use to `usage.csv`. Run it before you delete the ticket's workspace, because some hosts delete the transcripts it reads. `adapters/orca/due.py human-rows` finds any human row this step missed.
  - For each change the human requested, ask whether a review-skill rule would have caught it. When the same kind of comment shows up a second time, propose that rule to the user.
- **`<repo>-baseline.diff`**: `git diff --binary <base> -- .`, saved before each review round and named in the brief.
- **`<repo>-review-ledger.md`**: one ledger per repo, appended each round.
- Cross-ticket stats (rounds, findings, human results, Codex tokens per ticket, when Codex takes a role): `python3 -I ~/agent-workflow/bin/outcomes.py stats --since <date>`.
- **`<audience>-report.md`**: only when a product call is needed. One table, a recommendation per row.

## Before coding

Skip this section for a small ticket without a `map.md`. Write `design.md` (Scratch files) instead.

1. Fetch any external design doc into `/tmp/<ticket>/`, then run the **planner** (`pipeline.py next`) to explore the codebase and write `/tmp/<ticket>/map.md`, `/tmp/<ticket>/map-fieldrefs.md` and `/tmp/<ticket>/spec.md` (under 15 KB) in one pass, with frozen contracts and—when the change is large—an ordered slice plan.
2. Confirm every row of the fieldrefs checklist is marked (`cat /tmp/<ticket>/map*.md | grep -c -- '- \[ \]'` prints 0).
3. Plan review: a fresh subagent of the orchestrator's own host (in Claude Code, the `Agent` tool, `general-purpose`, not a fork) reviews `spec.md`, `map.md`, `decisions.md` and the ticket. It may read the code but doesn't edit anything. It reports:
   - writers, readers, inserts and copies of each changed record that the lists miss;
   - failure modes with no planned handling;
   - for every new mechanism a decision adds (a field, counter, cache, lock, script), each path that creates, copies or writes the records it touches, and what happens to it there;
   - places where code could meet the written spec and decisions and still break the ticket's intent;
   - user-visible wording, labels, layout or data bindings that the ticket, `spec.md` and `decisions.md` leave open;
   - whether each proposed slice has a stable boundary contract and can compile and pass `checks.py` on its own;
   - for each combination row in `spec.md`, whether its quote names the existing step. A row whose quote does not becomes a question.

   The reviewer writes each question for the user as `- Ask <n>: <question>`, numbered after the Ask lines in `spec.md`.
4. Save the report as `/tmp/<ticket>/plan-review.md`. Update `spec.md`, `map.md` and `decisions.md` from it. Ask the user every open question and confirm any proposed slice split before the first builder starts, then start coding.

Run step 3 again before coding any decision that adds a new mechanism mid-ticket.

## After implementing

- Before the first review round, the builder writes `/tmp/<ticket>/<repo>-failure-modes.md`. It lists each new input, write path and event the change adds. For each one it says how the code handles malformed input, a partial failure and a replay or duplicate, and names the test for it. It uses the client add-on's standards and rubric (the reviewer's rules) as the checklist. `ticket.py ready` refuses a round without this file.
- Before every review round, including after a repair, the builder checks docs in one pass. It lists each behavior the change adds, changes or removes. It searches the repo's docs, runbooks, docstrings, comments and test names for each behavior. It fixes every stale description in that pass, not only the one a reviewer cited. The repair note lists the files it fixed.
- Before every review round, including after a repair, run `python3 -I ~/agent-workflow/bin/checks.py run --repo <checkout> --ticket <ticket> --base <base>` and fix every `NEW` failure first. It runs lint, mypy and the unit tests that touch the change. Never run the full unit suite locally: CI runs it after the push. Then save the round (it refuses without a passing receipt for the current code) with `python3 -I ~/agent-workflow/bin/round.py save --ticket <ticket> --round <n> --repo <checkout> --base <base>` (`<n>` is one more than the last round `ticket.py status` shows) and run `python3 -I ~/agent-workflow/bin/ticket.py ready --ticket <ticket> --repo <checkout>`, with `--final` before the final review. Send the review only on `READY`. A hook runs the same check on every brief that names a `review_skills` entry and blocks it unless `ticket.py ready` passes, so a review brief carries `Ticket: <ticket>`, one `Checkout: <absolute path>` line per repo and, for the final review, `Final: yes`. For each repo in the add-on's related repos that the ticket reads but doesn't change, the brief also carries `Related: <absolute path>`. The same hook blocks full pytest runs in gated repos.
- Delegate the independent read-only reviewer via `pipeline.py next`, then record its structured JSON verdict with `pipeline.py record-review`. Default to internal working-tree review (committed, staged, unstaged and relevant untracked changes). The reviewer owns review and tests under the rubrics the client add-on names and never edits the checkout. Required findings go back to the phase's builder (Repairs, below). Minor and Nit findings left by a `CLEAN` round stay visible in `review-guide.json` for the human reviewer. Substantive post-CLEAN edits reopen review. Trivial deltas keep `CLEAN` once `checks.py` passes (see Accepting and shipping). Nothing is published between local repairs.
- **Triage each round's required findings.** Codex reviewers raise more findings than a human would keep. So before a repair, the orchestrator reads the lines each new Blocking and Should-fix finding of that round cites. Findings from earlier rounds stay with the reviewers, who resolve or withdraw them. It writes a triage file that marks each one `keep`, `downgrade` or `drop`, and records it with `pipeline.py record-review --triage <file>` (format in `bin/pipeline.py`). Rules:
  - Drop or downgrade a finding that fails the realistic-path bar, that a recorded decision already settles, or that the late-round rule makes optional (review-loop step 3).
  - Each drop or downgrade needs `path:line` evidence and a reason.
  - A finding the reviewer marked `requirement: true` needs `Approved by user <date>` in the reason.
  - Keep a finding when you are unsure.

  The reviewer's verdict file stays unchanged. The ledger, the round status and `outcomes.csv` use the triaged severities. When no required finding remains, the round becomes `CLEAN` (full review) or `DELTA_PASS` (delta). The repair brief lists only the kept findings. The next reviewer sees the `triage:` lines and raises a dropped finding again only with new evidence. Copy each dropped or downgraded finding into the `pushback` list of `review-guide.json`.
- `INCOMPLETE` and `NEEDS_DECISION` are unfinished: resolve the concrete dependency before continuing.
  - For `INCOMPLETE` round `<n>`, check out the related repo and add its path to `related` in `/tmp/<ticket>/pipeline.json`, or record in `decisions.md` where the contract comes from instead.
  - Then add `- Resolved r<n>: <how>` to `decisions.md`. `pipeline.py next` then reruns the review in full on the same code.
  - Don't automatically restart an unchanged failed or budget-exhausted cycle.
- Stop repairing when the same area keeps failing. `ticket.py` warns and `pipeline.py next` prints `STOP` when either is true:
  - a finding ID comes back in 3 rounds;
  - one file is cited by Blocking findings in two rounds in a row. Reviewers renumber a repeat each round, so this test uses the file. Should-fix findings and `triage:` lines don't count.

  Find the assumption or requirement nobody has stated that those findings depend on, and ask the user to choose: redesign the area, put the file back to base and add new code beside it, or narrow the scope. Record the answer as `Repeat r<n>: <choice>. Approved by user <date>` in `decisions.md`, where `<n>` is the last reviewed round. The check then ignores rounds up to `<n>`.
- `ticket.py ready` refuses a round past 10 for one repo. Treat it like a recurring finding: stop, find the unstated requirement or decision, and ask the user. Go on only with `Round cap <n>: Approved by user <date>` in `decisions.md`.
- Before the final review, the change runs once where it will really run: a dev deploy, a dev run of the job or script, or a smoke call. Record the run link and result in `/tmp/<ticket>/real-run.md` and give it to the reviewer. If nothing can run for real, add a `No real run: <reason>` line to `decisions.md`.

## Repairing findings

1. When a finding names a cause, fix the cause. Examples of a cause: a step runs at the wrong point, or reads the wrong input (such as raw text before the existing normalisation).
   - Move or change that step. Then test the reported examples against the changed step.
   - Do not add more cases or patterns to the old step. That fixes only the examples, and the next review finds more.
2. Before repairing a finding, search the scope for the same kind of bug (the same pattern, input shape or edge). Fix every instance in that repair and add a test for each one. List the instances in the repair note, and add each new failure mode to `<repo>-failure-modes.md`.
3. The ticket decides which inputs the new behaviour covers. The base code does not decide. For each input that a finding disputes, the orchestrator reads the ticket text and the existing code the ticket names:
   - When the ticket covers the input, implement what the ticket says, even if the rule gets wider.
   - When the ticket excludes the input, make the new rule stricter.
   - When the ticket does not settle it, return a `NEEDS_DECISION` item. Do not choose the base behaviour without asking.
4. Run `checks.py` (above); it picks the tests that touch the repair.
5. Save the repair diff and new round snapshot with `round.py save` (writes `/tmp/<ticket>/<repo>-round-<n>.diff`).
6. Run `pipeline.py next` to launch the next review, then record its verdict with `pipeline.py record-review`.

`pipeline.py next` picks the review type from the saved repair diff:
- A repair over 50 changed lines or 3 files, or one that changes a file an earlier repair changed, gets a delta review first. A delta reviews only the repair. A delta with required findings comes back as `FINDINGS` or `NEEDS_DECISION`. A clean delta (`DELTA_PASS`) leads to the final full review.
- Any other repair goes straight to the final full review (`Final: yes`), with the open findings to verify.

`pipeline.py next --final` forces the final full review. Use it when the repair changed scope, a public contract, the architecture or a decision.

## Accepting and shipping

- `CLEAN` needs zero Blocking/Should-fix, full independent coverage and passing required checks on the same final snapshot, with rubric severities mapped as the client add-on says; minor findings and nits stay visible but optional.
- After accepting `CLEAN`, run `python3 -I ~/agent-workflow/bin/review-gate.py guide --ticket <ticket>` from the checkout. It writes `review.html`, `pr.md` and the optional tour file `<checkout>/.orca/difftour/<ticket>.difftour.json`, which git ignores (readable in Orca via `adapters/orca/difftour/`), and opens `review.html` (Traceability, Diff and Audit views) in the browser on macOS. Use `pr.md` as the base of the PR description. It also copies the ledgers, decisions, guide, `outcomes.csv` and receipt to `~/agent-workflow/clients/<origin owner>/evidence/<ticket>/<checkout>-<tree>/`. Never commit or publish that folder.
- A PreToolUse gate blocks `git push` and `gh pr create` in gated repos unless the exact code has a CLEAN receipt. Code that already passed review also passes, and the gate logs it as `auto:` in `gate-overrides.log`. That covers a rebase or a port whose change on `origin/main` matches a receipt, a lower branch of a stack whose top has a receipt, and a trivial post-CLEAN delta (Python formatting, comments, import order, and undecorated return or local annotations, JS/TS whitespace and comments outside strings, regexes and template text (not `.jsx`/`.tsx`), comment-only edits in other supported files, or up to 15 changed lines in existing test or `.md`/`.mdx`/`.rst` doc files, with passing `checks.py` and zero integrity flags). Both `pipeline.py advance-slice` and the push gate diff against the original reviewed tree so edits cannot chain. Use `REVIEW_GATE_SKIP="<reason>"` only when the user explicitly approved skipping that review.
- Human-requested fixes are new code: save the fix diff since the reviewed head and run a review round via `pipeline.py next`. A fix that changes a contract or a decision gets a full review.
- After an authorized publication, check that head, base, the reviewed scope and the design/contract evidence still match; otherwise review the new head. Local acceptance never establishes a PR verdict, and internal rounds never publish or ask verdict questions.
- Report each child's work and any incomplete verification plainly. Keep the optional plugin Stop review gate disabled.

## Lessons

- Read related prior PRs and existing patterns before designing, not halfway through.
- Whenever an event or API shape changes, validate real producer payloads against the consumer schema.
- Never run a formatter on the whole repo; revert anything it touched outside the change set.
