# Example client review add-on

<!-- Copy to clients/<owner>/review.md, where <owner> is the origin URL's owner in lower case
     (git@github.com:Some-Org/repo.git -> some-org). The review-loop, be-review and fe-review skills read it. -->

## Rubrics

- Backend repos (`billing-service`): `be-review --internal --working-tree [--base <ref>]`.
- Frontend repos (`billing-web`): `fe-review --internal --working-tree [--base <ref>]`.
- Mixed changes need both.
- Reviewing the published PR, only when explicitly asked: `--internal <PR reference>`.

## Severities

`be-review` reports Blocking and Should-fix directly. For `fe-review`, CRITICAL is Blocking and a major WARN is Should-fix.

## Standards

- Backend: `clients/<owner>/backend-rules.md` for settled decisions and conventions the baseline doesn't cover. Read in full.
- Frontend: the repo's `docs/FRONTEND_STANDARDS.md`, read in full.

## Related repos

A ticket that changes one of these checks its contract against the other; review briefs carry a `Related: <absolute path>` line for it.

- `billing-web` → `~/code/billing-service`

## Design docs

- Source: where design pages live (a wiki through its MCP tools, or the repo's `docs/`).
- Codex reviewers may have no network, so the orchestrator fetches the relevant pages first and puts excerpts and page versions in the brief.
- A change that departs from a design page needs a decision in `decisions.md`.
