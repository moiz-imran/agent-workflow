#!/usr/bin/env python3
"""Append validated rows to a ticket's outcomes.csv, and report across tickets.

  python3 -I outcomes.py add --ticket T --round N --snapshot TREE --status S
        [--blocking 0 --should-fix 0 --accepted 0 --rejected 0 --regressions 0] [--repo PATH]
  python3 -I outcomes.py add --ticket T --round human --status APPROVED --human-changes 2 --human-bugs 0 --pr-lines 240
  python3 -I outcomes.py stats [--since YYYY-MM-DD]
  python3 -I outcomes.py version

Rows are written to /tmp/<ticket>/outcomes.csv (writable from the Codex sandbox).
review-gate.py archive copies every ticket folder to ~/agent-workflow/clients/<owner>/tickets/
and rebuilds each client's outcomes.csv and the combined ~/agent-workflow/outcomes.csv; stats runs that first, then
reads the combined file, so in-progress tickets are included.
Every row ends with `workflow`: a short hash of the workflow files (WORKFLOW_FILES) when it was written,
so stats can group rounds by the workflow version that ran them. Rows before 2026-12 have none.
"""
import argparse
import csv
import datetime as dt
import hashlib
import importlib.util
import re
import shutil
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROUND_STATUS = {"CLEAN", "FINDINGS", "NEEDS_DECISION", "DELTA_PASS", "INCOMPLETE"}
HUMAN_STATUS = {"APPROVED", "CHANGES_REQUESTED", "NO_REVIEW"}
# Earlier labels, folded for stats only; files are not rewritten. NEEDS_OPUS was renamed 2026-12-05.
LEGACY = {"REPAIR_REQUIRED": "FINDINGS", "NOT_CLEAN": "FINDINGS", "CHANGES_NEEDED": "FINDINGS",
          "NEEDS_OPUS": "NEEDS_DECISION", "FINAL_REVIEW_PENDING": "INCOMPLETE", "PUSHED_NO_REVIEW": "NO_REVIEW"}
REPO_ALIASES = {}  # old short repo names -> directory names, if your history has any
COMBINED = Path.home() / "agent-workflow" / "outcomes.csv"
HERE = Path(__file__).resolve().parent
WORKFLOW_FILES = ["ticket-workflow.md", "delegation.md", "standards/*.md", "clients/*/*.md", "bin/*.py", "bin/*.toml",
                  "~/.claude/CLAUDE.md", "~/.claude/skills/*review*/SKILL.md", "~/.codex/skills/*review*/SKILL.md",
                  "~/.codex/AGENTS.md"]


def workflow_version():
    """8-hex hash over the workflow files' names and contents; test files and backups don't count."""
    h, root = hashlib.sha256(), Path.home() / "agent-workflow"
    for pat in WORKFLOW_FILES:
        base, pat = (Path.home(), pat[2:]) if pat.startswith("~/") else (root, pat)
        for f in sorted(base.glob(pat)):
            if f.is_file() and not f.name.startswith("test_"):
                h.update(f"{f.relative_to(base)}\0".encode() + f.read_bytes() + b"\0")
    return h.hexdigest()[:8]


TICKET_ID = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")  # the id alone: side folders (ABC-1-web) count under ABC-1


def repo_name(cwd):
    url = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True,
                         check=True).stdout.strip().rstrip("/")
    return re.sub(r"\.git$", "", url.rsplit("/", 1)[-1]).lower()


def add(a):
    human = a.round == "human"
    allowed = HUMAN_STATUS if human else ROUND_STATUS
    if a.status not in allowed:
        sys.exit(f"status must be one of {sorted(allowed)}")
    if not human and not a.round.isdigit():
        sys.exit("round is a number, or 'human'")
    if human and None in (a.human_changes, a.human_bugs, a.pr_lines):
        sys.exit("a human row needs --human-changes, --human-bugs and --pr-lines")
    n = lambda v: "" if v is None else str(v)
    row = [dt.date.today().isoformat(), a.ticket, repo_name(a.repo), a.round, a.snapshot or "",
           n(a.blocking), n(a.should_fix), n(a.accepted), n(a.rejected), n(a.regressions), a.status,
           n(a.human_changes) if human else "", n(a.human_bugs) if human else "", n(a.pr_lines) if human else "", workflow_version()]
    path = Path("/tmp") / a.ticket / "outcomes.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    archived = sorted((Path.home() / "agent-workflow" / "clients").glob(f"*/tickets/{a.ticket}/outcomes.csv"))
    if not path.exists() and archived:  # scratch folder gone: archive would copy a one-row file over the old rows
        shutil.copy(archived[0], path)
    if not human and path.exists():
        with open(path) as f:
            taken = {(r[2], r[3]) for r in csv.reader(f) if len(r) > 3}
        if (row[2], a.round) in taken:
            nxt = max(int(r) for repo, r in taken if repo == row[2] and r.isdigit()) + 1
            sys.exit(f"round {a.round} already has a row for {row[2]}; a new review (even on the same tree) is round {nxt}")
    with open(path, "a", newline="") as f:
        csv.writer(f).writerow(row)
    print(",".join(row), "->", path)


CODEX_DB = Path.home() / ".codex" / "state_5.sqlite"


def codex_tokens(since, db=CODEX_DB):
    """Threads and total tokens per ticket from Codex's thread index.

    Codex keeps most rollouts out of ~/.codex/sessions now, so the jsonl scan saw 13 of 144 threads in the
    week to 2026-11-30. The index has no fresh/cached split: tokens_used is the thread's total."""
    out = defaultdict(lambda: [0, 0])
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        found = con.execute("select coalesce(git_branch, ''), cwd, title, first_user_message, tokens_used from threads "
                            "where created_at >= strftime('%s', ?)", (since,)).fetchall()
    except sqlite3.Error as e:
        print(f"(Codex usage skipped: {db}: {e})", file=sys.stderr)
        return out
    for branch, cwd, title, first, tokens in found:
        # shortcut: first id-shaped word wins, branch first; a prompt that says UTF-8 before its ticket is misfiled.
        m = TICKET_ID.search(" ".join((branch, cwd, title, first[:4000])))
        t = out[m[0] if m else "(no ticket)"]
        t[0] += 1
        t[1] += tokens or 0
    return out


def stats(a):
    try:
        spec = importlib.util.spec_from_file_location("gate", HERE / "review-gate.py")
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        gate.archive()
    except OSError as e:
        print(f"(archive skipped: {e}; using the last combined file)", file=sys.stderr)
    with open(COMBINED) as f:
        rows = [r for r in csv.DictReader(f) if r["date"][:10] >= a.since]
    by = defaultdict(list)
    for r in rows:
        by[r["ticket"]].append(r)
    tokens = codex_tokens(a.since)
    num = lambda v: int(v) if str(v).strip().isdigit() else 0
    print(f"# Workflow stats since {a.since}\n")
    print("| Ticket | Repos | Rounds | Blocking | Should-fix | Regressions | Last status | Human review | Codex threads | Codex tokens |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for t in sorted(by):
        rs = [r for r in by[t] if r["round"] != "human"]
        hs = [r for r in by[t] if r["round"] == "human"]
        last = LEGACY.get(rs[-1]["status"], rs[-1]["status"]) if rs else ""
        human = "; ".join(f"{LEGACY.get(h['status'], h['status']) or '?'} ({h['human_changes_requested'] or 0} changes, "
                          f"{h['human_bugs_found'] or 0} bugs, {h.get('pr_lines') or '?'} lines)" for h in hs) or "—"
        s, total = tokens.pop(t, [0, 0])
        print(f"| {t} | {', '.join(sorted({REPO_ALIASES.get(r['repo'], r['repo']) for r in by[t]}))} | {len(rs)} | {sum(num(r['blocking']) for r in rs)} | "
              f"{sum(num(r['should_fix']) for r in rs)} | {sum(num(r['repair_regressions']) for r in rs)} | {last} | {human} | "
              f"{s} | {total / 1e6:.1f}M |")
    for t, (s, total) in sorted(tokens.items()):
        print(f"| {t} | — | 0 | | | | | | {s} | {total / 1e6:.1f}M |")
    by_wf = defaultdict(lambda: [set(), 0, 0, 0])
    for r in rows:
        w = by_wf[r.get("workflow") or "(none)"]
        w[0].add(r["ticket"])
        if r["round"] == "human":
            w[3] += num(r["human_bugs_found"])
        else:
            w[1] += 1
            w[2] += num(r["repair_regressions"])
    print("\n| Workflow | Tickets | Rounds | Regressions | Human bugs |\n|---|---|---|---|---|")
    for v, (ts, n, reg, bugs) in sorted(by_wf.items()):
        print(f"| {v} | {len(ts)} | {n} | {reg} | {bugs} |")
    print("\nA human row carries the version current at the human review, not the one that built the code.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("--ticket", required=True)
    p.add_argument("--round", required=True)
    p.add_argument("--status", required=True)
    p.add_argument("--snapshot")
    p.add_argument("--repo", default=".")
    for k in ("blocking", "should-fix", "accepted", "rejected", "regressions", "human-changes", "human-bugs", "pr-lines"):
        p.add_argument(f"--{k}", type=int)
    sub.add_parser("version")
    s = sub.add_parser("stats")
    s.add_argument("--since", default=(dt.date.today() - dt.timedelta(days=7)).isoformat())
    a = ap.parse_args()
    if a.cmd == "version":
        print(workflow_version())
    else:
        add(a) if a.cmd == "add" else stats(a)


if __name__ == "__main__":
    main()
