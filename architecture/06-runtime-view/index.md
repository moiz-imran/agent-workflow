# Runtime view

Four flows carry most of the behaviour. Each page has one sequence diagram, then the steps with citations.

| Scenario | What it shows |
|---|---|
| [Push gate](push-gate.md) | An agent runs `git push`. The hook decides whether that exact code passed review. |
| [Review round](review-round.md) | A builder's change goes from checks to a recorded verdict and, on CLEAN, a receipt. |
| [Next phase](next-phase.md) | `pipeline.py next` reads the scratch folder and decides what runs next, or stops for a person. |
| [Install](install.md) | `npx ratified init` installs the workflow without overwriting the owner's edits. |
