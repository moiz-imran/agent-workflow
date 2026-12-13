---
name: fe-review
description: Review a frontend PR or a ticket's frontend working tree across quality, standards and simplicity, and report one combined review. Standards are the frontend baseline plus the repo's own, as the client add-on says. Internal working-tree rounds return findings only; PR reviews are approval-gated before anything is posted.
---

# Frontend Review

Arguments: `$ARGUMENTS`: optional `--internal`, plus either `--working-tree` (optional `--base <ref>`) or a PR number. Parse flags before using the remaining PR number in commands. (Agents without argument substitution: use the explicit target given.) If blank, review the committed current branch diff against main.

## Client add-on

Read `~/agent-workflow/clients/<owner>/review.md`, where `<owner>` is the owner part of the checkout's origin URL in lower case. It may name: standards docs and checklist skills per kind of change, nit rules, related repos, and design-doc sources. With no add-on, use the defaults below and say in the review that no add-on exists.

## Standards layers

Read both layers in full (every section, not a keyword search) at the reviewed revision:

1. **Baseline:** `~/agent-workflow/standards/frontend.md`.
2. **Repo layer:** the frontend docs and checklist skills the add-on lists. With no add-on, the repo's `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md` and any `docs/*STANDARDS*` file. Run any checklist skill it names (Skill tool in Claude Code; read its `SKILL.md` in full in Codex).

Where both layers cover the same topic, the repo layer wins. A direct contradiction goes in the ledger or review notes, never as a finding. Each standards finding cites its source: `baseline §<n>` or the repo doc's section. A finding backed only by the baseline is a minor WARN unless it is marked **(major)** there or meets the major bar on its own.

## Internal review (`--internal`)

For automated rounds, `--internal` takes precedence over the posting, question and attach steps below. Keep all quality, standards, simplicity, prior-round and contract checks inside the delegated reviewer worker. This mode reports only: no edits, commits, pushes, GitHub writes (including pending reviews) or verdict questions. Missing inputs or tool access make the round incomplete; report them without interactive questions. Underlying skills inherit these restrictions.

Read the repo instructions, both standards layers and the full source, callers and tests needed to substantiate findings. Read supplied prior internal findings and resolutions and any PR reviews and replies. Full reviews cover the complete current target; targeted repair verification alone cannot establish `complete=true`. Reuse unchanged evidence within a cycle by recorded revision; refresh changed inputs and revalidate contract sources for final acceptance. Keep detailed evidence in the controller's scratch ledger.

Use the `gh` CLI for GitHub. For an internal PR review, record head and base SHAs and read files through `gh api` pinned to the head SHA in the PR's head repository (`--method GET` when passing `ref` as a field). Never substitute an unrelated local checkout. Re-check both refs before returning.

Return compact categorized findings and the verdict table, then one JSON summary (actual counts):

```json
{"mode":"internal","target":"PR or working tree","revision":"head SHA or snapshot identity","complete":false,"blocking":null,"should_fix":null,"minor_warn":null,"nit":null,"question":null,"unverified":["missing source or check"]}
```

`blocking` counts CRITICAL findings; `should_fix` counts major WARNs, including standards and simplicity findings that meet the major bar. Minor WARNs and nits are optional unless the user requires them. Count each finding once. `complete=true` requires full coverage of an unchanged target; zero means reviewed and clear, never unknown. Include file:line, severity, evidence and a concrete fix for each finding.

## Setup: get the diff

**`--working-tree` (no PR number):** review the full implementation against the merge-base with `main` (or `--base <ref>`): committed, staged, unstaged and relevant non-ignored untracked files. Never stage files to make a diff.

```bash
review_base=$(git merge-base main HEAD)
git rev-parse HEAD
git status --short
git diff --binary "$review_base" --
git ls-files --others --exclude-standard
```

Capture a snapshot identity from HEAD plus a digest of the tracked diff and reviewed untracked paths and contents, and capture it again before returning. If the base can't resolve, report incomplete. `--working-tree` never enters the posting steps.

**PR number:** the controller runs only these, then hands off to the gatherer:

```bash
gh pr view $ARGUMENTS --json title,body,url,baseRefName,headRefName,baseRefOid,headRefOid,additions,deletions,changedFiles,author
gh api user --jq '.login'
gh pr checks $ARGUMENTS
```

The gatherer fetches the diff itself (`gh pr diff`, pinned to the recorded head SHA).

**Blank:** the gatherer runs `git log main...HEAD --oneline` and `git diff main...HEAD`.

**Link the PR (manual PR mode only, same turn as `gh pr view`, re-reviews too).** In T3 Code, load `select:mcp__t3-code__link_pull_request,mcp__t3-code__t3_thread_update`, call `link_pull_request` with the PR URL and rename the thread `PR Review #<n>: <short subject>`. In the Claude desktop app, use `mcp__ccd_pr__get_status` and `mcp__ccd_pr__bind_pr` instead. In Orca (`ORCA_AGENT_SESSION_ID` is set), run `orca chat rename --name "PR Review #<n>: <short subject>"`. If the tools don't load after one retry, say so and continue. On another host that can link a PR to the thread, do it here; otherwise skip this step.

## Re-review: read the previous round

If the PR already has a review (or the user says "re-review"), read prior findings and the developers' replies first:

```bash
gh api repos/{owner}/{repo}/pulls/<n>/reviews --jq '.[] | {id, state, user: .user.login, body}'
gh api repos/{owner}/{repo}/pulls/<n>/comments --jq '.[] | {path, line, in_reply_to_id, user: .user.login, body}'
```

- Fixed: verify and drop it.
- Disagreed or explained: treat as context; re-raise only if the reasoning is factually wrong, and say why.
- No reply and not fixed: re-raise, marked `(unaddressed from previous round)`.
- Fixed as the finding asked: closed. A new concern about that fix is a new finding and must pass the realistic-path bar on its own.

When you brief the gatherer for a re-review, give it the prior findings and replies. Do not ask it to look again at a finding that is closed.

## Contracts with related repos

If the diff crosses into another repo (request/response types, endpoint paths, query params, enum values, event or message shapes, shared schemas), verify it against that repo's code:

- If the ticket also changes that repo, use the brief's `Checkout:` line for it; otherwise the brief's `Related:` line; outside the loop, the path the add-on's related repos list gives.
- Record that repo's HEAD and whether it has uncommitted changes.
- A mismatch is CRITICAL: it fails at runtime, not at build.
- No checkout available means the contract is unverified, and the review is `INCOMPLETE`.

## Gather findings

**A reviewer worker gathers the findings in every mode, unless the user says otherwise in this request.** Start it as the `reviewer` role in `~/agent-workflow/bin/roles.toml`, through your host's route (`~/agent-workflow/delegation.md` gives it). If you are already that worker, do it here. One self-contained read-only brief: repo, PR number or working-tree target, head and base SHAs, current GitHub user and author, CI result, mode, prior-round context, the add-on path and any `Checkout:`/`Related:` lines. The gatherer never writes to GitHub. If the reviewer's agent is unavailable or the delegation fails, stop and tell the user.

The gatherer runs all three angles and returns one combined finding set:

1. **Quality:** the `code-review-and-quality` skill if installed, otherwise this repo's `review-rubric` skill (correctness, edge cases, error handling).
2. **Standards:** both layers above, plus any checklist skill the add-on names.
3. **Simplicity:** the `ponytail-review` skill if installed (in Codex, the newest `~/.claude/plugins/cache/ponytail/ponytail/*/skills/ponytail-review/SKILL.md`); otherwise a plain pass for code that can be deleted, reused or made shorter. Report these in plain terms, as what to cut and why; never name the tool.

Coverage record: each skill and the path read; each standards doc with its line count and the lines read; head and base SHAs; each related repo's revision. A missing record, a skipped skill or a standards doc not read in full means `INCOMPLETE`.

**Checks.** Don't run typecheck, lint, build or tests: review by reading. For a PR, cite `gh pr checks`: passing CI counts as verified; failing CI is a finding naming the job, subject to the audit exception. Inside the review loop, `checks.py` owns the checks; cite its receipt if the brief gives one. Otherwise say the checks were not run.

**Dependency-audit exception.** A failing dependency audit is a finding only when the diff changes packages (including lockfile versions) and the audit output shows those changes caused it. Otherwise report it under `### CI` with the job link, outside the counts and verdict, and mention that merge rules may still block.

## Verdict

One severity-ranked list under **Quality**, **Standards** and **Simplicity**, with no mention of passes or underlying skills.

| | Count |
|---|---|
| CRITICAL findings | n |
| WARN findings (major / minor) | n / n |
| Standards violations | n |
| Simplicity flags | n |

- **major WARN:** likely wrong behaviour on a realistic path, data loss, broken accessibility (a break of a rule in baseline §7 or the repo layer's accessibility section), a security or performance regression, or a standards break that causes one of those.
- **minor WARN:** works today but fragile, unclear or off-standard.
- Standards and simplicity findings are WARNs, minor unless they meet the major bar. Nits never count; the add-on may name more nit rules.

**Realistic-path bar:** Every **CRITICAL** and **major WARN** finding must have a trigger from real data, a published contract, or a normal user action. Do not raise a finding for synthetic inputs that no real backend or user can send. Do not raise a finding for a narrow race condition or a mid-write crash without a written requirement. A write that can overwrite another writer's change on a normal concurrent path (no compare-and-set or version check) is not a narrow race. It meets the bar. If you cannot confirm whether a real source emits a shape, ask a **Question**. If tests already cover working code, report extra mutation-test variants as **Nit** at most. In `--internal` mode, do not raise speculative findings.

**Edge inputs:** a finding about an unusual input value needs a cited real record, log line, fixture or contract that shows the value occurs. Unusual values include a boundary size, an old or extreme date, a rare time zone and every retry failing. Without that citation, report the finding as a **Question** or a minor WARN. These examples do not qualify on their own: a document 37 bytes under the 16 MiB BSON limit, a date before 1900 or in year 0001, and all three compare-and-swap attempts conflicting.

**Check the gatherer's findings (manual PR mode only).** Before you print the verdict, apply the realistic-path bar and the re-review rules to each finding the gatherer returns. Drop each finding that fails them. List the dropped findings with a one-line reason in chat, never in the posted review.

Applied in order:

- `INCOMPLETE`: a required source, contract check or angle is unverified. Keep known findings visible.
- `BLOCK` (Request changes): any CRITICAL or major WARN.
- `APPROVE`: otherwise; list minor WARNs as non-blocking notes.

## Post to GitHub

**Manual PR mode only; skip with `--internal` or `--working-tree`.** Always run this step for a PR number; don't wait to be asked.

**On a client's PR, word baseline-only findings as plain reasoning** (what goes wrong and the fix) without citing the baseline doc. Cite repo-layer sections as usual.

Print the full findings in chat first, then use `AskUserQuestion` to ask how to submit:

- Incomplete coverage: recommend **Don't post**; offer Pending. Never offer Approve.
- The author is the current GitHub user: offer only **Don't post** (recommended) and Pending.
- Otherwise, recommend the option matching the verdict.
- Never recommend Pending.

Options: **Request changes** (`event=REQUEST_CHANGES`), **Approve** (`event=APPROVE`), **Pending** (omit `event`), **Don't post**.

Rules: inline comments for every finding tied to a line (diff position, not line number); `suggestion` blocks wherever the fix is known; the body uses the template below.

```markdown
## Review Summary

**Verdict:** <BLOCK | APPROVE | INCOMPLETE>

| | Count |
|---|---|
| CRITICAL findings | n |
| WARN findings (major / minor) | n / n |
| Standards violations | n |
| Simplicity flags | n |

### Quality
### Standards
### Simplicity
### Nits
### Contracts
- <verified against `<repo>@<sha>`, "No contract changes." or "Related repo not available: unverified.">
### Previous Round
- <resolved: n, still open: n; omit on a first review>

---
*Inline comments below cover findings tied to specific lines.*
```

Omit sections that don't apply; always keep the table.

```bash
gh repo view --json nameWithOwner --jq '.nameWithOwner'
gh pr view <n> --json headRefOid --jq '.headRefOid'   # re-check: a moved head makes the review stale
gh api repos/{owner}/{repo}/pulls/<n>/reviews --method POST \
  --field commit_id=<sha> --field body="<body>" \
  --field "comments[][path]=<file>" --field "comments[][position]=<pos>" --field "comments[][body]=<comment>"
# add --field event=REQUEST_CHANGES or event=APPROVE per the user's choice; omit it for Pending
```

With no PR number in blank mode, tell the user to pass one or open a PR; internal and working-tree rounds just return their report.
