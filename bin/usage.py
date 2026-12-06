#!/usr/bin/env python3
"""Token use per ticket checkout, read from the session logs Codex and Claude already write.

  python3 -I usage.py [--ticket T] [--since YYYY-MM-DD] [--csv]
  python3 -I usage.py --ticket T --save   # keep the totals in usage.csv before the workspace is deleted

Codex: the last token_count event of each rollout-*.jsonl in ~/.codex/sessions and ~/.codex/archived_sessions,
grouped by session_meta.cwd.
Claude: assistant-message usage in ~/.claude/projects/**/*.jsonl (subagents included), grouped by cwd,
each API response counted once (message id + request id).
--ticket keeps checkouts whose path contains the ticket key (case-insensitive) and adds that ticket's
review rounds and findings from outcomes.csv.

Counters stay separate: fresh input, cache write, cache read, output, and reasoning (a subset of
output, never added). Codex input_tokens includes cache reads, so fresh = input - cached.
These are processed tokens. They are not subscription quota or dollars; compare only similar tickets.
ponytail: groups by checkout path, so builder, controller and orchestrator Claude sessions in the same
checkout share one row; split by session when role costs matter.
Deleting a workspace in Orca deletes its Claude transcripts (seen Dec 2026). Codex sessions are kept by
date, not by workspace, and stay while they are archived rather than deleted. So run --save after the
human review, before deleting the workspace. --save keeps one row per ticket, checkout and provider in
usage.csv, and never replaces a row with one from fewer sessions (a rerun after deletion loses nothing).
"""
import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

HOME = Path.home()
CODEX = (HOME / ".codex" / "sessions", HOME / ".codex" / "archived_sessions")
CLAUDE = HOME / ".claude" / "projects"
OUTCOMES = Path(__file__).resolve().parent.parent / "outcomes.csv"
USAGE = OUTCOMES.with_name("usage.csv")
FIELDS = ("sessions", "fresh", "cache_write", "cache_read", "output", "reasoning")


def codex_sessions(since, want):
    for f in (f for root in CODEX for f in root.rglob("rollout-*.jsonl")):
        cwd, last, first = None, None, None
        with open(f, errors="ignore") as fh:
            for line in fh:
                if '"session_meta"' not in line and '"token_count"' not in line:
                    continue  # ponytail: substring prefilter; rollouts run to megabytes
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                p = d.get("payload") or {}
                if d.get("type") == "session_meta" and cwd is None:
                    cwd, first = p.get("cwd"), d.get("timestamp", "")
                    if not want(cwd or ""):
                        break  # other ticket: skip the rest of a large file
                elif p.get("type") == "token_count" and (p.get("info") or {}).get("total_token_usage"):
                    last = p["info"]["total_token_usage"]
        if cwd and last and first[:10] >= since and want(cwd):
            cached = last.get("cached_input_tokens", 0)
            yield cwd, first[:10], {"fresh": last.get("input_tokens", 0) - cached, "cache_read": cached,
                                    "cache_write": last.get("cache_write_input_tokens", 0),
                                    "output": last.get("output_tokens", 0),
                                    "reasoning": last.get("reasoning_output_tokens", 0)}


def codex_outside(ticket, since):
    """Codex sessions started in the home folder that mention the ticket. Their tokens are not counted:
    a home-folder session can cover several tickets, so they can't be attributed to one."""
    n = 0
    for f in (f for root in CODEX for f in root.rglob("rollout-*.jsonl")):
        with open(f, errors="ignore") as fh:
            try:
                meta = json.loads(fh.readline())
            except ValueError:
                continue
            p = meta.get("payload") or {}
            if (p.get("cwd") == str(HOME) and meta.get("timestamp", "")[:10] >= since
                    and ticket.lower() in fh.read().lower()):
                n += 1
    return n


def claude_sessions(since, want):
    for f in CLAUDE.rglob("*.jsonl"):
        if not want(f.relative_to(CLAUDE).parts[0]):  # the project folder name encodes the cwd
            continue
        cwd, day, seen, t = None, "", set(), defaultdict(int)
        with open(f, errors="ignore") as fh:
            for line in fh:
                if '"usage"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                m = d.get("message") or {}
                u, key = m.get("usage"), (m.get("id"), d.get("requestId"))
                if d.get("type") != "assistant" or not u or key in seen:
                    continue
                seen.add(key)
                cwd, day = cwd or d.get("cwd"), day or d.get("timestamp", "")[:10]
                t["fresh"] += u.get("input_tokens", 0)
                t["cache_write"] += u.get("cache_creation_input_tokens", 0)
                t["cache_read"] += u.get("cache_read_input_tokens", 0)
                t["output"] += u.get("output_tokens", 0)
                t["reasoning"] += (u.get("output_tokens_details") or {}).get("thinking_tokens", 0)
        if cwd and t and day >= since and want(cwd):
            yield cwd, day, t


def ticket_outcomes(ticket):
    if not OUTCOMES.exists():
        return ""
    with open(OUTCOMES) as f:
        rows = [r for r in csv.DictReader(f) if r["ticket"].lower() == ticket.lower() and r["round"].isdigit()]
    if not rows:
        return "outcomes.csv: no review rounds"
    n = lambda k: sum(int(r[k] or 0) for r in rows)
    return f"outcomes.csv: {len(rows)} review rounds, {n('blocking')} blocking, {n('should_fix')} should-fix"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticket")
    ap.add_argument("--since", default="0000")
    ap.add_argument("--csv", action="store_true")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--out", default=str(USAGE))
    a = ap.parse_args()
    if a.save and not a.ticket:
        ap.error("--save needs --ticket")

    rows = defaultdict(lambda: defaultdict(int))  # (cwd, provider) -> counters
    days = defaultdict(set)
    want = lambda s: not a.ticket or a.ticket.lower() in s.lower()
    for provider, source in (("codex", codex_sessions), ("claude", claude_sessions)):
        for cwd, day, t in source(a.since, want):
            r = rows[(cwd, provider)]
            r["sessions"] += 1
            for k, v in t.items():
                r[k] += v
            days[cwd].add(day)
    outside = codex_outside(a.ticket, a.since) if a.ticket else 0
    if outside:
        print(f"{outside} Codex session(s) ran from {HOME} and mention {a.ticket}. They are not counted below.",
              file=sys.stderr)
    if not rows:
        sys.exit("no sessions matched")

    if a.save:
        out, cols = Path(a.out), ["ticket", "checkout", "provider", "first_day", *FIELDS]
        kept = {}
        if out.exists():
            with open(out) as f:
                kept = {(r["ticket"], r["checkout"], r["provider"]): r for r in csv.DictReader(f)}
        for (cwd, prov), r in rows.items():
            new = {"ticket": a.ticket.upper(), "checkout": cwd, "provider": prov, "first_day": min(days[cwd]), **r}
            old = kept.get((new["ticket"], cwd, prov))
            if not old or int(old["sessions"]) <= r["sessions"]:
                kept[(new["ticket"], cwd, prov)] = new
        with open(out, "w", newline="") as f:
            w = csv.DictWriter(f, cols)
            w.writeheader()
            w.writerows(sorted(kept.values(), key=lambda r: (r["first_day"], r["ticket"], r["checkout"], r["provider"])))
        print(f"saved {len(rows)} row(s) for {a.ticket.upper()} to {out}")
    if a.csv:
        w = csv.writer(sys.stdout)
        w.writerow(["checkout", "provider", "first_day", *FIELDS])
        for (cwd, prov), r in sorted(rows.items()):
            w.writerow([cwd, prov, min(days[cwd]), *(r[k] for k in FIELDS)])
        return 0
    fmt = lambda v: f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}k" if v >= 1e3 else str(v)
    for cwd in sorted({c for c, _ in rows}, key=lambda c: min(days[c])):
        print(f"{cwd}  ({min(days[cwd])} .. {max(days[cwd])})")
        for prov in ("claude", "codex"):
            if r := rows.get((cwd, prov)):
                print(f"  {prov:<6} {r['sessions']:>3} sessions  fresh {fmt(r['fresh'])} · cache write {fmt(r['cache_write'])}"
                      f" · cache read {fmt(r['cache_read'])} · output {fmt(r['output'])} (reasoning {fmt(r['reasoning'])})")
    if a.ticket:
        print(ticket_outcomes(a.ticket))
    print("Processed tokens, not quota or cost. Compare only similar tickets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
