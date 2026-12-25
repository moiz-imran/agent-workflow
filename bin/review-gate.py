#!/usr/bin/env python3
"""Workflow gates, run as a PreToolUse hook (JSON on stdin) in Claude Code, Codex and Antigravity (agy).

Repos are gated by gates.toml (next to this script): those matching gate_origins, minus any it ignores.
No arguments: the hook. It blocks
  - a push or PR creation unless the exact code has a CLEAN review receipt. Code that already passed
    review passes too, and is logged as `auto:` in gate-overrides.log: a commit whose change on
    the origin's default branch (origin/HEAD, else origin/main) matches a receipt's (a rebase or
    a port), an ancestor of a branch tip with a receipt, or a trivial post-CLEAN delta (Python
    formatting, comments, imports, and undecorated return or local annotations, JS/TS whitespace
    and comments, comment-only edits in other supported files, or up to 15 test/doc lines)
    with passing checks.py and zero integrity flags;
  - a full pytest run (no test file named): checks.py runs the tests that
    touch the change and CI runs the rest. PYTEST_GATE_SKIP="<user's reason>" overrides;
  - a review brief (delegate_task, t3_thread_send, an `orca` command's --spec/--body/--prompt
    text or file, or a `t3 thread start|send` message, naming a review_skills entry) unless
    `ticket.py ready` passes for every `Checkout:` line. The brief needs `Ticket: <ticket>`,
    one `Checkout: <path>` per repo, and `Final: yes` for the final review. A
    `Gate skip: <user's reason>` line overrides.
receipt --ticket T [--scope ticket|slice|integration]: record the current working tree as CLEAN.
         Slice receipts authorize local slice advancement only, never git push or PR creation.
archive: copy ticket scratch folders to ~/.ratified/clients/<origin owner>/tickets/ and
         rebuild each client's outcomes.csv and the combined ~/.ratified/outcomes.csv.
guide --ticket T: render /tmp/T/review-guide.json + the diff into review.html and pr.md.
test: run the parser self-check.

shortcut: follows `cd` and `git -C`; a push or pytest hidden in a script, subshell, `env`/`timeout`
wrapper or make target is not seen. The brief lines are trusted: leaving out `Final: yes` runs the
non-final check.
"""
import csv
import hashlib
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
ROOT = Path.home() / ".ratified"
SCRATCH = Path("/tmp").resolve()
RECEIPTS = SCRATCH / "agent-review-receipts"
sys.path.insert(0, str(HERE))
from checks import default_branch, load_toml

CONFIG = load_toml(HERE / "gates.toml")
TICKET_DIR = re.compile(CONFIG.get("ticket", r"^[A-Z][A-Z0-9]+-\d+$"))
EVAL_MARK = ".eval-trial"  # eval/run.py puts this in its trials' scratch folders: they are not real tickets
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


PUSH_VALUE_FLAGS = {"--repo", "-o", "--push-option", "--receive-pack", "--exec", "--signed"}


def push_refs(rest):
    """Source refs targeted by `git push <rest>`, defaulting to ('HEAD',)."""
    pos, i = [], 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            pos.extend(rest[i + 1:])
            break
        if tok in PUSH_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        pos.append(tok)
        i += 1
    if len(pos) <= 1:
        return ("HEAD",)
    refs = []
    for spec in pos[1:]:
        src = spec.lstrip("+").partition(":")[0]
        if src:  # empty src (e.g. `:branch`) is a remote delete, not pushing local code
            refs.append(src)
    return tuple(refs) if refs else ("HEAD",)


def gated_operations(command, cwd):
    """Return (cwd, skip_reason, refs) for each push or PR creation in a shell command."""
    found = []
    for where, argv, env in commands(command, cwd):
        skip = env.get("REVIEW_GATE_SKIP", "")
        if argv[0] == "gh" and argv[1:3] == ["pr", "create"]:
            found.append((where, skip, ("HEAD",)))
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
                found.append((here, skip, push_refs(rest)))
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
            f"Run the tests that touch the change with `python3 -I ~/.ratified/bin/checks.py run --repo {top} "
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


# `t3 thread start [flags] <project> <message>` and `t3 thread send [flags] <thread> <message>`.
T3_VALUE_FLAGS = {"--base-dir", "--title", "--provider", "--model", "--option", "--worktree", "--branch",
                  "--log-level", "--completions"}


def t3_calls(command, cwd):
    """Yield (cwd, subcommand, {flag: [values]}, positionals, stdin file) per `t3 thread start|send`.

    The stdin file is None without a `<` redirect and "" for a heredoc, which the gate can't read."""
    for c, argv, _ in commands(command, cwd):
        if os.path.basename(argv[0]) != "t3" or argv[1:2] != ["thread"] or argv[2:3] not in (["start"], ["send"]):
            continue
        flags, pos, src, i, args = {}, [], None, 0, argv[3:]
        while i < len(args):
            a = args[i]
            if a.startswith("<<"):
                src = ""
            elif a.startswith("<"):
                src = a[1:] or (args[i + 1] if i + 1 < len(args) else "")
                i += 0 if a[1:] else 1
            elif a.startswith("-") and a != "-":
                flag, eq, value = a.partition("=")
                if flag in T3_VALUE_FLAGS and not eq:
                    value, i = (args[i + 1] if i + 1 < len(args) else ""), i + 1
                flags.setdefault(flag, []).append(value)
            else:
                pos.append(a)
            i += 1
        yield c, argv[2], flags, pos, src


def t3_briefs(command, cwd):
    """Messages a `t3 thread start|send` command sends to an agent; None marks one the gate can't read.

    `-` reads stdin, so only a `< file` redirect is readable. A pipe or heredoc is not."""
    out = []
    for c, _, _, pos, src in t3_calls(command, cwd):
        if len(pos) < 2:
            continue
        if pos[1] != "-":
            out.append(pos[1])
            continue
        try:
            out.append(Path(c, os.path.expanduser(src)).read_text() if src else None)
        except OSError:
            out.append(None)
    return out


def t3_role_problem(command, cwd, roles=None, providers=None):
    """Workflow Guard's roles.toml policy for `t3 thread start`: the model, effort and no Codex fast mode.

    A start with no --provider, or one whose agent has no role, is left alone, as the guard does.
    shortcut: the gate can only deny, so a missing model or effort is denied, not added."""
    for _, sub, flags, _, _ in t3_calls(command, cwd):
        if sub != "start" or not flags.get("--provider"):
            continue
        roles = _parse_roles() if roles is None else roles
        if providers is None:
            manifest = HERE.parent / "adapters" / "t3" / "host.toml"
            host = tomllib.loads(manifest.read_text()) if manifest.exists() else {}
            local = load_toml(HERE / "roles.toml").get("host") or {}
            providers = {**host.get("providers", {}), **local.get("providers", {})}
        provider = flags["--provider"][-1]
        agent = next((a for a, p in providers.items() if p == provider), provider)
        mine = [r for r in roles.values() if r["agent"] == agent]
        if not mine:
            continue
        models = list(dict.fromkeys(r["model"] for r in mine))
        m = (flags.get("--model") or [""])[-1]
        if not m:
            return f"Workflow guard: name the {agent} model with --model {' or '.join(models)}."
        if m not in models:
            return f"Workflow guard: {agent} model {m} has no role in roles.toml; use {' or '.join(models)}."
        opts = dict(o.partition("=")[::2] for o in flags.get("--option", []))
        if agent == "codex" and opts.get("fastMode", "").lower() == "true":
            return "Workflow guard: Codex fast mode is off-policy."
        use = [r for r in mine if r["model"] == m]
        allowed = list(dict.fromkeys(e for r in use for e in [r.get("effort") or "", *r.get("efforts", [])] if e))
        e = opts.get("effort")
        if allowed and not e:
            return f"Workflow guard: add --option effort={use[0].get('effort') or allowed[0]} for {m}."
        if allowed and e not in allowed:
            return f"Workflow guard: {agent} effort {e} isn't allowed for {m}; use {' or '.join(allowed)}."
    return None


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

    shortcut: last 500 commits on the default branch; older picks need a review or a skip.
    """
    def patches(*args):
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                              errors="replace", check=True).stdout
    main = default_branch(cwd)
    new = git(cwd, "rev-list", "HEAD", "--not", main, "--glob=refs/remotes/origin/release/*").split()
    if not new:
        return False
    on_main = {changed_lines(p) for p in patches("log", "-p", "-U0", "--no-color", "--format=%x01", "-n", "500",
                                                 main).split("\x01")}
    return all(changed_lines(patches("show", "--format=", "-U0", "--no-color", c)) in on_main for c in new)


def patch_key(cwd, commit, tree):
    """Hash of the change tree makes on top of the default branch, without context lines or line numbers, or None if empty.

    shortcut: the same patch on a moved main can still conflict in meaning with main's new code."""
    base = git(cwd, "merge-base", commit, default_branch(cwd))
    text = subprocess.run(["git", "-C", str(cwd), "diff", "-U0", "--no-color", base, tree], capture_output=True,
                          text=True, errors="replace", check=True).stdout
    lines = changed_lines(text)
    return hashlib.sha256(lines.encode()).hexdigest() if lines else None


def already_reviewed(cwd, ref, origin):
    """Why ref, which has no receipt of its own, is code that already passed review, or None."""
    recs = {}
    for p in RECEIPTS.iterdir() if RECEIPTS.is_dir() else []:
        try:
            r = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if r.get("scope") != "slice" and origin_key(r.get("repo") or "") == origin_key(origin):
            recs[p.name] = r
    if not recs:
        return None
    commit = git(cwd, "rev-parse", f"{ref}^{{commit}}")
    try:
        key = patch_key(cwd, commit, commit)
    except subprocess.CalledProcessError:
        key = None
    for tree, r in recs.items():
        if key and r.get("patch") == key:
            return f"same change as reviewed tree {tree[:12]}"
    for line in git(cwd, "for-each-ref", "--format=%(objectname) %(tree)", "refs/heads", "refs/remotes").splitlines():
        tip, tree = line.split()
        if tree in recs and tip != commit and subprocess.run(
                ["git", "-C", str(cwd), "merge-base", "--is-ancestor", commit, tip], check=False).returncode == 0:
            return f"ancestor of reviewed tree {tree[:12]}"
    cur_tree = git(cwd, "rev-parse", f"{ref}^{{tree}}")
    repo = origin_key(origin).rsplit("/", 1)[-1]
    import ticket as TK
    for tree, r in sorted(recs.items(), key=lambda kv: kv[1].get("at") or "", reverse=True):
        t = r.get("ticket")
        if not t:
            continue
        folder = SCRATCH / t
        ledger = folder / f"{repo}-review-ledger.md"
        if ledger.exists() and TK.open_findings(ledger.read_text()):
            continue
        if (outcomes_clean_problem(folder, repo, tree) is None and TK.receipt_state(folder, repo, cur_tree) is None
                and (why := TK.trivial_delta(cwd, tree, cur_tree))):
            return f"trivial delta ({why}) from reviewed tree {tree[:12]}"
    return None


def on_release(cwd):
    """True when HEAD is built on a release branch's own commits: a release pick, or a branch stacked on one."""
    main = default_branch(cwd)
    for ref in git(cwd, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/release/").split():
        base = subprocess.run(["git", "-C", str(cwd), "merge-base", "HEAD", ref],
                              check=False, capture_output=True, text=True)
        if base.returncode == 0 and subprocess.run(["git", "-C", str(cwd), "merge-base", "--is-ancestor",
                                                    base.stdout.strip(), main], check=False).returncode == 1:
            return True
    return False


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
        if folder.is_dir() and TICKET_DIR.match(folder.name) and not (folder / EVAL_MARK).exists():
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


def outcomes_clean_problem(folder, repo, tree):
    """Why outcomes.csv does not establish CLEAN for repo on tree, or None."""
    f = folder / "outcomes.csv"
    if not f.exists():
        return f"no outcomes.csv at {f}"
    with open(f) as fh:
        rows = [r for r in csv.reader(fh) if len(r) > 10 and r[3] != "human" and r[2].lower() == repo.lower()]
    if not rows:
        return f"outcomes.csv has no review round for {repo}"
    last = rows[-1]
    if last[10] != "CLEAN":
        return f"latest outcomes.csv round ({last[3]}) for {repo} has status {last[10]!r}, not CLEAN"
    snap = last[4].strip()
    if len(snap) < 12 or not (tree.startswith(snap) or snap.startswith(tree[:12])):
        return f"latest CLEAN outcomes row records snapshot {snap or '(empty)'}, not {tree[:12]}"
    for idx, label in ((5, "blocking"), (6, "should_fix")):
        val = last[idx].strip()
        if val and val != "0":
            return f"latest CLEAN outcomes row still reports {val} {label} finding(s)"
    return None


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


POLISH = re.compile(r"^Polish: ([0-9a-f]{40}) -> ([0-9a-f]{40})\s*$", re.MULTILINE)


def has_receipt(tree, origin):
    """A publication-eligible CLEAN receipt for this tree, written in the same repository.

    Slice-scoped receipts authorize local slice advancement only, never git push or PR creation."""
    try:
        r = json.loads((RECEIPTS / tree).read_text())
        return r.get("scope") != "slice" and origin_key(r.get("repo") or "") == origin_key(origin)  # ssh and https URLs match
    except (OSError, ValueError):
        return False


def receipt(ticket, scope="ticket"):
    if scope not in ("ticket", "slice", "integration"):
        sys.exit(f"No receipt: invalid scope {scope!r} (expected ticket, slice or integration).")
    tree = working_tree(os.getcwd())
    # Origin name, not the checkout folder: worktrees get their own folder names.
    repo = Path(git(os.getcwd(), "remote", "get-url", "origin")).name.removesuffix(".git")
    folder = SCRATCH / ticket
    ledger = folder / f"{repo}-review-ledger.md"
    others = sorted(folder.glob("*-review-ledger.md"))
    if not ledger.exists() and len(others) == 1:
        ledger = others[0]  # shortcut: checkout folder name may differ from the ledger's repo name
    text = ledger.read_text() if ledger.exists() else ""
    why = ledger_problem(text, tree) if ledger.exists() else f"no ledger at {ledger}"
    if not why:
        why = outcomes_clean_problem(folder, repo, tree)
    if not why:
        sys.path.insert(0, str(HERE))
        import ticket as TK
        opened = TK.open_findings(text)
        if opened:
            why = "ledger still has open required findings: " + ", ".join(f"{f} ({s})" for f, s in opened)
    if why and POLISH.search(text):
        sys.exit("No receipt: post-CLEAN polish does not carry over CLEAN receipts; run a full review on the polished snapshot.")
    if why:
        sys.exit(f"No receipt: {why}. Label every round full or delta and end with a CLEAN full review of this tree.")
    origin = git(os.getcwd(), "remote", "get-url", "origin")
    try:  # lets a rebase or a port of this exact change pass the push gate later
        patch = patch_key(os.getcwd(), "HEAD", tree)
    except subprocess.CalledProcessError:  # no default branch on the origin
        patch = None
    RECEIPTS.mkdir(exist_ok=True)
    (RECEIPTS / tree).write_text(json.dumps({
        "ticket": ticket, "repo": origin, "scope": scope, "patch": patch, "at": time.strftime("%FT%TZ", time.gmtime())}))
    print(tree)


def problem(cwd, skip, command, refs=("HEAD",)):
    """Reason to block, or None."""
    try:
        top = git(cwd, "rev-parse", "--show-toplevel")
        origin = git(cwd, "remote", "get-url", "origin")
        trees = [(ref, git(cwd, "rev-parse", f"{ref}^{{tree}}")) for ref in refs]
    except (subprocess.CalledProcessError, OSError):
        return None
    if not gated(top, origin):
        return None
    try:
        archive()
    except OSError:
        pass
    missing = [(ref, tree) for ref, tree in trees if not has_receipt(tree, origin)]
    if not missing:
        return None
    auto = []
    for ref, tree in missing:
        try:
            why = already_reviewed(cwd, ref, origin)
        except subprocess.CalledProcessError:
            why = None
        auto.append((tree, why))
    if all(why for _, why in auto):
        with open(ROOT / "gate-overrides.log", "a") as log:
            log.writelines(f"{time.strftime('%FT%TZ', time.gmtime())}\t{origin}\t{tree}\tauto: {why}\t{command}\n"
                           for tree, why in auto)
        return None
    try:
        if refs == ("HEAD",) and is_release_pick(cwd):
            return None
        if refs == ("HEAD",) and any(fnmatch(origin_key(origin), p.lower()) for p in CONFIG.get("unreviewed_release_picks", [])) \
                and on_release(cwd):
            return None
    except subprocess.CalledProcessError:
        pass
    if skip:
        if weak := weak_reason(skip, "REVIEW_GATE_SKIP"):
            return weak
        with open(ROOT / "gate-overrides.log", "a") as log:
            log.writelines(f"{time.strftime('%FT%TZ', time.gmtime())}\t{origin}\t{tree}\t{skip}\t{command}\n"
                           for _ref, tree in missing)
        return None
    ref, tree = missing[0]
    return (f"Review gate: {origin} {ref} tree {tree[:12]} has no CLEAN review receipt, so this exact code "
            "has not passed the review loop. Release picks pass automatically only when their changes match a "
            "commit on the default branch, or (repos under `unreviewed_release_picks` in gates.toml) when HEAD is built on an origin release/* branch, so fetch first if this is one. Otherwise run the review on this snapshot. Only if the user explicitly "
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
    reasons = [problem(c, s, command, refs) for c, s, refs in gated_operations(command, cwd)]
    reasons += [pytest_problem(c, s, t, command) for c, s, t in pytest_runs(command, cwd)]
    for brief in orca_briefs(command, cwd):
        reasons.append(dispatch_problem(brief) if brief is not None else
                       "Review gate: this orca command sends a brief the gate can't read (stdin "
                       "or a missing file). Write it to a file and pass --spec-file/--body-file <path>.")
    reasons.append(t3_role_problem(command, cwd))
    for brief in t3_briefs(command, cwd):
        reasons.append(dispatch_problem(brief) if brief is not None else
                       "Review gate: this t3 command sends a message the gate can't read (a pipe, heredoc "
                       "or missing file). Write it to a file and pass `- < <path>`.")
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


def _parse_roles(roles_path=None):
    data = load_toml(roles_path or (HERE / "roles.toml"))
    return {k: v for k, v in data.items() if isinstance(v, dict) and "agent" in v and "model" in v}


def _parse_outcomes(csv_path, repo_name=None):
    if not csv_path.exists():
        return []
    rows = []
    with csv_path.open() as f:
        for r in csv.reader(f):
            if not r or r[0] == "date" or len(r) < 11:
                continue
            row = {
                "date": r[0], "ticket": r[1], "repo": r[2], "round": r[3],
                "snapshot": r[4].split()[0] if r[4] else "",
                "blocking": int(r[5]) if r[5].isdigit() else 0,
                "should_fix": int(r[6]) if r[6].isdigit() else 0,
                "status": r[10], "workflow": r[14] if len(r) > 14 else "",
            }
            if repo_name and row["repo"].lower() != repo_name.lower():
                continue
            rows.append(row)
    return rows


def guide(ticket):
    """Render the reviewer's guide: review-guide.json + the real diff -> review.html and pr.md."""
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
    # shortcut: the guide's own list scopes the page; decisions.md only fills tagged ids it left out
    # (one decisions.md can hold several branches' decisions, so never dump all of it)
    decisions = g.get("decisions") or logged
    decisions = {**decisions, **{k: logged[k] for k in sorted(used - set(decisions)) if k in logged}}
    notes = {f["path"]: f for f in g.get("order", []) + g.get("skim", [])}
    skim = {f["path"] for f in g.get("skim", [])}
    paths = [p for p in notes if p in files and p not in skim] + [p for p in files if p not in notes] \
        + [p for p in notes if p in skim and p in files]
    tree = working_tree(cwd)
    origin_url = git(cwd, "remote", "get-url", "origin")
    repo_name = origin_url.rstrip("/").split("/")[-1].removesuffix(".git") if origin_url else Path(cwd).name
    receipt_file = RECEIPTS / tree
    receipt_data = json.loads(receipt_file.read_text()) if receipt_file.exists() else {}
    outcomes_path = folder / "outcomes.csv"
    rounds = _parse_outcomes(outcomes_path, repo_name) or _parse_outcomes(outcomes_path)
    data = {
        **g, "decisions": decisions, "repo": repo_name, "tree": tree,
        "receipt": receipt_data, "rounds": rounds, "roles": _parse_roles(),
        "files": [{**notes.get(p, {"why": "Not in the guide."}), "path": p, "diff": files[p], "skim": p in skim} for p in paths],
    }
    blob = json.dumps(data).replace("</", "<\\/")
    title = f"{g.get('ticket', ticket)} — Review Guide"
    (folder / "review.html").write_text(GUIDE_HTML.replace("__TITLE__", title).replace("__DATA__", blob))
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
    keep = ROOT / "clients" / owner(origin_url) / "evidence" / ticket / f"{Path(cwd).name}-{tree[:12]}"
    keep.mkdir(parents=True, exist_ok=True)
    for f in [*folder.glob("*-review-ledger.md"), *(folder / n for n in
              ("decisions.md", "review-guide.json", "review.html", "pr.md", "outcomes.csv"))]:
        if f.exists(): shutil.copy2(f, keep)
    if receipt_file.exists(): shutil.copy2(receipt_file, keep / "receipt.json")
    print(folder / "review.html", folder / "pr.md", keep, tour, sep="\n")
    if sys.platform == "darwin":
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


GUIDE_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/diff2html@3.4.48/bundles/css/diff2html.min.css">
<script src="https://cdn.jsdelivr.net/npm/diff2html@3.4.48/bundles/js/diff2html-ui.min.js"></script>
<style>
  *, *::before, *::after { box-sizing: border-box; }
  :root {
    --top: 52px;
    --mono: ui-monospace, "SF Mono", SFMono-Regular, Menlo, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", system-ui, sans-serif;
  }
  html[data-theme="dark"] {
    color-scheme: dark;
    --bg: #0b0c10;
    --surface: #111318;
    --surface-2: #171a21;
    --surface-hover: #1d212b;
    --ink: #ededf0;
    --ink-2: #9ca3af;
    --ink-3: #646b78;
    --line: rgba(255, 255, 255, 0.08);
    --line-2: rgba(255, 255, 255, 0.16);
    --trace: #34d399;
    --trace-ring: rgba(52, 211, 153, 0.32);
    --trace-bg: rgba(16, 185, 129, 0.12);
    --edge: rgba(255, 255, 255, 0.08);
    --edge-hi: #34d399;
    --ok: #34d399;
    --ok-bg: rgba(16, 185, 129, 0.13);
    --warn: #fbbf24;
    --warn-bg: rgba(245, 158, 11, 0.14);
    --err: #f87171;
    --err-bg: rgba(239, 68, 68, 0.14);
    --purple: #94a3b8;
    --purple-bg: rgba(148, 163, 184, 0.14);
    --shadow: 0 18px 48px rgba(0, 0, 0, 0.58), 0 0 0 1px rgba(255, 255, 255, 0.09);
    --chev: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12' fill='none'%3E%3Cpath d='M3 4.5L6 7.5L9 4.5' stroke='%239ca3af' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  }
  html[data-theme="light"] {
    color-scheme: light;
    --bg: #f6f7f9;
    --surface: #ffffff;
    --surface-2: #f1f3f6;
    --surface-hover: #e9ecf1;
    --ink: #111318;
    --ink-2: #525866;
    --ink-3: #868e9c;
    --line: rgba(17, 19, 24, 0.09);
    --line-2: rgba(17, 19, 24, 0.17);
    --trace: #059669;
    --trace-ring: rgba(5, 150, 105, 0.24);
    --trace-bg: rgba(5, 150, 105, 0.08);
    --edge: rgba(17, 19, 24, 0.10);
    --edge-hi: #059669;
    --ok: #059669;
    --ok-bg: rgba(5, 150, 105, 0.10);
    --warn: #b45309;
    --warn-bg: rgba(217, 119, 6, 0.12);
    --err: #dc2626;
    --err-bg: rgba(220, 38, 38, 0.10);
    --purple: #475569;
    --purple-bg: rgba(71, 85, 105, 0.10);
    --shadow: 0 14px 36px rgba(15, 23, 42, 0.12), 0 0 0 1px rgba(17, 19, 24, 0.08);
    --chev: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12' fill='none'%3E%3Cpath d='M3 4.5L6 7.5L9 4.5' stroke='%23525866' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E");
  }

  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    overflow: hidden;
    background: var(--bg);
    color: var(--ink);
    font: 13.5px/1.5 var(--sans);
    -webkit-font-smoothing: antialiased;
    font-variant-numeric: tabular-nums;
  }
  button { font: inherit; color: inherit; background: none; border: 0; padding: 0; cursor: pointer; }
  button:focus-visible, select:focus-visible { outline: 2px solid var(--trace); outline-offset: 1px; border-radius: 4px; }
  .mono { font-family: var(--mono); }
  .dim { color: var(--ink-2); }
  .add { color: var(--ok); }
  .del { color: var(--err); }

  /* App Shell: locked viewport, panes scroll independently */
  .app {
    display: flex;
    flex-direction: column;
    height: 100vh;
    overflow: hidden;
  }

  /* Top Bar */
  .topbar {
    flex: none;
    height: var(--top);
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 0 20px;
    background: var(--surface);
    border-bottom: 1px solid var(--line);
    z-index: 30;
  }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .ticket-id { font: 600 13.5px var(--mono); letter-spacing: -0.01em; }
  .repo-tag { color: var(--ink-3); font: 500 12px var(--mono); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .clean-pill {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 2px 9px; border-radius: 999px;
    background: var(--ok-bg); color: var(--ok);
    font: 600 11px var(--mono); letter-spacing: 0.02em; flex-shrink: 0;
  }
  .clean-pill .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--ok); }
  .spacer { flex: 1; }

  /* Segmented Controls */
  .seg {
    display: inline-flex; padding: 3px; border-radius: 8px;
    background: var(--surface-2); border: 1px solid var(--line); gap: 2px; flex-shrink: 0;
  }
  .seg button {
    padding: 4px 12px; border-radius: 6px; font-size: 12px; font-weight: 500;
    color: var(--ink-2); display: inline-flex; align-items: center; gap: 6px;
    transition: background 0.15s, color 0.15s;
  }
  .seg button:hover { color: var(--ink); }
  .seg button[aria-selected="true"], .seg button[aria-pressed="true"] {
    background: var(--surface); color: var(--ink);
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.16), 0 0 0 1px var(--line);
  }
  .seg .cnt { font: 500 11px var(--mono); color: var(--ink-3); }
  .seg button[aria-selected="true"] .cnt { color: var(--trace); }

  .top-actions { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
  .prog { display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--ink-2); }
  .prog-track { width: 84px; height: 4px; border-radius: 999px; background: var(--surface-2); overflow: hidden; }
  .prog-fill { height: 100%; background: var(--ok); border-radius: 999px; transition: width 0.2s ease; }

  .ctrl-btn {
    padding: 5px 10px; border-radius: 6px;
    border: 1px solid var(--line); background: var(--surface-2);
    font-size: 12px; font-weight: 500; color: var(--ink-2);
    transition: border-color 0.15s, color 0.15s, background 0.15s;
    white-space: nowrap;
  }
  .ctrl-btn:hover { color: var(--ink); border-color: var(--line-2); background: var(--surface-hover); }
  .ctrl-btn[aria-pressed="true"] { color: var(--trace); border-color: var(--trace); background: var(--trace-bg); }

  /* Custom Padded Select (fixes chevron crowding) */
  .node-select {
    appearance: none;
    -webkit-appearance: none;
    background: var(--surface-2) var(--chev) no-repeat right 10px center;
    background-size: 12px 12px;
    color: var(--ink);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 5px 30px 5px 10px;
    font: 500 12px var(--mono);
    max-width: 260px;
    cursor: pointer;
    transition: border-color 0.15s;
  }
  .node-select:hover { border-color: var(--line-2); }

  /* Views fill remaining height below topbar */
  .view {
    display: none;
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }
  .view.active {
    display: flex;
    flex-direction: column;
  }

  /* GRAPH VIEW */
  .subbar {
    flex: none;
    display: flex; align-items: center; gap: 10px;
    padding: 8px 20px;
    background: var(--surface);
    border-bottom: 1px solid var(--line);
    flex-wrap: wrap;
  }
  .meta-line { font: 500 11.5px var(--mono); color: var(--ink-3); }
  .legend { display: flex; align-items: center; gap: 12px; font-size: 11.5px; color: var(--ink-2); margin-left: 8px; }
  .legend-item { display: inline-flex; align-items: center; gap: 5px; }
  .swatch { width: 8px; height: 8px; border-radius: 2px; }

  .graph-scroll {
    flex: 1;
    min-height: 0;
    overflow: auto;
    position: relative;
  }
  .graph-stage {
    position: relative;
    padding: 20px 24px 36px;
    min-width: 960px;
    min-height: 100%;
  }
  .graph-svg {
    position: absolute;
    inset: 0;
    pointer-events: none;
    z-index: 1;
  }
  .edge-path {
    fill: none;
    stroke: var(--edge);
    stroke-width: 1.25;
    transition: stroke 0.16s ease, stroke-width 0.16s ease, opacity 0.16s ease;
  }
  .edge-path.dim { opacity: 0.16; }
  .edge-path.hi { stroke: var(--edge-hi); stroke-width: 2; opacity: 1; }

  .graph-grid {
    position: relative;
    z-index: 2;
    display: grid;
    grid-template-columns: repeat(4, minmax(210px, 1fr));
    gap: 44px;
    align-items: start;
  }
  .col-head {
    display: flex; align-items: baseline; justify-content: space-between;
    padding: 0 2px 10px; margin-bottom: 6px; border-bottom: 1px solid var(--line);
  }
  .col-title { font-size: 11.5px; font-weight: 600; letter-spacing: 0.05em; text-transform: uppercase; color: var(--ink-2); }
  .col-count { font: 500 11px var(--mono); color: var(--ink-3); }
  .col-group {
    font: 600 10.5px var(--mono); text-transform: uppercase; letter-spacing: 0.05em;
    color: var(--ink-3); margin: 14px 2px 6px;
  }
  .col-group:first-of-type { margin-top: 4px; }
  .col-stack { display: flex; flex-direction: column; gap: 8px; }

  .gnode {
    width: 100%; text-align: left; padding: 9px 11px; border-radius: 8px;
    background: var(--surface); border: 1px solid var(--line);
    transition: border-color 0.14s, background 0.14s, opacity 0.16s, box-shadow 0.16s;
  }
  .gnode:hover { border-color: var(--line-2); background: var(--surface-hover); }
  .gnode.dim { opacity: 0.2; }
  .gnode.hidden-node { display: none; }
  .gnode.linked { border-color: var(--trace); box-shadow: 0 0 0 1px var(--trace-ring); }
  .gnode.selected { border-color: var(--trace); background: var(--trace-bg); box-shadow: 0 0 0 2px var(--trace-ring); }
  .gnode-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 3px; }
  .gnode-id { font: 600 11.5px var(--mono); color: var(--ink); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .gnode-label {
    font-size: 12px; color: var(--ink-2);
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.35;
  }
  .gnode-sub { margin-top: 5px; font: 500 10.5px var(--mono); color: var(--ink-3); display: flex; align-items: center; gap: 6px; overflow: hidden; }
  .gnode-sub span:first-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .badge {
    display: inline-flex; align-items: center; padding: 1px 6px; border-radius: 4px;
    font: 600 10px var(--mono); letter-spacing: 0.02em; flex-shrink: 0;
  }
  .b-ok { background: var(--ok-bg); color: var(--ok); }
  .b-warn { background: var(--warn-bg); color: var(--warn); }
  .b-err { background: var(--err-bg); color: var(--err); }
  .b-purple { background: var(--purple-bg); color: var(--purple); }
  .b-blue { background: var(--trace-bg); color: var(--trace); }
  .b-muted { background: var(--surface-2); color: var(--ink-3); }

  /* Docked Inspector Bar (pinned cleanly at bottom of Graph view) */
  .inspector {
    flex: none;
    padding: 14px 20px;
    background: var(--surface);
    border-top: 1px solid var(--line-2);
    box-shadow: 0 -8px 28px rgba(0, 0, 0, 0.25);
    display: none;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 12px 24px;
    align-items: center;
    z-index: 10;
  }
  .inspector.open { display: grid; }
  .insp-head { display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }
  .insp-title { font: 600 13px var(--mono); color: var(--ink); }
  .insp-body { color: var(--ink-2); font-size: 12.5px; margin: 0 0 8px; max-width: 95ch; }
  .insp-chips { display: flex; flex-wrap: wrap; gap: 6px; }
  .insp-chip {
    padding: 2px 8px; border-radius: 5px; background: var(--surface-2);
    border: 1px solid var(--line); font: 500 11px var(--mono); color: var(--ink-2);
  }
  .insp-chip:hover { border-color: var(--trace); color: var(--ink); }
  .insp-actions { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }
  .btn-primary {
    padding: 6px 13px; border-radius: 6px; background: var(--trace); color: #051b11;
    font-size: 12px; font-weight: 600; white-space: nowrap;
  }
  html[data-theme="light"] .btn-primary { color: #ffffff; }
  .btn-primary:hover { filter: brightness(1.08); }

  /* Compact Adversarial Verification Strip */
  .verify-strip {
    flex: none;
    display: flex;
    align-items: center;
    gap: 14px;
    padding: 9px 20px;
    background: var(--bg);
    border-bottom: 1px solid var(--line);
    flex-wrap: wrap;
    font-size: 12px;
  }
  .v-chain {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font: 500 11.5px var(--mono);
    color: var(--ink-2);
  }
  .v-role {
    padding: 2px 7px;
    border-radius: 5px;
    background: var(--surface);
    border: 1px solid var(--line);
    color: var(--ink);
  }
  .v-role span { color: var(--ink-3); margin-right: 4px; }
  .v-arrow { color: var(--ink-3); }
  .v-metrics {
    display: inline-flex;
    align-items: center;
    gap: 12px;
    font: 500 11.5px var(--mono);
    color: var(--ink-2);
  }
  .v-metrics b { color: var(--ink); font-weight: 600; }
  .v-audit-link {
    margin-left: auto;
    font: 500 11.5px var(--mono);
    color: var(--trace);
    padding: 3px 8px;
    border-radius: 5px;
    border: 1px solid var(--trace-ring);
    background: var(--trace-bg);
  }
  .v-audit-link:hover { filter: brightness(1.1); }

  /* DIFF VIEW: independent scroll for rail & diff pane */
  .diff-layout {
    flex: 1;
    min-height: 0;
    display: grid;
    grid-template-columns: 310px minmax(0, 1fr);
    overflow: hidden;
  }
  .diff-rail {
    background: var(--surface);
    border-right: 1px solid var(--line);
    display: flex;
    flex-direction: column;
    min-height: 0;
    overflow: hidden;
  }
  .rail-tabs {
    flex: none;
    display: flex;
    border-bottom: 1px solid var(--line);
    padding: 0 8px;
  }
  .rail-tabs button {
    flex: 1; padding: 11px 4px; font-size: 12.5px; font-weight: 500;
    color: var(--ink-2); border-bottom: 2px solid transparent; margin-bottom: -1px;
  }
  .rail-tabs button:hover { color: var(--ink); }
  .rail-tabs button[aria-selected="true"] { color: var(--ink); border-color: var(--trace); }
  .rail-tabs .cnt { margin-left: 4px; font: 11px var(--mono); color: var(--ink-3); }
  .rail-pane { flex: 1; min-height: 0; overflow-y: auto; padding: 8px; }
  .rail-pane[hidden] { display: none; }
  .rail-keys {
    flex: none; border-top: 1px solid var(--line); padding: 8px 14px;
    font-size: 11.5px; color: var(--ink-3);
  }
  kbd {
    font: 10.5px var(--mono); padding: 1px 5px;
    border: 1px solid var(--line-2); border-bottom-width: 2px; border-radius: 4px; color: var(--ink-2);
  }

  .fi {
    display: grid; grid-template-columns: 16px 18px minmax(0, 1fr);
    gap: 8px; align-items: center; padding: 6px 8px; border-radius: 6px;
    color: var(--ink); text-decoration: none; width: 100%; text-align: left;
  }
  .fi:hover { background: var(--surface-2); }
  .fi.cur { background: var(--trace-bg); }
  .fi.cur .n { color: var(--trace); }
  .fi .n { font: 11px var(--mono); color: var(--ink-3); text-align: right; }
  .fi .nm { min-width: 0; line-height: 1.3; }
  .fi .nm b { display: block; font-size: 12.5px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .fi .sub { display: flex; gap: 6px; align-items: center; }
  .fi .sub small { flex: 1; min-width: 0; font-size: 11px; color: var(--ink-3); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; direction: rtl; text-align: left; }
  .fi.done .nm b { color: var(--ink-3); font-weight: 400; }
  .ck { width: 15px; height: 15px; border-radius: 50%; border: 1.5px solid var(--line-2); display: grid; place-items: center; }
  .fi.done .ck { background: var(--ok); border-color: var(--ok); }
  .fi.done .ck::after { content: ""; width: 3.5px; height: 7px; border: solid var(--surface); border-width: 0 1.8px 1.8px 0; transform: translateY(-1px) rotate(45deg); }
  .st { font: 11px var(--mono); display: inline-flex; gap: 5px; align-items: center; flex-shrink: 0; }

  .rail-item-card { padding: 10px 8px; font-size: 12.5px; }
  .rail-item-card + .rail-item-card { border-top: 1px solid var(--line); }
  .rail-item-card p { margin: 5px 0 0; color: var(--ink-2); }
  .rail-item-card .where { margin-top: 5px; font-size: 11.5px; color: var(--ink-3); }
  .rail-item-card .where button { color: var(--trace); font-family: var(--mono); font-size: 11px; margin-right: 6px; }
  .rail-item-card .where button:hover { text-decoration: underline; }

  /* Diff Main Pane (independently scrollable!) */
  .diff-main {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: 0 24px 60px;
    position: relative;
  }
  .ov {
    background: var(--surface); border: 1px solid var(--line); border-radius: 10px;
    padding: 20px 22px; margin: 20px 0;
  }
  .ov-top { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 8px; }
  .ov h1 { margin: 0; font: 600 20px/1.25 var(--mono); }
  .ov .sum { margin: 0; color: var(--ink-2); max-width: 105ch; font-size: 14px; }
  .stats { display: flex; flex-wrap: wrap; gap: 12px 36px; margin: 16px 0; padding: 14px 0; border-block: 1px solid var(--line); }
  .stat small { display: block; font-size: 11.5px; color: var(--ink-3); }
  .stat b { font-size: 17px; font-weight: 600; }

  .sep { display: flex; align-items: center; gap: 12px; margin: 28px 0 12px; font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--ink-3); }
  .sep::after { content: ""; flex: 1; height: 1px; background: var(--line); }

  .file {
    background: var(--surface); border: 1px solid var(--line); border-radius: 10px; margin-bottom: 16px;
  }
  .file.flash-card { border-color: var(--trace); box-shadow: 0 0 0 2px var(--trace-ring); }
  .fh {
    position: sticky; top: 0; z-index: 15;
    display: flex; align-items: center; gap: 10px; padding: 9px 14px;
    background: var(--surface); border-bottom: 1px solid var(--line); border-radius: 10px 10px 0 0;
  }
  .file.shut .fh { border-bottom: 0; border-radius: 10px; }
  .fold { display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1; text-align: left; }
  .fold svg { width: 15px; height: 15px; color: var(--ink-3); flex: none; transition: transform 0.14s; }
  .file.shut .fold svg { transform: rotate(-90deg); }
  .path { font: 13px var(--mono); overflow-wrap: anywhere; }
  .path .dir { color: var(--ink-3); }
  .path b { font-weight: 600; }
  .file.shut .body { display: none; }
  .meta { padding: 12px 16px; display: grid; gap: 8px; border-bottom: 1px solid var(--line); }
  .why { margin: 0; color: var(--ink-2); font-size: 13px; }
  .chips { display: flex; flex-wrap: wrap; gap: 5px; }
  .chip {
    display: inline-block; font: 500 11.5px var(--mono); color: var(--ink-2);
    border: 1px solid var(--line-2); border-radius: 5px; padding: 1px 7px;
  }
  button.chip:hover { color: var(--ink); border-color: var(--trace); }
  .chip.on { background: var(--trace); border-color: var(--trace); color: #fff; }
  .callout {
    display: flex; gap: 10px; align-items: baseline; padding: 8px 12px; border-radius: 6px;
    font-size: 12.5px; text-align: left; width: 100%; border-left: 3px solid transparent;
  }
  .callout.open { background: var(--warn-bg); border-color: var(--warn); }
  .callout.fixed { background: var(--ok-bg); border-color: var(--ok); }
  .callout.dec { background: var(--surface-2); border-color: var(--trace); }
  .vw {
    display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--ink-2);
    border: 1px solid var(--line-2); border-radius: 6px; padding: 4px 10px; cursor: pointer; user-select: none; flex-shrink: 0;
  }
  .vw:has(input:checked) { background: var(--ok-bg); border-color: transparent; color: var(--ok); }
  .vw input { margin: 0; accent-color: var(--ok); }

  /* Diff2Html Theme Harmonization (keep diff2html native layout intact) */
  .diff { overflow: auto; border-radius: 0 0 10px 10px; }
  .d2h-file-header { display: none; }
  .d2h-file-wrapper { border: 0; border-radius: 0; margin: 0; }
  html[data-theme="dark"] .d2h-wrapper,
  html[data-theme="dark"] .d2h-diff-table,
  html[data-theme="dark"] .d2h-cntx,
  html[data-theme="dark"] .d2h-emptyplaceholder { background: #0d0f14 !important; color: #e4e4e7 !important; }
  html[data-theme="dark"] .d2h-code-linenumber,
  html[data-theme="dark"] .d2h-code-side-linenumber { background: #111318 !important; color: #5c6370 !important; border-color: rgba(255,255,255,0.06) !important; }
  html[data-theme="dark"] .d2h-info,
  html[data-theme="dark"] .d2h-code-linenumber.d2h-info,
  html[data-theme="dark"] .d2h-code-side-linenumber.d2h-info { background: #141923 !important; color: #8fb0f0 !important; border-color: rgba(255,255,255,0.06) !important; }
  html[data-theme="dark"] .d2h-ins,
  html[data-theme="dark"] .d2h-ins.d2h-change { background: rgba(16, 185, 129, 0.13) !important; border-color: rgba(16, 185, 129, 0.22) !important; }
  html[data-theme="dark"] .d2h-code-linenumber.d2h-ins,
  html[data-theme="dark"] .d2h-code-side-linenumber.d2h-ins { background: rgba(16, 185, 129, 0.18) !important; color: #6ee7b7 !important; }
  html[data-theme="dark"] .d2h-del,
  html[data-theme="dark"] .d2h-del.d2h-change { background: rgba(239, 68, 68, 0.13) !important; border-color: rgba(239, 68, 68, 0.22) !important; }
  html[data-theme="dark"] .d2h-code-linenumber.d2h-del,
  html[data-theme="dark"] .d2h-code-side-linenumber.d2h-del { background: rgba(239, 68, 68, 0.18) !important; color: #fca5a5 !important; }
  html[data-theme="dark"] .d2h-ins ins { background: rgba(16, 185, 129, 0.32) !important; color: #ecfdf5 !important; }
  html[data-theme="dark"] .d2h-del del { background: rgba(239, 68, 68, 0.32) !important; color: #fef2f2 !important; }
  html[data-theme="dark"] .d2h-code-line-ctn,
  html[data-theme="dark"] .d2h-code-line-prefix { color: #e4e4e7 !important; }
  tr.flag td:first-child { box-shadow: inset 3px 0 var(--warn); }
  tr.flag td { background-image: linear-gradient(var(--warn-bg), var(--warn-bg)); }
  tr.flag.fixed td:first-child { box-shadow: inset 3px 0 var(--ok); }
  tr.flag.fixed td { background-image: none; }

  /* AUDIT VIEW */
  .audit-scroll {
    flex: 1; min-height: 0; overflow-y: auto; padding: 24px;
  }
  .audit-inner { max-width: 1180px; width: 100%; margin: 0 auto; display: flex; flex-direction: column; gap: 18px; }
  .pipeline-strip { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
  .role-card { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 14px; min-width: 0; overflow-wrap: anywhere; }
  .role-k { font: 600 10.5px var(--mono); text-transform: uppercase; letter-spacing: 0.05em; color: var(--ink-3); }
  .role-m { font: 600 13.5px var(--mono); margin: 5px 0 3px; color: var(--ink); }
  .role-d { font-size: 12px; color: var(--ink-2); }
  .audit-grid { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 16px; align-items: start; }
  .panel { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 16px; min-width: 0; overflow: hidden; }
  .panel h3 { margin: 0 0 12px; font-size: 11.5px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--ink-2); }
  .round-row {
    display: grid; grid-template-columns: 74px 86px minmax(0, 1fr) auto; gap: 10px;
    padding: 9px 0; border-top: 1px solid var(--line); align-items: center; font-size: 12.5px;
  }
  .round-row:first-of-type { border-top: 0; padding-top: 2px; }
  .kv-row { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; padding: 8px 0; border-top: 1px solid var(--line); font-size: 12.5px; }
  .kv-row:first-of-type { border-top: 0; padding-top: 2px; }
  .kv-row .mono { overflow-wrap: anywhere; text-align: right; }
  .check-row { padding: 9px 0; border-top: 1px solid var(--line); }
  .check-row:first-of-type { border-top: 0; padding-top: 2px; }
  .check-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
  .check-cmd { font: 500 12px var(--mono); color: var(--ink); overflow-wrap: anywhere; }
  .check-res { margin-top: 4px; font-size: 12px; color: var(--ink-2); overflow-wrap: anywhere; }

  @media (max-width: 960px) {
    .diff-layout { grid-template-columns: 1fr; }
    .diff-rail { max-height: 36vh; border-right: 0; border-bottom: 1px solid var(--line); }
    .pipeline-strip, .audit-grid { grid-template-columns: 1fr; }
  }
</style>
</head>
<body>
<script type="application/json" id="data">__DATA__</script>
<div class="app">
  <header class="topbar">
    <div class="brand">
      <span class="ticket-id" id="topTicket"></span>
      <span class="clean-pill" id="topClean"><span class="dot"></span>CLEAN</span>
      <span class="repo-tag" id="topRepo"></span>
    </div>
    <div class="spacer"></div>
    <div class="seg" role="tablist" aria-label="Review view" id="viewSeg">
      <button role="tab" aria-selected="true" data-view="graph">Traceability</button>
      <button role="tab" aria-selected="false" data-view="diff">Diff <span class="cnt" id="cntFiles"></span></button>
      <button role="tab" aria-selected="false" data-view="audit">Audit <span class="cnt" id="cntRounds"></span></button>
    </div>
    <div class="spacer"></div>
    <div class="top-actions">
      <div class="prog">
        <span id="progText"></span>
        <div class="prog-track"><div class="prog-fill" id="progFill" style="width:0%"></div></div>
      </div>
      <button class="ctrl-btn" id="themeBtn">Light</button>
    </div>
  </header>

  <!-- TRACEABILITY GRAPH -->
  <section class="view active" id="view-graph">
    <div class="verify-strip" id="verifyStrip"></div>
    <div class="subbar">
      <div class="meta-line" id="graphMeta"></div>
      <div class="legend">
        <span class="legend-item"><span class="swatch" style="background:var(--purple)"></span>Decision</span>
        <span class="legend-item"><span class="swatch" style="background:var(--ok)"></span>Check / Fixed</span>
        <span class="legend-item"><span class="swatch" style="background:var(--warn)"></span>Open note</span>
        <span class="legend-item"><span class="swatch" style="background:var(--trace)"></span>Active trace</span>
      </div>
      <div class="spacer"></div>
      <select class="node-select" id="nodeSelect" aria-label="Select node"></select>
      <button class="ctrl-btn" id="skimBtn" aria-pressed="true">Hide skim</button>
      <button class="ctrl-btn" id="connBtn" aria-pressed="false">Connected only</button>
      <button class="ctrl-btn" id="resetBtn">Reset</button>
    </div>
    <div class="graph-scroll" id="graphScroll">
      <div class="graph-stage" id="graphStage">
        <svg class="graph-svg" id="graphSvg"></svg>
        <div class="graph-grid" id="graphGrid"></div>
      </div>
    </div>
    <div class="inspector" id="inspector"></div>
  </section>

  <!-- DIFF VIEW -->
  <section class="view" id="view-diff">
    <div class="diff-layout">
      <nav class="diff-rail" id="diffRail" aria-label="Files and decisions"></nav>
      <main class="diff-main" id="diffMain"></main>
    </div>
  </section>

  <!-- AUDIT VIEW -->
  <section class="view" id="view-audit">
    <div class="audit-scroll"><div class="audit-inner" id="auditInner"></div></div>
  </section>
</div>

<script>
const D = JSON.parse(document.getElementById('data').textContent);
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt = x => x.toLocaleString('en-US');
const hash = s => { let h = 5381; for (let i = 0; i < s.length; i++) h = (h * 33 ^ s.charCodeAt(i)) | 0; return h.toString(36); };
const KEY = 'review-guide-v2:' + D.ticket + ':' + D.base;
const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } };
const save = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} };

// Theme init (default dark)
let theme = load('review-guide-v2:theme', 'dark');
let diffsReady = false;
function applyTheme(t) {
  theme = t;
  document.documentElement.dataset.theme = t;
  $('#themeBtn').textContent = t === 'dark' ? 'Light' : 'Dark';
  save('review-guide-v2:theme', t);
  if (diffsReady) {
    D.files.forEach(f => { f.drawn = null; if (!$('#f-' + f.i)?.classList.contains('shut')) drawDiff(f); });
  }
}
applyTheme(theme);

// Enrich files
const notes = D.pushback || [], checks = D.checks || [], follow = D.follow_ups || [], rounds = D.rounds || [];
let readCount = 0;
D.files.forEach((f, i) => {
  let a = 0, d = 0, h = false;
  for (const l of (f.diff || '').split('\n')) {
    if (l.startsWith('@@')) h = true;
    else if (h && l[0] === '+') a++;
    else if (h && l[0] === '-') d++;
  }
  const cut = f.path.lastIndexOf('/');
  Object.assign(f, {
    i, id: 'FILE_' + i, add: a, del: d,
    dir: f.path.slice(0, cut + 1), base: f.path.slice(cut + 1),
    h: hash(f.diff || ''), n: f.skim ? '·' : ++readCount,
    notes: notes.filter(p => p.path === f.path),
    status: /^new file mode/m.test(f.diff || '') ? 'new' : /^deleted file mode/m.test(f.diff || '') ? 'deleted' : ''
  });
});

const viewed = load(KEY, {});
const isViewed = f => viewed[f.path] === f.h;
let layout = load('review-guide-v2:layout', innerWidth >= 1450 ? 'side-by-side' : 'line-by-line');
const decs = Object.entries(D.decisions || {}).sort(([a], [b]) => a.localeCompare(b, undefined, { numeric: true }));
const decFiles = {};
D.files.forEach(f => (f.decisions || []).forEach(k => (decFiles[k] = decFiles[k] || []).push(f)));

// Derive logical Module/Area for Column 2 (or use D.commits when >= 2 commits exist)
function moduleName(path) {
  const parts = path.split('/');
  if (parts[0] === 'tests') return parts.slice(0, 2).join('/');
  if (parts[0] === 'docs') return 'docs';
  if (parts.length >= 4 && (parts[1] === 'services' || parts[1] === 'api')) {
    return parts[2].endsWith('.py') ? parts[2].replace(/_service\.py$|\.py$/, '') : parts[2];
  }
  if (parts.length >= 3) return parts[1];
  return parts[0];
}

// Build Graph Model (4 columns)
const nodes = [];
const nodeById = {};
const addNode = n => { nodes.push(n); nodeById[n.id] = n; return n; };

// Col 0: Decisions
decs.forEach(([k, text]) => {
  const fs = decFiles[k] || [];
  addNode({
    id: k, col: 0, group: 'Decisions', type: 'Decision', title: k,
    label: text, detail: text,
    badge: fs.length ? `${fs.length} file${fs.length > 1 ? 's' : ''}` : 'unlinked',
    badgeCls: fs.length ? 'b-purple' : 'b-muted',
    fileIds: fs.map(f => f.id)
  });
});

// Col 1: Findings & Checks
notes.forEach((p, idx) => {
  const f = D.files.find(x => x.path === p.path);
  addNode({
    id: 'P_' + idx, col: 1, group: 'Review findings', type: 'Finding',
    title: `${p.path.split('/').pop()}:${p.line}`,
    label: p.what, detail: p.what,
    badge: p.fixed ? 'Fixed' : 'Open', badgeCls: p.fixed ? 'b-ok' : 'b-warn',
    fileId: f ? f.id : null, line: p.line
  });
});
checks.forEach((c, idx) => {
  const ok = /\bpass/i.test(c.result || '');
  addNode({
    id: 'C_' + idx, col: 1, group: 'Scoped checks', type: 'Check',
    title: c.cmd, label: c.result, detail: `${c.cmd} — ${c.result}`,
    badge: ok ? 'PASS' : 'CHECK', badgeCls: ok ? 'b-ok' : 'b-muted'
  });
});

// Col 2: Modules / Areas (or Commits)
const modMap = {};
D.files.forEach(f => {
  const m = moduleName(f.path);
  (modMap[m] = modMap[m] || []).push(f);
});
Object.entries(modMap).forEach(([m, fs], idx) => {
  const readN = fs.filter(x => !x.skim).length;
  const skimN = fs.length - readN;
  const modId = 'M_' + idx;
  fs.forEach(f => f.modId = modId);
  addNode({
    id: modId, col: 2, group: 'Modules / Areas', type: 'Module',
    title: m,
    label: `${readN ? readN + ' core' : ''}${readN && skimN ? ' · ' : ''}${skimN ? skimN + ' skim' : ''}`,
    detail: `Module "${m}" groups ${fs.length} changed file${fs.length > 1 ? 's' : ''}: ${fs.map(x => x.base).join(', ')}.`,
    badge: `${fs.length} file${fs.length > 1 ? 's' : ''}`, badgeCls: 'b-blue',
    fileIds: fs.map(f => f.id)
  });
});

// Col 3: Files
D.files.forEach(f => {
  addNode({
    id: f.id, col: 3, group: f.skim ? 'Skim' : 'Read in order', type: 'File',
    title: f.base, dir: f.dir, label: f.why || 'Not in the guide.',
    detail: f.why || 'Not in the guide.',
    add: f.add, del: f.del, skim: !!f.skim, fileIndex: f.i,
    openNotes: f.notes.filter(p => !p.fixed).length,
    decisions: f.decisions || [], modId: f.modId
  });
});

// Build truthful edges (no false transitive bleed)
const edges = [];
const edgeSet = new Set();
const addEdge = (a, b, tag = '') => {
  const key = a + '->' + b;
  if (edgeSet.has(key)) return;
  edgeSet.add(key);
  edges.push({ a, b, tag });
};

// Findings -> File's Module -> File, and Decision -> Finding
notes.forEach((p, idx) => {
  const pid = 'P_' + idx;
  const f = D.files.find(x => x.path === p.path);
  if (!f) return;
  addEdge(pid, f.modId, f.id);
  (f.decisions || []).forEach(dk => { if (nodeById[dk]) addEdge(dk, pid, f.id); });
});

// Decisions -> Module directly for files that have no finding (or always connect cleanly)
D.files.forEach(f => {
  addEdge(f.modId, f.id, f.id);
  const hasFinding = f.notes.length > 0;
  if (!hasFinding) {
    (f.decisions || []).forEach(dk => { if (nodeById[dk]) addEdge(dk, f.modId, f.id); });
  }
});

// Checks -> Modules
checks.forEach((_, idx) => {
  Object.keys(modMap).forEach((__, midx) => addEdge('C_' + idx, 'M_' + midx, 'check'));
});

// Exact path-aware lineage resolver (prevents unrelated bleed through shared modules)
function getLineage(id) {
  if (!id || !nodeById[id]) return { nodes: new Set(), edges: new Set() };
  const n = nodeById[id];
  const hitNodes = new Set([id]);
  const hitFiles = new Set();

  if (n.type === 'Decision') {
    (n.fileIds || []).forEach(fid => hitFiles.add(fid));
  } else if (n.type === 'File') {
    hitFiles.add(n.id);
  } else if (n.type === 'Finding') {
    if (n.fileId) hitFiles.add(n.fileId);
  } else if (n.type === 'Module') {
    (n.fileIds || []).forEach(fid => hitFiles.add(fid));
  } else if (n.type === 'Check') {
    D.files.forEach(f => hitFiles.add(f.id));
  }

  // Expand exact nodes for hitFiles
  hitFiles.forEach(fid => {
    const f = nodeById[fid];
    if (!f) return;
    hitNodes.add(fid);
    hitNodes.add(f.modId);
    if (n.type !== 'Decision' && n.type !== 'Check') {
      (f.decisions || []).forEach(dk => { if (nodeById[dk]) hitNodes.add(dk); });
    }
    if (n.type !== 'Check') {
      notes.forEach((p, idx) => { if (p.path === D.files[f.fileIndex].path) hitNodes.add('P_' + idx); });
    }
    if (n.type === 'File' || n.type === 'Module') {
      checks.forEach((_, idx) => hitNodes.add('C_' + idx));
    }
  });

  const hitEdges = new Set();
  edges.forEach((e, idx) => {
    if (!hitNodes.has(e.a) || !hitNodes.has(e.b)) return;
    if (n.type === 'Check') {
      if (e.a === id || (nodeById[e.a].type === 'Module' && hitFiles.has(e.b))) hitEdges.add(idx);
      return;
    }
    if (e.tag === 'check' && n.type === 'Decision') return;
    hitEdges.add(idx);
  });

  return { nodes: hitNodes, edges: hitEdges };
}

// Header info
$('#topTicket').textContent = D.ticket;
$('#topClean').innerHTML = `<span class="dot"></span>CLEAN${D.tree ? ' · ' + esc(D.tree.slice(0, 8)) : ''}`;
$('#topRepo').textContent = D.repo || '';
$('#cntFiles').textContent = D.files.length;
$('#cntRounds').textContent = rounds.length ? `${rounds.length} rounds` : 'receipt';

// Graph State
let selectedId = D.files[0]?.id || null;
let hideSkim = D.files.length > 10;
let connectedOnly = false;
let activeView = 'graph';
$('#skimBtn').setAttribute('aria-pressed', hideSkim);

const colTitles = ['Decisions', 'Findings & Checks', 'Modules / Areas', 'Files'];

function renderGraph() {
  const grid = $('#graphGrid');
  grid.innerHTML = '';
  for (let c = 0; c < 4; c++) {
    const colNodes = nodes.filter(n => n.col === c);
    const colEl = document.createElement('div');
    colEl.innerHTML = `<div class="col-head"><span class="col-title">${colTitles[c]}</span><span class="col-count">${colNodes.length}</span></div>`;
    const groups = [...new Set(colNodes.map(n => n.group))];
    groups.forEach(g => {
      const gWrap = document.createElement('div');
      gWrap.dataset.group = g;
      const gEl = document.createElement('div');
      gEl.className = 'col-group';
      gEl.textContent = g;
      gWrap.appendChild(gEl);
      const stack = document.createElement('div');
      stack.className = 'col-stack';
      colNodes.filter(n => n.group === g).forEach(n => {
        const btn = document.createElement('button');
        btn.className = 'gnode';
        btn.dataset.id = n.id;
        let badgeHtml = n.badge ? `<span class="badge ${n.badgeCls}">${esc(n.badge)}</span>`
          : `<span class="mono" style="font-size:10.5px"><span class="add">+${n.add}</span> <span class="del">-${n.del}</span></span>`;
        btn.innerHTML = `
          <div class="gnode-top">
            <span class="gnode-id" title="${esc(n.dir ? n.dir + n.title : n.title)}">${esc(n.title)}</span>
            ${badgeHtml}
          </div>
          <div class="gnode-label">${esc(n.label)}</div>
          ${n.dir ? `<div class="gnode-sub"><span>${esc(n.dir)}</span>${n.openNotes ? `<span class="badge b-warn">${n.openNotes} open</span>` : ''}</div>` : ''}
        `;
        btn.addEventListener('click', () => selectNode(n.id === selectedId ? null : n.id));
        stack.appendChild(btn);
      });
      gWrap.appendChild(stack);
      colEl.appendChild(gWrap);
    });
    grid.appendChild(colEl);
  }

  const sel = $('#nodeSelect');
  sel.innerHTML = `<option value="">Jump to node…</option>` +
    nodes.map(n => `<option value="${esc(n.id)}">${esc(n.title)} (${n.type})</option>`).join('');
  sel.onchange = () => selectNode(sel.value || null);
}

function drawEdges() {
  const stage = $('#graphStage');
  const svg = $('#graphSvg');
  const sr = stage.getBoundingClientRect();
  svg.setAttribute('width', stage.scrollWidth);
  svg.setAttribute('height', stage.scrollHeight);
  svg.innerHTML = '';

  const lin = getLineage(selectedId);
  let visibleEdges = 0;

  edges.forEach((e, idx) => {
    const aEl = stage.querySelector(`.gnode[data-id="${CSS.escape(e.a)}"]`);
    const bEl = stage.querySelector(`.gnode[data-id="${CSS.escape(e.b)}"]`);
    if (!aEl || !bEl || aEl.classList.contains('hidden-node') || bEl.classList.contains('hidden-node')) return;
    if (aEl.offsetParent === null || bEl.offsetParent === null) return;
    visibleEdges++;
    const ar = aEl.getBoundingClientRect();
    const br = bEl.getBoundingClientRect();
    const x1 = ar.right - sr.left;
    const y1 = ar.top + ar.height / 2 - sr.top;
    const x2 = br.left - sr.left;
    const y2 = br.top + br.height / 2 - sr.top;
    const dx = Math.max(30, (x2 - x1) * 0.45);
    const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    path.setAttribute('d', `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`);
    let cls = 'edge-path';
    if (selectedId) cls += lin.edges.has(idx) ? ' hi' : ' dim';
    path.setAttribute('class', cls);
    svg.appendChild(path);
  });

  const visNodes = $$('.gnode:not(.hidden-node)', stage).filter(x => x.offsetParent !== null).length;
  $('#graphMeta').textContent = `4 columns · ${visNodes} nodes · ${visibleEdges} edges`;
}

function renderInspector() {
  const box = $('#inspector');
  if (!selectedId || !nodeById[selectedId]) { box.classList.remove('open'); return; }
  const n = nodeById[selectedId];
  const lin = getLineage(selectedId);
  const relFiles = [...lin.nodes].map(id => nodeById[id]).filter(x => x.type === 'File');
  const relDecs = [...lin.nodes].map(id => nodeById[id]).filter(x => x.type === 'Decision');

  let cta = '';
  if (n.type === 'File') {
    cta = `<button class="btn-primary" onclick="openFileInDiff(${n.fileIndex})">Open in Diff →</button>`;
  } else if (n.type === 'Finding' && n.fileId) {
    cta = `<button class="btn-primary" onclick="openFileInDiff(${nodeById[n.fileId].fileIndex}, ${n.line})">Jump to L${n.line} →</button>`;
  } else if (relFiles.length) {
    cta = `<button class="btn-primary" onclick="openFileInDiff(${relFiles[0].fileIndex})">Inspect ${esc(relFiles[0].title)} →</button>`;
  }

  box.innerHTML = `
    <div>
      <div class="insp-head">
        <span class="badge ${n.badgeCls || 'b-blue'}">${esc(n.type)}</span>
        <span class="insp-title">${esc(n.dir ? n.dir + n.title : n.title)}</span>
      </div>
      <p class="insp-body">${esc(n.detail)}</p>
      <div class="insp-chips">
        ${relDecs.map(d => `<button class="insp-chip" onclick="selectNode('${esc(d.id)}')">${esc(d.id)}</button>`).join('')}
        ${relFiles.slice(0, 8).map(f => `<button class="insp-chip" onclick="openFileInDiff(${f.fileIndex})">${esc(f.title)}</button>`).join('')}
        ${relFiles.length > 8 ? `<span class="insp-chip">+${relFiles.length - 8} more</span>` : ''}
      </div>
    </div>
    <div class="insp-actions">
      ${cta}
      <button class="ctrl-btn" onclick="selectNode(null)">Close</button>
    </div>
  `;
  box.classList.add('open');
}

window.selectNode = function(id) {
  selectedId = id;
  $('#nodeSelect').value = id || '';
  const lin = getLineage(id);
  const skimWrap = $('[data-group="Skim"]', $('#graphGrid'));
  if (skimWrap) skimWrap.style.display = (hideSkim && !(id && nodeById[id]?.skim)) ? 'none' : '';

  $$('.gnode', $('#graphGrid')).forEach(el => {
    const nid = el.dataset.id;
    const isHit = lin.nodes.has(nid);
    el.classList.toggle('selected', nid === id);
    el.classList.toggle('linked', Boolean(id && isHit && nid !== id));
    el.classList.toggle('dim', Boolean(id && !isHit && !connectedOnly));
    el.classList.toggle('hidden-node', Boolean(id && connectedOnly && !isHit));
  });
  renderInspector();
  requestAnimationFrame(drawEdges);
};

// DIFF VIEW
function renderDiffView() {
  const openNotes = notes.filter(p => !p.fixed);
  const tot = D.files.reduce((s, f) => [s[0] + f.add, s[1] + f.del], [0, 0]);

  const fileItem = f => `<button class="fi" data-i="${f.i}"><span class="ck"></span><span class="n">${f.n}</span>
    <span class="nm"><b title="${esc(f.path)}">${esc(f.base)}</b><span class="sub"><small>${esc(f.dir.slice(0, -1)) || '&nbsp;'}</small>
    <span class="st"><span class="add">+${f.add}</span><span class="del">−${f.del}</span></span></span></span></button>`;

  $('#diffRail').innerHTML = `
    <div class="rail-tabs" role="tablist">
      <button role="tab" aria-selected="true" data-t="files">Files<span class="cnt">${D.files.length}</span></button>
      <button role="tab" aria-selected="false" data-t="decs">Decisions<span class="cnt">${decs.length}</span></button>
      <button role="tab" aria-selected="false" data-t="notes">Pushback<span class="cnt">${notes.length}</span></button>
    </div>
    <div class="rail-pane" data-p="files">
      <div class="col-group">Read in order</div>${D.files.filter(f => !f.skim).map(fileItem).join('')}
      ${D.files.some(f => f.skim) ? `<div class="col-group">Skim</div>${D.files.filter(f => f.skim).map(fileItem).join('')}` : ''}
    </div>
    <div class="rail-pane" data-p="decs" hidden>
      ${decs.map(([k, t]) => `<div class="rail-item-card"><span class="badge b-purple">${esc(k)}</span><p>${esc(t)}</p>
        ${(decFiles[k] || []).length ? `<div class="where">${decFiles[k].map(f => `<button onclick="openFileInDiff(${f.i})">${esc(f.base)}</button>`).join('')}</div>` : ''}</div>`).join('')}
    </div>
    <div class="rail-pane" data-p="notes" hidden>
      ${notes.map(p => {
        const f = D.files.find(x => x.path === p.path);
        return `<div class="rail-item-card"><span class="badge ${p.fixed ? 'b-ok' : 'b-warn'}">${p.fixed ? 'Fixed' : 'Open'}</span>
          <button class="mono" style="margin-left:6px;color:var(--trace);font-size:11.5px" onclick="openFileInDiff(${f ? f.i : 0}, ${p.line})">${esc(p.path.split('/').pop())}:${p.line}</button>
          <p>${esc(p.what)}</p></div>`;
      }).join('') || '<div class="rail-item-card dim">No pushback recorded.</div>'}
    </div>
    <div class="rail-keys"><kbd>j</kbd> <kbd>k</kbd> next / prev · <kbd>v</kbd> viewed</div>`;

  const card = f => `<article class="file" id="f-${f.i}"><header class="fh">
    <button class="fold" aria-expanded="true"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M4 6l4 4 4-4"/></svg>
    <span class="mono" style="font-size:11px;color:var(--ink-3);min-width:18px;text-align:right">${f.n}</span>
    <span class="path"><span class="dir">${esc(f.dir)}</span><b>${esc(f.base)}</b></span></button>
    <span class="st"><span class="add">+${fmt(f.add)}</span><span class="del">−${fmt(f.del)}</span></span>
    <button class="ctrl-btn" onclick="showInGraph('${f.id}')">Trace</button>
    <label class="vw"><input type="checkbox"> Viewed</label></header>
    <div class="body"><div class="meta"><p class="why">${esc(f.why || '')}</p>
    ${(f.decisions || []).length ? `<div class="chips">${f.decisions.map(k => `<button class="chip" data-k="${esc(k)}">${esc(k)}</button>`).join('')}</div>` : ''}
    <div class="decnotes"></div>
    ${f.notes.map(p => `<button class="callout ${p.fixed ? 'fixed' : 'open'}" onclick="openFileInDiff(${f.i}, ${p.line})"><span class="badge ${p.fixed ? 'b-ok' : 'b-warn'}">${p.fixed ? 'Fixed' : 'Open'}</span><span><span class="mono">L${p.line}</span> ${esc(p.what)}</span></button>`).join('')}
    </div><div class="diff"></div></div></article>`;

  $('#diffMain').innerHTML = `
    <section class="ov">
      <div class="ov-top">
        <h1>${esc(D.ticket)}</h1>
        <div class="seg" id="layoutSeg"><button data-l="side-by-side">Split</button><button data-l="line-by-line">Unified</button></div>
      </div>
      <p class="sum">${esc(D.summary || '')}</p>
      <div class="stats">
        <div class="stat"><small>Files</small><b>${readCount} to read</b> <span class="dim">· ${D.files.length - readCount} skim</span></div>
        <div class="stat"><small>Lines</small><b class="add">+${fmt(tot[0])}</b> <b class="del">−${fmt(tot[1])}</b></div>
        <div class="stat"><small>Pushback</small><b>${openNotes.length} open</b> <span class="dim">· ${notes.length - openNotes.length} fixed</span></div>
        <div class="stat"><small>Base</small><b class="mono">${esc(String(D.base || '').slice(0, 10))}</b></div>
      </div>
      ${follow.length ? `<div style="font-size:12.5px;color:var(--ink-2)"><strong>Follow-ups:</strong> ${follow.map(esc).join(' · ')}</div>` : ''}
    </section>
    ${D.files.map(f => (f.skim && !D.files[f.i - 1]?.skim ? '<div class="sep">Skim</div>' : '') + card(f)).join('')}`;
}

function drawDiff(f) {
  if (f.drawn === layout) return;
  const el = $(`#f-${f.i} .diff`);
  if (!el || !f.diff) return;
  el.innerHTML = '';
  const out = (f.status === 'new' || f.status === 'deleted') ? 'line-by-line' : layout;
  if (window.Diff2HtmlUI) {
    new Diff2HtmlUI(el, f.diff, { drawFileList: false, fileContentToggle: false, outputFormat: out, matching: 'lines', highlight: false, colorScheme: theme }).draw();
    const nums = $$(out === 'side-by-side' ? '.d2h-file-side-diff:last-child .d2h-code-side-linenumber' : '.line-num2', el);
    f.notes.forEach(p => nums.forEach(c => {
      if (c.textContent.trim() == p.line) {
        const tr = c.closest('tr');
        tr.classList.add('flag');
        tr.classList.toggle('fixed', !!p.fixed);
        tr.dataset.line = p.line;
      }
    }));
  } else {
    el.innerHTML = `<pre class="mono" style="padding:12px;margin:0;overflow:auto">${esc(f.diff)}</pre>`;
  }
  f.drawn = layout;
}

function setOpen(f, on) {
  const el = $('#f-' + f.i);
  if (!el) return;
  el.classList.toggle('shut', !on);
  $('.fold', el).setAttribute('aria-expanded', on);
  if (on) drawDiff(f);
}

function updateProgress() {
  const c = D.files.filter(isViewed).length;
  $('#progText').textContent = `${c} / ${D.files.length} viewed`;
  $('#progFill').style.width = `${D.files.length ? Math.round((c / D.files.length) * 100) : 0}%`;
  D.files.forEach(f => {
    const fi = $(`.fi[data-i="${f.i}"]`);
    if (fi) fi.classList.toggle('done', isViewed(f));
    const cb = $(`#f-${f.i} .vw input`);
    if (cb) cb.checked = isViewed(f);
  });
}

function setLayout(l) {
  layout = l;
  save('review-guide-v2:layout', l);
  $$('#layoutSeg button').forEach(b => b.setAttribute('aria-pressed', b.dataset.l === l));
  D.files.forEach(f => { if (!$('#f-' + f.i)?.classList.contains('shut')) drawDiff(f); });
}

window.openFileInDiff = function(idx, line) {
  switchView('diff');
  const f = D.files[idx];
  if (!f) return;
  setOpen(f, true);
  $$('.file.flash-card').forEach(x => x.classList.remove('flash-card'));
  const cardEl = $('#f-' + f.i);
  cardEl.classList.add('flash-card');
  const pane = $('#diffMain');
  const target = (line && $(`#f-${f.i} tr[data-line="${line}"]`)) || cardEl;
  const top = target.getBoundingClientRect().top - pane.getBoundingClientRect().top + pane.scrollTop - (line ? pane.clientHeight * 0.35 : 16);
  pane.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
  $$('.fi.cur').forEach(x => x.classList.remove('cur'));
  $(`.fi[data-i="${f.i}"]`)?.classList.add('cur');
};

window.showInGraph = function(id) {
  if (nodeById[id]?.skim && hideSkim) {
    hideSkim = false;
    $('#skimBtn').setAttribute('aria-pressed', 'false');
  }
  switchView('graph');
  selectNode(id);
};

// VERIFICATION STRIP (unique cross-model provenance & adversarial catch summary)
function renderVerifyStrip() {
  const r = D.roles || {};
  const totalBlock = rounds.reduce((s, x) => s + (x.blocking || 0), 0);
  const totalFix = rounds.reduce((s, x) => s + (x.should_fix || 0), 0);
  const openCount = notes.filter(p => !p.fixed).length;
  const roleTag = (lbl, entry) => `<span class="v-role"><span>${lbl}</span>${esc(entry?.agent || 'agent')}</span>`;
  $('#verifyStrip').innerHTML = `
    <div class="v-chain">
      ${roleTag('Plan', r.planner)}<span class="v-arrow">→</span>
      ${roleTag('Build', r.builder)}<span class="v-arrow">→</span>
      ${roleTag('Review', r.reviewer)}
    </div>
    <div class="v-metrics">
      ${rounds.length ? `<span><b>${rounds.length}</b> rounds</span>` : ''}
      ${totalBlock ? `<span><b>${totalBlock}</b> blocking caught</span>` : ''}
      ${totalFix ? `<span><b>${totalFix}</b> should-fix caught</span>` : ''}
      <span><b>${openCount}</b> open notes</span>
    </div>
    <button class="v-audit-link" onclick="switchView('audit')">Gate receipt · ${esc((D.tree || 'CLEAN').slice(0, 8))} →</button>
  `;
}

// AUDIT VIEW
function renderAudit() {
  const r = D.roles || {};
  const roleBox = (num, label, entry, desc) => `
    <div class="role-card">
      <div class="role-k">${num} · ${label}</div>
      <div class="role-m">${esc(entry?.agent ? `${entry.agent} / ${entry.model}` : 'Configured')}</div>
      <div class="role-d">${esc(desc)}</div>
    </div>`;

  const roundBadge = st => st === 'CLEAN' ? 'b-ok' : st === 'NEEDS_DECISION' ? 'b-purple' : st === 'INCOMPLETE' ? 'b-muted' : 'b-warn';

  $('#auditInner').innerHTML = `
    <div class="pipeline-strip">
      ${roleBox('1', 'Planner', r.planner, 'Read-only discovery, field refs & spec contract')}
      ${roleBox('2', 'Builder', r.builder, 'Implements slices & repairs reviewer findings')}
      ${roleBox('3', 'Reviewer', r.reviewer, 'Independent read-only cross-model review')}
      <div class="role-card">
        <div class="role-k">4 · Push Gate</div>
        <div class="role-m" style="color:var(--ok)">Receipt Verified</div>
        <div class="role-d">Tree ${esc((D.tree || '').slice(0, 12) || 'verified')} matched CLEAN receipt</div>
      </div>
    </div>
    <div class="audit-grid">
      <div class="panel">
        <h3>Review rounds (${rounds.length})</h3>
        ${rounds.map(x => `
          <div class="round-row">
            <span class="mono" style="font-weight:600">Round ${esc(x.round)}</span>
            <span class="mono dim" style="font-size:11.5px">${esc(x.snapshot.slice(0, 8))}</span>
            <span class="dim">${x.blocking} blocking · ${x.should_fix} should-fix · <span class="mono" style="font-size:11px">${esc(x.date)}</span></span>
            <span class="badge ${roundBadge(x.status)}">${esc(x.status)}</span>
          </div>`).join('') || '<div class="dim">No round history found in outcomes.csv.</div>'}
      </div>
      <div class="panel">
        <h3>Gate &amp; check receipts</h3>
        ${checks.map(c => {
          const ok = /\bpass|accepted|equal|0 new|captured/i.test(c.result || '');
          return `<div class="check-row">
            <div class="check-top"><span class="check-cmd">${esc(c.cmd)}</span><span class="badge ${ok ? 'b-ok' : 'b-muted'}">${ok ? 'PASS' : 'INFO'}</span></div>
            <div class="check-res">${esc(c.result)}</div>
          </div>`;
        }).join('')}
        <div class="kv-row"><span class="dim">Base commit</span><span class="mono" title="${esc(D.base || '')}">${esc(String(D.base || '—').slice(0, 12))}</span></div>
        <div class="kv-row"><span class="dim">Reviewed tree</span><span class="mono">${esc(D.tree || '—')}</span></div>
        <div class="kv-row"><span class="dim">Receipt timestamp</span><span class="mono">${esc(D.receipt?.at || '—')}</span></div>
        <div class="kv-row"><span class="dim">Workflow hash</span><span class="mono">${esc(rounds[rounds.length - 1]?.workflow || '—')}</span></div>
      </div>
    </div>`;
}

// View switching
window.switchView = function(v) {
  activeView = v;
  $$('#viewSeg button').forEach(b => b.setAttribute('aria-selected', b.dataset.view === v));
  $$('.view').forEach(el => el.classList.toggle('active', el.id === 'view-' + v));
  if (v === 'graph') requestAnimationFrame(drawEdges);
};

// Wire controls
$$('#viewSeg button').forEach(b => b.addEventListener('click', () => switchView(b.dataset.view)));
$('#themeBtn').addEventListener('click', () => applyTheme(theme === 'dark' ? 'light' : 'dark'));
$('#skimBtn').addEventListener('click', function() {
  hideSkim = !hideSkim;
  this.setAttribute('aria-pressed', hideSkim);
  selectNode(selectedId);
});
$('#connBtn').addEventListener('click', function() {
  connectedOnly = !connectedOnly;
  this.setAttribute('aria-pressed', connectedOnly);
  selectNode(selectedId);
});
$('#resetBtn').addEventListener('click', () => {
  connectedOnly = false;
  $('#connBtn').setAttribute('aria-pressed', 'false');
  selectNode(null);
});

renderVerifyStrip();
renderGraph();
renderDiffView();
renderAudit();
diffsReady = true;
D.files.forEach(f => setOpen(f, !f.skim && !isViewed(f)));
updateProgress();
setLayout(layout);
selectNode(selectedId);

document.addEventListener('click', e => {
  const t = e.target;
  let b;
  if (b = t.closest('#layoutSeg button')) return setLayout(b.dataset.l);
  if (b = t.closest('.rail-tabs button')) {
    $$('.rail-tabs button').forEach(x => x.setAttribute('aria-selected', x.dataset.t === b.dataset.t));
    $$('.rail-pane').forEach(p => p.hidden = p.dataset.p !== b.dataset.t);
    return;
  }
  if (b = t.closest('.fi')) return openFileInDiff(Number(b.dataset.i));
  if (b = t.closest('.fold')) {
    const f = D.files[Number(b.closest('.file').id.slice(2))];
    return setOpen(f, b.getAttribute('aria-expanded') !== 'true');
  }
  if (b = t.closest('button.chip')) {
    const k = b.dataset.k, box = $('.decnotes', b.closest('.file'));
    const had = $(`[data-k="${CSS.escape(k)}"]`, box);
    b.classList.toggle('on', !had);
    if (had) return had.remove();
    box.insertAdjacentHTML('beforeend', `<div class="callout dec" data-k="${esc(k)}"><span class="badge b-purple">${esc(k)}</span><span>${esc(D.decisions[k] || 'Not in decisions.md')}</span></div>`);
  }
});

document.addEventListener('change', e => {
  const c = e.target.closest('.vw input');
  if (!c) return;
  const f = D.files[Number(c.closest('.file').id.slice(2))];
  if (c.checked) viewed[f.path] = f.h; else delete viewed[f.path];
  save(KEY, viewed);
  updateProgress();
  setOpen(f, !c.checked);
});

let cur = 0;
addEventListener('keydown', e => {
  if (activeView !== 'diff' || e.metaKey || e.ctrlKey || e.altKey || /INPUT|TEXTAREA|SELECT/.test(e.target.tagName)) return;
  if (e.key === 'j' || e.key === 'k') {
    cur = Math.min(D.files.length - 1, Math.max(0, cur + (e.key === 'j' ? 1 : -1)));
    openFileInDiff(cur);
  } else if (e.key === 'v') {
    const f = D.files[cur];
    if (isViewed(f)) delete viewed[f.path]; else viewed[f.path] = f.h;
    save(KEY, viewed);
    updateProgress();
    setOpen(f, !isViewed(f));
  }
});

addEventListener('resize', () => { if (activeView === 'graph') drawEdges(); });
</script>
</body>
</html>
"""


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
    assert gated_operations("cd /r && git push", "/w") == [("/r", "", ("HEAD",))]
    assert gated_operations('REVIEW_GATE_SKIP="ok by user" git push', "/w") == [("/w", "ok by user", ("HEAD",))]
    assert gated_operations("git -C /r push origin other:main", "/w") == [("/r", "", ("other",))]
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
    global CONFIG, SCRATCH, RECEIPTS, TICKET_DIR, REVIEW_SKILLS
    CONFIG = tomllib.loads((HERE / "gates.toml").read_text())  # the user's gates.local.toml must not fail this test
    TICKET_DIR, REVIEW_SKILLS = re.compile(CONFIG["ticket"]), CONFIG["review_skills"]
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
    # t3: the message is the second positional; `-` is readable only from a `< file` redirect
    start = 't3 thread start . - --title "t r2" --model m --option effort=low --wait --json'  # no --provider: no role check
    assert t3_briefs(f"{start} < {tmp}/brief.md", "/w") == ["Run $review-loop round 2\n"]
    assert t3_briefs(f"cd {tmp} && ~/.t3/bin/t3 thread send mcp:x - --wait <fix.md", "/w") == ["fix F3 from round 2\n"]
    assert t3_briefs("t3 thread start --title x . 'Run review-loop'", "/w") == ["Run review-loop"]
    assert t3_briefs(f"cat {tmp}/brief.md | {start}", "/w") == [None]
    assert t3_briefs(f"{start} <<EOF\nRun review-loop\nEOF", "/w") == [None]
    assert t3_briefs(f"{start} < {tmp}/missing.md", "/w") == [None]
    assert t3_briefs("t3 thread show mcp:x --json", "/w") == [] and t3_briefs("t3 serve", "/w") == []
    assert "Checkout:" in gate_reason(f"{start} < {tmp}/brief.md", "/w")
    assert "can't read" in gate_reason(f"cat {tmp}/brief.md | {start}", "/w")
    assert gate_reason(f"t3 thread send mcp:x - < {tmp}/fix.md", "/w") is None  # a repair brief isn't a review brief
    # t3 role policy, from a fixed roles copy so local roles can't change the checks
    roles = {"builder": {"agent": "claude", "model": "c1", "effort": "medium", "efforts": ["high"]},
             "reviewer": {"agent": "codex", "model": "x1", "effort": "medium"}}
    prov = {"claude": "claudeAgent", "codex": "my-codex"}
    rp = lambda c: t3_role_problem(c, "/w", roles, prov)
    assert rp("t3 thread start . hi --provider claudeAgent --model c1 --option effort=high") is None
    assert rp("t3 thread start . hi --provider=my-codex --model=x1 --option=effort=medium") is None
    assert "has no role" in rp("t3 thread start . hi --provider claudeAgent --model c9 --option effort=high")
    assert "isn't allowed" in rp("t3 thread start . hi --provider my-codex --model x1 --option effort=low")
    assert "--option effort=medium" in rp("t3 thread start . hi --provider claudeAgent --model c1")
    assert "name the codex model" in rp("t3 thread start . hi --provider my-codex")
    assert "fast mode" in rp("t3 thread start . hi --provider my-codex --model x1 --option effort=medium --option fastMode=true")
    assert rp("t3 thread start . hi --provider opencode --model anything") is None  # no role: left alone
    assert rp("t3 thread start . hi") is None and rp("t3 thread send mcp:x hi --provider my-codex") is None
    assert "Checkout:" in dispatch_problem("Run $review-loop round 3 for ABC-1")
    global ROOT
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
    # on_release: a branch on a release branch's own commits passes, one cut from main doesn't.
    r = Path(tempfile.mkdtemp())
    g = lambda *a: git(r, "-c", "user.name=t", "-c", "user.email=t@t", *a)
    g("init", "-q", "-b", "main")
    g("commit", "-q", "--allow-empty", "-m", "a")
    g("update-ref", "refs/remotes/origin/main", "HEAD")
    g("checkout", "-q", "-b", "rel")
    g("commit", "-q", "--allow-empty", "-m", "release only")
    g("update-ref", "refs/remotes/origin/release/x", "HEAD")
    g("checkout", "-q", "-b", "pick")
    g("commit", "-q", "--allow-empty", "-m", "pick")
    assert on_release(r)
    g("checkout", "-q", "-b", "feature", "main")
    g("commit", "-q", "--allow-empty", "-m", "feature")
    assert not on_release(r)
    # already_reviewed: a rebased or ported change, a lower stacked branch, and a trivial post-CLEAN delta pass; other code doesn't.
    RECEIPTS, real_receipts = Path(tempfile.mkdtemp()), RECEIPTS
    SCRATCH, real_scratch = Path(tempfile.mkdtemp()), SCRATCH
    origin = "git@github.com:Client/app.git"
    g("checkout", "-q", "-b", "feat", "main")
    (r / "f.py").write_text("x = 1\n")
    (r / "tests").mkdir()
    (r / "tests" / "test_f.py").write_text("def test_f():\n    a, b = [1, 2]\n    assert a == 1\n")
    g("add", "f.py", "tests/test_f.py")
    g("commit", "-q", "-m", "lower")
    (r / "f.py").write_text("x = 1\ny = 2\n")
    g("commit", "-q", "-am", "top")
    top = git(r, "rev-parse", "HEAD^{tree}")
    (RECEIPTS / top).write_text(json.dumps({"ticket": "TRIV-1", "repo": origin, "scope": "ticket", "patch": patch_key(r, "HEAD", top)}))
    assert already_reviewed(r, "HEAD~1", origin) == f"ancestor of reviewed tree {top[:12]}"
    # Trivial post-CLEAN delta passes only with CLEAN outcomes + passing checks.py for the same ticket
    (r / "tests" / "test_f.py").write_text("def test_f():\n    a, b = (1, 2)\n    assert a is not None\n    assert a == 1\n")
    g("commit", "-q", "-am", "pre-commit lint fix")
    triv_tree = git(r, "rev-parse", "HEAD^{tree}")
    assert already_reviewed(r, "HEAD", origin) is None  # no outcomes.csv / checks receipt yet
    tfolder = SCRATCH / "TRIV-1"
    (tfolder / "checks").mkdir(parents=True)
    (tfolder / "outcomes.csv").write_text(f"2026-12-14,TRIV-1,app,1,{top[:12]},0,0,0,0,0,CLEAN,,,,\n")
    assert already_reviewed(r, "HEAD", origin) is None  # checks.py not yet run on triv_tree
    (tfolder / "checks" / "app-result.json").write_text(json.dumps({"tree": triv_tree, "ok": True}))
    assert already_reviewed(r, "HEAD", origin) == f"trivial delta (3 test/doc lines) from reviewed tree {top[:12]}"
    # A later FINDINGS round blocks the trivial delta carry-over
    with open(tfolder / "outcomes.csv", "a") as fh:
        fh.write(f"2026-12-14,TRIV-1,app,2,{triv_tree[:12]},1,0,0,0,0,FINDINGS,,,,\n")
    assert already_reviewed(r, "HEAD", origin) is None
    (tfolder / "outcomes.csv").write_text(f"2026-12-14,TRIV-1,app,1,{top[:12]},0,0,0,0,0,CLEAN,,,,\n")
    # A prod runtime edit after CLEAN is rejected even with passing checks.py
    (r / "f.py").write_text("x = 1\ny = 3\n")
    g("commit", "-q", "-am", "prod edit")
    prod_tree = git(r, "rev-parse", "HEAD^{tree}")
    (tfolder / "checks" / "app-result.json").write_text(json.dumps({"tree": prod_tree, "ok": True}))
    assert already_reviewed(r, "HEAD", origin) is None
    g("reset", "-q", "--hard", "HEAD~2")
    g("checkout", "-q", "main")
    (r / "g.py").write_text("z = 3\n")
    g("add", "g.py")
    g("commit", "-q", "-m", "main moves")
    g("update-ref", "refs/remotes/origin/main", "HEAD")
    g("checkout", "-q", "-b", "rebased")
    g("cherry-pick", "feat~1", "feat")
    assert already_reviewed(r, "HEAD", origin) == f"same change as reviewed tree {top[:12]}"
    (r / "f.py").write_text("x = 1\ny = 3\n")
    g("commit", "-q", "-am", "edit")
    assert already_reviewed(r, "HEAD", origin) is None
    assert already_reviewed(r, "HEAD", "git@github.com:Client/fork.git") is None
    (RECEIPTS / top).write_text(json.dumps({"ticket": "TRIV-1", "repo": origin, "scope": "slice", "patch": "x"}))
    assert already_reviewed(r, "feat~1", origin) is None  # a slice receipt never authorizes a push
    shutil.rmtree(RECEIPTS)
    shutil.rmtree(SCRATCH)
    RECEIPTS, SCRATCH = real_receipts, real_scratch
    shutil.rmtree(r)
    # A default branch named develop: the rebase hash and release picks follow origin/HEAD, not origin/main.
    r = Path(tempfile.mkdtemp())
    g("init", "-q", "-b", "develop")
    g("commit", "-q", "--allow-empty", "-m", "a")
    g("update-ref", "refs/remotes/origin/develop", "HEAD")
    g("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/develop")
    g("checkout", "-q", "-b", "feat")
    (r / "f.py").write_text("x = 1\n")
    g("add", "f.py")
    g("commit", "-q", "-m", "feat")
    key = patch_key(r, "HEAD", git(r, "rev-parse", "HEAD^{tree}"))
    assert key
    g("checkout", "-q", "develop")
    (r / "g.py").write_text("z = 3\n")
    g("add", "g.py")
    g("commit", "-q", "-m", "develop moves")
    g("update-ref", "refs/remotes/origin/develop", "HEAD")
    g("checkout", "-q", "-b", "rebased")
    g("cherry-pick", "feat")
    assert patch_key(r, "HEAD", git(r, "rev-parse", "HEAD^{tree}")) == key
    g("checkout", "-q", "-b", "pick", "develop~1")
    g("cherry-pick", "-x", "develop")  # -x: a new commit, not the same one
    assert is_release_pick(r)
    g("checkout", "-q", "feat")
    assert not is_release_pick(r)
    shutil.rmtree(r)
    # archive: files by the recorded origin, else where the ticket was archived before, else unsorted.
    SCRATCH, scratch = ROOT / "tmp", SCRATCH
    for name, origin in (("AB-1", "git@github.com:ClientA/x.git"), ("AB-2", None), ("AB-3", None), ("notes", None)):
        (SCRATCH / name).mkdir(parents=True)
        (SCRATCH / name / "outcomes.csv").write_text(f"2026-11-22,{name},x,1\n")
        if origin:
            (SCRATCH / name / "x.origin").write_text(origin + "\n")
    (ROOT / "clients" / "clientb" / "tickets" / "AB-2").mkdir(parents=True)
    (SCRATCH / "EVAL-1").mkdir()
    (SCRATCH / "EVAL-1" / EVAL_MARK).write_text("")
    (SCRATCH / "EVAL-1" / "outcomes.csv").write_text("2026-11-22,EVAL-1,x,1\n")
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
    assert push_refs(["origin", "other:main"]) == ("other",)
    assert push_refs(["-u", "origin", "+feat"]) == ("feat",)
    assert push_refs(["origin", ":old-branch"]) == ("HEAD",)
    with tempfile.TemporaryDirectory() as td:
        tf = Path(td)
        assert "no outcomes.csv" in outcomes_clean_problem(tf, "app", t)
        (tf / "outcomes.csv").write_text(f"2026-12-10,T-1,app,1,{t[:12]},1,0,0,0,0,FINDINGS,,,,\n")
        assert "not CLEAN" in outcomes_clean_problem(tf, "app", t)
        (tf / "outcomes.csv").write_text(f"2026-12-10,T-1,app,1,{t[:12]},1,0,0,0,0,CLEAN,,,,\n")
        assert "blocking" in outcomes_clean_problem(tf, "app", t)
        (tf / "outcomes.csv").write_text(f"2026-12-10,T-1,app,1,{t[:12]},0,0,0,0,0,CLEAN,,,,\n")
        assert outcomes_clean_problem(tf, "app", t) is None
        # Slice receipts must not authorize git push / PR creation.
        old_rec = RECEIPTS
        RECEIPTS = tf / "receipts"
        RECEIPTS.mkdir()
        origin = "git@github.com:Client/app.git"
        (RECEIPTS / t).write_text(json.dumps({"repo": origin, "scope": "slice"}))
        assert not has_receipt(t, origin)
        (RECEIPTS / t).write_text(json.dumps({"repo": origin, "scope": "integration"}))
        assert has_receipt(t, origin)
        (RECEIPTS / t).write_text(json.dumps({"repo": origin, "scope": "ticket"}))
        assert has_receipt(t, origin)
        RECEIPTS = old_rec
        (tf / "roles.toml").write_text(
            '[builder]\nagent = "claude"\nmodel = "m1"\nefforts = ["high"]\n[host]\nstart = "s"\n')
        (tf / "roles.local.toml").write_text(
            '[builder]\nmodel = "m2"\nefforts = ["high", "max"]\n')
        parsed = _parse_roles(tf / "roles.toml")
        assert parsed == {"builder": {"agent": "claude", "model": "m2", "efforts": ["high", "max"]}}, parsed
        out_csv = tf / "out.csv"
        out_csv.write_text(
            f"date,ticket,repo,round,snapshot\n"
            f"2026-12-10,T-1,app,1,{t[:12]} extra,0,1,0,0,0,FINDINGS,,,,abcd1234\n"
            f"2026-12-10,T-1,other,1,{t[:12]},0,0,0,0,0,CLEAN,,,,abcd1234\n")
        assert len(_parse_outcomes(out_csv)) == 2
        got_rows = _parse_outcomes(out_csv, "app")
        assert len(got_rows) == 1 and got_rows[0]["should_fix"] == 1 and got_rows[0]["workflow"] == "abcd1234", got_rows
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


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        hook()
    elif args[0] == "archive":
        archive()
    elif args[0] == "test":
        selftest()
    elif args[:2] == ["receipt", "--ticket"] and len(args) in (3, 5):
        scope = args[4] if len(args) == 5 and args[3] == "--scope" else ("ticket" if len(args) == 3 else None)
        if not scope:
            sys.exit(__doc__)
        receipt(args[2], scope)
    elif args[:2] == ["guide", "--ticket"] and len(args) == 3:
        guide(args[2])
    else:
        sys.exit(__doc__)
