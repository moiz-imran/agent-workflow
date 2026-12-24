# Plan review: document-followers

Read: `ticket.md`, `map.md`, `map-fieldrefs.md`, `spec.md`, `decisions.md` and the code they cite.

- Writers and readers: the list is complete. `copy.ts:42` has no field named `followers`, so a search for the name alone misses it.
- Combinations: both quotes name the existing step. Ask 1 and Ask 2 are the only open ones.
- **D2 works against the ticket.** The ticket says followers "get too many notifications". D2 keeps a notification for every formatting change, which is today's behaviour (`edit.ts:9`). Ask the user again.
- Failure modes: none without planned handling.
- Slices: one is enough.
