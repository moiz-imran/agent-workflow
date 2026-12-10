#!/usr/bin/env python3
"""Prechecks for the workflow's Orca automations (see README.md here): exit 0 when there is work, 1 when not.

  python3 -I due.py digest [--mark]
  python3 -I due.py pr-comments [--list] [--mark]
  python3 -I due.py human-rows [--list]

digest:      outcomes.csv or gate-overrides.log changed since the last digest.
pr-comments: an open PR of yours has a bot comment or review newer than the last check.
             --list prints `<pr url>\t<author>\t<comment url>` per new comment.
human-rows:  a PR of yours for a ticket in outcomes.csv has
             a human review event newer than that ticket and repo's last `human` row. An event is an
             APPROVED or CHANGES_REQUESTED review by a person, or a merge with neither (NO_REVIEW).
             --list prints `<ticket>\t<repo>\t<pr url>\t<status>\t<date>` per event.
             Needs no --mark: the rows it asks for close it.
--mark records now as the last run; the automation's agent runs it when it finishes.

ponytail: stamps are mtimes of files in ~/agent-workflow/.state; no history kept.
"""
import csv
import json
import re
import subprocess
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

HOME = Path.home() / "agent-workflow"
STATE = HOME / ".state"


def stamp(name):
    p = STATE / name
    return p.stat().st_mtime if p.exists() else 0.0


def mark(name):
    STATE.mkdir(exist_ok=True)
    (STATE / name).touch()


def gh(*a):
    return json.loads(subprocess.run(["gh", *a], capture_output=True, text=True, check=True).stdout or "[]")


# Review bots only; deploy bots (vercel, cloudflare) comment on every push.
REVIEW_BOTS = ("chatgpt-codex-connector", "coderabbitai", "copilot-pull-request-reviewer", "claude")


def is_bot(login):
    return login.endswith("[bot]") or login in REVIEW_BOTS


def new_comments(since):
    out = []
    for pr in gh("search", "prs", "--author=@me", "--state=open", "--json", "url,repository,number", "--limit", "50"):
        base = f"repos/{pr['repository']['nameWithOwner']}"
        n = pr["number"]
        items = (gh("api", "--paginate", f"{base}/pulls/{n}/comments")
                 + gh("api", "--paginate", f"{base}/issues/{n}/comments")
                 + gh("api", "--paginate", f"{base}/pulls/{n}/reviews"))
        for c in items:
            when = c.get("updated_at") or c.get("submitted_at") or ""
            if when and is_bot(c["user"]["login"]) and datetime.fromisoformat(when).timestamp() > since:
                out.append((pr["url"], c["user"]["login"], c.get("html_url", "")))
    return out


KEY = re.compile(r"[A-Z][A-Z0-9]+-\d+")
REPO_ALIASES = {}  # as outcomes.py: old short repo names -> directory names, or set [repo_aliases] in bin/gates.local.toml


def configured_aliases():
    aliases = dict(REPO_ALIASES)
    for name in ("gates.toml", "gates.local.toml"):
        p = HOME / "bin" / name
        if p.exists():
            extra = tomllib.loads(p.read_text()).get("repo_aliases") or {}
            if isinstance(extra, dict):
                aliases.update({str(k): str(v) for k, v in extra.items()})
    return {**aliases, **REPO_ALIASES}


def human_gaps(rows, prs, detail):
    """(ticket, repo, pr url, status, date) for each human review event newer than the last `human` row.

    An event is an APPROVED or CHANGES_REQUESTED review by a person, or a merge with neither (NO_REVIEW).
    rows: outcomes.csv dicts. prs: gh search results. detail(pr): gh pr view JSON with
    baseRefName, state, mergedAt and reviews. Release picks (base release/*) are rollout, not review.
    ponytail: compares dates; a second review on the same day as the last row is missed.
    """
    aliases = configured_aliases()
    name, last = {}, {}  # (key, repo) -> ticket folder name (keeps ABC-12-web) / last human row date
    for r in rows:
        k = KEY.match(r["ticket"])
        if not k:
            continue
        key = (k.group(), aliases.get(r["repo"], r["repo"]))
        if r["round"] == "human":
            last[key] = max(last.get(key, ""), r["date"][:10])
        else:
            name[key] = r["ticket"]
    out = []
    for pr in prs:
        k = KEY.search(pr["title"])
        key = (k.group(), pr["repository"]["name"]) if k else None
        if key not in name:
            continue
        d = detail(pr)
        if d["baseRefName"].startswith("release/"):
            continue
        events = [(v["state"], v["submittedAt"][:10]) for v in d["reviews"]
                  if v["state"] in ("APPROVED", "CHANGES_REQUESTED") and not is_bot(v["author"]["login"])]
        if not events and d["state"] == "MERGED":
            events = [("NO_REVIEW", d["mergedAt"][:10])]
        out += [(name[key], key[1], pr["url"], st, day) for st, day in events if day > last.get(key, "")]
    return sorted(out, key=lambda e: (e[0], e[1], e[4]))


def github_gaps():
    since = datetime.fromtimestamp(time.time() - 90 * 86400).date().isoformat()
    prs = gh("search", "prs", "--author=@me", f"--updated=>={since}", "--json", "url,repository,number,title", "--limit", "200")
    me = gh("api", "user")["login"]
    def detail(pr):
        d = gh("pr", "view", pr["url"], "--json", "baseRefName,state,mergedAt,reviews")
        d["reviews"] = [v for v in d["reviews"] if v["author"]["login"] != me]
        return d
    with open(HOME / "outcomes.csv") as f:
        rows = list(csv.DictReader(f))
    return human_gaps(rows, prs, detail)


def main(argv):
    if not argv or argv[0] not in ("digest", "pr-comments", "human-rows"):
        sys.exit(__doc__)
    cmd, flags = argv[0], set(argv[1:])
    name = cmd + ".stamp"
    if cmd == "digest":
        due = any(p.exists() and p.stat().st_mtime > stamp(name) for p in (HOME / "outcomes.csv", HOME / "gate-overrides.log"))
    elif cmd == "human-rows":
        found = github_gaps()
        if "--list" in flags:
            print("\n".join("\t".join(map(str, r)) for r in found))
        due = bool(found)
    else:
        found = new_comments(stamp(name))
        if "--list" in flags:
            print("\n".join("\t".join(r) for r in found))
        due = bool(found)
    if "--mark" in flags:
        mark(name)
    return 0 if due else 1


def demo():
    global STATE, HOME
    import tempfile
    HOME = STATE = Path(tempfile.mkdtemp())
    (HOME / "bin").mkdir()
    (HOME / "bin" / "gates.local.toml").write_text('[repo_aliases]\nsvc-short = "svc-long"\n')
    (HOME / "outcomes.csv").write_text("x\n")
    assert main(["digest"]) == 0
    time.sleep(0.01)
    main(["digest", "--mark"])
    assert main(["digest"]) == 1
    assert is_bot("chatgpt-codex-connector[bot]") and not is_bot("alice")
    rows = [{"ticket": "AB-1", "repo": "svc", "round": "1", "date": "2026-11-01"},
            {"ticket": "AB-1", "repo": "svc", "round": "human", "date": "2026-11-05"},
            {"ticket": "AB-2-web", "repo": "web", "round": "1", "date": "2026-11-01"},
            {"ticket": "AB-3", "repo": "svc", "round": "1", "date": "2026-11-01"},
            {"ticket": "AB-4", "repo": "svc-short", "round": "1", "date": "2026-11-01"}]
    pr = lambda n, t, repo: {"url": f"u{n}", "number": n, "title": t, "repository": {"name": repo}}
    rv = lambda who, state, day: {"author": {"login": who}, "state": state, "submittedAt": day + "T10:00:00Z"}
    detail = {1: {"baseRefName": "main", "state": "MERGED", "mergedAt": "2026-11-09T00:00:00Z",
                      "reviews": [rv("ann", "CHANGES_REQUESTED", "2026-11-04"), rv("ann", "APPROVED", "2026-11-08"),
                               rv("coderabbitai", "APPROVED", "2026-11-08")]},
              2: {"baseRefName": "main", "state": "MERGED", "mergedAt": "2026-11-07T00:00:00Z",
                      "reviews": [rv("bob", "COMMENTED", "2026-11-06")]},
              3: {"baseRefName": "release/nov", "state": "MERGED", "mergedAt": "2026-11-07T00:00:00Z", "reviews": []},
              4: {"baseRefName": "main", "state": "MERGED", "mergedAt": "2026-11-07T00:00:00Z", "reviews": []},
              5: {"baseRefName": "main", "state": "MERGED", "mergedAt": "2026-11-07T00:00:00Z", "reviews": [rv("ann", "APPROVED", "2026-11-06")]}}
    prs = [pr(1, "feat(AB-1): x", "svc"), pr(2, "fix(AB-2): y", "web"), pr(3, "AB-3 release pick", "svc"),
           pr(4, "fix(ZZ-9): not ours", "svc"), pr(5, "fix(AB-4): old alias", "svc-long")]
    got = human_gaps(rows, prs, lambda p: detail[p["number"]])
    # AB-1: the 11-04 review is older than its row, the bot is ignored. AB-2: merged on comments only.
    # AB-3: release pick skipped. ZZ-9: no rounds, not ours.
    assert got == [("AB-1", "svc", "u1", "APPROVED", "2026-11-08"),
                   ("AB-2-web", "web", "u2", "NO_REVIEW", "2026-11-07"),
                   ("AB-4", "svc-long", "u5", "APPROVED", "2026-11-06")], got  # an aliased row matches
    print("ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        demo()
    else:
        sys.exit(main(sys.argv[1:]))
