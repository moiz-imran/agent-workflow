#!/usr/bin/env python3
"""Run one function over a fixed set of inputs at two versions and show what changed.

  python3 -I corpus-diff.py --func pkg.module:function --corpus inputs.json
         [--a BASE_REF] [--b WORKTREE|REF] [--repo PATH] [--out table.md]

inputs.json is a JSON list. Each item is passed as the single argument, or, when it
is an object with "args"/"kwargs", unpacked. Coroutine functions are awaited.
--a defaults to merge-base <default> HEAD, where <default> is origin/HEAD (else
origin/main, else origin/master); --b defaults to WORKTREE (the checkout
as it is now, uncommitted edits included). Results are compared as JSON (repr for
anything else; exceptions as {"raises": "Type: message"}).

Prints every input whose result changed, as a before/after table: give that table
to the delta reviewer. An input whose result changes without a finding behind it
is a repair regression. Exit 1 when anything changed.
"""
import argparse
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from checks import default_branch

RUNNER = r"""
import asyncio, importlib, inspect, json, sys
mod, fn = sys.argv[1].split(":")
f = getattr(importlib.import_module(mod), fn)
out = []
for item in json.load(open(sys.argv[2])):
    a, kw = (item.get("args", []), item.get("kwargs", {})) if isinstance(item, dict) and ({"args", "kwargs"} & item.keys()) else ([item], {})
    try:
        r = f(*a, **kw)
        r = asyncio.run(r) if inspect.isawaitable(r) else r
        try:
            json.dumps(r); out.append(r)
        except TypeError:
            out.append({"repr": repr(r)})
    except Exception as e:
        out.append({"raises": f"{type(e).__name__}: {e}"[:300]})
print(json.dumps(out))
"""


def git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, check=True).stdout.strip()


def venv_python(repo):
    for root in (Path(repo), Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent):
        if (p := root / ".venv" / "bin" / "python").exists():
            return str(p)
    return sys.executable


def results(repo, ref, func, corpus, python):
    with tempfile.TemporaryDirectory(prefix="corpus-") as d:
        cwd = repo
        if ref != "WORKTREE":
            with tempfile.TemporaryFile() as f:
                subprocess.run(["git", "-C", str(repo), "archive", ref], stdout=f, check=True)
                f.seek(0)
                with tarfile.open(fileobj=f) as tar:
                    tar.extractall(d, filter="data")
            cwd = d
        p = subprocess.run([python, "-c", RUNNER, func, str(Path(corpus).resolve())], check=False, cwd=cwd,
                           capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(cwd)})
        if p.returncode:
            sys.exit(f"{ref}: {p.stderr.strip()[-2000:]}")
        return json.loads(p.stdout.strip().splitlines()[-1])


def cell(v):
    return json.dumps(v, ensure_ascii=False).replace("|", "\\|")[:200]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--func", required=True)
    ap.add_argument("--corpus", required=True)
    ap.add_argument("--a")
    ap.add_argument("--b", default="WORKTREE")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--out")
    x = ap.parse_args()
    repo = git(x.repo, "rev-parse", "--show-toplevel")
    a_ref = x.a or git(repo, "merge-base", default_branch(repo), "HEAD")
    inputs = json.loads(Path(x.corpus).read_text())
    python = venv_python(repo)
    before = results(repo, a_ref, x.func, x.corpus, python)
    after = results(repo, x.b, x.func, x.corpus, python)
    changed = [(i, inp, b, c) for i, (inp, b, c) in enumerate(zip(inputs, before, after)) if b != c]
    lines = [f"# {x.func}: {len(changed)} of {len(inputs)} inputs changed ({a_ref[:12]} -> {x.b[:12]})", ""]
    if changed:
        lines += ["| # | Input | Before | After |", "|---|---|---|---|"]
        lines += [f"| {i} | {cell(inp)} | {cell(b)} | {cell(c)} |" for i, inp, b, c in changed]
    text = "\n".join(lines) + "\n"
    if x.out:
        Path(x.out).write_text(text)
    print(text)
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main())
