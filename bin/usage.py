#!/usr/bin/env python3
"""Token use per ticket checkout, read from the session logs Codex, Claude and Antigravity already write.

  python3 -I usage.py [--ticket T] [--since YYYY-MM-DD] [--csv] [--by-role]
  python3 -I usage.py --ticket T --save   # keep the totals in usage.csv before the workspace is deleted

Codex: the last token_count event of each rollout-*.jsonl in ~/.codex/sessions and ~/.codex/archived_sessions,
grouped by session_meta.cwd.
Claude: assistant-message usage in ~/.claude/projects/**/*.jsonl (subagents included), grouped by cwd,
each API response counted once (message id + request id).
Antigravity (agy): per-step tokens in ~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl,
grouped by the conversation's first non-home folder in conversation_summaries.db. Its input_tokens excludes
cache reads. It records no cache writes or reasoning.
--ticket keeps checkouts whose path contains the ticket key (case-insensitive) and adds that ticket's
review rounds and findings from outcomes.csv.
--by-role classifies each session into planner, builder, review_controller, reviewer or orchestrator from its
first user prompt and provider.

Counters stay separate: fresh input, cache write, cache read, output, and reasoning (a subset of
output, never added). Codex input_tokens includes cache reads, so fresh = input - cached.
These are processed tokens. They are not subscription quota or dollars; compare only similar tickets.
Deleting a workspace in Orca deletes its Claude transcripts (seen Dec 2026). Codex sessions are kept by
date, not by workspace, and stay while they are archived rather than deleted. So run --save after the
human review, before deleting the workspace. --save keeps one row per ticket, checkout and provider in
usage.csv, and never replaces a row with one from fewer sessions (a rerun after deletion loses nothing).
"""
import argparse
import csv
import json
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import unquote, urlparse

HOME = Path.home()
CODEX = (HOME / ".codex" / "sessions", HOME / ".codex" / "archived_sessions")
CLAUDE = HOME / ".claude" / "projects"
AGY = HOME / ".gemini" / "antigravity-cli"
OUTCOMES = Path(__file__).resolve().parent.parent / "outcomes.csv"
USAGE = OUTCOMES.with_name("usage.csv")
FIELDS = ("sessions", "fresh", "cache_write", "cache_read", "output", "reasoning")


def infer_role(provider, prompt):
    """Best-effort role label from the session's first user prompt and provider."""
    p = (prompt or "").lower()
    if re.search(r"\brole:\s*review controller\b|review-loop skill as the controller", p):
        return "review_controller"
    if re.search(r"\brole:\s*(?:independent\s+read-only\s+)?reviewer\b", p) or provider == "codex":
        return "reviewer"
    # Sessions from before the planner role say "Role: investigator".
    if re.search(r"\brole:\s*(?:planner|investigator)\b|write .*spec\.md|write map\.md", p) or provider == "antigravity":
        return "planner"
    if re.search(r"\brole:\s*builder\b|repair round \d+", p):
        return "builder"
    return "orchestrator"


def _first_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict) and isinstance(c.get("text"), str))
    return ""


def codex_sessions(since, want):
    for f in (f for root in CODEX for f in root.rglob("rollout-*.jsonl")):
        cwd, last, first, prompt = None, None, None, ""
        with open(f, errors="ignore") as fh:
            for line in fh:
                if '"session_meta"' not in line and '"token_count"' not in line and (prompt or '"user_message"' not in line):
                    continue  # shortcut: substring prefilter; rollouts run to megabytes
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                p = d.get("payload") or {}
                if d.get("type") == "session_meta" and cwd is None:
                    cwd, first = p.get("cwd"), d.get("timestamp", "")
                    if not want(cwd or ""):
                        break  # other ticket: skip the rest of a large file
                elif not prompt and p.get("type") == "user_message":
                    prompt = str(p.get("message") or "")[:500]
                elif p.get("type") == "token_count" and (p.get("info") or {}).get("total_token_usage"):
                    last = p["info"]["total_token_usage"]
        if cwd and last and first[:10] >= since and want(cwd):
            cached = last.get("cached_input_tokens", 0)
            yield cwd, first[:10], infer_role("codex", prompt), {
                "fresh": last.get("input_tokens", 0) - cached, "cache_read": cached,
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
        cwd, day, seen, t, prompt = None, "", set(), defaultdict(int), ""
        with open(f, errors="ignore") as fh:
            for line in fh:
                if '"usage"' not in line and (prompt or '"user"' not in line):
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                m = d.get("message") or {}
                if not prompt and d.get("type") == "user":
                    prompt = _first_text(m.get("content"))[:500]
                    continue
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
            yield cwd, day, infer_role("claude", prompt), t


def agy_folders():
    """conversation id -> checkout: the first workspace folder that is not the home folder."""
    try:
        db = sqlite3.connect(f"file:{AGY / 'conversation_summaries.db'}?immutable=1", uri=True)  # mode=ro fails here; agy may hold it open
        rows = db.execute("select conversation_id, workspace_uris from conversation_summaries").fetchall()
        db.close()
    except sqlite3.Error:
        return {}
    out = {}
    for cid, uris in rows:
        try:
            dirs = [unquote(urlparse(u).path) for u in json.loads(uris)]
        except ValueError:
            continue
        if dirs:
            out[cid] = next((x for x in dirs if x != str(HOME)), dirs[0])
    return out


def agy_sessions(since, want):
    folders = agy_folders()
    for f in (AGY / "brain").glob("*/.system_generated/logs/transcript.jsonl"):
        cwd = folders.get(f.parents[2].name)
        if not cwd or not want(cwd):
            continue
        day, t, prompt = "", defaultdict(int), ""
        with open(f, errors="ignore") as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if not prompt and d.get("role") == "user":
                    prompt = str(d.get("content") or d.get("text") or "")[:500]
                day = day or d.get("created_at", "")[:10]
                t["fresh"] += d.get("input_tokens", 0)
                t["cache_read"] += d.get("cache_read_tokens", 0)
                t["output"] += d.get("output_tokens", 0)
        if any(t.values()) and day >= since:
            yield cwd, day, infer_role("antigravity", prompt), t


def ticket_outcomes(ticket):
    if not OUTCOMES.exists():
        return ""
    with open(OUTCOMES) as fh:
        rows = [r for r in csv.DictReader(fh) if r["ticket"].lower() == ticket.lower() and r["round"].isdigit()]
    if not rows:
        return "outcomes.csv: no review rounds"
    n = lambda k: sum(int(r[k] or 0) for r in rows)
    return f"outcomes.csv: {len(rows)} review rounds, {n('blocking')} blocking, {n('should_fix')} should-fix"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticket")
    ap.add_argument("--since", default="0000")
    ap.add_argument("--csv", action="store_true")
    ap.add_argument("--by-role", action="store_true")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--out", default=str(USAGE))
    a = ap.parse_args()
    if a.save and not a.ticket:
        ap.error("--save needs --ticket")

    rows = defaultdict(lambda: defaultdict(int))  # (cwd, provider) -> counters
    by_role = defaultdict(lambda: defaultdict(int))  # (cwd, role, provider) -> counters
    days = defaultdict(set)
    want = lambda s: not a.ticket or a.ticket.lower() in s.lower()
    for provider, source in (("codex", codex_sessions), ("claude", claude_sessions),
                             ("antigravity", agy_sessions)):
        for cwd, day, role, t in source(a.since, want):
            for bucket in (rows[(cwd, provider)], by_role[(cwd, role, provider)]):
                bucket["sessions"] += 1
                for k, v in t.items():
                    bucket[k] += v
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
        if a.by_role:
            w.writerow(["checkout", "role", "provider", "first_day", *FIELDS])
            for (cwd, role, prov), r in sorted(by_role.items()):
                w.writerow([cwd, role, prov, min(days[cwd]), *(r[k] for k in FIELDS)])
        else:
            w.writerow(["checkout", "provider", "first_day", *FIELDS])
            for (cwd, prov), r in sorted(rows.items()):
                w.writerow([cwd, prov, min(days[cwd]), *(r[k] for k in FIELDS)])
        return 0
    fmt = lambda v: f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v / 1e3:.0f}k" if v >= 1e3 else str(v)
    for cwd in sorted({c for c, _ in rows}, key=lambda c: min(days[c])):
        print(f"{cwd}  ({min(days[cwd])} .. {max(days[cwd])})")
        if a.by_role:
            for (_, role, prov), r in sorted((k, v) for k, v in by_role.items() if k[0] == cwd):
                print(f"  {role:<17} {prov:<11} {r['sessions']:>3} sessions  fresh {fmt(r['fresh'])} · cache write {fmt(r['cache_write'])}"
                      f" · cache read {fmt(r['cache_read'])} · output {fmt(r['output'])} (reasoning {fmt(r['reasoning'])})")
        else:
            for prov in ("claude", "codex", "antigravity"):
                if r := rows.get((cwd, prov)):
                    print(f"  {prov:<11} {r['sessions']:>3} sessions  fresh {fmt(r['fresh'])} · cache write {fmt(r['cache_write'])}"
                          f" · cache read {fmt(r['cache_read'])} · output {fmt(r['output'])} (reasoning {fmt(r['reasoning'])})")
    if a.ticket:
        print(ticket_outcomes(a.ticket))
    print("Processed tokens, not quota or cost. Compare only similar tickets.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
