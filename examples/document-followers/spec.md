# Spec: document-followers

## Target behaviour

| Action | Notifications | Followers |
|---|---|---|
| Edit that changes the text | One per follower | Unchanged |
| Edit that changes only the format | None (D2) | Unchanged |
| Move to another folder | None (D1) | Unchanged |
| Copy | None | The copy has none. The original keeps its own. |

## Contracts

- `Document`, `Notification` and the four function signatures do not change.
- `Store.save` still writes a document and its notifications together.

## How the new steps combine with existing steps

| New step | Existing step | What settles it |
|---|---|---|
| Keep followers on a move | A move creates the document again with `newDocument` | "Moving a document must not lose its followers." |
| Start a copy with no followers | A copy clones every field | "A copy is a new document. It starts with no followers, and the original keeps its own." |
| Notify on a change | A move saves the document | No quote. Ask 1, answered in D1. |
| Notify on a change | An edit saves text and format together | No quote. Ask 2, answered in D2. |

## Errors, retries and replays

- An unknown document id still throws, and nothing is saved.
- The same text edit sent twice notifies once, because the second one changes no text.

## Questions for the user (answered in `decisions.md`)

- Ask 1: Does a move notify followers? Recommend no.
- Ask 2: Does a formatting-only edit notify followers? Recommend no.

One slice: four files, one layer.
