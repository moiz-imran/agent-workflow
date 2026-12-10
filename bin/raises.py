#!/usr/bin/env python3
"""Draft the failure-modes table for code that calls an external service.

  python3 -I raises.py PATH [PATH ...]      (files or package folders)

For each function: exceptions it raises, exceptions it catches (and whether the
handler re-raises, raises something else or swallows), HTTP status codes it
compares against, and calls that turn responses into errors (raise_for_status).
Then the list of every exception type seen, which is the starting row list for
the decisions.md failure-modes entry.

shortcut: static and local; it cannot see what a library raises internally or
what the server sends. Treat the output as the first draft of the table, then
add the outcomes that only show up at runtime (timeouts, malformed bodies, codes
the server documents).
"""
import ast
import os
import sys
from collections import defaultdict


def use_repo_python(paths):
    """Re-run under the target repo's .venv python when it is newer (new syntax won't parse otherwise)."""
    if os.environ.get("AGENT_TOOLS_REEXEC"):
        return
    import subprocess as sp
    for p in paths:
        d = os.path.abspath(p if os.path.isdir(p) else os.path.dirname(p))
        try:
            common = sp.run(["git", "-C", d, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir"],
                            capture_output=True, text=True, check=True).stdout.split()
        except (sp.CalledProcessError, OSError):
            continue
        for root in (common[0], os.path.dirname(common[1])):
            py = os.path.join(root, ".venv", "bin", "python")
            if os.path.exists(py):
                ver = sp.run([py, "-c", "import sys;print(sys.version_info[:2])"], check=False, capture_output=True, text=True).stdout.strip()
                if ver != str(sys.version_info[:2]):
                    os.environ["AGENT_TOOLS_REEXEC"] = "1"
                    os.execv(py, [py, "-I", *sys.argv])
                return


def name_of(node):
    if node is None:
        return "bare"
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return f"{name_of(node.value)}.{node.attr}" if isinstance(node.value, (ast.Name, ast.Attribute)) else node.attr
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Tuple):
        return ", ".join(name_of(e) for e in node.elts)
    return ast.unparse(node)[:40]


def handler_kind(h):
    raises = [n for n in ast.walk(h) if isinstance(n, ast.Raise)]
    if not raises:
        return "swallowed"
    if any(r.exc is None for r in raises):
        return "re-raised"
    return "raises " + ", ".join(sorted({name_of(r.exc) for r in raises}))


def status_codes(fn):
    codes = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Compare):
            for c in [n.left, *n.comparators]:
                for k in ast.walk(c):
                    if isinstance(k, ast.Constant) and isinstance(k.value, int) and 100 <= k.value <= 599:
                        codes.add(k.value)
    return sorted(codes)


def analyse(path):
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    rows = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        raised = sorted({name_of(n.exc) for n in ast.walk(fn) if isinstance(n, ast.Raise) and n.exc is not None})
        caught = [f"{name_of(h.type)} → {handler_kind(h)}" for n in ast.walk(fn) if isinstance(n, ast.Try) for h in n.handlers]
        rfs = any(isinstance(n, ast.Attribute) and n.attr == "raise_for_status" for n in ast.walk(fn))
        codes = status_codes(fn)
        if raised or caught or codes or rfs:
            rows.append((fn.lineno, fn.name, raised, caught, codes, rfs))
    return rows


def files(paths):
    for p in paths:
        if os.path.isdir(p):
            for d, _, fs in os.walk(p):
                yield from (os.path.join(d, f) for f in sorted(fs) if f.endswith(".py"))
        else:
            yield p


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    use_repo_python(sys.argv[1:])
    seen = defaultdict(set)
    print("# Failure-modes draft\n")
    print("| Location | Function | Raises | Catches → handling | Status codes | raise_for_status |")
    print("|---|---|---|---|---|---|")
    for f in files(sys.argv[1:]):
        try:
            found = analyse(f)
        except SyntaxError as e:
            print(f"| `{f}` | (could not parse: {e.msg}; run with the repo's .venv python) | | | | |")
            continue
        for line, name, raised, caught, codes, rfs in found:
            for r in raised:
                seen[r].add(f"{f}:{line}")
            print(f"| `{f}:{line}` | `{name}` | {', '.join(raised) or '—'} | {'; '.join(caught) or '—'} | "
                  f"{', '.join(map(str, codes)) or '—'} | {'yes' if rfs else '—'} |")
    print("\n## Exception types raised\n")
    for e in sorted(seen):
        print(f"- `{e}` ({len(seen[e])} places)")
    print("\nAdd runtime-only outcomes (timeout, connection error, malformed body, documented service codes) by hand.")


if __name__ == "__main__":
    main()
