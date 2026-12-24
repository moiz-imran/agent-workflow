# Failure modes: app (document-followers)

| Write path or event | Malformed input | Partial failure | Replay or duplicate | Test |
|---|---|---|---|---|
| Text edit, one notification per follower | An unknown id throws and nothing is saved. | `Store.save` writes the document and its notifications together. | The second edit changes no text, so it notifies nobody. A user can follow only once. | `a text edit notifies each follower once`, `the same text edit sent twice notifies once`, `an unknown document throws and saves nothing` |
| Formatting-only edit | Same as a text edit. | One write. | Nothing to send. | `a formatting-only edit notifies nobody` |
| Move | An unknown id throws and nothing is saved. | One write. | The second move writes the same folder. | `a move keeps the followers and notifies nobody` |
| Copy (added with the F1 repair) | An unknown id throws and nothing is saved. | One write, to the copy only. | A second copy needs its own id and gets its own title. | `a copy starts with no followers and the original keeps its own`, `a copy gets a free title` |

Repair note, F1: `copy.ts:42` is the only place that clones a document into a new one. The other `...doc` spreads (`edit.ts:8`, `move.ts:5`, `follow.ts:7`) save the same document again, so they must keep the followers.
