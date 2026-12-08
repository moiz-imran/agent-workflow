# Frontend baseline standards

Framework-agnostic rules for every frontend repo. A repo's own standards (named in the client add-on, or found in the repo) win wherever they cover the same topic; a contradiction is recorded in the ledger, not raised as a finding.

Severity: a rule marked **(major)** is a major WARN when broken on a realistic path. Everything else is a minor WARN unless the break meets the major bar on its own (wrong behaviour, data loss, broken accessibility, security or performance regression).

Realistic path: real data, a published contract, or a normal user action can trigger the failure. Do not raise a finding for synthetic inputs that no real backend or user can send. Do not raise a finding for a narrow race condition or a mid-write crash without a written requirement. If you cannot confirm whether a real source emits a shape, ask a Question.

## 1. Server data

- Data from an API has one owner: the repo's data-fetching/cache layer. Components read from it. **(major)** when the change copies server data into separate client state that can drift from it.
- One endpoint is called from one place (a query hook, loader or store action), not from several components.
- No hand-rolled fetching inside render-lifecycle hooks when the repo has a data layer: it brings race conditions, duplicate requests and stale loading flags.
- Requests that can be superseded (search, filter, navigation) are cancellable or their stale results ignored. **(major)** when a stale response can overwrite a newer one.

## 2. UI state

- Local state first. Shared state only when components far apart in the tree need the same value.
- State that should survive a reload or be shareable (filters, pagination, selected tab) lives in the URL.
- Model mutually exclusive states as one discriminated value (`status: loading | error | success`), not several booleans that allow impossible combinations.

## 3. Contracts and types

- Every API response shape has a named type. When the API and UI shapes differ (casing, dates as strings), keep both types and one mapping between them.
- No untyped escapes (`any`, unchecked casts). Data of unknown shape is narrowed at the boundary: a schema parse or a type guard.
- Configuration and environment variables are validated once at startup, so a bad deploy fails at boot, not at the first request.

## 4. Layering

- Components don't call the HTTP client directly; they go through the repo's service or data layer.
- One configured HTTP client (base URL, auth, error normalisation), not ad-hoc clients per feature.
- Service and pure helper modules have no UI-framework imports, so they test without a renderer.
- Route/page files compose; business logic lives in hooks, services or helpers.

## 5. Loading, error and empty states

- Every view that shows remote data handles loading, error and empty. **(major)** when an error or empty result leaves the user with a blank or stuck screen.
- Each route or major section has an error boundary (or the framework's equivalent).
- Errors are never swallowed: they reach the user, a retry, or the logger, with enough context to debug.
- Errors from the API are typed or normalised, so code can branch on status (403 vs 500) without string matching.

## 6. Forms

- Input is validated by a schema, with messages next to the fields. Rules that mirror the server's (lengths, formats, required) match the server's. **(major)** when the client accepts what the server rejects without a usable message, or the reverse.
- Submits are protected against double submission and show progress and failure.

## 7. Accessibility

- Every input has a label (visible, or `aria-label`); a placeholder is not a label. **(major)**
- Icon-only buttons have an accessible name. **(major)**
- Interactive elements are real buttons and links, reachable and operable by keyboard. **(major)**
- Focus is visible; removing an outline needs a replacement indicator.
- Dialogs are labelled by their visible title, trap focus while open and return it on close.
- Prefer the component library's accessible component over a custom one.

## 8. Styling

- Use the design system's tokens for colour, spacing and type; no raw hex values or one-off pixel sizes.
- No `!important`. No inline styles for layout when the repo has a styling system.
- Don't override library component internals; extend the theme.

## 9. Performance

- Heavy dependencies not needed on first load (editors, charts, diagram libraries) are loaded lazily.
- Images are sized and optimised through the framework's image handling where it has one.
- Long lists are paginated or virtualised. **(major)** when an unbounded list can render thousands of rows.
- Render server-side by default where the framework supports it; client-only code stays at the smallest interactive leaf.

## 10. Security

- No secrets in client code or in environment variables exposed to the browser. **(major)**
- Untrusted data is never rendered as raw HTML without sanitising. **(major)**
- Redirect targets taken from input are checked against an allow list. **(major)**

## 11. Tests

- Tests assert what the user sees and what the network receives, not internal calls or internal state.
- New logic (a branch, a mapping, a validation rule) has a test; library internals, routing and styling don't need one.
- If tests already cover working code, report extra mutation-test variants as Nit at most.

## 12. Text and size

- If the repo localises, user-facing strings go through its translation layer.
- A component well past ~200 lines, or doing several jobs, is split.
