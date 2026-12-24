# Fieldrefs: followers

`fieldrefs.py` reads Python only. The planner made this list by hand from `git grep -n -e followers -e newDocument -- src`. The search misses `copy.ts`, which clones the whole document. The planner added that row by hand.

- [x] `src/documents/store.ts:7` `Document`: not relevant, the type.
- [x] `src/documents/store.ts:30` `newDocument`: writer, starts with an empty list.
- [x] `src/documents/follow.ts:6` `followDocument`: reader, stops a second follow.
- [x] `src/documents/follow.ts:7` `followDocument`: writer, adds one user.
- [x] `src/documents/edit.ts:9` `editDocument`: reader, makes one notification per follower.
- [x] `src/documents/move.ts:6` `moveDocument`: writer, replaces the list with an empty one.
- [x] `src/documents/copy.ts:42` `copyDocument`: writer, clones the list with `...original`.
