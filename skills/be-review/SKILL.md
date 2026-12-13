---
name: be-review
description: Review a backend PR or a ticket's backend working tree against the backend baseline, the repo's own conventions, the client's rules and relevant design docs. Standalone PR reviews prepare approval-gated inline GitHub comments; internal rounds return findings without publishing.
argument-hint: "[--internal] [--working-tree [--base <ref>] | PR# | repo#PR# | PR URL]"
---

# Backend Review

Standalone reviews target a **GitHub PR** and prepare inline comments for approval. Automated internal rounds may instead review an explicit local working-tree snapshot. Both use the same standards, design docs and rules.

## Setup

- **GitHub CLI:** `gh pr` and `gh api` for PR metadata, diffs, file contents, prior reviews and replies, and approval-gated review submission. GitHub MCP is not required.
- **Design docs:** from the source the client add-on names (for example a wiki through its MCP tools). With none, the repo's `docs/` and documents linked from the PR or ticket.

In PR mode, read source with `gh api` pinned to the PR's **head SHA**, not the local checkout or a moving branch name. Use explicit repo/PR identifiers so the current checkout can't redirect a review. If `gh` or its access is unavailable, report the dependency; internal rounds are incomplete.

## Usage

```
/be-review                 # the PR for the current branch
/be-review <PR#>           # by number, in the repo of the current dir
/be-review <repo>#<PR#>    # explicit; the add-on's repo table maps short names
/be-review <github PR url>
/be-review --internal --working-tree [--base <ref>]
```

Effort can be tuned in the request: "quick pass" (only high-confidence blocking issues) vs "thorough" (broader coverage; uncertain findings labelled Question).

## Client add-on and standards

Read `~/agent-workflow/clients/<owner>/review.md`, where `<owner>` is the owner part of the origin URL in lower case. It may name: a repo table and per-repo quirks, a rules file of settled decisions, the design-doc source and its index, commit/branch/ticket conventions, and related repos. With no add-on, use the defaults here and say in the review that no add-on exists.

Read these layers in full at the reviewed revision:

1. **Baseline:** `~/agent-workflow/standards/backend.md`.
2. **Repo layer:** the repo's `AGENTS.md` and `CONTRIBUTING.md` (or `CLAUDE.md` and docs it points to), plus any rules file the add-on names. A repo with none of these takes conventions from neighbouring code; say so.

Where layers cover the same topic, the repo layer wins, and the add-on's settled decisions win over both: don't re-litigate them. A contradiction goes in the review notes, never as a finding. Each standards finding cites its source: `baseline §<n>`, the repo doc's section, or the rule. On a client's PR, word baseline-only findings as plain reasoning without citing the baseline doc.

## Internal review (`--internal`)

Parse flags before resolving the target. This mode takes precedence over the PR-only, approval, posting and question instructions below. It is read-only: no code edits, commits, pushes, GitHub writes (including pending reviews), verdict questions or PR binding. Missing required inputs or tools make the round incomplete; report the dependency without interactive questions. Underlying skills inherit these restrictions.

- **PR target:** review at the published head SHA, recording the base SHA too. Source and conventions come through `gh api` pinned to that head; never substitute local fixes. Read prior reviews and developer replies. Re-check head and base before returning; moved refs require re-review or an incomplete result.
- **`--working-tree`:** only with `--internal`, without a PR target. Review the full feature diff at the supplied absolute checkout: committed branch changes, staged and unstaged edits, and relevant non-ignored untracked additions. Resolve `git merge-base <base> HEAD` (`--base <ref>`, otherwise `main` unless the add-on says otherwise); if it can't resolve, report incomplete. Inspect `git diff --binary <merge-base> --`, `git status --short` and `git ls-files --others --exclude-standard`; read relevant untracked contents, full source, callers, tests and local conventions. Never stage files to review them. Identify the snapshot by HEAD, base SHA and hashes of the tracked diff plus reviewed untracked paths and contents; confirm it is unchanged before returning. Scope exclusions are explicit. This mode replaces workflow steps 1, 2 and 4 with these reads.

In both modes, apply every dimension, standard and call-path check below. Read the relevant design docs (reviewers may have no network, as in Codex's sandbox: use the excerpts and page versions the brief supplies; missing required design evidence is incomplete). Within one cycle, reuse unchanged source and doc evidence by revision or page version; revalidate it for the final review. Current project instructions and explicit decisions win over stale guidance.

Return compact evidence-backed findings and one JSON summary; omit the walkthrough and submission prompt:

```json
{"mode":"internal","target":"owner/repo#number or working tree","revision":"head/base SHAs or snapshot identity","complete":false,"blocking":null,"should_fix":null,"nit":null,"question":null,"unverified":["missing source or check"]}
```

`complete=true` only after all required sources and checks are covered for the reported revision; zero means reviewed and clear, never unknown. Include file:line, severity, evidence and a concrete fix for each finding; distinguish unresolved prior findings from new ones.

## Workflow

**A reviewer worker does the review in standalone mode too, unless the user says otherwise in this request.** It may have no network, so you do the fetching: steps 1, 3 and 4, writing the diff, file list, prior reviews and replies, and design-doc excerpts (with page versions) to a scratch file, and running `git fetch origin <head SHA>` in a local checkout of the repo. Then one read-only worker, started as the `reviewer` role in `~/agent-workflow/bin/roles.toml` through the route `~/agent-workflow/delegation.md` gives for this host, does steps 2 and 5 from that file and `git show <head SHA>:<path>` (an exception to the local-read guardrail). The brief names the PR, head and base SHAs, checkout, scratch file, add-on path and any `Related:` checkouts. Check its findings against the cited code. Apply the realistic-path bar and the re-review rules in step 4 to each finding, and drop each finding that fails them. List the dropped findings with a one-line reason in chat, never on GitHub. Then do steps 6 and 7 yourself; the worker never writes to GitHub. If the reviewer's agent is unavailable or the delegation fails, stop and tell the user. Internal mode is unaffected.

### 1. Resolve the PR
- A number or URL given: use it. A bare number uses `gh repo view --json nameWithOwner --jq '.nameWithOwner'`; a short `repo#number` maps through the add-on's repo table.
- No argument: `gh pr view --json number,url`. If ambiguous, ask (manual) or report incomplete (internal).
- Record `review_repo` and `review_number`. Fetch `gh api "repos/$review_repo/pulls/$review_number"`; record `.head.sha`, `.base.sha`, `.head.repo.full_name`, `.base.repo.full_name`. Source reads use the head repository (forks included); review operations use the base repository.
- Confirm the resolved `owner/repo#number` in one line before heavy work.
- **Name the thread in this step (manual mode only), on re-reviews too.** The name is `PR Review #<n>: <short subject>`.
  - In T3 Code, load `select:mcp__t3-code__link_pull_request,mcp__t3-code__t3_thread_update`. Call `link_pull_request` with the PR URL and rename the thread. If the tools don't load after a retry, say so and continue.
  - In Orca (`ORCA_AGENT_SESSION_ID` is set), run `orca chat rename --name "PR Review #<n>: <short subject>"`.

### 2. Load the conventions
Read the standards layers above at the recorded head:

```bash
gh api --method GET "repos/$review_head_repo/contents/$review_file" \
  --raw-field "ref=$review_head_sha" --header 'Accept: application/vnd.github.raw+json'
```

Keep `--method GET`: a field without it makes `gh api` POST. Read deleted files at the base and label those citations base-side.

### 3. Pick and read the design docs
Use the add-on's design-doc index to pick the **1–3** docs most relevant to the changed paths and PR title, and read them with the tool it names. Don't read the whole tree. Review the diff against them: does the change match the documented contract, schema, auth model or pipeline? Drift is a finding. When the anti-pattern originates in the doc, say so and recommend fixing the spec too.

### 4. Fetch the diff
- `gh pr diff "$review_number" --repo "$review_repo"` and `gh api --paginate "repos/$review_repo/pulls/$review_number/files?per_page=100"` for the complete file list. Never treat a truncated patch as full coverage.
- Prior reviews and replies:

```bash
gh api --paginate "repos/$review_repo/pulls/$review_number/reviews?per_page=100"
gh api --paginate "repos/$review_repo/pulls/$review_number/comments?per_page=100"
gh api --paginate "repos/$review_repo/issues/$review_number/comments?per_page=100"
```

Engage with developer replies and verify earlier fixes before repeating a finding. A finding fixed as it asked is closed. A new concern about that fix is a new finding and must pass the realistic-path bar on its own. Do not ask the reviewer worker to look again at a closed finding. Re-fetch metadata before returning or posting; changed SHAs need refreshed evidence, never mixed revisions.

### 5. Review
Cover the dimensions below, the standards layers and the design docs. For each finding: **file:line**, **severity**, one sentence on why it matters (citing the doc or rule), and a concrete **fix**.

### 6. Present findings for approval; don't post yet
Open with **What this PR does & how**: 4–8 lines on the problem and the path the engineer took (endpoints, models, functions, data sources, key choices, how the pieces fit). A walkthrough, not a critique. For a stack of PRs, summarise each slice.

Then list all findings by severity, and ask with `AskUserQuestion` in the same turn (header `Verdict`, "Submit the review for `<owner/repo>#<n>`?"), recommended option first, labelled `(Recommended)`, finding counts in the descriptions:

- `Request changes`: post all, submit REQUEST_CHANGES. Recommended whenever a Blocking or Should-fix stands.
- `Approve with comments`: post all, submit APPROVE. Recommended when only Nits and Questions remain.
- `Comment only`: post all, submit COMMENT.
- `Don't post`: nothing goes to GitHub.

A subset comes through the free-text `Other`; don't ask a second question.

### 7. Post inline comments on a pending review
On approval:
- Re-fetch metadata and compare SHAs; if either moved, re-verify and get approval for the refreshed list.
- Write the payload to a temporary JSON file with a JSON serializer: `commit_id` (reviewed head), `body` (2–3 line summary), `comments` (`path`, `body`, integer `line`, `side` = `RIGHT` or `LEFT`). Anchors must be in the reviewed diff; keep non-inline findings in the report. Never interpolate comment text into shell commands.
- Create the pending review: `gh api --method POST "repos/$review_repo/pulls/$review_number/reviews" --input <payload>` with no `event`. Record the review ID.
- Re-check SHAs; if changed, leave it pending and report.
- Submit: `gh api --method POST "repos/$review_repo/pulls/$review_number/reviews/<id>/events" --input <submit-file>` with the chosen `event` and the summary `body`.
- On an uncertain write result, inspect existing reviews before retrying.

Internal mode skips this section entirely.

## Review dimensions

- **Correctness:** logic bugs, off-by-one, wrong conditionals, unhandled None or empty, error paths, race conditions, wrong async/await.
- **Design-doc conformance** (step 3).
- **Reuse and simplification:** duplication an existing helper or interface covers; over-engineering.
- **Efficiency:** N+1 queries, recomputation, over-fetching.
- **Tests:** baseline §7 plus the repo's test conventions.
- **Contracts:** baseline §3. Review the API itself, not only the code: the bar is sound resource modelling, not "works for the current frontend". Escalate to Blocking for a canonical or long-lived contract.
- **Related repos:** a change that crosses into another repo is checked against that repo's code: its `Checkout:` line when the ticket changes it too, otherwise the brief's `Related:` line, otherwise the add-on's related repos. Record its HEAD and whether it is dirty. No checkout means the contract is unverified and the review incomplete.
- **Conventions:** commit title, branch name and ticket link as the repo or add-on defines them. Ask for the ticket if the PR doesn't reference one; never invent one.

## Severity

- **Blocking:** correctness bug, data loss or corruption, security issue, broken contract, drift from a documented design contract, or a hard violation of a repo "follow these" rule or a **(Blocking)** baseline rule.
- **Should-fix:** a real problem with a clear fix; not strictly merge-blocking. It breaks a written rule (baseline, repo or add-on), or leaves behaviour fragile on a realistic path. Naming and convention drift is a Nit unless it causes a bug or breaks a written rule.
- **Nit:** style, readability or minor reuse; optional. Prefix the comment with `Nit:`. A different way of writing the code that no written rule or existing convention prefers is a Nit, however strongly you'd write it otherwise.
- **Question:** you're unsure; ask rather than assert.

**Realistic-path bar:** Every **Blocking** and **Should-fix** finding must have a trigger from real data, a published contract, or a normal run. Do not raise a finding for synthetic malformed inputs that no real producer or user can send. Do not raise a finding for a narrow concurrency race or a crash between two writes without a written requirement. A write that can overwrite another writer's change on a normal concurrent path (no compare-and-set or version check) is not a narrow race. It meets the bar. If you cannot confirm whether a real source emits a shape, ask a **Question**. If tests already cover working code, report extra mutation-test variants as **Nit** at most.

**Edge inputs:** a finding about an unusual input value needs a cited real record, log line, fixture or contract that shows the value occurs. Unusual values include a boundary size, an old or extreme date, a rare time zone and every retry failing. Without that citation, report the finding as a **Question** or a **Nit**. These examples do not qualify on their own: a document 37 bytes under the 16 MiB BSON limit, a date before 1900 or in year 0001, and all three compare-and-swap attempts conflicting.

The bar for approval is that the change improves the code's health, not that it is how you would have written it. Bias toward fewer, high-confidence findings. In standalone PR mode, you can post a real concern with a concrete fix and ask if it is intentional. In `--internal` mode, do not raise speculative findings. Raise only confirmed issues that meet the realistic-path bar, or ask a **Question** when context is missing.

## Verify before you assert: trace the whole call path

A finding about runtime behaviour (error propagation, retry and dead-letter semantics, transaction scope, what a query filters, ordering and concurrency, idempotency, "X happens at deploy") needs every layer between the entry point and the claim opened and read.

- **The outermost `except` is rarely the real policy.** Thin entry points mean the handling lives in the service behind them; read to the end of the chain.
- **Don't invent specifics.** Counts, alarm names, thresholds and batch sizes appear only when read from this repo's code or config.
- **Cite where you verified it:** the `file:line` that proves the behaviour, in the comment. No citation means not verified.
- **Read every cited file from the selected revision.** For another repository, record its SHA. Label base-side evidence.
- **Unopened layer → Question** naming the layer you didn't read. Never upgrade an untraced hypothesis to Should-fix or Blocking.

When the author pushes back with a specific code path, read it before replying. If they're right, withdraw the finding in a sentence or two and re-check your other findings the same way.

## Output format (before posting)

```
PR: <owner>/<repo>#<n> — <title>  (<files> files, +<add>/-<del>)
Standards read: baseline, <repo docs>, <rules file> | Design docs read: <title (id)> | none needed

What this PR does & how
  <4–8 lines>

Blocking
  - path/to/file.py:42 — <one line> (refs: <doc/rule>) → <fix>
Should-fix
Nit / Question

Summary: <2–3 lines>.
```

Then the step-6 `AskUserQuestion`, never a typed "want me to post these?".

## Guardrails

- `gh` for GitHub I/O; local code reads only in `--internal --working-tree`, apart from identifying the current repo and branch.
- Never push; this skill only reads and comments.
- Never post without the step-6 approval.
- Never edit design docs on the author's behalf: a code/spec mismatch is a requested change for the author in both places.
- Cite design docs by title and page ID or URL, never by a local path.
