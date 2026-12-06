#!/usr/bin/env python3
"""List every function that touches a stored field, and who calls it.

Usage:
  python3 -I fieldrefs.py --field orderContext --field order_context REPO [REPO ...]
         [--depth 1] [--tests] [--max-callers 15]

Hop 1: every line in a .py file that mentions a field name (whole word),
grouped by the innermost function it sits in.
Hop 2+: call sites of those functions (`name(` or `.name(`) across all repos,
again grouped by enclosing function, up to --depth levels of callers.

Output is a Markdown checklist for map.md: each function gets one row to mark
writer / reader / not relevant.

ponytail: name-based call matching, not type resolution. Calls through
injected ports are caught when the method name is distinctive; a common name
(more than --max-callers call sites) is reported as "too common" for a human
to check instead of being expanded.
"""
import argparse
import ast
import os
import re
import sys
from collections import defaultdict

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".code-review-graph"}


def py_files(root, tests):
    """Tracked and untracked-but-not-ignored .py files (git), else a filtered walk."""
    import subprocess as sp
    try:
        listed = sp.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard", "--", "*.py"],
                        capture_output=True, text=True, check=True).stdout.split("\n")
    except (sp.CalledProcessError, OSError):
        listed = None
    if listed is not None:
        for rel in filter(None, listed):
            parts = rel.split("/")
            if not tests and ("tests" in parts[:-1] or parts[-1].startswith("test_")):
                continue
            if os.path.exists(os.path.join(root, rel)):
                yield os.path.join(root, rel)
        return
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        rel = os.path.relpath(d, root)
        if not tests and (rel == "tests" or rel.startswith("tests" + os.sep) or "/tests/" in f"/{rel}/"):
            continue
        for f in files:
            if f.endswith(".py") and (tests or not f.startswith("test_")):
                yield os.path.join(d, f)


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


class Index:
    """Per-file source lines and function spans (innermost lookup)."""

    def __init__(self, roots, tests):
        self.files = {}  # path -> (repo_name, lines, spans)
        self.skipped = []
        for root in roots:
            name = os.path.basename(os.path.abspath(root))
            for p in py_files(root, tests):
                try:
                    with open(p, encoding="utf-8") as fh:
                        src = fh.read()
                    tree = ast.parse(src)
                except (SyntaxError, UnicodeDecodeError) as e:
                    self.skipped.append(f"{p}: {type(e).__name__}")
                    continue
                spans = []
                for node, cls in walk_defs(tree, None):
                    short = None if isinstance(node, ast.ClassDef) else node.name
                    spans.append((node.lineno, node.end_lineno, f"{cls}.{node.name}" if cls else node.name, short))
                self.files[p] = (name, os.path.relpath(p, root), src.splitlines(), spans)

    def enclosing(self, path, line):
        best = None
        for start, end, qual, short in self.files[path][3]:
            if start <= line <= end and (best is None or start >= best[0]):
                best = (start, qual, short)
        return best  # (def_line, qualified, short) or None for module level

    def grep(self, pattern):
        rx = re.compile(pattern)
        for p, (_, _, lines, _) in self.files.items():
            for i, text in enumerate(lines, 1):
                if rx.search(text):
                    yield p, i

    def label(self, path):
        repo, rel, _, _ = self.files[path]
        return f"{repo}:{rel}"


def walk_defs(node, cls):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield child, cls
            yield from walk_defs(child, cls)
        elif isinstance(child, ast.ClassDef):
            yield child, cls  # class body (e.g. schema fields); not expanded to callers
            yield from walk_defs(child, child.name)
        else:
            yield from walk_defs(child, cls)


def group(index, hits):
    """(path, line) hits -> {(path, def_line, qualified, short): [lines]}"""
    out = defaultdict(list)
    for p, line in hits:
        enc = index.enclosing(p, line)
        key = (p, enc[0], enc[1], enc[2]) if enc else (p, 0, "<module>", None)
        out[key].append(line)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repos", nargs="+")
    ap.add_argument("--field", action="append", required=True)
    ap.add_argument("--depth", type=int, default=1, help="levels of callers to follow (default 1)")
    ap.add_argument("--tests", action="store_true", help="include test files")
    ap.add_argument("--max-callers", type=int, default=15)
    a = ap.parse_args()
    use_repo_python(a.repos)

    idx = Index(a.repos, a.tests)
    field_rx = r"(?<![A-Za-z0-9_])(" + "|".join(map(re.escape, a.field)) + r")(?![A-Za-z0-9_])"
    level = group(idx, idx.grep(field_rx))
    seen = {k[3] for k in level if k[3]}
    files = set()

    print(f"# Field references: {', '.join(a.field)}\n")
    print("Mark each row: writer / reader / not relevant (with reason).\n")
    for depth in range(a.depth + 1):
        title = "Functions that mention the field" if depth == 0 else f"Callers, level {depth}"
        print(f"## {title} ({len(level)})\n")
        nxt_hits, common = [], []
        for (p, def_line, qual, short), lines in sorted(level.items(), key=lambda kv: (idx.label(kv[0][0]), kv[0][1])):
            files.add(idx.label(p))
            shown = ",".join(map(str, sorted(set(lines))[:8])) + ("…" if len(set(lines)) > 8 else "")
            print(f"- [ ] `{idx.label(p)}:{def_line or lines[0]}` `{qual}` (lines {shown})")
        if depth == a.depth:
            break
        for (p, def_line, qual, short) in level:
            if not short or short.startswith("__"):
                continue
            calls = [(cp, cl) for cp, cl in idx.grep(r"(?<![A-Za-z0-9_])" + re.escape(short) + r"\s*\(")
                     if not idx.files[cp][2][cl - 1].lstrip().startswith(("def ", "async def "))]
            if len(calls) > a.max_callers:
                common.append(f"`{short}` ({len(calls)} call sites)")
                continue
            nxt_hits.extend(calls)
        level = {k: v for k, v in group(idx, nxt_hits).items() if k[3] not in seen}
        seen |= {k[3] for k in level if k[3]}
        if common:
            print(f"\nToo common to expand, check by hand: {', '.join(sorted(set(common)))}")
        print()
    print(f"\n{len(files)} files.")
    if idx.skipped:
        print(f"\nWARNING: {len(idx.skipped)} files could not be parsed and were skipped (run with the repo's .venv python):")
        print("\n".join(f"- {x}" for x in idx.skipped))


if __name__ == "__main__":
    sys.exit(main())
