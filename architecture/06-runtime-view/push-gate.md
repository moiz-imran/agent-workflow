# Push gate

An agent in a gated repo runs `git push` or `gh pr create`. The agent's PreToolUse hook runs `review-gate.py` before the command.

```mermaid
sequenceDiagram
  participant A as Agent
  participant H as review-gate.py hook
  participant G as git
  participant R as /tmp/agent-review-receipts
  A->>H: PreToolUse JSON (shell command, cwd)
  H->>H: split into simple commands, find push and PR calls
  H->>G: top level, origin URL, tree of each pushed ref
  H->>H: gated(top, origin)?
  H->>R: receipt for each tree, same origin, not slice scope?
  alt every tree has a receipt
    H-->>A: no output (allow)
  else a tree has no receipt
    H->>G: same change as a receipt? ancestor of a reviewed tip? trivial delta?
    alt all already reviewed
      H->>H: log "auto:" to gate-overrides.log
      H-->>A: allow
    else release pick or approved skip
      H-->>A: allow (a skip is logged)
    else
      H-->>A: deny, with the reason and the way forward
    end
  end
```

1. The hook reads the payload. Each agent shapes it differently, so `shell_call` takes the command from whichever field is there (`ratified:bin/review-gate.py shell_call`). A call to a T3 `delegate_task` or `t3_thread_send` tool goes to the brief gate instead (ratified:bin/review-gate.py:672-673).
2. `commands` splits the line on `;`, `&` and `|`, strips leading `VAR=value` pairs into an env map and follows `cd` (`ratified:bin/review-gate.py commands`). `gated_operations` picks out `gh pr create` and `git push`, follows `git -C`, and skips `--delete` and `--dry-run` (ratified:bin/review-gate.py:155-174). `push_refs` finds the source refs, so `git push origin feature` checks `feature`, not `HEAD` (ratified:bin/review-gate.py:129-152).
3. `problem` resolves the top level, the origin and each pushed tree. Any git error here returns no reason, so the command goes through (ratified:bin/review-gate.py:602-607). A repo that `gates.toml` does not gate goes through too (ratified:bin/review-gate.py:608-609).
4. Before it checks receipts, the gate archives every ticket folder into `~/.ratified/clients/` (ratified:bin/review-gate.py:610-613).
5. `has_receipt` reads `/tmp/agent-review-receipts/<tree>`. The receipt counts only when its origin matches, ssh and https forms alike, and its scope is not `slice` (ratified:bin/review-gate.py:553-561).
6. For a tree with no receipt, `already_reviewed` tries three ways in order (`ratified:bin/review-gate.py already_reviewed`):
   - the change on top of `origin/main` hashes the same as a receipt's change, so it is a rebase or port (ratified:bin/review-gate.py:447-449);
   - the commit is an ancestor of a branch tip whose tree has a receipt (ratified:bin/review-gate.py:450-454);
   - the tree is a trivial delta from a reviewed tree, the ledger has no open findings and the checks receipt matches (ratified:bin/review-gate.py:458-468).
   When every missing tree passes one of these, the push goes through and each pass is logged as `auto:` (ratified:bin/review-gate.py:624-628).
7. A release pick goes through when every new commit matches a commit on `origin/main`, or when the origin is listed in `unreviewed_release_picks` and HEAD is built on a release branch (ratified:bin/review-gate.py:629-636).
8. A `REVIEW_GATE_SKIP` value goes through only with a real reason: at least three words, and a date or decision number when it cites a standing rule (`ratified:bin/review-gate.py weak_reason`). The skip is logged (ratified:bin/review-gate.py:637-643).
9. Otherwise the hook denies the call. The reason names the tree, says the code has not passed review and says how to proceed (ratified:bin/review-gate.py:644-648). `verdict` writes the deny in the calling agent's format (`ratified:bin/review-gate.py verdict`).

The demo plays this flow end to end with scripted agents: a push blocked before review, allowed after CLEAN, and blocked again after a one-line edit (ratified:README.md:85-92).
