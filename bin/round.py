#!/usr/bin/env python3
"""Save and verify review-round snapshots in the ticket scratch folder.

  python3 -I round.py save   --ticket T --round N [--base REF] [--repo PATH]
  python3 -I round.py verify --ticket T --round N [--repo PATH]

save:   records the working-copy tree (tracked + untracked, real index untouched)
        in /tmp/T/<repo>-round-N.tree, the origin URL in /tmp/T/<repo>.origin, writes /tmp/T/<repo>-baseline.diff
        (base commit -> tree), /tmp/T/<repo>-integrity.md when that diff adds test skips or
        lint/type suppressions, removes tests or changes check config, and, when an earlier round exists,
        /tmp/T/<repo>-round-N.diff (previous round's tree -> tree).
        The base is --base, else the one saved earlier in /tmp/T/<repo>-base.sha,
        else merge-base <default> HEAD, where <default> is origin/HEAD (else origin/main, else origin/master).
        Refuses to save while the previous round has no row in /tmp/T/outcomes.csv, or
        while /tmp/T/checks/<repo>-result.json is missing, failed or for other code.
verify: recomputes the tree and exits 1 if it differs from the saved round.
<repo> is the origin repository name (e.g. billing-service).
"""
import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import checks as C


def git(cwd, *a, env=None):
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, check=True, env=env).stdout


def working_tree(cwd):
    """Tree hash of the working copy (tracked + untracked), real index untouched.

    Starts from a copy of the real index so cached file stats spare rehashing unchanged files.
    """
    with tempfile.TemporaryDirectory() as d:
        idx = Path(d) / "index"
        env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
        real = Path(git(cwd, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
        if real.exists():
            shutil.copy2(real, idx)
        else:
            git(cwd, "read-tree", "HEAD", env=env)
        git(cwd, "add", "-A", env=env)
        return git(cwd, "write-tree", env=env).strip()


# Integrity observations: changes that can make checks pass without the code being right.
# They are leads for the reviewer, never findings by themselves (a skip or suppression may be justified).
ADDED_MARKERS = re.compile(
    r"@pytest\.mark\.(skip|skipif|xfail)\b|\bpytest\.(skip|xfail)\(|@unittest\.(skip|expectedFailure)"
    r"|#\s*noqa\b|#\s*type:\s*ignore|#\s*pyright:\s*ignore|#\s*pylint:\s*disable|#\s*ruff:\s*noqa|pragma:\s*no\s*cover"
    r"|\b(it|test|describe)\.(skip|only|todo)\b|\b(xit|xtest|xdescribe|fit|fdescribe)\("
    r"|eslint-disable|@ts-(ignore|expect-error|nocheck)|(istanbul|c8|v8)\s+ignore")
REMOVED_TEST = re.compile(r"^\s*(async\s+)?def\s+test_\w+|^\s*(it|test)\s*\(")
TEST_PATH = re.compile(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$|[^/]*\.(test|spec)\.[cm]?[jt]sx?$)")
CHECK_CONFIG = re.compile(r"(^|/)(pyproject\.toml|setup\.cfg|mypy\.ini|ruff\.toml|\.ruff\.toml|pytest\.ini|tox\.ini"
                          r"|conftest\.py|\.coveragerc|\.eslintrc[^/]*|eslint\.config\.[^/]+|tsconfig[^/]*\.json"
                          r"|(vitest|jest|vite)\.config\.[^/]+|package\.json)$")


def integrity(diff):
    """Observation lines for a unified diff (base -> tree). shortcut: regex over diff lines, not a parser;
    a marker inside a string also matches, which the reviewer can dismiss."""
    out, path, old, new, seen = [], None, 0, 0, set()
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = line.rsplit(" b/", 1)[-1]
            continue
        if line.startswith("deleted file mode") and path and TEST_PATH.search(path):
            out.append(f"- `{path}`: test file deleted")
        if line.startswith(("--- ", "+++ ")) and path:
            if CHECK_CONFIG.search(path) and path not in seen:
                seen.add(path)
                out.append(f"- `{path}`: check or test configuration changed")
            continue
        if m := re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", line):
            old, new = int(m[1]), int(m[2])
            continue
        if line.startswith("+"):
            if m := ADDED_MARKERS.search(line):
                out.append(f"- `{path}:{new}`: added `{m[0]}`")
            new += 1
        elif line.startswith("-"):
            if path and TEST_PATH.search(path) and REMOVED_TEST.search(line[1:]):
                out.append(f"- `{path}:{old}` (base): removed `{line[1:].strip()[:80]}`")
            old += 1
        elif line.startswith(" "):
            old, new = old + 1, new + 1
    return out


def repo_name(cwd):
    url = git(cwd, "remote", "get-url", "origin").strip().rstrip("/")
    return re.sub(r"\.git$", "", url.rsplit("/", 1)[-1]).lower()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["save", "verify"])
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--round", required=True, type=int)
    ap.add_argument("--base")
    ap.add_argument("--repo", default=".")
    a = ap.parse_args()

    repo = git(a.repo, "rev-parse", "--show-toplevel").strip()
    name = repo_name(repo)
    folder = Path("/tmp") / a.ticket
    folder.mkdir(parents=True, exist_ok=True)
    tree_file = folder / f"{name}-round-{a.round}.tree"
    tree = working_tree(repo)

    if a.cmd == "verify":
        if not tree_file.exists():
            sys.exit(f"no saved snapshot {tree_file}")
        saved = tree_file.read_text().split()[0]
        print(f"{'UNCHANGED' if saved == tree else 'CHANGED'} {name} round {a.round}: saved {saved[:12]}, now {tree[:12]}")
        return 0 if saved == tree else 1

    earlier = sorted((int(m[1]), p) for p in folder.glob(f"{name}-round-*.tree")
                     if (m := re.search(r"-round-(\d+)\.tree$", p.name)) and int(m[1]) < a.round)
    if earlier:
        prev_round = earlier[-1][0]
        rows = folder / "outcomes.csv"
        logged = False
        if rows.exists():
            with open(rows) as fh:
                logged = any(len(r) > 3 and r[2] == name and r[3] == str(prev_round) for r in csv.reader(fh))
        if not logged:
            sys.exit(f"round {prev_round} has no outcomes row; record it first with "
                     f"outcomes.py add --ticket {a.ticket} --round {prev_round} --status ...")

    rec = folder / "checks" / f"{name}-result.json"
    r = json.loads(rec.read_text()) if rec.exists() else {}
    if r.get("tree") != tree or not r.get("ok"):
        why = ("no checks receipt" if not r else "checks receipt is for other code" if r.get("tree") != tree
               else f"checks found {r.get('new_failures')} new failure(s)")
        sys.exit(f"{why} ({rec}); run checks.py run --repo {repo} --ticket {a.ticket} --base <base> "
                 "and fix NEW failures before saving the round")

    base_file = folder / f"{name}-base.sha"
    if a.base:
        base = git(repo, "rev-parse", f"{a.base}^{{commit}}").strip()
    elif base_file.exists():
        base = base_file.read_text().strip()
    else:
        base = git(repo, "merge-base", C.default_branch(repo), "HEAD").strip()
    base_file.write_text(base + "\n")
    tree_file.write_text(f"{tree} base={base}\n")
    (folder / f"{name}.origin").write_text(git(repo, "remote", "get-url", "origin"))  # archive files the ticket by client
    baseline = git(repo, "diff", "--binary", base, tree)
    (folder / f"{name}-baseline.diff").write_text(baseline)
    print(f"{name} round {a.round}: tree {tree}, base {base}")
    print(f"  baseline: {git(repo, 'diff', '--shortstat', base, tree).strip() or 'no changes'}")
    notes, note_file = integrity(baseline), folder / f"{name}-integrity.md"
    if notes:
        note_file.write_text(f"# Integrity observations: {name} round {a.round} (base {base[:12]})\n\n"
                             "Leads for the reviewer, not findings. Judge each against the ticket.\n\n"
                             + "\n".join(notes) + "\n")
        print(f"  integrity: {len(notes)} observation(s) -> {note_file.name}")
    else:
        note_file.unlink(missing_ok=True)
    if earlier:
        prev_round, prev = earlier[-1]
        prev_tree = prev.read_text().split()[0]
        (folder / f"{name}-round-{a.round}.diff").write_text(git(repo, "diff", "--binary", prev_tree, tree))
        print(f"  since round {prev_round}: {git(repo, 'diff', '--shortstat', prev_tree, tree).strip() or 'no changes'}"
              f" -> {name}-round-{a.round}.diff")
    return 0


if __name__ == "__main__":
    sys.exit(main())
