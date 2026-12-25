#!/usr/bin/env python3
"""Run a repo's required checks quietly and split failures into new vs baseline.

  python3 -I checks.py run [--repo PATH] [--ticket T] [--base SHA] [--only lint,unit]

Commands come from checks.toml (keyed by the origin repo name). Full logs go to
/tmp/<ticket>/checks/ (or /tmp/agent-checks/). Only the summary and failure
signatures are printed. With --base, the same commands run once on an export of
the base commit (cached per repo+commit in /tmp/agent-checks-cache) and every
failure is marked NEW or BASELINE. A BASELINE failure has the same signature on
the base; a different message in the same test is NEW.

Exit 0 when nothing NEW failed (or, without --base, nothing failed).
shortcut: signatures drop line numbers and hex addresses; good enough to match the
same failure across commits, not a semantic diff.
"""
import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = Path("/tmp/agent-checks-cache")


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


def git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, check=True).stdout.strip()


def default_branch(cwd):
    """The origin's default branch as a remote-tracking ref, such as 'origin/main' or 'origin/develop'.

    Reads refs/remotes/origin/HEAD (set by `git clone`, or by `git remote set-head origin --auto`).
    When that is missing or dangling, the first of origin/main and origin/master that exists; else 'origin/main',
    so a repo without either fails as it did before.
    """
    head = subprocess.run(["git", "-C", str(cwd), "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD"],
                          capture_output=True, text=True, check=False).stdout.strip()
    for ref in filter(None, (head, "origin/main", "origin/master")):
        if subprocess.run(["git", "-C", str(cwd), "rev-parse", "-q", "--verify", f"refs/remotes/{ref}^{{commit}}"],
                          capture_output=True, check=False).returncode == 0:
            return ref
    return "origin/main"


def repo_name(cwd):
    return re.sub(r"\.git$", "", git(cwd, "remote", "get-url", "origin").rstrip("/").rsplit("/", 1)[-1]).lower()


def link_node_modules(repo):
    """Fresh worktrees have no node_modules: link the main checkout's, or npm falls back to global tools."""
    if not (repo / "package.json").exists() or (repo / "node_modules" / ".bin").is_dir():
        return
    main = Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent / "node_modules"
    if (repo / "node_modules").exists() or not (main / ".bin").is_dir():
        # An empty or missing install makes `npm run` fall back to global tools and report nonsense.
        sys.exit(f"no installed node_modules in {repo} or {main.parent}; run `npm ci` in {main.parent} first")
    # shortcut: shares the main checkout's install; a branch that changes dependencies needs its own `npm ci`.
    (repo / "node_modules").symlink_to(main)
    print(f"linked {repo / 'node_modules'} -> {main}")


def venv_python(cwd):
    for root in (Path(cwd), Path(git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent):
        p = root / ".venv" / "bin" / "python"
        if p.exists():
            return str(p)
    sys.exit(f"no .venv found for {cwd}")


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
            subprocess.run(["git", "-C", str(cwd), "read-tree", "HEAD"], env=env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(cwd), "add", "-A"], env=env, check=True, capture_output=True)
        return subprocess.run(["git", "-C", str(cwd), "write-tree"], env=env, check=True, capture_output=True, text=True).stdout.strip()


def export(cwd, ref, dest):
    """Untracked-free copy of a commit, without writing to the repo's .git."""
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as f:
        subprocess.run(["git", "-C", str(cwd), "archive", ref], stdout=f, check=True)
        f.seek(0)
        with tarfile.open(fileobj=f) as tar:
            tar.extractall(dest, filter="data")
    # Untracked dependencies the commands need; without them every base check fails and hides new failures.
    # shortcut: the checkout's installed node_modules, not the base's lockfile; a dependency bump shows up as NEW.
    for root in (Path(cwd), Path(git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")).parent):
        if (root / "node_modules").is_dir() and not (dest / "node_modules").exists():
            (dest / "node_modules").symlink_to(root / "node_modules")


PYTEST = re.compile(r"^(FAILED|ERROR) (\S+)(?: - (.*))?$")
LOCATED = re.compile(r"^(\S+\.pyi?):\d+:(?:\d+:)? (?:(error|note): )?(.*)$")  # mypy and ruff, line numbers dropped
TSC = re.compile(r"^(\S+\.[cm]?[jt]sx?)\(\d+,\d+\): error (TS\d+: .*)$")
ESLINT_FILE = re.compile(r"^(\S+\.[cm]?[jt]sx?|\S+\.(?:vue|svelte|json))$")  # eslint's default format: a file line,
ESLINT_ROW = re.compile(r"^\d+:\d+\s+error\s+(.*?)(?:\s{2,}(\S+))?$")       # then indented "12:5  error  msg  rule" rows
VITEST = re.compile(r"^FAIL\s+(?:\|[^|\s]+\|\s+)?(\S+\.[cm]?[jt]sx?)(?: > (.*))?$")  # vitest projects prefix "|node| "


def signatures(output):
    sigs, eslint_file = set(), None
    for line in map(str.strip, output.splitlines()):
        if ESLINT_FILE.match(line):
            eslint_file = line
            continue
        if m := PYTEST.match(line):
            sig = f"{m[1]} {m[2]} - {(m[3] or '')[:160]}"
        elif (m := LOCATED.match(line)) and m[2] != "note":
            sig = f"{m[1]}: {m[3]}"
        elif m := TSC.match(line):
            sig = f"{m[1]}: {m[2]}"
        elif eslint_file and (m := ESLINT_ROW.match(line)):
            sig = f"{eslint_file}: {m[1]} [{m[2] or ''}]"
        elif m := VITEST.match(line):
            sig = f"FAIL {m[1]} > {m[2] or ''}"
        else:
            continue
        sigs.add(re.sub(r"0x[0-9a-f]+", "0x?", sig))
    return sigs


def summary(output):
    lines = [l for l in output.strip().splitlines() if l.strip()]
    return lines[-1][:200] if lines else ""


def changed_files(repo, base, python_only=True):
    """Files changed since base (or the merge-base with the origin's default branch), untracked included."""
    base = base or git(repo, "merge-base", default_branch(repo), "HEAD")
    out = git(repo, "diff", "--name-only", base) + "\n" + git(repo, "ls-files", "-o", "--exclude-standard")
    if python_only:
        return sorted({f for f in out.splitlines() if f.endswith(".py")})
    return sorted({f for f in out.splitlines() if f and (Path(repo) / f).is_file()})  # deleted files dropped


def select_tests(repo, changed, root):
    root = root.strip("/")
    tests = sorted(str(p.relative_to(repo)) for p in (Path(repo) / root).rglob("test_*.py"))
    picked, pats = set(), []
    for f in changed:
        name = Path(f).stem
        if f.startswith(root + "/") and name.startswith("test_"):
            if (Path(repo) / f).exists():
                picked.add(f)
            continue
        if name == "conftest":
            picked.update(t for t in tests if Path(t).parent.is_relative_to(Path(f).parent))
            continue
        mod = f[:-3].replace("/", ".").removesuffix(".__init__").removeprefix("src.")  # shortcut: only the src/ layout; add more roots when a repo needs them
        parent, _, leaf = mod.rpartition(".")
        pats.append(re.compile(rf"\b{re.escape(mod)}\b(?!\.)"))  # a package change selects tests importing the package itself, not every submodule
        if parent:
            pats.append(re.compile(rf"from\s+{re.escape(parent)}\s+import\s+(\([^)]*|[^\n]*)\b{re.escape(leaf)}\b"))
        picked.update(t for t in tests if Path(t).stem == f"test_{leaf}")
    for t in tests:
        if t not in picked and pats:
            text = (Path(repo) / t).read_text(errors="ignore")
            if any(p.search(text) for p in pats):
                picked.add(t)
    return sorted(picked)


def run_checks(cmds, cwd, python, logdir, label, tests=(), changed=()):
    out = {}
    for name, cmd in cmds.items():
        t = time.time()
        argv = []
        for part in shlex.split(cmd):
            argv += list(tests) if part == "{tests}" else list(changed) if part == "{changed}" else [part.format(python=python)]
        p = subprocess.run(argv, check=False, cwd=cwd, capture_output=True, text=True)
        text = (p.stdout + p.stderr).replace(f"{Path(cwd).resolve()}/", "").replace(f"{cwd}/", "")  # head and base paths compare
        if python and Path(python).parent.parent.name == ".venv":  # base runs in a temp export with the head's venv
            text = text.replace(f"{Path(python).absolute().parents[2]}/", "")  # absolute, not resolve: venv python is a symlink
        log = logdir / f"{label}-{name}.log"
        log.write_text(text)
        out[name] = {"rc": p.returncode, "summary": summary(text), "sigs": sorted(signatures(text)) if p.returncode else [],
                     "seconds": round(time.time() - t), "log": str(log)}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run"])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--ticket")
    ap.add_argument("--base")
    ap.add_argument("--only")
    ap.add_argument("--config", default=str(HERE / "checks.toml"))
    a = ap.parse_args()

    repo = Path(git(a.repo, "rev-parse", "--show-toplevel"))
    name = repo_name(repo)
    cmds = dict(load_toml(a.config).get(name) or {})
    test_root = cmds.pop("test_root", "tests")
    all_configured = sorted(cmds.keys())
    if not cmds:
        sys.exit(f"no checks configured for {name} in {a.config}")
    if a.only:
        wanted = {k.strip() for k in a.only.split(",") if k.strip()}
        cmds = {k: v for k, v in cmds.items() if k in wanted}
        if not cmds:
            sys.exit(f"--only {a.only!r} matched no configured checks for {name} (available: {', '.join(all_configured)})")
    python = venv_python(repo) if any("{python}" in v for v in cmds.values()) else None  # non-Python repos need no venv
    link_node_modules(repo)
    logdir = Path(f"/tmp/{a.ticket}/checks") if a.ticket else Path("/tmp/agent-checks") / name
    logdir.mkdir(parents=True, exist_ok=True)

    scoped = {k for k, v in cmds.items() if "{tests}" in v}
    by_file = {k for k, v in cmds.items() if "{changed}" in v}  # e.g. `vitest related --run {changed}`
    tests = select_tests(repo, changed_files(repo, a.base), test_root) if scoped else []
    changed = changed_files(repo, a.base, python_only=False) if by_file else []
    skipped = (scoped if not tests else set()) | (by_file if not changed else set())
    cmds = {k: v for k, v in cmds.items() if k not in skipped}
    # Cache key includes the selection, so a different selection reruns on the base.
    sel = lambda k: (tests if k in scoped else []) + (changed if k in by_file else [])
    key = lambda k: f"{k}@{hashlib.sha1(' '.join(sel(k)).encode()).hexdigest()[:10]}" if k in scoped | by_file else k

    tree_before = working_tree(repo)
    head = run_checks(cmds, repo, python, logdir, "head", tests, changed)
    base = {}
    if a.base and cmds:
        sha = git(repo, "rev-parse", f"{a.base}^{{commit}}")
        cache = CACHE / name / f"{sha}.json"
        cached = json.loads(cache.read_text()) if cache.exists() else {}
        missing = {k: v for k, v in cmds.items() if key(k) not in cached}
        if missing:
            with tempfile.TemporaryDirectory(prefix="checks-base-") as d:
                export(repo, sha, Path(d))
                base_tests = [t for t in tests if (Path(d) / t).exists()]  # new test files don't exist on the base
                base_changed = [c for c in changed if (Path(d) / c).exists()]
                runnable = {k: v for k, v in missing.items()
                            if (k not in scoped or base_tests) and (k not in by_file or base_changed)}
                ran = run_checks(runnable, d, python, logdir, f"base-{sha[:12]}", base_tests, base_changed)
                ran.update({k: {"rc": 0, "summary": "no selected tests on base", "sigs": [], "seconds": 0, "log": ""}
                            for k in missing if k not in runnable})
                cached.update({key(k): v for k, v in ran.items()})
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(cached, indent=1))
        base = {k: cached[key(k)] for k in cmds}

    new_total = 0
    print(f"# Checks: {name} @ {repo}" + (f" vs base {a.base}" if a.base else ""))
    if scoped:
        print(f"\nSelected {len(tests)} test files touching the change (full suite runs in CI)"
              + (f"; written to {logdir}/selected-tests.txt" if tests else ""))
        (logdir / "selected-tests.txt").write_text("\n".join(tests) + "\n")
    for k in sorted(skipped):
        print(f"\n## {k}: SKIPPED — no {'tests touch' if k in scoped else 'files in'} the change")
    for k, r in head.items():
        status = "PASS" if r["rc"] == 0 else "FAIL"
        print(f"\n## {k}: {status} ({r['seconds']}s) — {r['summary']}\n   log: {r['log']}")
        if r["rc"] == 0:
            continue
        unparsed = ["(no failure lines parsed; see log)"]
        b = base.get(k)
        base_sigs = set(b["sigs"] or unparsed) if b and b["rc"] else set()
        for sig in r["sigs"] or unparsed:
            is_new = not a.base or not r["sigs"] or sig not in base_sigs  # unparsed output can't be matched to the base
            new_total += is_new
            print(f"   {'NEW' if is_new else 'BASELINE'}: {sig}")
    fixed = sorted({s for k in base for s in base[k].get("sigs", [])} - {s for k in head for s in head[k]["sigs"]})
    if fixed:
        print(f"\nFailing on base, passing now: {len(fixed)}")
    tree_after = working_tree(repo)
    drifted = tree_before != tree_after
    if drifted:
        print(f"\nRESULT: FAIL (working tree changed during checks: {tree_before[:12]} -> {tree_after[:12]}; rerun checks.py)")
    else:
        print(f"\nRESULT: {'OK' if new_total == 0 else f'{new_total} NEW FAILURE(S)' if a.base else 'FAILURES'}")
    ok = (new_total == 0) and not drifted
    receipt = {"tree": tree_after, "base": a.base, "ok": ok, "new_failures": new_total,
               "partial": bool(a.only), "configured": all_configured, "tree_drifted": drifted,
               "checks": {k: "PASS" if r["rc"] == 0 else "FAIL" for k, r in head.items()} | {k: "SKIPPED" for k in skipped},
               "tests": len(tests), "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    out = logdir / (f"{name}-partial-result.json" if a.only else f"{name}-result.json")  # partial runs never clobber the full receipt
    out.write_text(json.dumps(receipt, indent=1))
    print(f"receipt: {out} (tree {receipt['tree'][:12]})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
