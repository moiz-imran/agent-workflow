# Backend baseline standards

Language- and framework-agnostic rules for every backend repo. A repo's own standards (its `AGENTS.md`, contributing docs and whatever the client add-on names) win wherever they cover the same topic; a contradiction is recorded in the ledger, not raised as a finding.

Severity: a rule marked **(Blocking)** is Blocking when broken on a realistic path. Everything else is Should-fix, or a Nit for pure readability, unless the break is a correctness, data or security problem on its own.

Realistic path: real data, a published contract, or a normal run can trigger the failure. Do not raise a finding for synthetic malformed inputs that no real producer or user can send. Do not raise a finding for a narrow concurrency race or a crash between two writes without a written requirement. If you cannot confirm whether a real source emits a shape, ask a Question.

## 1. Layering

- Business logic depends on interfaces for infrastructure (database, queues, storage, third-party APIs), not on concrete clients. **(Blocking)** when a service imports an infrastructure SDK directly where the repo has an interface for it.
- A new infrastructure capability ships the interface, the real implementation and an in-memory fake for tests.
- Entry points (HTTP handlers, queue consumers, scheduled jobs) stay thin: parse input, wire dependencies, call a service.
- Request validation and normalisation happen once, at the entry point. Services take already-validated values so other callers can reuse them; validating again inside the service is a finding.

## 2. Data access

- Sorting, counting, filtering and pagination run in the database when it can do them. **(Blocking)** when a full record set is loaded into memory to page, count or sort it.
- Queries that run per request are served by an index; a sort the index can't serve on a large collection is a finding.
- No N+1 queries: related records are fetched in one query or a batch.
- A service reads only its own database. Data owned by another service arrives through its API or events.
- Writes that must stay consistent happen in one transaction or with a documented compensating step. **(Blocking)** when a partial failure leaves records contradicting each other.

## 3. API contracts

- Paths and representations name domain resources (nouns), not screens or widgets. No UI state (tabs, display labels, layout ordinals) in a resource.
- One endpoint returns one shape; a parameter that swaps the whole response shape is usually two resources.
- The same data isn't served under several endpoint names.
- One casing convention for body fields and query parameters across the whole API, with no per-endpoint exceptions. Any drift is Should-fix, never a Nit.
- Breaking a published contract (renaming or removing a field, changing a type or nullability, changing a status code) is **(Blocking)** unless every consumer changes with it.
- Error responses have a stable machine-readable code, not only a message.

## 4. Errors and retries

- Errors come from the repo's error hierarchy, split into transient (retry) and permanent (dead-letter or fail fast).
- Nothing is swallowed: a caught exception is handled, re-raised or logged with context. **(Blocking)** when a swallowed error loses data or reports success for a failed write.
- Queue and event consumers are idempotent, since deliveries repeat. **(Blocking)** when a redelivery creates duplicates or double-applies a change.
- Calls to other services have timeouts.

## 5. Shared helpers

- IDs, timestamps and logging go through the repo's helpers, never ad-hoc calls (`uuid4()`, `utcnow()`, `print`).
- Logs are structured and carry the identifiers needed to trace a request; no secrets or personal data in logs.

## 6. Secrets and configuration

- No credentials, connection strings or tokens in code or tests. **(Blocking)**
- Secrets are resolved at runtime (first use or startup), not at import time.
- Configuration is validated once at startup.
- Every inbound endpoint checks authentication and authorisation, or says explicitly why it is public. **(Blocking)**

## 7. Tests

- New logic has tests. Unit tests use in-memory fakes; no network.
- Test data for stored payloads is built with the real builder or writer when one exists, not written by hand.
- A filter, pattern or normaliser that ignores part of its input has a test showing a real change in the ignored part is still detected.
- A fix for a bug adds the test that would have caught it.
- If tests already cover working code, report extra mutation-test variants as Nit at most.

## 8. Naming

- Naming and convention drift (casing, index names, enum values, error codes, file and symbol names) is Should-fix with a concrete "use this style" fix, never a Nit.

## 9. Operations

- Every new failure, skip or give-up path is visible to whoever runs the service: it fails the run so an existing alarm fires, or it publishes a metric that has an alarm. A caught error, a skipped record or an unresolvable input that only logs is Should-fix; **(Blocking)** when it loses data or work silently.
- Anything that waits (a hold, a retry, a pending state) has a bound: an age limit, or a metric and an alarm on how long it has waited.
- An assumption about production data (volumes, page counts, that every case has a matching record, how many records are already past a date) is checked against real data, with the numbers in the ledger or the PR. A first run over existing data (a backlog, past dates) is handled on purpose.
- A scheduled job fits its time budget at realistic volume and doesn't overlap another job that shares its concurrency limit or data.
- When environments are refreshed or restored (staging from prod, say), state kept in several stores stays consistent: no record claims work is done when the store it points to was replaced.
- A new function, job or service gets its own least-privilege role; reusing a broader role is Should-fix.
