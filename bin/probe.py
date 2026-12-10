#!/usr/bin/env python3
"""Replay one read-only review on past snapshots that a human later found bugs in.

  python3 -I probe.py cases [--out FILE]
  python3 -I probe.py run   --cases FILE --label NAME [--swap LIVE=DRAFT ...] [--only TICKET] [--out DIR]
  python3 -I probe.py score --cases FILE [--out DIR]
  python3 -I probe.py test

cases: reads the combined outcomes.csv. For each human row with human_bugs_found > 0, the last
       CLEAN internal round before it on the same ticket becomes a case. Its tree and base come from
       the archived <repo>-round-N.tree. Fill in `checkout`, `bug` and `match` (regexes a finding
       must hit to count as catching the bug) by hand, then drop cases you can't describe.
run:   one reviewer per case (roles.toml's reviewer, read-only) on a temporary worktree at the
       case's tree. --swap tells it to read the draft wherever a skill or rubric points to the live
       file. Run once with --label live and no swaps, then once with --label draft and the swaps.
       shortcut: runs reviewers through `codex exec` only; add another agent's CLI here when you use one.
score: per case and label, whether a finding matched `match` (caught) and how many didn't (other).
"""
import argparse
import csv
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

HOME = Path.home() / "agent-workflow"
COMBINED = HOME / "outcomes.csv"
OUT = HOME / "probe"
LEGACY_CLEAN = {"CLEAN", "APPROVE", "approved", "approve"}  # pre-2026-11-19 round labels
SKILLS = Path.home() / ".codex" / "skills"


def merge_toml(base, local):
    """Merge local TOML overlay into base: dicts merge recursively, lists extend without duplicates."""
    out = dict(base)
    for k, v in local.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge_toml(out[k], v)
        elif isinstance(v, list) and isinstance(out.get(k), list):
            merged = list(out[k])
            for item in v:
                if item not in merged:
                    merged.append(item)
            out[k] = merged
        else:
            out[k] = v
    return out


def load_toml(path):
    """Load `<name>.toml` and merge sibling `<name>.local.toml` if present."""
    p = Path(path)
    data = tomllib.loads(p.read_text()) if p.exists() else {}
    if not p.name.endswith(".local.toml"):
        local = p.with_suffix(".local.toml")
        if local.exists():
            data = merge_toml(data, tomllib.loads(local.read_text()))
    return data


REVIEWER = load_toml(Path(__file__).resolve().parent / "roles.toml")["reviewer"]


def num(v):
    return int(v) if str(v or "").strip().isdigit() else 0


def tree_file(ticket, tree):
    """The archived round file that saved this tree, as (base, path), or (None, None)."""
    for f in HOME.glob(f"clients/*/tickets/{ticket}/*-round-*.tree"):
        parts = f.read_text().split()
        if parts and parts[0] == tree:
            return next((p[5:] for p in parts if p.startswith("base=")), None), f
    return None, None


def find_cases(rows, lookup=tree_file):
    cases, seen = [], set()
    for i, r in enumerate(rows):
        if r["round"] != "human" or num(r["human_bugs_found"]) == 0:
            continue
        prior = [p for p in rows[:i] if p["ticket"] == r["ticket"] and p["round"] != "human"
                 and p["status"] in LEGACY_CLEAN]
        if not prior or (r["ticket"], prior[-1]["snapshot"]) in seen:
            continue
        p = prior[-1]
        seen.add((r["ticket"], p["snapshot"]))
        base, _f = lookup(r["ticket"], p["snapshot"])
        cases.append({
            "ticket": r["ticket"], "repo": p["repo"], "round": p["round"], "tree": p["snapshot"],
            "base": base or "", "checkout": "", "bugs": num(r["human_bugs_found"]),
            "skill": "fe-review" if "frontend" in p["repo"] else "be-review",
            "bug": "", "match": [],
            "note": "" if base else "no archived .tree for this snapshot: set tree and base by hand",
        })
    return cases


def brief(case, wt, swaps):
    swap = "".join(f"- wherever an instruction points to `{a}`, read `{b}` instead\n" for a, b in swaps)
    return f"""You are an independent read-only reviewer for an internal review round. This is a replay:
nothing is published, no ledger, no outcomes row, no network.

Checkout: {wt} (detached; the working tree is the change under review)
Base: {case['base']}
Review the full change: `git -C {wt} diff {case['base']}`.
Follow the review skill at {SKILLS / case['skill'] / 'SKILL.md'} in internal mode, with the client
rubric it selects for this repo ({case['repo']}). Inspect callers and source yourself; do not run the
full test suite.
{('File substitutions:' + chr(10) + swap) if swap else ''}
Return only JSON, nothing else:
{{"findings": [{{"severity": "Blocking|Should-fix|Consider", "file": "", "line": 0, "title": "", "detail": ""}}]}}
"""


def materialize(checkout, base, tree, wt):
    git = lambda *a: subprocess.run(["git", "-C", *a], capture_output=True, text=True, check=True)
    git(checkout, "cat-file", "-e", f"{tree}^{{tree}}")  # raises if the tree was pruned
    git(checkout, "worktree", "add", "--detach", wt, base)
    git(wt, "read-tree", "-u", "--reset", tree)


def run(a):
    cases = [c for c in json.loads(Path(a.cases).read_text()) if not a.only or c["ticket"] == a.only]
    swaps = [s.split("=", 1) for s in a.swap]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if REVIEWER["agent"] != "codex":
        sys.exit(f"probe.py runs reviewers with codex exec; roles.toml's reviewer is {REVIEWER['agent']}")
    print(f"{len(cases)} review(s) by {REVIEWER['model']}, label {a.label}")
    for c in cases:
        dest = out / f"{c['ticket']}-{c['repo']}-r{c['round']}.{a.label}.json"
        if dest.exists():
            print(f"skip {dest.name}: done")  # rerun resumes; delete the file to redo
            continue
        if not (c["checkout"] and c["base"] and c["match"]):
            print(f"skip {c['ticket']}: needs checkout, base and match")
            continue
        wt = tempfile.mkdtemp(prefix=f"probe-{c['ticket']}-")
        try:
            materialize(c["checkout"], c["base"], c["tree"], wt)
        except subprocess.CalledProcessError as e:
            print(f"skip {c['ticket']}: {e.stderr.strip()[:200]}")
            continue
        try:
            r = subprocess.run(["codex", "exec", "-m", REVIEWER["model"], "-c", f'model_reasoning_effort="{REVIEWER["effort"]}"',
                                "-s", "read-only", "-C", wt, "-o", str(dest), "-"],
                               input=brief(c, wt, swaps), text=True, check=False, capture_output=True, timeout=3600)
            print(f"{'done' if r.returncode == 0 else 'FAILED'} {dest.name}")
            if r.returncode:
                dest.unlink(missing_ok=True)
                print(r.stderr[-500:])
        finally:
            subprocess.run(["git", "-C", c["checkout"], "worktree", "remove", "--force", wt], check=False, capture_output=True)


def findings(text):
    try:
        return json.loads(text[text.index("{"):text.rindex("}") + 1])["findings"]
    except (ValueError, KeyError):
        return None


def tally(case, fs):
    pats = [re.compile(m, re.IGNORECASE) for m in case["match"]]
    hit = [f for f in fs if any(p.search(f"{f.get('title', '')} {f.get('detail', '')}") for p in pats)]
    return bool(hit), len(fs) - len(hit)


def score(a):
    cases = json.loads(Path(a.cases).read_text())
    out = Path(a.out)
    labels = sorted({p.suffixes[-2][1:] for p in out.glob("*.json") if len(p.suffixes) >= 2})
    print("| Case | Bug | " + " | ".join(labels) + " |")
    print("|---|---|" + "---|" * len(labels))
    totals = {l: [0, 0] for l in labels}
    for c in cases:
        cells = []
        for l in labels:
            f = out / f"{c['ticket']}-{c['repo']}-r{c['round']}.{l}.json"
            fs = findings(f.read_text()) if f.exists() else None
            if fs is None:
                cells.append("—" if not f.exists() else "unparsed")
                continue
            caught, other = tally(c, fs)
            totals[l][0] += caught
            totals[l][1] += other
            cells.append(f"{'caught' if caught else 'missed'}, {other} other")
        print(f"| {c['ticket']} {c['repo']} | {c['bug'][:60]} | " + " | ".join(cells) + " |")
    print("| **Total** | | " + " | ".join(f"{t[0]} caught, {t[1]} other" for t in totals.values()) + " |")
    print("\n'other' counts every finding that didn't match: real new bugs and noise both. Read them before deciding.")


def test():
    rows = [{"ticket": "T-1", "repo": "r", "round": "1", "snapshot": "aaa", "status": "FINDINGS", "human_bugs_found": ""},
            {"ticket": "T-1", "repo": "r", "round": "2", "snapshot": "bbb", "status": "CLEAN", "human_bugs_found": ""},
            {"ticket": "T-1", "repo": "r", "round": "human", "snapshot": "bbb", "status": "CHANGES_REQUESTED", "human_bugs_found": "1"},
            {"ticket": "T-1", "repo": "r", "round": "human", "snapshot": "bbb", "status": "APPROVED", "human_bugs_found": "1"},
            {"ticket": "T-2", "repo": "r", "round": "human", "snapshot": "x", "status": "APPROVED", "human_bugs_found": "2"}]
    cs = find_cases(rows, lookup=lambda t, tree: ("base1", None))
    assert [(c["ticket"], c["tree"], c["base"]) for c in cs] == [("T-1", "bbb", "base1")], cs  # no dup, T-2 has no CLEAN
    case = {"match": [r"en.?dash", "U\\+2013"]}
    assert tally(case, [{"title": "En dash not folded"}, {"title": "naming"}]) == (True, 1)
    assert tally(case, [{"title": "naming"}]) == (False, 1)
    assert findings('noise {"findings": [{"title": "x"}]} tail') == [{"title": "x"}]
    assert findings("no json") is None
    b = brief({"base": "b", "repo": "r", "skill": "be-review"}, "/wt", [("/live/x.md", "/draft/x.md")])
    assert "read `/draft/x.md`" in b and "Base: b" in b
    with tempfile.TemporaryDirectory() as d:  # materialize: worktree at base, files from the saved tree
        repo, wt = Path(d) / "repo", str(Path(d) / "wt")
        g = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout.strip()
        repo.mkdir()
        g("init", "-q")
        (repo / "a.py").write_text("old\n")
        g("add", ".")
        g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        base = g("rev-parse", "HEAD")
        (repo / "a.py").write_text("new\n")
        (repo / "b.py").write_text("added\n")
        g("add", ".")
        tree = g("write-tree")
        g("reset", "-q", "--hard")
        materialize(str(repo), base, tree, wt)
        assert (Path(wt) / "a.py").read_text() == "new\n" and (Path(wt) / "b.py").exists()
        assert "b.py" in subprocess.run(["git", "-C", wt, "diff", "--stat", base], check=False, capture_output=True, text=True).stdout
    with tempfile.TemporaryDirectory() as d:
        rd = Path(d)
        (rd / "roles.toml").write_text('[reviewer]\nagent = "codex"\nmodel = "m1"\nefforts = ["low"]\n')
        (rd / "roles.local.toml").write_text('[reviewer]\nmodel = "m2"\nefforts = ["low", "high"]\n')
        merged = load_toml(rd / "roles.toml")["reviewer"]
        assert merged == {"agent": "codex", "model": "m2", "efforts": ["low", "high"]}, merged
    print("probe.py: ok")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cases")
    c.add_argument("--out", default=str(OUT / "cases.json"))
    r = sub.add_parser("run")
    r.add_argument("--cases", default=str(OUT / "cases.json"))
    r.add_argument("--label", required=True)
    r.add_argument("--swap", action="append", default=[], help="LIVE=DRAFT, repeatable")
    r.add_argument("--only")
    r.add_argument("--out", default=str(OUT / "runs"))
    s = sub.add_parser("score")
    s.add_argument("--cases", default=str(OUT / "cases.json"))
    s.add_argument("--out", default=str(OUT / "runs"))
    sub.add_parser("test")
    a = ap.parse_args()
    if a.cmd == "cases":
        with open(COMBINED) as f:
            cases = find_cases(list(csv.DictReader(f)))
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        if Path(a.out).exists():
            sys.exit(f"{a.out} exists; it may hold hand-written bugs. Move it or pass --out.")
        Path(a.out).write_text(json.dumps(cases, indent=2) + "\n")
        print(f"{len(cases)} case(s) -> {a.out}; fill in checkout, bug and match")
    elif a.cmd == "run":
        run(a)
    elif a.cmd == "score":
        score(a)
    else:
        test()


if __name__ == "__main__":
    main()
