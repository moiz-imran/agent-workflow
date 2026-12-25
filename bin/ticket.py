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
recurring: findings raised in 3 or more rounds, and files cited by Blocking or CRITICAL
          lines in two rounds in a row. Should-fix lines and `triage:` lines don't count
          for the file check. Either usually means a missing decision, not missing code.
          This command reads every round; status and ready warn only since the last CLEAN
          round. A decisions.md line "Repeat r<n>: <what the user chose>. Approved by user
          <date>" clears rounds up to n.

shortcut: ledgers are free text. Findings are lines with "**F<id> Blocking|Should-fix|CRITICAL";
a finding is closed when a later line names it with closed/resolved/fixed/withdrawn/
superseded/verified, and every finding before the last CLEAN round is closed. Ledgers written another way are under-counted; read the ledger then.
"""
import argparse
import ast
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

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import round as R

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
# shortcut: trusts the orchestrator's text, so a false claim still passes; store approvals outside its reach to enforce
APPROVED = re.compile(r"(?<!not )(?<!never )(?<!n't )\bapproved by user \d{4}-\d{2}-\d{2}\b", re.IGNORECASE)


def approved_lines(text, prefix):
    """The <n> of each decisions.md line '<prefix><n>: ...' that carries a user approval with a date."""
    return [int(n) for n, rest in re.findall(rf"^\s*{prefix}(\d+):(.*)$", text, re.MULTILINE | re.IGNORECASE)
            if APPROVED.search(rest)]
TRIVIAL_TEST_DOC_CAP = 15  # changed lines (added + deleted) allowed in test/doc files after CLEAN without a new round
DOC_PATH = re.compile(r"\.(?:md|mdx|rst)$", re.IGNORECASE)
TYPING_MODS = {"typing", "typing_extensions", "collections.abc"}
COMMENT_PREFIX = {
    **dict.fromkeys((".sh", ".yaml", ".yml", ".toml", ".rb"), "#"),
    **dict.fromkeys((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt"), "//"),
}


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


def _is_type_checking(test):
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


def _norm_py_body(stmts, in_class=False, drop_bare_ann=False, strip_doc=False):
    out, imports = [], []

    def flush_imports():
        if imports:
            out.append(ast.ImportFrom(module="__imports__", names=[ast.alias(name=repr(x)) for x in sorted(imports)], level=0))
            imports.clear()

    start = 1 if (strip_doc and stmts and isinstance(stmts[0], ast.Expr)
                  and isinstance(stmts[0].value, ast.Constant) and isinstance(stmts[0].value.value, str)) else 0
    for s in stmts[start:]:
        if isinstance(s, ast.Import):
            for a in s.names:
                if a.name.split(".")[0] not in ("typing", "typing_extensions") and a.name != "collections.abc":
                    imports.append(("import", 0, a.name, a.asname or ""))
            continue
        if isinstance(s, ast.ImportFrom):
            if not (s.level == 0 and s.module in TYPING_MODS):
                for a in s.names:
                    imports.append(("from", s.level, s.module or "", a.name, a.asname or ""))
            continue
        flush_imports()
        if isinstance(s, ast.If) and _is_type_checking(s.test):
            out.extend(_norm_py_body(s.orelse, in_class=in_class, drop_bare_ann=drop_bare_ann))
            continue
        if isinstance(s, ast.AnnAssign) and not in_class:
            if s.value is not None:
                out.append(ast.Assign(targets=[s.target], value=s.value))
            elif not drop_bare_ann:
                out.append(s)
            continue
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not s.decorator_list:
                s.returns = None
            s.body = _norm_py_body(s.body, in_class=False, drop_bare_ann=True, strip_doc=True)
        elif isinstance(s, ast.ClassDef):
            s.body = _norm_py_body(s.body, in_class=True, drop_bare_ann=False, strip_doc=True)
        else:
            for attr in ("body", "orelse", "finalbody"):
                if isinstance(getattr(s, attr, None), list):
                    setattr(s, attr, _norm_py_body(getattr(s, attr), in_class=in_class, drop_bare_ann=drop_bare_ann))
            for h in getattr(s, "handlers", ()) or ():
                h.body = _norm_py_body(h.body, in_class=in_class, drop_bare_ann=drop_bare_ann)
            for c in getattr(s, "cases", ()) or ():
                c.body = _norm_py_body(c.body, in_class=in_class, drop_bare_ann=drop_bare_ann)
        out.append(s)
    flush_imports()
    return out


def _py_ast_key(source):
    """Canonical Python AST ignoring formatting, comments, docstrings, import order and undecorated return/local annotations."""
    try:
        mod = ast.parse(source)
    except SyntaxError:
        return None
    mod.body = _norm_py_body(mod.body, in_class=False, drop_bare_ann=False, strip_doc=True)
    return ast.dump(mod, include_attributes=False)


# shortcut: not .jsx/.tsx, where whitespace between tags renders; they keep the comment-only rule.
JS_EXTS = {".ts", ".mts", ".cts", ".js", ".mjs", ".cjs"}
JS_PUNCT = [">>>=", "...", "===", "!==", "**=", "<<=", ">>=", ">>>", "&&=", "||=", "??=", "=>", "==", "!=", "<=", ">=",
            "&&", "||", "??", "?.", "++", "--", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<", ">>", "**"]  # longest first
JS_REGEX_AFTER = {"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case", "do",
                  "else", "yield", "await"}
JS_NO_BREAK_AFTER = {"return", "throw", "break", "continue", "yield", "async"}
JS_WORD = re.compile(r"[\w$\u0080-￿]+")


def _js_template(src, i):
    """End of the template text that starts at src[i], and True if it stops at `${`, or None if unterminated."""
    while i < len(src):
        if src[i] == "\\":
            i += 2
        elif src[i] == "`":
            return i + 1, False
        elif src.startswith("${", i):
            return i + 2, True
        else:
            i += 1
    return None


def _js_tokens(src):
    """JS/TS tokens without whitespace and comments, or None when the scan fails.

    Strings, template text and regex literals stay verbatim. A line break is kept where ASI depends on it:
    after return/throw/break/continue/yield/async and before ++, -- and =>.
    shortcut: `/` after `)` or `]` reads as division, so whitespace inside `if (x) /a b/` is missed; rare."""
    out, stack, i, n, brk = [], [], 0, len(src), False

    def emit(tok):
        nonlocal brk
        if brk and ((out and out[-1] in JS_NO_BREAK_AFTER) or tok in ("++", "--", "=>")):
            out.append("\n")
        out.append(tok)
        brk = False

    while i < n:
        c = src[i]
        if c.isspace() or c == "\ufeff":
            brk = brk or c in "\n\r\u2028\u2029"
            i += 1
        elif src.startswith("//", i):
            while i < n and src[i] not in "\n\r\u2028\u2029":
                i += 1
        elif src.startswith("/*", i):
            end = src.find("*/", i + 2)
            if end < 0:
                return None
            brk = brk or any(ch in src[i:end] for ch in "\n\r\u2028\u2029")
            i = end + 2
        elif c in "'\"":
            j = i + 1
            while j < n and src[j] != c and src[j] not in "\n\r":
                j += 2 if src[j] == "\\" else 1
            if j >= n or src[j] != c:
                return None
            emit(src[i:j + 1])
            i = j + 1
        elif c == "`" or (c == "}" and stack and stack[-1] == "tpl"):
            if c == "}":
                stack.pop()
            if not (r := _js_template(src, i + 1)):
                return None
            if r[1]:
                stack.append("tpl")
            emit(src[i:r[0]])
            i = r[0]
        elif c == "/":
            prev = out[-1] if out else ""
            if prev and prev not in JS_REGEX_AFTER and (prev[-1] in ")]'\"`" or JS_WORD.fullmatch(prev[-1])):
                tok = next((p for p in JS_PUNCT if src.startswith(p, i)), "/")
                emit(tok)
                i += len(tok)
                continue
            j, cls = i + 1, False  # a regex literal; when unsure the scan reads one, which fails closed
            while j < n and src[j] not in "\n\r" and (cls or src[j] != "/"):
                if src[j] == "\\":
                    j += 1
                elif src[j] in "[]":
                    cls = src[j] == "["
                j += 1
            if j >= n or src[j] != "/":
                return None
            m = JS_WORD.match(src, j + 1)
            end = m.end() if m else j + 1
            emit(src[i:end])
            i = end
        elif m := JS_WORD.match(src, i):
            emit(m[0])
            i = m.end()
        else:
            tok = next((p for p in JS_PUNCT if src.startswith(p, i)), c)
            if tok == "{":
                stack.append("{")
            elif tok == "}" and stack:
                stack.pop()
            emit(tok)
            i += len(tok)
    return out


def _comment_only_diff(file_diff, ext):
    prefix = COMMENT_PREFIX.get(ext)
    if not prefix:
        return False
    changed = [line[1:] for line in file_diff.splitlines()
               if line[:1] in "+-" and not line.startswith(("+++ ", "--- "))]
    non_blank = [line for line in changed if line.strip()]
    return bool(non_blank) and all(line.lstrip().startswith(prefix) for line in non_blank)


def _non_behavioral(path, old_text, new_text, file_diff):
    ext = Path(path).suffix.lower()
    if ext in (".py", ".pyi"):
        k1, k2 = _py_ast_key(old_text), _py_ast_key(new_text)
        return k1 is not None and k1 == k2
    if ext in JS_EXTS:
        k1, k2 = _js_tokens(old_text), _js_tokens(new_text)
        return k1 is not None and k1 == k2
    return _comment_only_diff(file_diff, ext)


def _git_raw(cwd, *a):
    p = subprocess.run(["git", "-C", str(cwd), "-c", "core.quotepath=false", *a],
                       capture_output=True, text=True, errors="replace", check=False)
    return p.stdout if p.returncode == 0 else None


def trivial_delta(repo, clean_tree, cur_tree):
    """Reason cur_tree may keep clean_tree's CLEAN status without a new round, or None.

    Allows only: modified existing text files, zero round.py integrity flags (no suppressions, skipped/deleted
    tests or check-config edits), Python AST-preserving changes (formatting, comments, docstrings, import order,
    undecorated return and local annotations), JS/TS changes with the same tokens (whitespace and comments
    outside strings, regexes and template text), extension-matched comment-only diffs in other supported files,
    plus up to TRIVIAL_TEST_DOC_CAP changed lines in test or doc files."""
    if not clean_tree or not cur_tree or clean_tree == cur_tree:
        return None
    if (_git_raw(repo, "cat-file", "-t", clean_tree) or "").strip() != "tree":
        return None
    if (_git_raw(repo, "cat-file", "-t", cur_tree) or "").strip() != "tree":
        return None
    status_out = _git_raw(repo, "diff", "--name-status", "--no-renames", clean_tree, cur_tree)
    numstat_out = _git_raw(repo, "diff", "--numstat", "--no-renames", clean_tree, cur_tree)
    full_diff = _git_raw(repo, "diff", "--binary", "--no-renames", clean_tree, cur_tree)
    if status_out is None or numstat_out is None or full_diff is None:
        return None
    if re.search(r"^(?:old|new) mode ", full_diff, re.MULTILINE):
        return None
    statuses = [line.split("\t", 1) for line in status_out.splitlines() if "\t" in line]
    if not statuses or any(st != "M" for st, _ in statuses):
        return None
    if R.integrity(full_diff):
        return None
    stats = {}
    for line in numstat_out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3 or parts[0] == "-" or parts[1] == "-":
            return None  # binary file
        stats[parts[2]] = int(parts[0]) + int(parts[1])
    non_behav, test_doc_lines = 0, 0
    for _, path in statuses:
        old_text = _git_raw(repo, "show", f"{clean_tree}:{path}")
        new_text = _git_raw(repo, "show", f"{cur_tree}:{path}")
        file_diff = _git_raw(repo, "diff", "-U0", "--no-color", clean_tree, cur_tree, "--", path)
        if old_text is None or new_text is None or file_diff is None:
            return None
        if _non_behavioral(path, old_text, new_text, file_diff):
            non_behav += 1
            continue
        if R.TEST_PATH.search(path) or DOC_PATH.search(path):
            test_doc_lines += stats.get(path, TRIVIAL_TEST_DOC_CAP + 1)
            if test_doc_lines > TRIVIAL_TEST_DOC_CAP:
                return None
            continue
        return None
    parts = []
    if non_behav:
        parts.append("formatting/comments/imports/annotations")
    if test_doc_lines:
        parts.append(f"{test_doc_lines} test/doc line{'s' if test_doc_lines != 1 else ''}")
    return ", ".join(parts) or None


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
    raised = approved_lines(dtext, "Round cap ")
    cap = max([ROUND_CAP, *raised])
    if saved and max(saved) > cap:
        problems.append(f"round {max(saved)} is past the round cap of {cap}. Stop repairing and ask the user whether a "
                        "requirement, decision or the scope is wrong; to continue anyway, record "
                        "'Round cap <n>: Approved by user <YYYY-MM-DD>' in decisions.md")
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
    """Repeats: a finding ID raised in 3 or more rounds, or a file cited by Blocking or CRITICAL
    lines in two rounds in a row (triage lines don't count). Reviewers renumber a repeat each round, so the file catches what the ID misses."""
    d = folder / "decisions.md"
    acked = max([0, *approved_lines(d.read_text(), "Repeat r")]) if d.exists() else 0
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
