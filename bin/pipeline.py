#!/usr/bin/env python3
"""The ticket pipeline as code: what runs next, its brief, and the one command that starts it.

  python3 -I pipeline.py init --ticket T --base REF --repo PATH [--repo PATH …] [--related PATH …] [--small]
  python3 -I pipeline.py next --ticket T [--final]
  python3 -I pipeline.py set  --ticket T [--builder dispatch:<id> --repo PATH] [--task <id>]
  python3 -I pipeline.py status [--ticket T]

status prints JSON for the Ticket Board panel: every /tmp ticket's verdict, phase and review rounds.
It makes next's decision but writes nothing.

init writes /tmp/<ticket>/pipeline.json. next reads the scratch folder (map.md, plan-review.md,
decisions.md, ledgers, outcomes.csv, checks receipts, saved rounds), prints the phase and why,
writes that phase's brief to /tmp/<ticket>/briefs/ and prints the Orca command to run. A phase
that needs the orchestrator or the user (plan review, NEEDS_DECISION, a recurring finding) prints
STOP and what to do instead. Exit 0 = a command to run, 2 = STOP, 3 = done (CLEAN everywhere).

The agent, model and effort for each role come from roles.toml next to this script.

Each repo gets its own builder, started in that repo's Orca workspace (`--worktree path:<checkout>`).
Repos go one at a time in --repo order: build, review rounds, CLEAN, then the next repo's builder.
List the repo whose contract the others consume first (backend before frontend).

ponytail: prints commands instead of running them, because Orca's --json ids are not a
stable contract here; the orchestrator runs the line and records the builder with `set`.
"""
import argparse
import json
import re
import sys
import time
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ticket as T

RECEIPTS = Path("/tmp").resolve() / "agent-review-receipts"  # review-gate.py writes these
OVERRIDES = Path.home() / "agent-workflow" / "gate-overrides.log"  # review-gate.py logs each approved skip here

ROLES = tomllib.loads((Path(__file__).resolve().parent / "roles.toml").read_text())


def role(name):
    """The worker-start flags for a role in roles.toml."""
    r = ROLES[name]
    # effort is optional: some agents take no effort flag.
    return f"--agent {r['agent']} --model {r['model']}" + (f" --effort {r['effort']}" if r.get("effort") else "")


PLAYBOOK = "~/agent-workflow/ticket-workflow.md"
READ_ALL = f"Read {PLAYBOOK} first and follow your role in it."
# Builders and investigators read only their sections: the rest of the playbook is the orchestrator's.
READ = {"builder": f"Read only these sections of {PLAYBOOK}: Roles, After implementing, Repairing findings. The rest is the orchestrator's.",
        "investigator": f"Read only these sections of {PLAYBOOK}: Roles, Scratch files. The rest is the orchestrator's."}
CLIENT_RULES = ("Read the client add-on (~/agent-workflow/clients/<origin owner>/review.md) and the standards and rubric "
                "it names: the reviewer judges your code by them.")


def load(folder):
    f = folder / "pipeline.json"
    if not f.exists():
        sys.exit(f"no {f}; run pipeline.py init first")
    return json.loads(f.read_text())


def decisions(folder):
    d = folder / "decisions.md"
    return sorted(set(re.findall(r"^\s*(?:#+\s*|- \*\*|\*\*)?(D\d+)\b", d.read_text(), re.MULTILINE)),
                  key=lambda x: int(x[1:])) if d.exists() else []


def brief(folder, name, lines):
    p = folder / "briefs" / f"{name}.md"
    p.parent.mkdir(exist_ok=True)
    p.write_text("\n".join(lines) + "\n")
    return p


def builders(s):
    """{checkout: dispatch}; a single-builder state from before per-repo builders covers every repo."""
    b = dict(s.get("builders") or {})
    return b or ({r: s["builder"] for r in s["repos"]} if s.get("builder") else {})


def start(p, title, agent, s, deps=True, where="current"):
    dep = f" --deps '[\"{s['last_task']}\"]'" if deps and s.get("last_task") else ""
    return (f"orca orchestration worker-start --environment local {agent} --worktree {where} "
            f"--task-title \"{title}\"{dep} --spec-file {p}")


def head(s, ticket, folder):
    return [f"Ticket: {ticket}", *[f"Checkout: {r}" for r in s["repos"]], *[f"Related: {r}" for r in s["related"]],
            f"Base: {s['base']}", f"Scratch: {folder}", f"Decisions in force: {', '.join(decisions(folder)) or 'none yet'}",
            READ_ALL,
            "Never sleep or poll for a worker. After you start one, end your turn: Orca wakes you when it reports.", ""]


def reading(lines, who):
    return [READ[who] if line == READ_ALL else line for line in lines]


def last_status(folder, repo):
    rows = [r for r in T.outcome_rows(folder) if r[2] == T.repo_name(repo) and r[3] != "human"]
    return (rows[-1][10], int(rows[-1][3])) if rows else (None, 0)


def clean_now(folder, repo, state):
    """CLEAN, and the code is still the tree that round reviewed (a later edit reopens the repo)."""
    st, n = state
    if st != "CLEAN":
        return False
    name, tree, saved, problems = T.code_state(folder, repo)
    if saved.get(n) == tree and not problems:
        return True
    # A Minor/Nit polish after CLEAN keeps the repo done once review-gate.py wrote a receipt for its tree,
    # or once that tree was pushed under an approved REVIEW_GATE_SKIP (a lint fix a commit hook made).
    return ((RECEIPTS / tree).exists() and not T.receipt_state(folder, name, tree)) or skipped(tree)


def skipped(tree):
    """True when review-gate.py logged a push of this exact tree under an approved REVIEW_GATE_SKIP."""
    if not OVERRIDES.exists():
        return False
    # push rows are: time, origin, tree, reason, command (pytest and review-dispatch rows have other shapes)
    return any(len(f) == 5 and f[2] == tree for f in (line.split("\t") for line in OVERRIDES.read_text().splitlines()))


def pushed(repo):
    """The checkout has no local edits and its branch matches its upstream: the PR has this exact code."""
    try:
        return not T.git(repo, "status", "--porcelain") and not T.git(repo, "rev-list", "@{u}..HEAD")
    except Exception:  # noqa: BLE001 - no upstream yet, or git fails for another reason: either way not pushed
        return False


def plan(ticket, folder, s, final, write=True):
    """(code, phase, message, brief name or None, brief lines). code: 0 run, 2 stop, 3 done.
    write=False (status) skips the repair brief, the one file plan() writes itself."""
    h = head(s, ticket, folder)
    m = folder / "map.md"
    if not s["small"] and not m.exists():
        return 0, "investigate", "no map.md", "investigate", reading(h, "investigator") + [
            ("Role: investigator (read-only). Write map.md as the playbook's Scratch files section says, and keep it under "
             "15 KB. Put the fieldrefs.py checklist for every stored field the ticket changes in map-fieldrefs.md, not map.md. "
             "End map.md with the NEEDS_DECISION list. It includes every user-visible wording, label, layout or data binding "
             "that the ticket does not state.")]
    if m.exists():
        if unmarked := T.unmarked_rows(folder):
            return 2, "map", f"{unmarked} fieldrefs rows are unmarked; send them back to the investigator", None, []
        if not (folder / "plan-review.md").exists():
            return 2, "plan-review", "run the plan review (playbook, Before coding step 2) with the Agent tool, save plan-review.md, update map.md and decisions.md", None, []
    b = builders(s)
    states = {r: last_status(folder, r) for r in s["repos"]}
    todo = [r for r in s["repos"] if not clean_now(folder, r, states[r])]
    if not todo and all(pushed(r) for r in s["repos"]):
        return 3, "human review", "every repo is clean and pushed", None, []
    if not todo:
        return 3, "accept", "CLEAN in every repo: run review-gate.py guide from each checkout, then the rollout builder", None, []
    # ponytail: one repo at a time, in --repo order; the next builder starts only on a CLEAN contract.
    r, (st, n) = todo[0], states[todo[0]]
    name, others = T.repo_name(r), [o for o in s["repos"] if o != r]
    done = [o for o in s["repos"] if o not in todo]
    hr = [f"Ticket: {ticket}", f"Checkout: {r}", *[f"Related: {o}" for o in others + s["related"]], *h[len(s["repos"]) + 1:]]
    if r not in b:
        return 0, "build", f"no builder for {name} yet", f"build-{name}", reading(hr, "builder") + [
            f"Role: builder for the implementation phase in {name} only. Implement this repo's part per map.md "
            "and decisions.md. Grep map-fieldrefs.md for a field when you need its writers and readers. Don't read it whole. "
            "Read the Related checkouts but never edit them: each repo has its own builder. "
            + (f"{', '.join(T.repo_name(o) for o in done)} already passed review (CLEAN): build against its code as it is. "
               if done else "")
            + "If the cross-repo contract in decisions.md doesn't hold, stop with NEEDS_DECISION. "
            "Before you write code, list every user-visible wording, label, layout or data binding that the ticket, map.md "
            "and decisions.md don't state. If the list is not empty, stop with NEEDS_DECISION. "
            "Keep what shared helpers return to their existing callers. When the change needs new behaviour, add new code "
            "next to the helper. " + CLIENT_RULES + " "
            f"Before the first review, write {folder}/{name}-failure-modes.md (playbook: After implementing). "
            "Before you report: checks.py run, round.py save, ticket.py ready for your checkout. "
            "Return the ready output, or NEEDS_DECISION items; never decide scope yourself."]

    again = T.recurring(folder)
    if again:
        return 2, "recurring", (f"repeating: {'; '.join(again)}. Find the missing decision and ask the user (decision gate): "
                                "redesign the area, put the file back to base and add new code beside it, or narrow the scope. "
                                f"Record 'Repeat r<last round>: <the user's choice>' in {folder}/decisions.md"), None, []
    if st in ("NEEDS_DECISION", "NEEDS_OPUS", "INCOMPLETE"):  # NEEDS_OPUS: the old label
        return 2, "decide", f"{name} round {n} is {st}: read the ledger at that round and decide (or gate)", None, []
    if st == "FINDINGS":
        ledger = folder / f"{name}-review-ledger.md"
        opened = T.open_findings(ledger.read_text()) if ledger.exists() else []
        lines = reading(hr, "builder") + [
            f"Repair round {n} of {name}: {', '.join(f for f, _ in opened) or 'see the ledger'}. Ledger: {ledger}",
            ("Fix each finding's whole kind of bug, not only the reported case. Search the change for the same pattern, "
             "input shape or edge. Fix every instance and add a test for each one. List them in the repair note, and add "
             f"each new failure mode to {folder}/{name}-failure-modes.md."),
            "Follow the playbook's Repairing section (checks.py, save the repair diff, round.py save, ticket.py ready)."]
        p = brief(folder, f"repair-{name}-r{n}", lines) if write else folder / "briefs" / f"repair-{name}-r{n}.md"
        return 0, "repair", f"{name} round {n} has findings", None, [
            f"orca orchestration send --to {b[r]} --subject \"{ticket} repair r{n}\" --body-file {p}"]
    _, _, _, problems = T.code_state(folder, r)
    if problems:
        return 2, "not-ready", f"{name}'s builder hasn't finished: " + "; ".join(problems) + f". Message {b[r]} if it has stopped", None, []
    final = final or st == "DELTA_PASS"
    notes = folder / f"{name}-integrity.md"
    return 0, f"review r{n + 1}", f"{name} is saved and ready", f"review-{name}-r{n + 1}", hr + [
        *(["Final: yes"] if final else []),
        *([(f"Integrity observations: {notes}. Name this file in the reviewer's brief. It lists added skips "
           "and suppressions, removed tests and changed check config. Each one is a lead to judge, not a finding.")]
          if notes.exists() else []),
        (f"Role: review controller for round {n + 1} of {name}. Review only the Checkout. Read the Related repos only for context. "
        "Run the review-loop skill as the controller; start the reviewer with "
        f"`orca orchestration worker-start --environment local {role('reviewer')} --worktree current --spec-file <its brief>`. "
        "Record the outcomes row and return one result.")]


STALE_DAYS = 14  # status hides tickets untouched this long; their /tmp folders linger after shipping


def checkout_name(path):
    """The repo name outcomes.csv uses; Orca's workspaces/<repo>/<name> layout when the checkout is gone."""
    try:
        return T.repo_name(Path(path))
    except Exception:  # noqa: BLE001 - a removed checkout raises from git or the path; fall back to the folder name
        return Path(path).parent.name.lower()


def status(folder):
    """One ticket for the board: next's verdict without writing anything, and its review rounds per repo."""
    s = load(folder)
    gone = [Path(p).name for p in s["repos"] if not Path(p).is_dir()]
    try:
        if gone:  # usually a reopened ticket that got a new workspace
            raise LookupError(f"checkout {', '.join(gone)} no longer exists: run pipeline.py init with the current checkout")
        code, phase, why, _, _ = plan(folder.name, folder, s, False, write=False)
        verdict = {0: "NEXT", 2: "STOP", 3: "DONE"}[code]
    except LookupError as e:
        verdict, phase, why = "ERROR", "checkout gone", str(e)
    except Exception as e:  # noqa: BLE001 - a removed checkout or an older scratch layout; show it, don't hide the ticket
        verdict, phase, why = "ERROR", "?", f"{type(e).__name__}: {e}"
    repos = {checkout_name(p): {"repo": checkout_name(p), "path": p, "builder": s.get("builders", {}).get(p), "rounds": [], "human": None} for p in s["repos"]}
    for r in T.outcome_rows(folder):
        repo = repos.get(r[2])
        if repo is None:  # a repo dropped from pipeline.json: its rows don't decide anything
            continue
        if r[3] == "human":
            repo["human"], repo["human_date"] = r[10], r[0]
        elif r[3].isdigit():
            num = lambda v: int(v) if v.isdigit() else 0
            repo["rounds"].append({"n": int(r[3]), "status": r[10], "blocking": num(r[5]), "should_fix": num(r[6])})
            # ponytail: a round on a later day than the verdict means the PR reopened; a same-day reopen is missed,
            # because rows carry dates only and late round rows land after the verdict on the same day
            if r[0] > repo.get("human_date", r[0]):
                repo["human"] = None
                repo.pop("human_date")
    for v in repos.values():
        v.pop("human_date", None)
    shipped = all(v["human"] == "APPROVED" for v in repos.values())
    return {"ticket": folder.name, "verdict": verdict, "phase": phase, "why": why, "shipped": shipped,
            "updated": max(p.stat().st_mtime for p in folder.iterdir()), "repos": list(repos.values())}


def board(ticket=None, root=Path("/tmp"), now=None):
    folders = [root / ticket] if ticket else sorted(p.parent for p in root.glob("*/pipeline.json"))
    out = [status(f) for f in folders]
    if ticket:
        return out
    cutoff = (now or time.time()) - STALE_DAYS * 86400
    return [t for t in out if not t["shipped"] and t["updated"] >= cutoff]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["init", "next", "set", "status"])
    ap.add_argument("--ticket")
    ap.add_argument("--base")
    ap.add_argument("--repo", action="append", default=[])
    ap.add_argument("--related", action="append", default=[])
    ap.add_argument("--small", action="store_true")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--builder")
    ap.add_argument("--task", help="with set: the Orca task id of the phase just started, for the next one's --deps")
    a = ap.parse_args()
    if a.cmd == "status":
        print(json.dumps(board(a.ticket)))
        return 0
    if not a.ticket:
        ap.error(f"{a.cmd} needs --ticket")
    folder = Path("/tmp") / a.ticket
    f = folder / "pipeline.json"
    if a.cmd == "init":
        if not (a.base and a.repo):
            ap.error("init needs --base and --repo")
        folder.mkdir(exist_ok=True)
        f.write_text(json.dumps({"base": a.base, "repos": [str(Path(r).resolve()) for r in a.repo],
                                 "related": [str(Path(r).resolve()) for r in a.related], "small": a.small}, indent=1))
        print(f"wrote {f}")
        return 0
    s = load(folder)
    if a.cmd == "set":
        if a.builder:
            repo = str(Path(a.repo[0]).resolve()) if a.repo else (s["repos"][0] if len(s["repos"]) == 1 else None)
            if repo not in s["repos"]:
                ap.error("set --builder needs --repo naming one of the ticket's checkouts")
            s["builders"] = {**builders(s), repo: a.builder}
            s.pop("builder", None)
        if a.task:
            s["last_task"] = a.task
        f.write_text(json.dumps(s, indent=1))
        return 0
    code, phase, why, name, out = plan(a.ticket, folder, s, a.final)
    print(f"{'STOP' if code == 2 else 'DONE' if code == 3 else 'NEXT'}: {phase} ({why})")
    if name:
        p = brief(folder, name, out)
        agent = role("investigator" if phase == "investigate" else "review_controller" if phase.startswith("review") else "builder")
        where = f"path:{out[1].removeprefix('Checkout: ')}" if phase == "build" or phase.startswith("review") else "current"
        print(start(p, f"{a.ticket} {phase} {name.removeprefix('build-')}" if phase == "build" else f"{a.ticket} {phase}", agent, s, where=where))
        print(f"then: python3 -I ~/agent-workflow/bin/pipeline.py set --ticket {a.ticket} --task <task id>"
              + (f" --builder dispatch:<dispatch id> --repo {out[1].removeprefix('Checkout: ')}" if phase == "build" else ""))
    else:
        print(*out, sep="\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
