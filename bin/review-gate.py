#!/usr/bin/env python3
"""Workflow gates, run as a PreToolUse hook (JSON on stdin) in Claude Code, Codex and Antigravity (agy).

Repos are gated by gates.toml (next to this script): those matching gate_origins, minus any it ignores.
No arguments: the hook. It blocks
  - a push or PR creation unless the exact code has a CLEAN review receipt;
  - a full pytest run (no test file named): checks.py runs the tests that
    touch the change and CI runs the rest. PYTEST_GATE_SKIP="<user's reason>" overrides;
  - a review brief (delegate_task, t3_thread_send, or an `orca` command's --spec/--body/--prompt
    text or file, naming a review_skills entry) unless
    `ticket.py ready` passes for every `Checkout:` line. The brief needs `Ticket: <ticket>`,
    one `Checkout: <path>` per repo, and `Final: yes` for the final review. A
    `Gate skip: <user's reason>` line overrides.
receipt --ticket T: record the current working tree as CLEAN (run by the review controller). After a
         CLEAN round, a Minor/Nit polish keeps the receipt when the ledger's last lines carry
         `Polish: <CLEAN tree> -> <current tree>`, the diff is at most POLISH_CAP lines and checks.py passed.
archive: copy ticket scratch folders to ~/agent-workflow/clients/<origin owner>/tickets/ and
         rebuild each client's outcomes.csv and the combined ~/agent-workflow/outcomes.csv.
guide --ticket T: render /tmp/T/review-guide.json + the diff into review.html and pr.md.
test: run the parser self-check.

ponytail: follows `cd` and `git -C`; a push or pytest hidden in a script, subshell, `env`/`timeout`
wrapper or make target is not seen. The brief lines are trusted: leaving out `Final: yes` runs the
non-final check.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from fnmatch import fnmatch
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = Path.home() / "agent-workflow"
SCRATCH = Path("/tmp").resolve()
RECEIPTS = SCRATCH / "agent-review-receipts"
_cfg = HERE / "gates.toml"
CONFIG = tomllib.loads(_cfg.read_text()) if _cfg.exists() else {}
TICKET_DIR = re.compile(CONFIG.get("ticket", r"^[A-Z][A-Z0-9]+-\d+$"))
REVIEW_SKILLS = CONFIG.get("review_skills", ["review-loop"])


def origin_key(url):
    """'git@github.com:Org/Repo.git' or 'https://github.com/Org/Repo' -> 'github.com/org/repo'."""
    m = re.search(r"^(?:\w+://)?(?:[^@/]+@)?([^/:]+)[:/](.+?)(?:\.git)?/*$", url.strip())
    return f"{m[1]}/{m[2]}".lower() if m else url.strip().lower()


def owner(url):
    return origin_key(url).split("/")[1] if "/" in origin_key(url) else "unsorted"


def gated(top, origin):
    """True when the origin matches gate_origins (if set) and gates.toml doesn't ignore the checkout or origin."""
    key, paths = origin_key(origin), {top, os.path.realpath(top)}
    only = CONFIG.get("gate_origins")
    if only is not None and not any(fnmatch(key, pat.lower()) for pat in only):
        return False
    if any(fnmatch(key, pat.lower()) for pat in CONFIG.get("ignore_origins", [])):
        return False
    return not any(fnmatch(p, os.path.expanduser(pat)) or fnmatch(p, os.path.realpath(os.path.expanduser(pat)))
                   for pat in CONFIG.get("ignore_paths", []) for p in paths)
HEADER = ("date,ticket,repo,round,snapshot,blocking,should_fix,accepted,rejected,"
          "repair_regressions,status,human_changes_requested,human_bugs_found,pr_lines,workflow\n")


def git(cwd, *args, env=None):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=True, env=env).stdout.strip()


def working_tree(cwd):
    """Tree hash of the working copy, without touching the real index."""
    with tempfile.TemporaryDirectory() as d:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(d) / "index")}
        git(cwd, "read-tree", "HEAD", env=env)
        git(cwd, "add", "-A", env=env)
        return git(cwd, "write-tree", env=env)


def commands(command, cwd):
    """Yield (cwd, argv, env prefix) for each simple command in a shell line, following `cd`."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=";&|\n")
    lex.whitespace, lex.whitespace_split = " \t\r", True
    try:
        tokens = list(lex)
    except ValueError:
        return []
    segments, current = [], []
    for token in tokens:
        if token and set(token) <= set(";&|\n"):
            segments.append(current)
            current = []
        else:
            current.append(token)
    segments.append(current)
    for argv in segments:
        env = {}
        while argv and re.match(r"^[A-Za-z_]\w*=", argv[0]):
            name, _, value = argv.pop(0).partition("=")
            env[name] = value
        if argv and argv[0] == "cd" and len(argv) > 1:
            cwd = os.path.join(cwd, os.path.expanduser(argv[1]))
        elif argv:
            yield cwd, argv, env


def gated_operations(command, cwd):
    """Return (cwd, skip_reason) for each push or PR creation in a shell command."""
    found = []
    for where, argv, env in commands(command, cwd):
        skip = env.get("REVIEW_GATE_SKIP", "")
        if argv[0] == "gh" and argv[1:3] == ["pr", "create"]:
            found.append((where, skip))
        elif argv[0] == "git":
            at, here = 1, where
            while at < len(argv) and argv[at].startswith("-"):
                if argv[at] == "-C" and at + 1 < len(argv):
                    here = os.path.join(here, os.path.expanduser(argv[at + 1]))
                    at += 1
                elif argv[at] == "-c":
                    at += 1
                at += 1
            rest = argv[at + 1:]
            if argv[at:at + 1] == ["push"] and not {"--delete", "-d", "--dry-run", "-n"} & set(rest):
                found.append((here, skip))
    return found


PYTEST_VALUE_FLAGS = {"-k", "-m", "-n", "-p", "-c", "-o", "-W", "--dist", "--rootdir", "--deselect", "--ignore",
                      "--ignore-glob", "--maxfail", "--tb", "--durations", "--junitxml", "--cov", "--cov-report",
                      "--log-level", "--basetemp", "--confcutdir", "--import-mode", "--numprocesses"}
BROAD = {".", "tests", "tests/unit", "tests/integration", "test", "src"}


def pytest_runs(command, cwd):
    """Return (cwd, skip_reason, targets) for each pytest call that names no test file."""
    found = []
    for where, argv, env in commands(command, cwd):
        if argv[0] in ("uv", "poetry", "pipenv") and argv[1:2] == ["run"]:
            argv = argv[2:]
        if argv and os.path.basename(argv[0]) in ("pytest", "py.test"):
            args = argv[1:]
        elif argv and re.fullmatch(r"python[\d.]*", os.path.basename(argv[0])) and "-m" in argv \
                and argv[argv.index("-m") + 1:argv.index("-m") + 2] == ["pytest"]:
            args = argv[argv.index("-m") + 2:]
        else:
            continue
        if {"--version", "-h", "--help", "--co", "--collect-only", "--fixtures", "--markers"} & set(args):
            continue
        targets, i = [], 0
        while i < len(args):
            if args[i] in PYTEST_VALUE_FLAGS:
                i += 1
            elif not args[i].startswith("-"):
                targets.append(args[i])
            i += 1
        specific = [t for t in targets if t.endswith(".py") or "::" in t.split("/")[-1] or ".py::" in t
                    or (not os.path.isabs(t) and os.path.normpath(t) not in BROAD)]  # absolute: pytest_problem
        if not specific:
            found.append((where, env.get("PYTEST_GATE_SKIP", ""), targets))
    return found


def weak_reason(skip, var):
    """Why a skip reason doesn't count, or None. It must say why (3+ words); a "standing rule" says where
    it was approved (a date or a decisions.md D-number). A bare `1` explains nothing."""
    if len(re.findall(r"[A-Za-z]{2,}", skip)) < 3:
        return (f"Gate: {var}={skip!r} doesn't say why. Use the user's reason in a few words, "
                f'e.g. {var}="user approved: docs-only change after CLEAN round 4".')
    if re.search(r"standing rule", skip, re.IGNORECASE) and not re.search(r"\d{4}-\d\d-\d\d|\bD\d+\b", skip):
        return f"Gate: {var} cites a standing rule; name where it was approved (a date or the decisions.md D-number)."
    return None


def pytest_problem(cwd, skip, targets, command):
    try:
        top = git(cwd, "rev-parse", "--show-toplevel")
        origin = git(cwd, "remote", "get-url", "origin")
    except (subprocess.CalledProcessError, OSError):
        return None
    if not gated(top, origin):
        return None
    # An absolute path to the repo's test root is as broad as `tests`.
    if any(os.path.relpath(os.path.realpath(os.path.join(cwd, t)), os.path.realpath(top)) not in BROAD
           for t in targets):
        return None
    if skip:
        if weak := weak_reason(skip, "PYTEST_GATE_SKIP"):
            return weak
        with open(ROOT / "gate-overrides.log", "a") as log:
            log.write(f"{time.strftime('%FT%TZ', time.gmtime())}\tpytest\t{origin}\t{skip}\t{command}\n")
        return None
    return ("Test gate: this runs the whole pytest suite, which eats RAM and time; CI runs it after the push. "
            f"Run the tests that touch the change with `python3 -I ~/agent-workflow/bin/checks.py run --repo {top} "
            "--ticket <ticket> --base <base>`, or name the test files or node ids. Only if the user explicitly asks "
            'for a full run, retry with PYTEST_GATE_SKIP="<their reason>" before the command.')


ORCA_CLIS = {"orca", "orca-dev", "orca-ide"}
# Any orca command that hands an agent text: orchestration worker-start/task-create/send/reply,
# worktree create --prompt, agent launch --prompt. dispatch_problem ignores texts that aren't review briefs.
ORCA_TEXT_FLAGS = {"--spec": False, "--body": False, "--prompt": False, "--spec-file": True, "--body-file": True}


def orca_briefs(command, cwd):
    """Texts an `orca` command sends to a worker (Orca's form of delegate_task / t3_thread_send).

    A brief we can't read (stdin, missing file) comes back as a marker so the gate asks for a readable file."""
    out = []
    for c, argv, _ in commands(command, cwd):
        if os.path.basename(argv[0]) not in ORCA_CLIS:
            continue
        args = argv[1:]
        for i, a in enumerate(args):
            flag, eq, inline = a.partition("=")
            if flag not in ORCA_TEXT_FLAGS:
                continue
            value = inline if eq else (args[i + 1] if i + 1 < len(args) else "")
            if not ORCA_TEXT_FLAGS[flag]:
                out.append(value)
                continue
            try:
                if value == "-":
                    raise OSError("stdin")
                out.append(Path(c, os.path.expanduser(value)).read_text())
            except OSError:
                out.append(None)
    return out


def dispatch_problem(text):
    """Reason to block a review brief that `ticket.py ready` rejects, or None."""
    if not any(s in text for s in REVIEW_SKILLS):
        return None
    line = lambda key: re.findall(rf"^\s*{key}:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if skip := line("Gate skip"):
        if weak := weak_reason(skip[0], "Gate skip"):
            return weak
        with open(ROOT / "gate-overrides.log", "a") as log:
            log.write(f"{time.strftime('%FT%TZ', time.gmtime())}\treview-dispatch\t{skip[0]}\t{text[:200]!r}\n")
        return None
    tickets, checkouts = line("Ticket"), line("Checkout")
    if not tickets or not checkouts:
        return ("Review gate: a review brief needs a `Ticket: <ticket>` line and one `Checkout: <absolute path>` "
                "line per repo, so `ticket.py ready` can run before the review is sent. If this message is not "
                f"asking for a review, don't name {' or '.join(REVIEW_SKILLS)} in it.")
    final = any(v.lower() == "yes" for v in line("Final"))
    out = []
    for c in checkouts:
        p = subprocess.run([sys.executable, "-I", str(HERE / "ticket.py"), "ready", "--ticket", tickets[0],
                            "--repo", os.path.expanduser(c)] + (["--final"] if final else []),
                           check=False, capture_output=True, text=True, timeout=50)
        if p.returncode:
            out.append(f"{c}:\n{(p.stdout + p.stderr).strip()}")
    if not out:
        return None
    return ("Review gate: `ticket.py ready` says this code is not ready for review, so the round would be "
            "wasted.\n" + "\n".join(out) + "\nFix these (playbook: After implementing), then send the review. "
            "Only if the user explicitly approves skipping, add a `Gate skip: <their reason>` line.")


def changed_lines(text):
    """Files and added/removed lines of a -U0 patch, ignoring surrounding context."""
    keep = (l for l in text.splitlines() if l.startswith(("diff --git", "+", "-")))
    return "\n".join(l for l in keep if not l.startswith(("+++ ", "--- "))).strip()


def is_release_pick(cwd):
    """True when every new commit makes the same changes as a commit already on main.

    ponytail: last 500 commits on origin/main; older picks need a review or a skip.
    """
    def patches(*args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                              errors="replace", check=True).stdout
    new = git(cwd, "rev-list", "HEAD", "--not", "origin/main", "--glob=refs/remotes/origin/release/*").split()
    if not new:
        return False
    on_main = {changed_lines(p) for p in patches("log", "-p", "-U0", "--no-color", "--format=%x01", "-n", "500",
                                                 "origin/main").split("\x01")}
    return all(changed_lines(patches("show", "--format=", "-U0", "--no-color", c)) in on_main for c in new)


def ticket_owner(folder):
    """Client a scratch folder belongs to: the origin round.py recorded, else where it was archived before."""
    for f in sorted(folder.glob("*.origin")):
        return owner(f.read_text())
    earlier = sorted((ROOT / "clients").glob(f"*/tickets/{folder.name}"))
    return earlier[0].parent.parent.name if earlier else "unsorted"


def archive():
    """Copy ticket scratch folders under clients/<owner>/tickets; rebuild per-client and combined outcomes."""
    clients = ROOT / "clients"
    for folder in SCRATCH.iterdir():
        if folder.is_dir() and TICKET_DIR.match(folder.name):
            who = ticket_owner(folder)
            dest = clients / who / "tickets" / folder.name
            if who != "unsorted":  # filed as unsorted before its first round recorded the origin
                shutil.rmtree(clients / "unsorted" / "tickets" / folder.name, ignore_errors=True)
            dest.mkdir(parents=True, exist_ok=True)
            subprocess.run(["rsync", "-a", "--max-size=5m", f"{folder}/", f"{dest}/"], check=False, capture_output=True)
    for client in sorted(clients.glob("*/")) if clients.exists() else []:
        rows = "".join(f.read_text() for f in sorted(client.glob("tickets/*/outcomes.csv")))
        (client / "outcomes.csv").write_text(HEADER + rows)
    rows = "".join(f.read_text() for f in sorted(clients.glob("*/tickets/*/outcomes.csv")))
    (ROOT / "outcomes.csv").write_text(HEADER + rows)


ROUND = re.compile(r"^## Round\b.*$", re.MULTILINE | re.IGNORECASE)


def ledger_problem(text, tree):
    """Why a ledger can't back a CLEAN receipt for tree, or None."""
    heads = ROUND.findall(text)
    if not heads:
        return "the ledger has no rounds"
    for h in heads:
        if not re.search(r"\b(full|delta)\b", h, re.IGNORECASE):
            return f"round heading is not labelled full or delta: {h}"
    if not re.search(r"\bfull\b", heads[-1], re.IGNORECASE):
        return f"the last round must be a full review: {heads[-1]}"
    last = text[text.rindex(heads[-1]):]
    if tree[:12] not in last:
        return f"the last full round does not record snapshot tree {tree[:12]}"
    return None


POLISH_CAP = 80  # ponytail: changed lines a post-CLEAN Minor/Nit polish may hold; raise it if real polishes hit it
POLISH = re.compile(r"^Polish: ([0-9a-f]{40}) -> ([0-9a-f]{40})\s*$", re.MULTILINE)


def polish_problem(cwd, text, tree, origin, checks):
    """Why tree can't take over the CLEAN receipt of the tree it polishes, or None."""
    heads = ROUND.findall(text)
    tail = text[text.rindex(heads[-1]):] if heads else text
    found = POLISH.findall(tail)
    if not found:
        return "no `Polish: <CLEAN tree> -> <current tree>` line after the last round"
    old, new = found[-1]
    if new != tree:
        return f"the Polish line names {new[:12]}, not the current tree {tree[:12]}"
    try:
        r = json.loads((RECEIPTS / old).read_text())
    except (OSError, ValueError):
        return f"the polished tree {old[:12]} has no CLEAN receipt"
    if origin_key(r.get("repo") or "") != origin_key(origin):
        return f"the receipt for {old[:12]} is from another repository"
    if r.get("polish_of"):
        return "that tree is already a polish: one polish per CLEAN round, so run a full review"
    rows = [line.split("\t") for line in git(cwd, "diff", "--numstat", old, tree).splitlines()]
    n = sum(POLISH_CAP + 1 if a == "-" else int(a) + int(b) for a, b, *_ in rows)  # binary files count as over the cap
    if n > POLISH_CAP:
        return f"the polish changes {n} lines (cap {POLISH_CAP}): send it as a repair with a delta and a final full review"
    try:
        c = json.loads(Path(checks).read_text())
    except (OSError, ValueError):
        return f"no checks receipt at {checks}"
    if c.get("tree") != tree or not c.get("ok"):
        return f"checks.py has not passed on {tree[:12]}: run it on the polished code"
    return None


def has_receipt(tree, origin):
    """A CLEAN receipt for this tree, written in the same repository."""
    try:
        return origin_key(json.loads((RECEIPTS / tree).read_text()).get("repo") or "") == origin_key(origin)  # ssh and https URLs match
    except (OSError, ValueError):
        return False


def receipt(ticket):
    tree = working_tree(os.getcwd())
    # Origin name, not the checkout folder: worktrees get their own folder names.
    repo = Path(git(os.getcwd(), "remote", "get-url", "origin")).name.removesuffix(".git")
    ledger = SCRATCH / ticket / f"{repo}-review-ledger.md"
    others = sorted((SCRATCH / ticket).glob("*-review-ledger.md"))
    if not ledger.exists() and len(others) == 1:
        ledger = others[0]  # ponytail: checkout folder name may differ from the ledger's repo name
    text = ledger.read_text() if ledger.exists() else ""
    why = ledger_problem(text, tree) if ledger.exists() else f"no ledger at {ledger}"
    origin, extra = git(os.getcwd(), "remote", "get-url", "origin"), {}
    if why and POLISH.search(text):
        checks = SCRATCH / ticket / "checks" / f"{repo.lower()}-result.json"
        if polish := polish_problem(os.getcwd(), text, tree, origin, checks):
            sys.exit(f"No receipt: {polish}.")
        why, extra = None, {"polish_of": POLISH.findall(text)[-1][0]}
    if why:
        sys.exit(f"No receipt: {why}. Label every round full or delta and end with a full review of this tree.")
    RECEIPTS.mkdir(exist_ok=True)
    (RECEIPTS / tree).write_text(json.dumps({
        "ticket": ticket, "repo": origin, "at": time.strftime("%FT%TZ", time.gmtime())} | extra))
    print(tree)


def problem(cwd, skip, command):
    """Reason to block, or None."""
    try:
        top = git(cwd, "rev-parse", "--show-toplevel")
        origin = git(cwd, "remote", "get-url", "origin")
        tree = git(cwd, "rev-parse", "HEAD^{tree}")
    except (subprocess.CalledProcessError, OSError):
        return None
    if not gated(top, origin):
        return None
    try:
        archive()
    except OSError:
        pass
    if has_receipt(tree, origin):
        return None
    try:
        if is_release_pick(cwd):
            return None
    except subprocess.CalledProcessError:
        pass
    if skip:
        if weak := weak_reason(skip, "REVIEW_GATE_SKIP"):
            return weak
        with open(ROOT / "gate-overrides.log", "a") as log:
            log.write(f"{time.strftime('%FT%TZ', time.gmtime())}\t{origin}\t{tree}\t{skip}\t{command}\n")
        return None
    return (f"Review gate: {origin} HEAD tree {tree[:12]} has no CLEAN review receipt, so this exact code "
            "has not passed the review loop. Release picks pass automatically only when their changes match a "
            "commit on origin/main, so fetch first if this is one. Otherwise run the review on this snapshot. Only if the user explicitly "
            'approves skipping it, retry with REVIEW_GATE_SKIP="<their reason>" before the command.')


def shell_call(payload):
    """(command, cwd) from a PreToolUse payload. Each agent shapes it differently:
    Claude sends Bash {command}, Codex {command} or {cmd} as a string or argv, agy toolCall.args.CommandLine."""
    ti = (payload.get("toolCall") or {}).get("args") or payload.get("tool_input") or {}
    command = ti.get("CommandLine") or ti.get("command") or ti.get("cmd") or ""
    if isinstance(command, list):
        command = command[-1] if command[:1] in (["bash"], ["sh"], ["zsh"]) else shlex.join(command)
    return (command if isinstance(command, str) else ""), payload.get("cwd") or ti.get("workdir") or os.getcwd()


def verdict(payload, reason):
    """The deny (reason) or pass (None) answer in the calling agent's hook format, or None to print nothing."""
    if "toolCall" in payload:
        return {"decision": "deny", "reason": reason} if reason else None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}} if reason else None


def hook():
    payload = json.load(sys.stdin)
    name, ti = payload.get("tool_name", ""), payload.get("tool_input") or {}
    if name.endswith(("__delegate_task", "__t3_thread_send")):
        reason = dispatch_problem(ti.get("task") or ti.get("message") or "")
    else:
        command, cwd = shell_call(payload)
        reason = gate_reason(command, cwd) if command else None
    out = verdict(payload, reason)
    if out:
        print(json.dumps(out))


def gate_reason(command, cwd):
    reasons = [problem(c, s, command) for c, s in gated_operations(command, cwd)]
    reasons += [pytest_problem(c, s, t, command) for c, s, t in pytest_runs(command, cwd)]
    for brief in orca_briefs(command, cwd):
        reasons.append(dispatch_problem(brief) if brief is not None else
                       "Review gate: this orca command sends a brief the gate can't read (stdin "
                       "or a missing file). Write it to a file and pass --spec-file/--body-file <path>.")
    return next((r for r in reasons if r), None)


def split_diff(text):
    """{path: that file's diff}, in git's order."""
    files = {}
    for chunk in re.split(r"(?m)^(?=diff --git )", text):
        m = re.match(r"diff --git a/.*? b/(.*)", chunk)
        if m:
            files[m.group(1)] = chunk
    return files


def parse_decisions(text):
    """{D1: current text} (older tickets use F1); an entry marked SUPERSEDED loses to the one below it."""
    out, last = {}, None
    for line in text.splitlines():
        m = re.match(r"\W*([DF]\d+)\W*\s(.*)", line)
        if m:
            last = m.group(1)
            if "SUPERSEDED" in line and last in out:
                continue
            out[last] = m.group(2)
            if "SUPERSEDED" in line:
                last = None
        elif last and line.strip() and not line.startswith("#"):
            out[last] += " " + line.strip()
    return out


def guide(ticket):
    """Render the reviewer's guide: Codex's review-guide.json + the real diff -> review.html and pr.md."""
    cwd, folder = os.getcwd(), SCRATCH / ticket
    g = json.loads((folder / "review-guide.json").read_text())
    with tempfile.TemporaryDirectory() as d:  # same snapshot the receipt hashes, untracked files included
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(d) / "index")}
        git(cwd, "read-tree", "HEAD", env=env)
        git(cwd, "add", "-A", env=env)
        files = split_diff(git(cwd, "diff", "--cached", "-M", g["base"], env=env))
    log = folder / "decisions.md"
    logged = parse_decisions(log.read_text()) if log.exists() else {}
    used = {x for f in g.get("order", []) for x in f.get("decisions", [])}
    # ponytail: the guide's own list scopes the page; decisions.md only fills tagged ids it left out
    # (one decisions.md can hold several branches' decisions, so never dump all of it)
    decisions = g.get("decisions") or logged
    decisions = {**decisions, **{k: logged[k] for k in sorted(used - set(decisions)) if k in logged}}
    notes = {f["path"]: f for f in g.get("order", []) + g.get("skim", [])}
    skim = {f["path"] for f in g.get("skim", [])}
    paths = [p for p in notes if p in files and p not in skim] + [p for p in files if p not in notes] \
        + [p for p in notes if p in skim and p in files]
    data = {**g, "decisions": decisions, "files": [
        {**notes.get(p, {"why": "Not in the guide."}), "path": p, "diff": files[p], "skim": p in skim} for p in paths]}
    blob = json.dumps(data).replace("</", "<\\/")
    (folder / "review.html").write_text(GUIDE_HTML.replace("__DATA__", blob))
    tour = write_tour(cwd, ticket, data)
    pr = [f"## What changed\n\n{g['summary']}\n\n## Reading order\n"]
    pr += [f"{i}. `{f['path']}`: {f['why']}" for i, f in enumerate(g.get("order", []), 1)]
    if skim:
        pr.append("\nSkim: " + ", ".join(f"`{p}`" for p in skim))
    pr.append("\n## Design notes\n")
    pr += [f"- {t}" for k, t in decisions.items() if k in used or not used]
    pr.append("\n## Checks\n")
    pr += [f"- {c['cmd']}: {c['result']}" for c in g.get("checks", [])]
    if g.get("follow_ups"):
        pr.append("\n## Follow-ups\n")
        pr += [f"- {x}" for x in g["follow_ups"]]
    (folder / "pr.md").write_text("\n".join(pr) + "\n")
    # Lasting copy: /tmp is wiped, so keep what was required, checked and approved per reviewed snapshot.
    tree = working_tree(cwd)
    keep = ROOT / "clients" / owner(git(cwd, "remote", "get-url", "origin")) / "evidence" / ticket / f"{Path(cwd).name}-{tree[:12]}"
    keep.mkdir(parents=True, exist_ok=True)
    for f in [*folder.glob("*-review-ledger.md"), *(folder / n for n in
              ("decisions.md", "review-guide.json", "review.html", "pr.md", "outcomes.csv"))]:
        if f.exists(): shutil.copy2(f, keep)
    if (RECEIPTS / tree).exists(): shutil.copy2(RECEIPTS / tree, keep / "receipt.json")
    print(folder / "review.html", folder / "pr.md", keep, tour, sep="\n")
    # In Orca the Diff Tour plugin opens the tour as a tab in this checkout; elsewhere the page opens in the browser.
    if os.environ.get("ORCA_ENVIRONMENT") and shutil.which("orca"):
        subprocess.run(["orca", "file", "open", str(tour)], cwd=cwd, check=False)
    elif sys.platform == "darwin":
        subprocess.run(["open", str(folder / "review.html")], check=False)


TOUR_DIR = Path(".orca") / "difftour"


def write_tour(cwd, ticket, data):
    """Write the guide for the Diff Tour plugin into the checkout, hidden from git.

    Orca opens only files inside a worktree. The folder goes in .git/info/exclude, so `git add -A`
    (and with it the receipt's tree hash) never sees it. The reviewer's comments survive a re-run;
    the verdict does not, because it was for the old snapshot.
    """
    exclude = Path(cwd, git(cwd, "rev-parse", "--git-common-dir")) / "info" / "exclude"
    lines = exclude.read_text().splitlines() if exclude.exists() else []
    if f"{TOUR_DIR}/" not in lines:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("".join(f"{x}\n" for x in [*lines, f"{TOUR_DIR}/"]))
    path = Path(cwd) / TOUR_DIR / f"{ticket}.difftour.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**data, "comments": old.get("comments", []), "verdict": None}, indent=2) + "\n")
    return path


GUIDE_HTML = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Review guide</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/diff2html@3.4.48/bundles/css/diff2html.min.css">
<script src="https://cdn.jsdelivr.net/npm/diff2html@3.4.48/bundles/js/diff2html-ui.min.js"></script>
<style>
:root{--bg:#fafaf9;--panel:#fff;--ink:#1c1917;--dim:#78716c;--line:#e7e5e4;--accent:#2563eb;--warn:#b45309;--warnbg:#fef3c7;--ok:#15803d}
@media (prefers-color-scheme:dark){:root{--bg:#0c0a09;--panel:#1c1917;--ink:#e7e5e4;--dim:#a8a29e;--line:#292524;--accent:#60a5fa;--warn:#fbbf24;--warnbg:#3a2a05;--ok:#4ade80}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 system-ui,sans-serif}
header{padding:24px 16px 12px;max-width:1600px;margin:auto}h1{margin:0 0 4px;font-size:20px}
.dim{color:var(--dim)}.pills{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.pill{border:1px solid var(--line);border-radius:99px;padding:2px 10px;font-size:12px;background:var(--panel)}
.pill b{color:var(--ok)}.follow{margin-top:10px;padding:8px 12px;border-left:3px solid var(--warn);background:var(--warnbg)}
main{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:16px;padding:0 16px 40px;max-width:1600px;margin:auto}
@media (max-width:900px){main{grid-template-columns:minmax(0,1fr)}aside{order:-1}}
@media (min-width:901px){aside{position:sticky;top:12px;align-self:start;max-height:calc(100vh - 24px);overflow:auto}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px;margin-bottom:12px}
.card h2{font-size:13px;text-transform:uppercase;letter-spacing:.05em;margin:0 0 8px;color:var(--dim)}
.dec{padding:6px;border-radius:6px;margin-bottom:4px}.dec:target,.dec.hot{background:var(--warnbg)}
.unseen{font-size:11px;color:var(--warn);font-weight:600}
.badge{display:inline-block;font:600 11px ui-monospace,monospace;color:var(--accent);border:1px solid currentColor;border-radius:4px;padding:0 5px;text-decoration:none;margin-right:3px}
details.file{background:var(--panel);border:1px solid var(--line);border-radius:8px;margin-bottom:12px}
details.file>summary{cursor:pointer;padding:10px 12px;display:flex;flex-wrap:wrap;gap:6px 10px;align-items:baseline}
.num{font:600 12px ui-monospace,monospace;color:var(--dim)}.path{font:600 13px ui-monospace,monospace;word-break:break-all}
.why{flex-basis:100%;color:var(--dim)}.flagnote{margin:0 12px 8px;padding:6px 10px;border-left:3px solid var(--warn);background:var(--warnbg);font-size:13px}
.flagnote a,.dec a{color:var(--accent);font:600 12px ui-monospace,monospace}.diff{overflow:auto;border-top:1px solid var(--line)}
.decnote{margin:0 12px 8px;padding:6px 10px;border-left:3px solid var(--accent);font-size:13px}
.badge.on{background:var(--accent);color:var(--panel);border-color:var(--accent)}
tr.flag td{outline:2px solid var(--warn);outline-offset:-2px}tr.flag.fixed td{outline:1px dashed var(--ok)}
.flagnote.fixed{border-left-color:var(--ok);background:none}.done{font-size:11px;color:var(--ok);font-weight:600}
.sep{margin:20px 0 8px;color:var(--dim);font-size:12px;text-transform:uppercase;letter-spacing:.05em}
button{font:inherit;font-size:12px;border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:6px;padding:3px 10px;cursor:pointer}
</style></head><body>
<script type="application/json" id="data">__DATA__</script>
<header id="hd"></header><main><section id="files"></section><aside id="side"></aside></main>
<script>
const D=JSON.parse(document.getElementById('data').textContent);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const used=new Set(D.files.flatMap(f=>f.decisions||[]));
let layout=matchMedia('(max-width:900px)').matches?'line-by-line':'side-by-side';
document.title=D.ticket+' review';
hd.innerHTML=`<h1>${esc(D.ticket)} review guide</h1><div class="dim">${esc(D.summary)}</div>
<div class="pills"><span class="pill">base ${esc(D.base)}</span>${(D.checks||[]).map(c=>`<span class="pill">${esc(c.cmd)}: <b>${esc(c.result)}</b></span>`).join('')}
<button id="lay">Toggle side-by-side</button></div>
${(D.follow_ups||[]).map(x=>`<div class="follow">Follow-up: ${esc(x)}</div>`).join('')}`;
side.innerHTML=`<div class="card"><h2>Decisions</h2>${Object.entries(D.decisions).map(([k,t])=>`<div class="dec" id="${k}">
<span class="badge">${k}</span>${used.has(k)?'':'<span class="unseen">NOT IN ANY FILE NOTE</span>'}<div>${esc(t)}</div></div>`).join('')}</div>
<div class="card"><h2>Where review pushed back</h2>${(D.pushback||[]).map(p=>`<div class="dec"><a href="#f-${D.files.findIndex(f=>f.path===p.path)}">${esc(p.path.split('/').pop())}:${p.line}</a>
${p.fixed?'<span class="done">FIXED</span>':'<span class="unseen">OPEN</span>'}<div>${esc(p.what)}</div></div>`).join('')||'<span class="dim">None</span>'}</div>`;
function draw(){files.innerHTML='';let n=0,sep=false;D.files.forEach((f,i)=>{
 if(f.skim&&!sep){sep=true;files.insertAdjacentHTML('beforeend','<div class="sep">Skim</div>')}
 const flags=(D.pushback||[]).filter(p=>p.path===f.path);
 const el=document.createElement('details');el.className='file';el.id='f-'+i;el.open=!f.skim;
 el.innerHTML=`<summary><span class="num">${f.skim?'·':++n}</span><span class="path">${esc(f.path)}</span>
 ${(f.decisions||[]).map(k=>`<a class="badge" href="#${k}">${k}</a>`).join('')}<span class="why">${esc(f.why||'')}</span></summary>
 <div class="decnotes"></div>${flags.map(p=>`<div class="flagnote${p.fixed?' fixed':''}">${p.fixed?'Fixed':'Open'}, line ${p.line}: ${esc(p.what)}</div>`).join('')}<div class="diff"></div>`;
 files.append(el);
 const out=/^(new|deleted) file mode/m.test(f.diff)?'line-by-line':layout;
 new Diff2HtmlUI(el.querySelector('.diff'),f.diff,{drawFileList:false,outputFormat:out,matching:'lines',highlight:false,colorScheme:'auto'}).draw();
 const nums=el.querySelectorAll(out==='side-by-side'?'.d2h-file-side-diff:last-child .d2h-code-side-linenumber':'.line-num2');
 flags.forEach(p=>nums.forEach(c=>{if(c.textContent.trim()==p.line)c.closest('tr').classList.add('flag',...(p.fixed?['fixed']:[]))}));
});}
draw();
lay.onclick=()=>{layout=layout==='side-by-side'?'line-by-line':'side-by-side';draw()};
// Click a badge: show that decision under the file (works when the sidebar is off screen) and flash it in the sidebar.
document.addEventListener('click',e=>{const b=e.target.closest('summary .badge');if(!b)return;e.preventDefault();
 const k=b.textContent,box=b.closest('details').querySelector('.decnotes'),open=box.querySelector(`[data-k="${k}"]`);
 b.classList.toggle('on',!open);if(open)return open.remove();
 box.insertAdjacentHTML('beforeend',`<div class="decnote" data-k="${k}"><b>${k}</b> ${esc(D.decisions[k]||'Not in decisions.md')}</div>`);
 const d=document.getElementById(k);if(d){d.classList.add('hot');setTimeout(()=>d.classList.remove('hot'),1500)}});
</script></body></html>"""


def selftest():
    cases = {
        "git status": 0, "git push": 1, "git push --dry-run": 0, "git push origin --delete x": 0,
        "git -C /r push origin b": 1, "git -c a=b push": 1, "gh pr create --fill": 1, "gh pr view": 0,
        "git commit -m 'then git push; done' && git push": 1, 'echo "git push"': 0,
        "cd /r && git push": 1, "git add . && git commit -m x; git push && gh pr create": 2,
        'REVIEW_GATE_SKIP="ok by user" git push': 1,
    }
    for command, count in cases.items():
        assert len(gated_operations(command, "/w")) == count, command
    assert gated_operations("cd /r && git push", "/w") == [("/r", "")]
    assert gated_operations('REVIEW_GATE_SKIP="ok by user" git push', "/w") == [("/w", "ok by user")]
    full = {"pytest": 1, "pytest -q -n 4": 1, "python -m pytest tests/unit": 1, "uv run pytest -x tests": 1,
            "cd /r && .venv/bin/python3 -I -m pytest -k slow": 1, "pytest tests/unit/test_a.py": 0,
            "pytest tests/unit/api": 0, "pytest 'tests/x.py::test_y' -q": 0, "pytest -k tests/unit/a.py": 1,
            "pytest --version && pytest -m smoke tests/unit/svc": 0,
            "pytest --version; pytest": 1, "echo pytest": 0, "checks.py run": 0}
    for command, count in full.items():
        assert len(pytest_runs(command, "/w")) == count, command
    assert pytest_runs("cd /r && PYTEST_GATE_SKIP=asked pytest", "/w") == [("/r", "asked", [])]
    for url in ("git@github.com:Org/Repo.git", "https://github.com/Org/Repo", "https://x@github.com/Org/Repo.git/",
                "ssh://git@github.com/Org/Repo.git"):
        assert origin_key(url) == "github.com/org/repo" and owner(url) == "org", url
    global CONFIG, SCRATCH
    CONFIG, saved = {"ignore_origins": ["github.com/me/*"], "ignore_paths": ["~/scratch/*"]}, CONFIG
    assert gated("/w", "git@github.com:Client/app.git")
    assert not gated("/w", "git@github.com:me/dotfiles.git")
    assert not gated(os.path.expanduser("~/scratch/x"), "git@github.com:Client/app.git")
    CONFIG["gate_origins"] = ["github.com/client/*"]
    assert gated("/w/app", "git@github.com:Client/app.git") and not gated("/w/x", "git@github.com:Other/x.git")
    agy = {"toolCall": {"name": "run_command", "args": {"CommandLine": "git push"}}, "cwd": "/w"}
    assert shell_call(agy) == ("git push", "/w")
    assert shell_call({"tool_input": {"cmd": ["bash", "-lc", "ls"]}, "cwd": "/w"}) == ("ls", "/w")
    assert verdict(agy, "no") == {"decision": "deny", "reason": "no"} and verdict(agy, None) is None
    assert verdict({}, None) is None and verdict({}, "no")["hookSpecificOutput"]["permissionDecision"] == "deny"
    del CONFIG["gate_origins"]
    CONFIG = saved
    assert TICKET_DIR.match("ABC-2233") and TICKET_DIR.match("AB2-7") and not TICKET_DIR.match("UTF-8x")
    assert dispatch_problem("fix F3 from round 2") is None
    tmp = Path(tempfile.mkdtemp())
    (tmp / "brief.md").write_text("Run $review-loop round 2\n")
    (tmp / "fix.md").write_text("fix F3 from round 2\n")
    assert orca_briefs("orca orchestration worker-start --spec 'Run review-loop' --agent codex", "/w") == ["Run review-loop"]
    assert orca_briefs(f"cd {tmp} && orca orchestration worker-start --spec-file brief.md --agent codex", "/w") == ["Run $review-loop round 2\n"]
    assert orca_briefs(f"orca orchestration send --to dispatch:x --subject s --body-file={tmp}/fix.md", "/w") == ["fix F3 from round 2\n"]
    assert orca_briefs("orca orchestration worker-start --spec-file - --agent codex", "/w") == [None]
    assert orca_briefs(f"orca orchestration send --body-file {tmp}/missing.md", "/w") == [None]
    assert orca_briefs("orca orchestration worker-list --json", "/w") == []
    assert orca_briefs("orca worktree create --name r --agent codex --prompt 'Run review-loop'", "/w") == ["Run review-loop"]
    assert orca_briefs("echo orca orchestration send --body x", "/w") == []
    assert "Checkout:" in dispatch_problem(orca_briefs(f"orca orchestration worker-start --spec-file {tmp}/brief.md", "/w")[0])
    assert "Checkout:" in dispatch_problem("Run $review-loop round 3 for ABC-1")
    global ROOT, RECEIPTS
    ROOT, real = Path(tempfile.mkdtemp()), ROOT  # keep the override line out of the real log
    RECEIPTS, real_receipts = ROOT / "receipts", RECEIPTS
    RECEIPTS.mkdir()
    (RECEIPTS / "t1").write_text(json.dumps({"repo": "git@github.com:Client/app.git"}))
    assert has_receipt("t1", "git@github.com:Client/app.git") and has_receipt("t1", "https://github.com/Client/app")
    assert not has_receipt("t1", "git@github.com:Client/fork.git") and not has_receipt("t2", "x")
    RECEIPTS = real_receipts
    assert dispatch_problem("Run review-loop\nGate skip: user said so") is None
    assert "doesn't say why" in dispatch_problem("Run review-loop\nGate skip: 1")
    for weak in ("1", "ok", "yes go"):
        assert weak_reason(weak, "X"), weak
    for fine in ("dev real run before final review", "user approved: annotation-only mypy fix",
                 "identical patch, standing rule D63", "standing rule approved 2026-11-24"):
        assert weak_reason(fine, "X") is None, fine
    assert "standing rule" in weak_reason("identical patch cherry-picked onto main (standing rule)", "X")
    # archive: files by the recorded origin, else where the ticket was archived before, else unsorted.
    SCRATCH, scratch = ROOT / "tmp", SCRATCH
    for name, origin in (("AB-1", "git@github.com:ClientA/x.git"), ("AB-2", None), ("AB-3", None), ("notes", None)):
        (SCRATCH / name).mkdir(parents=True)
        (SCRATCH / name / "outcomes.csv").write_text(f"2026-11-22,{name},x,1\n")
        if origin:
            (SCRATCH / name / "x.origin").write_text(origin + "\n")
    (ROOT / "clients" / "clientb" / "tickets" / "AB-2").mkdir(parents=True)
    archive()
    got = sorted(str(p.relative_to(ROOT)) for p in ROOT.glob("clients/*/tickets/*"))
    assert got == ["clients/clienta/tickets/AB-1", "clients/clientb/tickets/AB-2", "clients/unsorted/tickets/AB-3"], got
    assert (ROOT / "clients" / "clientb" / "outcomes.csv").read_text().count("\n") == 2
    assert (ROOT / "outcomes.csv").read_text().count("\n") == 4
    (SCRATCH / "AB-3" / "x.origin").write_text("git@github.com:ClientA/x.git\n")
    archive()
    assert not (ROOT / "clients" / "unsorted" / "tickets" / "AB-3").exists()
    assert (ROOT / "outcomes.csv").read_text().count("\n") == 4  # moved, not counted twice
    SCRATCH, ROOT = scratch, real
    d = "diff --git a/x b/x\n+1\ndiff --git a/y b/y\n+2\n"
    assert list(split_diff(d)) == ["x", "y"] and split_diff(d)["y"].endswith("+2\n")
    log = "# t\nF1. old\nF2. SUPERSEDED: was A\nF2. now B\n  because C\n"
    assert parse_decisions(log) == {"F1": "old", "F2": "now B because C"}
    assert parse_decisions("D1. new style") == {"D1": "new style"}
    t = "abcdef1234567890"
    ok = "## Round 1, d: full\nF1\n## Round 2, d: delta\nfixed\n## Round 3, d: full\nsnapshot abcdef123456\n"
    assert ledger_problem(ok, t) is None
    assert "not labelled" in ledger_problem("## Round 1\nsnapshot abcdef123456\n", t)
    assert "last round" in ledger_problem("## Round 1: full\n## Round 2: delta abcdef123456\n", t)
    assert "snapshot" in ledger_problem("## Round 1: full\nsnapshot 000\n", t)
    polish_selftest()
    tour_selftest()
    print("ok")


def tour_selftest():
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / "app"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
        (repo / "a.py").write_text("x = 1\n")
        before = working_tree(repo)
        path = write_tour(repo, "T-1", {"summary": "s"})
        assert working_tree(repo) == before  # the receipt's hash ignores the tour
        path.write_text(json.dumps({"comments": [{"id": "c1", "text": "fix"}], "verdict": "ship"}))
        write_tour(repo, "T-1", {"summary": "s2"})
        got = json.loads(path.read_text())
        assert got["summary"] == "s2" and got["comments"][0]["id"] == "c1" and got["verdict"] is None
        assert (repo / ".git/info/exclude").read_text().count(".orca/difftour/") == 1


def polish_selftest():
    global RECEIPTS
    real, origin = RECEIPTS, "git@github.com:Client/app.git"
    with tempfile.TemporaryDirectory() as d:
        repo, RECEIPTS = Path(d) / "app", Path(d) / "receipts"
        RECEIPTS.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
        (repo / "a.py").write_text("x = 1\n")
        clean = working_tree(repo)
        (RECEIPTS / clean).write_text(json.dumps({"repo": origin}))
        (repo / "a.py").write_text("x = 2  # nit\n")
        tree = working_tree(repo)
        checks = Path(d) / "checks.json"
        checks.write_text(json.dumps({"tree": tree, "ok": True}))
        ledger = f"## Round 3, d: full\nsnapshot {clean[:12]}\nPolish: {clean} -> {tree}\n"
        assert polish_problem(repo, ledger, tree, origin, checks) is None
        assert "no CLEAN receipt" in polish_problem(repo, ledger.replace(clean, "0" * 40), tree, origin, checks)
        assert "another repository" in polish_problem(repo, ledger, tree, "git@github.com:Client/fork.git", checks)
        assert "no `Polish" in polish_problem(repo, ledger + "## Round 4, d: delta\n", tree, origin, checks)
        checks.write_text(json.dumps({"tree": tree, "ok": False}))
        assert "checks.py" in polish_problem(repo, ledger, tree, origin, checks)
        checks.write_text(json.dumps({"tree": tree, "ok": True}))
        (RECEIPTS / clean).write_text(json.dumps({"repo": origin, "polish_of": "f" * 40}))
        assert "one polish" in polish_problem(repo, ledger, tree, origin, checks)
        (RECEIPTS / clean).write_text(json.dumps({"repo": origin}))
        (repo / "a.py").write_text("".join(f"x{i} = {i}\n" for i in range(POLISH_CAP)))
        big = working_tree(repo)
        assert "cap" in polish_problem(repo, ledger.replace(tree, big), big, origin, checks)
    RECEIPTS = real


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        hook()
    elif args[0] == "archive":
        archive()
    elif args[0] == "test":
        selftest()
    elif args[:2] == ["receipt", "--ticket"] and len(args) == 3:
        receipt(args[2])
    elif args[:2] == ["guide", "--ticket"] and len(args) == 3:
        guide(args[2])
    else:
        sys.exit(__doc__)
