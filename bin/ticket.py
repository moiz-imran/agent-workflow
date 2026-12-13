#!/usr/bin/env python3
"""The orchestrator's view of a ticket, read from its scratch folder.

  python3 -I ticket.py status   --ticket T [--repo PATH]
  python3 -I ticket.py ready    --ticket T --repo PATH [--final]
  python3 -I ticket.py recurring --ticket T

status:   rounds, last status, open findings, missing outcomes rows, and whether the
          checks receipt and the last saved round match the code as it is now.
ready:    the gate before a review is sent. Exit 1, listing each problem, unless:
          the checks receipt is for the current code and passed; the current code is
          saved as a round; every fieldrefs row in map*.md is marked; plan-review.md
          exists when map.md does; every CHANGES_REQUESTED human review on the branch's
          PR has a `--round human --status CHANGES_REQUESTED` outcomes row (skipped when
          gh can't answer); the round is not past ROUND_CAP for this repo, unless
          decisions.md has "Round cap <n>: Approved by user <date>" raising it to <n>.
          <repo>-failure-modes.md exists (the builder's self-check, playbook: After implementing).
          --final also needs real-run.md, or a decisions.md line starting "No real run:".
recurring: findings raised in 3 or more rounds, and files cited by Blocking or Should-fix
          lines in two rounds in a row. Either usually means a missing decision, not
          missing code. status and ready warn about these since the last CLEAN round.
          A decisions.md line "Repeat r<n>: <what the user chose>" clears rounds up to n.

shortcut: ledgers are free text. Findings are lines with "**F<id> Blocking|Should-fix";
a finding is closed when a later line names it with closed/resolved/fixed/withdrawn/
superseded/verified, and every finding before the last CLEAN round is closed. Ledgers written another way are under-counted; read the ledger then.
"""
import argparse
import csv
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RAISED = re.compile(r"\*\*(F[\w-]*\d[\w-]*)\b[^*\n]*?\b(Blocking|Should-fix|CRITICAL)\b", re.IGNORECASE)
CLOSED = re.compile(r"\b(F[\w-]*\d[\w-]*(?:\s*[/,]\s*F[\w-]*\d[\w-]*)*)\b[^.\n]{0,80}?"
                    r"\b(closed|resolved|fixed|withdrawn|superseded|verified)\b", re.IGNORECASE)
# The "Closed: F1, F2" line pipeline.py record-review writes.
CLOSED_LIST = re.compile(r"^Closed:\s*(F[\w-]*\d[\w-]*(?:\s*,\s*F[\w-]*\d[\w-]*)*)", re.MULTILINE)
CLEAN = re.compile(r"^(?:- )?(?:\*\*)?CLEAN\b", re.MULTILINE)
ROUND = re.compile(r"^## Round (\d+)", re.MULTILINE)
# Only Blocking lines mark an area for the repeat stop: Should-fix findings in one file are normal repair work.
SEVERE = re.compile(r"\b(Blocking|CRITICAL)\b", re.IGNORECASE)
# shortcut: a file:line cite on a Blocking line is the "area"; ledgers cite code that way in tables and prose.
CITE = re.compile(r"([\w.-]+\.(?:py|tsx?|jsx?|sql|ya?ml|json|s?css|java|go|kt)):\d+")
# shortcut: one cap for every repo; median ticket needs 2-8 rounds, the 38-50 round outliers burned ~36% of Codex tokens.
ROUND_CAP = 10


def git(cwd, *a, env=None):
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, check=True, env=env).stdout.strip()


def working_tree(cwd):
    """Tree hash of the working copy (tracked + untracked), real index untouched.

    Starts from a copy of the real index so cached file stats spare rehashing unchanged files.
    """
    with tempfile.TemporaryDirectory() as d:
        idx = Path(d) / "index"
        env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
        real = Path(git(cwd, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        if real.exists():
            shutil.copy2(real, idx)
        else:
            git(cwd, "read-tree", "HEAD", env=env)
        git(cwd, "add", "-A", env=env)
        return git(cwd, "write-tree", env=env)


def repo_name(cwd):
    return re.sub(r"\.git$", "", git(cwd, "remote", "get-url", "origin").rstrip("/").rsplit("/", 1)[-1]).lower()


def rounds(text):
    """[(round number, text of that round)] in ledger order."""
    marks = [(int(m[1]), m.start()) for m in ROUND.finditer(text)]
    return [(n, text[s:(marks[i + 1][1] if i + 1 < len(marks) else len(text))]) for i, (n, s) in enumerate(marks)]


def open_findings(text):
    """Required findings still open: raised after the last CLEAN round and not closed since."""
    rs = rounds(text) or [(0, text)]
    clean = [i for i, (_, body) in enumerate(rs) if CLEAN.search(body)]
    body = "".join(b for _, b in rs[clean[-1] + 1:]) if clean else text
    last, raised_lines = {}, set()
    for m in RAISED.finditer(body):
        last[m[1]] = ("open", m.start(), m[2])
        raised_lines.add(body.rfind("\n", 0, m.start()))
    for m in [*CLOSED.finditer(body), *CLOSED_LIST.finditer(body)]:
        if body.rfind("\n", 0, m.start()) in raised_lines:
            continue  # "closed"/"fixed" inside a finding's own summary does not close it
        for f in re.findall(r"F[\w-]*\d[\w-]*", m[1]):
            if f in last and m.start() > last[f][1]:
                last[f] = ("closed", m.start(), last[f][2])
    return sorted(((f, sev) for f, (state, _, sev) in last.items() if state == "open"),
                  key=lambda x: [int(n) for n in re.findall(r"\d+", x[0])])


def ledgers(folder):
    return sorted(folder.glob("*review-ledger.md"))


def outcome_rows(folder):
    f = folder / "outcomes.csv"
    return [r for r in csv.reader(open(f)) if len(r) > 10] if f.exists() else []


def saved_rounds(folder, name):
    out = {}
    for p in folder.glob(f"{name}-round-*.tree"):
        if m := re.search(r"-round-(\d+)\.tree$", p.name):
            out[int(m[1])] = p.read_text().split()[0]
    return out


def receipt_state(folder, name, tree):
    f = folder / "checks" / f"{name}-result.json"
    if not f.exists():
        return "no checks receipt"
    r = json.loads(f.read_text())
    if r.get("tree_drifted"):
        return "working tree changed during checks.py; rerun checks.py"
    if r.get("tree") != tree:
        return f"checks receipt is for older code ({r.get('tree', '?')[:12]}, {r.get('at', '?')}); rerun checks.py"
    return None if r.get("ok") else f"checks failed on the current code ({r.get('new_failures')} new): see {f}"


def code_state(folder, repo):
    name, tree = repo_name(repo), working_tree(repo)
    saved = saved_rounds(folder, name)
    problems = [p for p in [receipt_state(folder, name, tree)] if p]
    if not saved or saved[max(saved)] != tree:
        problems.append(f"current code is not saved as a round (last saved: {max(saved) if saved else 'none'}); run round.py save")
    return name, tree, saved, problems


def unrecorded_reviews(folder, repo):
    """The branch PR's human CHANGES_REQUESTED reviews that have no outcomes row, as a problem, or None.

    shortcut: compares counts, not review ids; a row logged for the wrong review still counts."""
    try:
        p = subprocess.run(["gh", "pr", "view", "--json", "number,reviews"], cwd=repo, check=False, capture_output=True,
                           text=True, timeout=20)
        pr = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pr = None
    if not pr:
        return None
    asked = sum(1 for r in pr.get("reviews", []) if r.get("state") == "CHANGES_REQUESTED"
                and not (r.get("author") or {}).get("login", "").endswith("[bot]"))
    name = repo_name(repo)
    logged = sum(1 for r in outcome_rows(folder) if r[2] == name and r[3] == "human" and r[10] == "CHANGES_REQUESTED")
    if asked <= logged:
        return None
    return (f"PR #{pr['number']} has {asked} human CHANGES_REQUESTED review(s) and outcomes.csv has {logged}; add each "
            f"with outcomes.py add --ticket {folder.name} --repo {repo} --round human --status CHANGES_REQUESTED "
            "--human-changes <n> --human-bugs <n> --pr-lines <n>")


def status(a, folder):
    rows = outcome_rows(folder)
    print(f"# {a.ticket}")
    for led in ledgers(folder):
        text = led.read_text(errors="ignore")
        rs = rounds(text)
        repo = led.name.removesuffix("-review-ledger.md")
        logged = {r[3] for r in rows if r[2] == repo}
        last = [r for r in rows if r[2] == repo]
        print(f"\n## {repo}: {len(rs)} rounds in the ledger, last status {last[-1][10] if last else '—'}")
        missing = [str(n) for n, _ in rs if str(n) not in logged]
        if missing:
            print(f"   rounds with no outcomes row: {', '.join(missing)}")
        opened = open_findings(text)
        print(f"   open findings: {', '.join(f'{f} ({s})' for f, s in opened) or 'none'}")
    if a.repo:
        name, tree, _saved, problems = code_state(folder, a.repo)
        print(f"\n## current code ({name}, tree {tree[:12]})")
        for p in problems or ["checks receipt and saved round match the current code"]:
            print(f"   {p}")
    again = recurring(folder)
    if again:
        print(f"\nRepeating: {'; '.join(again)}. Is a decision missing?")
    return 0


def ready(a, folder):
    _, tree, saved, problems = code_state(folder, a.repo)
    if unmarked := unmarked_rows(folder):
        problems.append(f"{unmarked} fieldrefs rows in map.md or map-fieldrefs.md are not marked")
    if (folder / "map.md").exists() and not (folder / "plan-review.md").exists():
        problems.append("no plan-review.md (playbook: Before coding)")
    if not (folder / f"{repo_name(a.repo)}-failure-modes.md").exists():
        problems.append(f"no {repo_name(a.repo)}-failure-modes.md (the builder's self-check, playbook: After implementing)")
    if gap := unrecorded_reviews(folder, a.repo):
        problems.append(gap)
    d = folder / "decisions.md"
    dtext = d.read_text() if d.exists() else ""
    raised = [int(n) for n in re.findall(r"^\s*Round cap (\d+):.*Approved by user", dtext, re.MULTILINE | re.IGNORECASE)]
    cap = max([ROUND_CAP, *raised])
    if saved and max(saved) > cap:
        problems.append(f"round {max(saved)} is past the round cap of {cap}. Stop repairing and ask the user whether a "
                        "requirement, decision or the scope is wrong; to continue anyway, record "
                        "'Round cap <n>: Approved by user <date>' in decisions.md")
    if a.final:
        waived = re.search(r"^\s*No real run:", dtext, re.MULTILINE)
        if not (folder / "real-run.md").exists() and not waived:
            problems.append("no real-run.md and no 'No real run:' line in decisions.md")
    again = recurring(folder)
    for p in problems:
        print(f"NOT READY: {p}")
    if again:
        print(f"WARNING: repeating: {'; '.join(again)}. Is a decision missing? Ask the user before repairing again.")
    if not problems:
        print(f"READY: tree {tree[:12]}")
    return 1 if problems else 0


def unmarked_rows(folder):
    """Unmarked fieldrefs rows; the checklist lives in map-fieldrefs.md, or in map.md on older tickets."""
    return sum(1 for f in ("map.md", "map-fieldrefs.md") if (folder / f).exists()
               for line in (folder / f).read_text().splitlines() if re.match(r"\s*- \[ \]", line))


def recurring(folder, since_clean=True):
    """Repeats: a finding ID raised in 3 or more rounds, or a file cited by Blocking
    lines in two rounds in a row (triage lines don't count). Reviewers renumber a repeat each round, so the file catches what the ID misses."""
    d = folder / "decisions.md"
    acked = max([0, *map(int, re.findall(r"^\s*Repeat r(\d+):", d.read_text(), re.MULTILINE))]) if d.exists() else 0
    out = []
    for led in ledgers(folder):
        rs = rounds(led.read_text(errors="ignore"))
        clean = [i for i, (_, body) in enumerate(rs) if CLEAN.search(body)]
        if since_clean and clean:
            rs = rs[clean[-1] + 1:]
        rs = [(n, body) for n, body in rs if n > acked]
        seen = {}
        for n, body in rs:
            for f in {m[1] for m in RAISED.finditer(body)}:
                seen.setdefault(f, []).append(n)
        out += [f"{f} (rounds {', '.join(map(str, ns))})" for f, ns in seen.items() if len(ns) >= 3]
        cited = [(n, {f for line in body.splitlines() if SEVERE.search(line) and "triage:" not in line
                    for f in CITE.findall(line)}) for n, body in rs]
        for (n1, a), (n2, b) in itertools.pairwise(cited):
            if a & b and not CLEAN.search(dict(rs)[n1]):
                out.append(f"{', '.join(sorted(a & b))} (findings in rounds {n1} and {n2})")
                break
    return out


def recurring_cmd(a, folder):
    found = recurring(folder, since_clean=False)
    print("\n".join(found) if found else "nothing repeats: no finding in 3+ rounds, no file in two rounds in a row")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["status", "ready", "recurring"])
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--repo")
    ap.add_argument("--final", action="store_true")
    a = ap.parse_args()
    if a.cmd == "ready" and not a.repo:
        ap.error("ready needs --repo")
    folder = Path("/tmp") / a.ticket
    if not folder.exists():
        sys.exit(f"no scratch folder {folder}")
    return {"status": status, "ready": ready, "recurring": recurring_cmd}[a.cmd](a, folder)


if __name__ == "__main__":
    sys.exit(main())
