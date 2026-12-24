## Round 1, 2026-12-25 03:40: full
Snapshot: b164961d7746d864ed6e0c16eee67d2512057407
Status: FINDINGS
Summary: Text edits, formatting-only edits and moves match the spec. Copies do not.
- **F1 Blocking** (src/documents/copy.ts:42) Copying a document copies its followers. The ticket says a copy starts with none.

## Round 2, 2026-12-25 03:40: full
Snapshot: 2d82f52053abec2a6c866b03e60b6ea18a9903b7
Status: CLEAN
Summary: All three ticket requirements, D1 and D2 hold. The repair changes only the copy. The new move test covers what the removed one checked.
Closed: F1
