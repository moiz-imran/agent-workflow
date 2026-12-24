# Map: document-followers

Read-only investigation, 2026-12-25. Base `a908ec13d999` on `main`; working tree: clean.

## Question

Where does the app write `followers`, and where does it send notifications?

## Current behaviour

- Every save notifies every follower, also when only the format changed: `src/documents/edit.ts:9`.
- A move rebuilds the document with `newDocument`, so its followers are lost: `src/documents/move.ts:6`.
- A move sends no notification: `src/documents/move.ts:6`.
- A copy takes every field of the original, followers included: `src/documents/copy.ts:42`.
- A user can follow a document only once: `src/documents/follow.ts:6`.

## Writers and readers

Three writers (`follow.ts`, `move.ts`, `copy.ts`) and one reader (`edit.ts`). The full list is in `map-fieldrefs.md`.

## Relevant code

| Path | Why it matters |
|---|---|
| `src/documents/edit.ts:6-11` | Decides who gets a notification. |
| `src/documents/move.ts:4-7` | Loses the followers. |
| `src/documents/copy.ts:41-46` | Clones the original's fields. |
| `src/documents/store.ts:23-26` | Writes a document and its notifications together. |

## Options

1. **Change the three functions in place.** Small change, no new mechanism. *(Recommended, because each rule has one place in the code.)*
2. **Add a followers service.** More code, and nothing else needs it yet.

## Checks

```sh
npm test
```

## Open questions

- None about the code.

## NEEDS_DECISION

- Ask 1: Does a move notify followers? Options: yes / no. Recommend no, because the text did not change.
- Ask 2: Does a formatting-only edit notify followers? Options: yes / no. Recommend no, because followers complain about too many notifications.
