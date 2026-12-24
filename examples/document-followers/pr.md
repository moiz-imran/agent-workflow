## What changed

Followers are notified once, and only when the text changes. A move keeps the followers. A copy starts with none.

## Reading order

1. `src/documents/edit.ts`: Text edits notify. Formatting-only edits don't.
2. `src/documents/move.ts`: A move keeps the followers and notifies nobody.
3. `src/documents/copy.ts`: A copy starts with no followers (F1).
4. `test/documents.test.ts`: One test for each rule in the spec.

## Design notes

- Don't notify followers on a move.
- Formatting-only edits don't notify.

## Checks

- node --test: pass
