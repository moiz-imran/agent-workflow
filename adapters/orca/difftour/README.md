# Diff Tour

Orca custom editor for `.difftour.json`, the reviewer's guide that
`review-gate.py guide --ticket T` writes to `<checkout>/.orca/difftour/T.difftour.json`.
The file carries the guide and every file's diff, so the tour needs no GitHub, PR or agent run.

- Overview: summary, checks, follow-ups, decisions, where review pushed back.
- One stop per file in the guide's reading order, skim files last. ←/→ or j/k.
- Click a line to comment. Comments and the verdict (`ship` or `changes`) are saved into the same file.

```sh
orca plugin test .         # editor/tour.test.ts
orca plugin dev watch .    # load into Orca while editing
```
