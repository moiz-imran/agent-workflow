#!/usr/bin/env python3
"""Append validated rows to a ticket's outcomes.csv, and report across tickets.

  python3 -I outcomes.py add --ticket T --round N --snapshot TREE --status S
        [--blocking 0 --should-fix 0 --accepted 0 --rejected 0 --regressions 0] [--repo PATH]
  python3 -I outcomes.py add --ticket T --round human --status APPROVED --human-changes 2 --human-bugs 0
  python3 -I outcomes.py stats [--since YYYY-MM-DD]

Rows are written to /tmp/<ticket>/outcomes.csv (writable from the Codex sandbox).
review-gate.py archive copies every ticket folder to ~/agent-workflow/clients/<owner>/tickets/
and rebuilds each client's outcomes.csv and the combined ~/agent-workflow/outcomes.csv; stats runs that first, then
reads the combined file, so in-progress tickets are included.
"""
import argparse
import csv
import datetime as dt
import glob
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROUND_STATUS = {"CLEAN", "FINDINGS", "NEEDS_OPUS", "DELTA_PASS", "INCOMPLETE"}
HUMAN_STATUS = {"APPROVED", "CHANGES_REQUESTED", "NO_REVIEW"}
# Labels used before 2026-11-19, folded for stats only; files are not rewritten.
LEGACY = {"REPAIR_REQUIRED": "FINDINGS", "NOT_CLEAN": "FINDINGS", "CHANGES_NEEDED": "FINDINGS",
          "NEEDS_DECISION": "NEEDS_OPUS", "FINAL_REVIEW_PENDING": "INCOMPLETE", "PUSHED_NO_REVIEW": "NO_REVIEW"}
REPO_ALIASES = {}  # old short repo names -> directory names, if your history has any
COMBINED = Path.home() / "agent-workflow" / "outcomes.csv"
HERE = Path(__file__).resolve().parent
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
    if human and (a.human_changes is None or a.human_bugs is None):
        sys.exit("a human row needs --human-changes and --human-bugs")
    n = lambda v: "" if v is None else str(v)
    row = [dt.date.today().isoformat(), a.ticket, repo_name(a.repo), a.round, a.snapshot or "",
           n(a.blocking), n(a.should_fix), n(a.accepted), n(a.rejected), n(a.regressions), a.status,
           n(a.human_changes) if human else "", n(a.human_bugs) if human else ""]
    path = Path("/tmp") / a.ticket / "outcomes.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", newline="") as f:
        csv.writer(f).writerow(row)
    print(",".join(row), "->", path)


def codex_tokens(since):
    """Fresh (uncached) and cached input tokens per ticket from Codex session logs."""
    out = defaultdict(lambda: [0, 0, 0])
    for f in glob.glob(os.path.expanduser("~/.codex/sessions/*/*/*/*.jsonl")):
        if "/".join(f.split("/")[-4:-1]).replace("/", "-") < since:
            continue
        text, last, cwd = "", None, ""
        for line in open(f, errors="ignore"):
            try:
                o = json.loads(line)
            except ValueError:
                continue
            p = o.get("payload", {})
            if o.get("type") == "session_meta":
                cwd = p.get("cwd", "")
            elif p.get("type") == "user_message" and len(text) < 4000:
                text += p.get("message") or ""
            elif p.get("type") == "token_count" and p.get("info"):
                last = p["info"]["total_token_usage"]
        # ponytail: first id-shaped word wins; a prompt that says UTF-8 before its ticket is misfiled.
        m = TICKET_ID.search(cwd + " " + text)
        if last:
            t = out[m[0] if m else "(no ticket)"]
            t[0] += 1
            t[1] += last["input_tokens"] - last.get("cached_input_tokens", 0)
            t[2] += last.get("cached_input_tokens", 0)
    return out


def stats(a):
    try:
        spec = importlib.util.spec_from_file_location("gate", HERE / "review-gate.py")
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        gate.archive()
    except OSError as e:
        print(f"(archive skipped: {e}; using the last combined file)", file=sys.stderr)
    rows = [r for r in csv.DictReader(open(COMBINED)) if r["date"][:10] >= a.since]
    by = defaultdict(list)
    for r in rows:
        by[r["ticket"]].append(r)
    tokens = codex_tokens(a.since)
    num = lambda v: int(v) if str(v).strip().isdigit() else 0
    print(f"# Workflow stats since {a.since}\n")
    print("| Ticket | Repos | Rounds | Blocking | Should-fix | Regressions | Last status | Human review | Codex sessions | Codex fresh / cached tokens |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for t in sorted(by):
        rs = [r for r in by[t] if r["round"] != "human"]
        hs = [r for r in by[t] if r["round"] == "human"]
        last = LEGACY.get(rs[-1]["status"], rs[-1]["status"]) if rs else ""
        human = "; ".join(f"{LEGACY.get(h['status'], h['status']) or '?'} ({h['human_changes_requested'] or 0} changes, "
                          f"{h['human_bugs_found'] or 0} bugs)" for h in hs) or "—"
        s, fresh, cached = tokens.pop(t, [0, 0, 0])
        print(f"| {t} | {', '.join(sorted({REPO_ALIASES.get(r['repo'], r['repo']) for r in by[t]}))} | {len(rs)} | {sum(num(r['blocking']) for r in rs)} | "
              f"{sum(num(r['should_fix']) for r in rs)} | {sum(num(r['repair_regressions']) for r in rs)} | {last} | {human} | "
              f"{s} | {fresh / 1e6:.1f}M / {cached / 1e6:.1f}M |")
    for t, (s, fresh, cached) in sorted(tokens.items()):
        print(f"| {t} | — | 0 | | | | | | {s} | {fresh / 1e6:.1f}M / {cached / 1e6:.1f}M |")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add")
    p.add_argument("--ticket", required=True)
    p.add_argument("--round", required=True)
    p.add_argument("--status", required=True)
    p.add_argument("--snapshot")
    p.add_argument("--repo", default=".")
    for k in ("blocking", "should-fix", "accepted", "rejected", "regressions", "human-changes", "human-bugs"):
        p.add_argument(f"--{k}", type=int)
    s = sub.add_parser("stats")
    s.add_argument("--since", default=(dt.date.today() - dt.timedelta(days=7)).isoformat())
    a = ap.parse_args()
    add(a) if a.cmd == "add" else stats(a)


if __name__ == "__main__":
    main()
