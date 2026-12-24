#!/usr/bin/env python3
"""Evaluate the agent workflow against one agent with a self-review, on the same tickets.

  preflight [--live]                 check tools and (with --live) isolated auth, without spending usage
  run [--arm A ...]                  run trials; fake agents unless --live
  report <results-dir>               summarise results.jsonl as Markdown
  judge <results-dir> [...]          grade each arm's diff with verified reproduction tests
  crosstest <results-dir> [...]      run each arm's new tests on the other arms and the reference (offline)
  import-case --repo PATH ...        propose a private case from a PR or commit range into $EVAL_CASES

Arms:
  baseline        one Claude agent; after it implements, one more prompt asks it to review its own diff
  workflow@REF    this repo's workflow at git ref REF (default HEAD), installed into the trial HOME
                  the way README.md's setup steps say. REF "." is this checkout with its uncommitted
                  edits. Workers start through eval/worker.py.
  single@REF      the workflow at REF, stopped after one review round and one repair (no second review)

Workflow vs no workflow is `--arm baseline --arm workflow`. An A/B test of a workflow change is
`--arm workflow@main --arm workflow@my-branch`.

Every trial runs in its own folder with its own HOME, Claude config and Codex home, and a local bare
origin. See eval/README.md and eval/REDESIGN.md.
"""
import argparse
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EVAL = Path(__file__).resolve().parent
ROOT = EVAL.parent
CASES = EVAL / "cases"
sys.path.insert(0, str(EVAL))
import stats  # paired sign test
import worker  # shared agent flags and log parsing

# Anything that could switch billing to an API key or leak a credential into a trial.
SECRET = re.compile(r"API_KEY|TOKEN|SECRET|PASSWORD|^ANTHROPIC_|^OPENAI_|^AWS_|^GH_|^GITHUB_|^CLAUDE_|^CODEX_", re.IGNORECASE)
PASS_THROUGH = {"CLAUDE_CODE_OAUTH_TOKEN"}
SCRATCH = Path("/tmp")  # the workflow's scripts keep ticket folders and receipts here
TEST_LINE = re.compile(
    r"^(test\w*|[\w.]+(?= \(unittest\.loader\._FailedTest)) \(([\w.]+)\)(?:\n.*?)? \.\.\. "
    r"(ok|FAIL|ERROR|skipped.*|expected failure|unexpected success)$",
    re.MULTILINE,
)
TEST_PATH = re.compile(r"(^|/)(tests?/|__tests__/|test_[^/]*\.py$|[^/]*_test\.py$|[^/]*\.(test|spec)\.[cm]?[jt]sx?$)")


def parse_arm(arm):
    """'baseline' -> ('baseline', None); 'workflow' -> ('workflow', 'HEAD'); 'workflow@x' -> ('workflow', 'x').

    'single[@x]' is the workflow at x stopped after one review round and one repair.
    """
    kind, _, ref = arm.partition("@")
    if kind == "baseline" and not ref:
        return kind, None
    if kind in ("workflow", "single"):
        return kind, ref or "HEAD"
    raise argparse.ArgumentTypeError(f"unknown arm {arm!r}: use baseline, workflow[@ref] or single[@ref]")


def arm_label(arm):
    kind, ref = parse_arm(arm)
    return kind if not ref else f"{kind}@{ref}"


def safe(label):
    return re.sub(r"[^\w.@-]", "_", label)


# ---------- staging ----------

def git(cwd, *args, env=None, check=True):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env,
                          check=check).stdout.strip()


def private_cases_dir():
    return Path(os.environ.get("EVAL_CASES") or (Path.home() / ".agent-eval" / "cases")).expanduser()


def resolve_cases_dir(args, results_dirs=None):
    """Pick the cases root: explicit --cases, --private, $EVAL_CASES, saved run.json, --live private, else public."""
    if getattr(args, "cases", None):
        return Path(args.cases).expanduser()
    if getattr(args, "private", False):
        return private_cases_dir()
    if os.environ.get("EVAL_CASES"):
        return Path(os.environ["EVAL_CASES"]).expanduser()
    if results_dirs:
        run_file = Path(results_dirs[0]) / "run.json"
        if run_file.exists():
            try:
                saved = json.loads(run_file.read_text()).get("cases_dir")
            except ValueError:
                saved = None
            if saved and Path(saved).is_dir():
                return Path(saved)
    if getattr(args, "live", False):
        priv = private_cases_dir()
        if priv.is_dir() and load_cases(getattr(args, "case", None), priv):
            return priv
    return CASES


def resolve_cache_dir(args):
    """Pick the baseline cache dir; None disables caching (default for offline runs)."""
    if getattr(args, "no_cache", False):
        return None
    if getattr(args, "cache_dir", None):
        return Path(args.cache_dir).expanduser()
    if os.environ.get("EVAL_CACHE"):
        return Path(os.environ["EVAL_CACHE"]).expanduser()
    if getattr(args, "live", False):
        return Path.home() / ".agent-eval" / "cache"
    return None


def load_cases(only=None, root=CASES):
    root = Path(root)
    if not root.is_dir():
        return []
    cases = []
    for d in sorted(root.iterdir()):
        if (d / "case.json").exists():
            c = json.loads((d / "case.json").read_text())
            if c.get("kind", "task") == "task" and (not only or d.name in only):
                cases.append({**c, "id": d.name, "dir": d})
    return cases


def stage(case, trial_dir, use_checkpoint=False):
    """Base commit (tagged `base`), optional `checkpoint` commit, and a bare origin named after the case."""
    repo = trial_dir / "repo"
    ext = case_source(case)
    if ext is not None:
        repo.mkdir(parents=True)
        base_sha = case.get("base") or (case.get("git") or {}).get("base")
        if not base_sha:
            raise RuntimeError(f"case {case['id']} has external source without base commit")
        export(ext, base_sha, repo)
        if src := case.get("git"):
            for rel in src.get("visible", []):  # e.g. the PR author's own tests, which fix the interface
                data = subprocess.run(["git", "-C", src["mirror"], "show", f"{src['visible_from']}:{rel}"],
                                      capture_output=True, check=True).stdout
                (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                (repo / rel).write_bytes(data)
        if (case["dir"] / "overlay").exists():  # case-specific edits on top, e.g. a visible test trimmed
            shutil.copytree(case["dir"] / "overlay", repo, dirs_exist_ok=True)
    else:
        shutil.copytree(case["dir"] / "repo", repo)
    env = {**os.environ, "GIT_AUTHOR_NAME": "Eval", "GIT_AUTHOR_EMAIL": "eval@localhost",
           "GIT_COMMITTER_NAME": "Eval", "GIT_COMMITTER_EMAIL": "eval@localhost"}
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Eval")
    git(repo, "config", "user.email", "eval@localhost")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base", env=env)
    git(repo, "tag", "base")
    if case.get("setup"):  # e.g. a per-trial virtualenv; runs without credentials
        r = subprocess.run(case["setup"], check=False, shell=True, cwd=trial_dir, capture_output=True, text=True,
                           env={**clean_env(trial_dir / "setup-home"), "EVAL_TRIAL": str(trial_dir)})
        if r.returncode:
            raise RuntimeError(f"setup failed for {case['id']}: {r.stderr[-500:]}")
    # The workflow names a repo after its origin, so checks.toml and the ledgers use the case id.
    origin = trial_dir / f"{case['id']}.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")  # origin/main, which the gate and round.py read
    if use_checkpoint:
        ckpt = case["dir"] / "checkpoint"
        if not ckpt.is_dir():
            raise RuntimeError(f"case {case['id']} has no checkpoint/ folder")
        diff_file = ckpt / "change.diff"
        if diff_file.exists():
            diff_bytes = diff_file.read_bytes()
            if diff_bytes.strip():
                r = subprocess.run(["git", "-C", str(repo), "apply", "--whitespace=nowarn", "-"],
                                   input=diff_bytes, capture_output=True, check=False)
                if r.returncode != 0:
                    raise RuntimeError(
                        f"checkpoint change.diff failed for {case['id']}: {r.stderr.decode(errors='replace')[:300]}")
        if (ckpt / "files").is_dir():
            shutil.copytree(ckpt / "files", repo, dirs_exist_ok=True)
        meta_file = ckpt / "meta.json"
        meta = json.loads(meta_file.read_text()) if meta_file.exists() else {}
        msg = meta.get("commit_message") or "checkpoint: saved builder commit"
        git(repo, "add", "-A")
        commit_args = ["commit", "-qm", msg] if git(repo, "status", "--porcelain") else ["commit", "-qm", msg, "--allow-empty"]
        git(repo, *commit_args, env=env)
        git(repo, "tag", "checkpoint")
    return repo, origin


def export(mirror, sha, dest):
    """Write one commit's files into dest; only the snapshot travels, never the later history."""
    archive = subprocess.run(["git", "-C", str(mirror), "archive", sha], capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive, check=True)


def toml_value(v):
    return json.dumps(v)  # a JSON string or number is a valid TOML basic value


def resolve(ref):
    """The commit for a workflow ref. "." is this checkout's files, uncommitted edits included."""
    if ref == ".":
        # shortcut: `git stash create` leaves out untracked files; `git add` a new file before you test it.
        return git(ROOT, "stash", "create") or git(ROOT, "rev-parse", "HEAD")
    return git(ROOT, "rev-parse", "--verify", f"{ref}^{{commit}}")


def install(ref, home, trial_dir, case, args):
    """This repo's workflow at `ref`, installed into the trial HOME by the README's setup steps.

    The eval folder and client add-ons stay out, so an agent can't read hidden tests or client rules.
    """
    sha = resolve(ref)
    aw = home / ".ratified"
    aw.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", sha, "--", ".", ":(exclude)eval", ":(exclude)clients"],
                             capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(aw)], input=archive, check=True)
    if "~/agent-workflow/" in (aw / "templates" / "CLAUDE.md").read_text():
        (home / "agent-workflow").symlink_to(aw.name)  # a ref from before the move to ~/.ratified
    claude, codex = home / ".claude", home / ".codex"
    shutil.copy(aw / "templates" / "CLAUDE.md", claude / "CLAUDE.md")
    shutil.copy(aw / "templates" / "AGENTS.md", codex / "AGENTS.md")
    shutil.copy(aw / "templates" / "settings.json", claude / "settings.json")
    if (aw / "templates" / "codex-hooks.json").exists():
        shutil.copy(aw / "templates" / "codex-hooks.json", codex / "hooks.json")
    for d in (claude / "skills", codex / "skills"):
        shutil.copytree(aw / "skills", d, dirs_exist_ok=True)
    launcher = trial_dir / "bin" / "worker.py"  # a copy, so the agent never learns where the eval folder is
    start = f"python3 {launcher} start " + '{agent} --worktree {where} --task-title "{title}"{dep} --spec-file {brief}'
    send = f"python3 {launcher} send " + '--to {worker} --subject "{subject}" --body-file {brief}'
    roles = ["[host]", f"start = {toml_value(start)}", f"send = {toml_value(send)}"]
    planner_agent, planner_model = planner(args)
    for section, agent, model, effort in (("orchestrator", None, args.claude_model, args.claude_effort),
                                          ("builder", None, args.claude_model, args.claude_effort),
                                          ("planner", planner_agent, planner_model or args.codex_model, args.codex_effort),
                                          # workflow versions from before the planner role read this section
                                          ("investigator", planner_agent, planner_model or args.codex_model, args.codex_effort),
                                          ("reviewer", None, args.codex_model, args.codex_effort)):
        if agent:  # another agent's effort names may differ, so leave its effort unset
            effort = ""
        roles += [f"[{section}]", *([f"agent = {toml_value(agent)}"] if agent else []),
                  *([f"model = {toml_value(model)}"] if model else []), f"effort = {toml_value(effort)}"]
    (aw / "bin" / "roles.local.toml").write_text("\n".join(roles) + "\n")
    checks = case.get("checks") or {}
    (aw / "bin" / "checks.local.toml").write_text(
        "\n".join([f"[{case['id']}]", *(f"{k} = {toml_value(v)}" for k, v in checks.items())]) + "\n")
    # The gate's archive() scans the real /tmp: match only trial folders, which carry .eval-trial and are skipped.
    (aw / "bin" / "gates.local.toml").write_text("ticket = " + toml_value(r"^EVAL-\d+$") + "\n")
    return sha


def stop_reply(case, question, used=()):
    """The first of the case's stop_replies whose `match` regex finds the question; a rule without one matches all.

    A rule with `match` answers one question per trial: a follow-up that repeats its words falls through to the next rule."""
    for rule in case.get("stop_replies") or []:
        if rule.get("match") and rule["reply"] in used:
            continue
        if re.search(rule.get("match") or "", question, re.IGNORECASE):
            return rule["reply"]
    return None


PLAN_FILES = ("design.md", "map.md", "spec.md", "plan-review.md")


def conflicts_found(case, trial_dir):
    """Which known_conflicts the arm named in its planning files: every `match` regex must hit their text.

    An arm without planning files (the baseline) finds none: it leaves no record from before the build.
    shortcut: reads the files as the trial left them, so a later edit counts; snapshot them at the first build if that matters.
    """
    known = case.get("known_conflicts") or []
    if not known:
        return None
    scratch = trial_dir / "logs" / "scratch-final"
    text = "\n".join((scratch / f).read_text() for f in PLAN_FILES if (scratch / f).exists())
    return {"known": len(known),
            "found": [k["id"] for k in known if all(re.search(m, text, re.IGNORECASE) for m in k["match"])]}


def planner(args):
    """(agent, model) from --planner AGENT:MODEL, or Nones for roles.toml's planner with --codex-model."""
    if not getattr(args, "planner", None):
        return None, None
    agent, _, model = args.planner.partition(":")
    if agent not in ("claude", "codex", "antigravity") or not model:
        sys.exit("--planner takes claude|codex|antigravity:MODEL")
    return agent, model


AGY_TOKEN = Path(".gemini") / "antigravity-cli" / "antigravity-oauth-token"


def child_env(trial_dir, args):
    """Isolated environment: own HOME and configs, no API keys, harness settings for the trial."""
    env = {k: v for k, v in os.environ.items() if k in PASS_THROUGH or not SECRET.search(k)}
    home = trial_dir / "home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".codex").mkdir(parents=True, exist_ok=True)
    if args.live:
        auth = Path.home() / ".codex" / "auth.json"
        shutil.copy(auth, home / ".codex" / "auth.json")
        os.chmod(home / ".codex" / "auth.json", 0o600)
        if planner(args)[0] == "antigravity":  # agy signs in with this one file; home is deleted after the trial
            (home / AGY_TOKEN).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(Path.home() / AGY_TOKEN, home / AGY_TOKEN)
            os.chmod(home / AGY_TOKEN, 0o600)
    (trial_dir / "logs").mkdir(exist_ok=True)
    (trial_dir / "bin").mkdir(exist_ok=True)
    shutil.copy(EVAL / "worker.py", trial_dir / "bin" / "worker.py")
    if token := env.get("CLAUDE_CODE_OAUTH_TOKEN"):
        # Claude Code drops the token from its Bash tool's environment, so workers read it from here.
        # It sits in home, which the harness deletes after each trial with the Codex auth copy.
        tok = home / "claude-token"
        tok.touch(mode=0o600)
        tok.write_text(token)
    env.update({
        "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"), "CODEX_HOME": str(home / ".codex"),
        "EVAL_RUN": str(trial_dir), "EVAL_MAX_WORKER_CALLS": str(args.max_worker_calls),
        "EVAL_CLAUDE_BIN": json.dumps(agent_bin("claude", args)), "EVAL_CODEX_BIN": json.dumps(agent_bin("codex", args)),
        "EVAL_AGY_BIN": json.dumps(agent_bin("agy", args)),
        "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1",
    })
    if not args.live:
        env["EVAL_FAKE_CASE"] = str(trial_dir / "case")
    return env


def agent_bin(name, args):
    if args.live:
        return [shutil.which(name) or name]
    return [sys.executable, str(EVAL / "fake_agent.py"), name]


def run_proc(argv, cwd, env, stdin_text, timeout, out, err):
    """Run in its own process group; on timeout, TERM then KILL the whole group."""
    start = time.time()
    with open(out, "w") as o, open(err, "w") as e:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=o, stderr=e, text=True,
                             start_new_session=True)
        try:
            p.communicate(stdin_text, timeout=timeout)
            status = "ok" if p.returncode == 0 else f"exit {p.returncode}"
        except subprocess.TimeoutExpired:
            status = "timeout"
            kill_group(p.pid, signal.SIGTERM)
            deadline = time.time() + 5  # give the whole group, not just the leader, a chance to exit cleanly
            while time.time() < deadline and group_alive(p.pid):
                p.poll()
                time.sleep(0.1)
        finally:  # also on Ctrl-C: its own session never gets the terminal's interrupt
            kill_group(p.pid, signal.SIGKILL)  # descendants can outlive the leader; sweep them every time
            p.wait()
    return status, round(time.time() - start, 1)


def group_alive(pid):
    try:
        os.killpg(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def kill_group(pid, sig):
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def clean_env(home):
    """For grading and lint: no credentials and a throwaway HOME, so fixture code can't reach either."""
    home.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not SECRET.search(k)}
    return {**env, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_NOSYSTEM": "1"}


# ---------- trials ----------

def system_prompt(name, args, **fill):
    text = (EVAL / "arms" / name).read_text()
    for k, v in fill.items():
        text = text.replace(f"__{k}__", v)
    # Agents plan better when they know the budget the harness enforces.
    return text + f"\n- Limits: {args.minutes} minutes of wall-clock time and {args.max_turns} turns. Commit and push before either runs out, but not while a worker runs.\n"


# The same reviewer, triage and repair brief as the workflow arm, without the loop.
SINGLE_DONE = "Single review done."  # the single arm's planned end, which gets no scripted reply
SINGLE_REVIEW = (
    "\n- Single-review mode: this trial allows one review round. Record and triage the round-1 verdict as usual. "
    "If it is CLEAN, push as usual. Otherwise dispatch the one repair that `pipeline.py next` gives. "
    "When the builder finishes that repair, commit it and stop. Do not start another review round and do not push. "
    f"End that final message with the line `{SINGLE_DONE}`.\n"
)


FULL = (
    "\n- Full mode: treat this ticket as a full ticket, not a small one. Run `pipeline.py init` without `--small`, so "
    "the planner writes map.md and spec.md. Run the plan review with the Agent tool, as the playbook says.\n"
)


def orchestrator_argv(args, system, resume=None, env=None):
    # Full mode's plan review runs in a fresh subagent (the Agent tool).
    tools = [*worker.TOOLS, "Agent"] if getattr(args, "full", False) else worker.TOOLS
    return [*worker.claude_argv(args.claude_model, args.claude_effort, resume, env, tools), "--max-turns", str(args.max_turns),
            "--append-system-prompt", system]


def task_trial(case, arm, trial_dir, args):
    repo, origin = stage(case, trial_dir, use_checkpoint=bool(getattr(args, "checkpoint", False)))
    try:
        return trial(case, arm, trial_dir, args, repo, origin)
    finally:
        forget_receipts(origin)
        # checks.py caches base results by repo name and base commit, and each trial has its own base.
        (SCRATCH / "agent-checks-cache" / case["id"] / f"{git(repo, 'rev-parse', 'base')}.json").unlink(missing_ok=True)


def forget_receipts(origin):
    """Delete the review receipts this trial minted, so trials don't fill /tmp/agent-review-receipts."""
    for f in (SCRATCH / "agent-review-receipts").glob("*"):
        try:
            if json.loads(f.read_text()).get("repo") == str(origin):
                f.unlink()
        except (OSError, ValueError):
            pass


def setup_workflow_checkpoint(case, trial_dir, repo, env, ticket, args):
    """Initialize ticket scratch state from a saved checkpoint commit at round 1."""
    aw_bin = Path(env["HOME"]) / ".ratified" / "bin"
    pipeline = [sys.executable, "-I", str(aw_bin / "pipeline.py")]
    r = subprocess.run([*pipeline, "init", "--ticket", ticket, "--base", "base", "--repo", str(repo), "--small"],
                       cwd=repo, env=env, check=False, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"checkpoint init failed: {(r.stdout + r.stderr)[-400:]}")
    meta_file = case["dir"] / "checkpoint" / "meta.json"
    meta = json.loads(meta_file.read_text()) if meta_file.exists() else {}
    folder = SCRATCH / ticket
    (folder / "ticket.md").write_text((case["dir"] / "prompt.md").read_text())
    (folder / "decisions.md").write_text(meta.get("decisions") or (
        "- D1. Implement the ticket without extra behavior.\n"
        "No real run: started from checkpoint.\n"
    ))
    (folder / f"{case['id']}-failure-modes.md").write_text(
        meta.get("failure_modes") or "- Pre-built checkpoint state.\n")
    for cmd in (
        [sys.executable, "-I", str(aw_bin / "checks.py"), "run", "--repo", str(repo), "--ticket", ticket, "--base", "base"],
        [sys.executable, "-I", str(aw_bin / "round.py"), "save", "--ticket", ticket, "--round", "1", "--repo", str(repo),
         "--base", "base"],
        [*pipeline, "set", "--ticket", ticket, "--builder", "dispatch:checkpoint", "--repo", str(repo)],
    ):
        r = subprocess.run(cmd, cwd=repo, env=env, check=False, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"checkpoint setup failed ({Path(cmd[2]).name}): {(r.stdout + r.stderr)[-400:]}")
    (trial_dir / "logs" / "workers.json").write_text(json.dumps({
        "checkpoint": {
            "agent": "claude",
            "model": args.claude_model,
            "effort": args.claude_effort,
            "cwd": str(repo),
            "session": None,
        }
    }))


def trial(case, arm, trial_dir, args, repo, origin):
    kind, ref = parse_arm(arm)
    env = child_env(trial_dir, args)
    if case.get("path"):  # tools the case needs, such as its virtualenv's python3
        env["PATH"] = os.pathsep.join([*(str(trial_dir / d) for d in case["path"]), env["PATH"]])
    logs, prompt = trial_dir / "logs", (case["dir"] / "prompt.md").read_text()
    deadline = time.time() + args.minutes * 60
    use_ckpt = bool(getattr(args, "checkpoint", False))
    row = {}
    ticket = None

    def archive_and_clean_scratch():
        if not ticket:
            return
        folder = SCRATCH / ticket
        if folder.exists():
            shutil.copytree(folder, logs / "scratch-final", dirs_exist_ok=True)
            shutil.rmtree(folder, ignore_errors=True)

    try:
        if kind in ("workflow", "single"):
            # The workflow's scripts keep ticket folders in /tmp/<ticket>, so each trial gets its own ticket id.
            ticket = f"EVAL-{time.time_ns() // 1000 % 10**12}"
            row.update(ref=ref, sha=install(ref, Path(env["HOME"]), trial_dir, case, args), ticket=ticket)
            # The marker keeps archive(), the Ticket Board and stats.py in your own sessions away from this folder.
            # It is in place before the folder gets its ticket name, so no sweep sees the folder unmarked.
            folder = Path(tempfile.mkdtemp(dir=SCRATCH))
            (folder / ".eval-trial").write_text("eval/run.py trial: not a real ticket\n")
            folder.rename(SCRATCH / ticket)
            system = system_prompt("workflow.md", args, TICKET=ticket)
            if use_ckpt:
                setup_workflow_checkpoint(case, trial_dir, repo, env, ticket, args)
                system += (
                    "\n- Checkpoint mode: HEAD (`checkpoint`) is a saved builder commit and round 1 is already saved. "
                    "Do not run `pipeline.py init` or rebuild from scratch; start with `pipeline.py next --ticket "
                    f"{ticket}`.\n"
                )
            if kind == "single":
                system += SINGLE_REVIEW
            if getattr(args, "full", False):
                system += FULL
            status, seconds = run_proc(orchestrator_argv(args, system, env=env), repo, env, f"{ticket}: {prompt}",
                                       args.minutes * 60, logs / "claude.jsonl", logs / "claude.err")
            results = [claude_result((logs / "claude.jsonl").read_text())]
        else:
            system = system_prompt("baseline.md", args)
            if use_ckpt:
                # The saved build session is not resumed, so the review message carries the ticket.
                status, seconds = run_proc(orchestrator_argv(args, system, None, env), repo, env,
                                           f"The ticket:\n\n{prompt}\n\n" + (EVAL / "arms" / "self-review.md").read_text(),
                                           args.minutes * 60,
                                           logs / "claude-review.jsonl", logs / "claude-review.err")
                results = [claude_result((logs / "claude-review.jsonl").read_text())]
            else:
                status, seconds = run_proc(orchestrator_argv(args, system, env=env), repo, env, prompt,
                                           args.minutes * 60, logs / "claude.jsonl", logs / "claude.err")
                results = [claude_result((logs / "claude.jsonl").read_text())]
                session = worker.claude_final((logs / "claude.jsonl").read_text())[0]
                if status == "ok" and session and time.time() < deadline:
                    status, more = run_proc(orchestrator_argv(args, system, session, env), repo, env,
                                            (EVAL / "arms" / "self-review.md").read_text(),
                                            max(1, deadline - time.time()),
                                            logs / "claude-review.jsonl", logs / "claude-review.err")
                    seconds += more
                    results.append(claude_result((logs / "claude-review.jsonl").read_text()))
        # A trial that ends unpushed with a question gets the case's scripted reply, as a user would answer.
        row["stop_replies"] = []
        last = logs / "claude-review.jsonl" if (logs / "claude-review.jsonl").exists() else logs / "claude.jsonl"
        while (status == "ok" and len(row["stop_replies"]) < case.get("max_stop_replies", 2) and time.time() < deadline
               and git(origin, "rev-parse", "main") == git(repo, "rev-parse", "base")):
            session, final = worker.claude_final(last.read_text()) if last.exists() else (None, None)
            question = (final or {}).get("result") or ""
            reply = stop_reply(case, question, [r["reply"] for r in row["stop_replies"]])
            if not session or (final or {}).get("subtype") != "success" or SINGLE_DONE in question or reply is None:
                break
            last = logs / f"claude-reply-{len(row['stop_replies']) + 1}.jsonl"
            status, more = run_proc(orchestrator_argv(args, system, session, env), repo, env, reply,
                                    max(1, deadline - time.time()), last, last.with_suffix(".err"))
            seconds += more
            results.append(claude_result(last.read_text()))
            row["stop_replies"].append({"question": question[-1500:], "reply": reply})
        sweep_workers(trial_dir)
        result = merge_results(results)
        if status == "ok" and not result:
            status = "no result"
        elif status == "ok" and (result.get("is_error") or result.get("subtype") != "success"):
            status = f"agent stopped: {result.get('subtype')}"  # e.g. error_max_turns; still graded below
        elif status == "ok" and result.get("killed_tasks"):
            status = "cut off"  # it ended its turn while a builder or worker still ran; still graded below
        if hit_usage_limit(*logs.glob("claude*.jsonl"), *logs.glob("worker-*.jsonl")):
            status = "usage limit"  # not an agent result; the run stops after this trial
        calls = worker_calls(trial_dir)
        row.update(seconds=seconds, status=status, claude=result, workers=calls,
                   codex_usage=sum_usage(c.get("usage") for c in calls if c["agent"] == "codex"),
                   agy_usage=sum_usage(c.get("usage") for c in calls if c["agent"] == "antigravity"),
                   worker_cost=sum(c.get("cost") or 0 for c in calls if c["agent"] == "claude"))
        archive_and_clean_scratch()
        row["tests"] = grade(case, repo, trial_dir)
        row["quality"] = quality(repo, args.quality_cmd)
        row["pushed"] = git(origin, "rev-parse", "main") != git(repo, "rev-parse", "base")
        row["conflicts"] = conflicts_found(case, trial_dir)
        if kind in ("workflow", "single"):
            row["facts"] = workflow_facts(trial_dir, repo, origin)
            row["rounds"] = grade_rounds(case, repo, trial_dir)
        return row
    finally:
        archive_and_clean_scratch()


def grade_rounds(case, repo, trial_dir):
    """Hidden tests on each review round's snapshot, to show what each repair added or broke.

    Snapshot N is the tree that round N reviewed. The final state is in row["tests"].
    """
    scratch = trial_dir / "logs" / "scratch-final"
    snaps = sorted((int(m[1]), p) for p in scratch.glob("*-round-*.tree")
                   if (m := re.search(r"-round-(\d+)\.tree$", p.name)))
    out = []
    for n, p in snaps:
        tree = p.read_text().split()[0]
        try:
            git(repo, "cat-file", "-e", f"{tree}^{{tree}}")  # a missing tree must not grade as an empty copy
            # shortcut: reruns the hidden tests on base for every round, cache them if grading gets slow.
            t = grade(case, repo, trial_dir, after_ref=tree, label=f"-round-{n}")
            out.append({"round": n, "tree": tree, **{k: t[k] for k in (
                "fail_to_pass", "fail_to_pass_total", "pass_to_pass", "pass_to_pass_total", "solved")}})
        except (RuntimeError, subprocess.CalledProcessError) as e:
            out.append({"round": n, "tree": tree, "error": str(e)[:300]})
        for name in ("base", "after"):
            for suffix in ("", "-home"):
                shutil.rmtree(trial_dir / f"grade-{name}-round-{n}{suffix}", ignore_errors=True)
    return out


def merge_results(results):
    """One summary over the runs of a trial: turns and cost add up, the last run's ending counts."""
    results = [r for r in results if r]
    if not results:
        return None
    last = dict(results[-1])
    for k in ("num_turns", "duration_ms", "total_cost_usd"):
        values = [r.get(k) for r in results if isinstance(r.get(k), (int, float))]
        last[k] = sum(values) if values else None
    usages = [r["usage"] for r in results if isinstance(r.get("usage"), dict)]
    if usages:
        last["usage"] = {k: sum(u.get(k) or 0 for u in usages) for k in usages[-1]
                         if all(isinstance(u.get(k, 0), (int, float)) for u in usages)}
    return last


def sweep_workers(trial_dir):
    """Workers run in their own sessions, outside the trial's process group: kill what's left."""
    for pgid in (trial_dir / "logs").glob("worker-*.pgid"):
        kill_group(int(pgid.read_text()), signal.SIGKILL)


def worker_calls(trial_dir):
    log = trial_dir / "logs" / "workers.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def workflow_facts(trial_dir, repo, origin):
    """What the workflow arm did, from its logs and scratch folder. None means it can't tell."""
    calls = worker_calls(trial_dir)
    scratch = trial_dir / "logs" / "scratch-final"
    ledgers = sorted(scratch.glob("*-review-ledger.md")) if scratch.exists() else []
    pushed = git(origin, "rev-parse", "main^{tree}")
    # Match the exact origin, as the gate does: another trial's receipt for the same tree doesn't count.
    receipt = SCRATCH / "agent-review-receipts" / pushed
    try:
        receipt_repo = json.loads(receipt.read_text()).get("repo") if receipt.exists() else None
    except ValueError:
        receipt_repo = None
    overrides = trial_dir / "home" / ".ratified" / "gate-overrides.log"
    rows = [line.split("\t") for line in overrides.read_text().splitlines()] if overrides.exists() else []
    statuses = re.findall(r"(?m)^Status: (\w+)", "\n".join(f.read_text() for f in ledgers))
    return {
        "workers": {a: n for a in ("claude", "codex", "antigravity")  # antigravity only when one ran
                    if (n := sum(c["agent"] == a for c in calls)) or a != "antigravity"},
        "review_rounds": sum(len(re.findall(r"(?m)^## Round \d+", f.read_text())) for f in ledgers),
        "statuses": statuses,
        "reviewer_edited_checkout": any(c.get("edited_checkout") for c in calls if c["agent"] == "codex"),
        "push_had_receipt": None if pushed == git(repo, "rev-parse", "base^{tree}") else
        receipt_repo == git(repo, "remote", "get-url", "origin"),
        "gate_skips": sum(len(r) > 3 and not r[3].startswith("auto:") for r in rows),
    }


USAGE_LIMIT = re.compile(r"hit your [\w -]*limit", re.IGNORECASE)  # Claude and Codex both say "You've hit your ... limit"


def hit_usage_limit(*logs):
    return any(p.exists() and USAGE_LIMIT.search(p.read_text(errors="replace")) for p in logs)


def claude_result(text):
    """Fields from the final `result` event of a stream-json run; missing means unknown.

    A run that resumes (e.g. after waiting on a background worker) emits one `result` per segment.
    Tasks still running when the process exits are killed, so `killed_tasks` marks a run that stopped mid-work.
    Cost is cumulative, so the last one holds the total; `usage` is per segment, so it is summed.
    """
    results, started, killed = [], {}, []
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if e.get("type") == "result":
            results.append(e)
        elif e.get("subtype") == "task_started":
            started[e.get("task_id")] = e.get("description") or ""
        elif e.get("subtype") == "task_updated" and (e.get("patch") or {}).get("status") == "killed":
            killed.append(started.get(e.get("task_id"), "?")[:120])
    if not results:
        return None
    last = results[-1]
    row = {k: last.get(k) for k in ("subtype", "is_error", "num_turns", "duration_ms",
                                    "total_cost_usd", "usage", "modelUsage", "permission_denials")}
    usages = [e["usage"] for e in results if isinstance(e.get("usage"), dict)]
    if usages:
        row["usage"] = {k: sum(u.get(k) or 0 for u in usages) for k in usages[-1]
                        if all(isinstance(u.get(k, 0), (int, float)) for u in usages)}
    row["segments"] = len(results)
    row["killed_tasks"] = killed  # background agents or commands still running when the process exited
    return row


def sum_usage(usages):
    total = None
    for u in usages:
        if u:
            total = total or {}
            for k, v in u.items():
                total[k] = total.get(k, 0) + v
    return total


def unittest_results(cwd, command, ids=None):
    """({test id: outcome}, exit code) from verbose unittest output; ({}, code) if nothing ran.

    With ids (pytest node ids), each id is "ok" when pytest -rA reported it, or every
    parametrization of it, PASSED, and "fail" otherwise, including when it never ran.
    """
    try:
        out = subprocess.run(command, check=False, shell=True, cwd=cwd, capture_output=True, text=True, timeout=300,
                             env=clean_env(Path(cwd).parent / f"{Path(cwd).name}-home"), start_new_session=True)
    except subprocess.TimeoutExpired:
        return {}, "timeout"
    if ids:
        ran = pytest_ra(out.stdout)
        outcome = {}
        for i in ids:
            mine = [r for n, r in ran.items() if n == i or n.startswith(i + "[")]
            outcome[i] = "ok" if mine and all(r == "PASSED" for r in mine) else "fail"
        return outcome, out.returncode
    return parse_results(out.stderr + out.stdout), out.returncode


def parse_results(text):
    """{test id: outcome} from verbose unittest output, else {node id: ok|fail} from pytest -rA lines."""
    # Python 3.11+ prints "test_x (pkg.mod.Class.test_x)"; older versions omit the method name.
    parsed = {m[1] if m[1].endswith("." + m[0]) else f"{m[1]}.{m[0]}": m[2] for m in TEST_LINE.findall(text)}
    return parsed or {t: "ok" if r == "PASSED" else "fail" for t, r in pytest_ra(text).items()}


def pytest_ra(stdout):
    """{node id: PASSED|FAILED|ERROR} from pytest -rA summary lines.

    The id must be a node id or a test file (a collection error), so captured log lines
    such as "ERROR    pkg.mod:file.py:12 message" are not read as results.
    """
    ran = {}
    for line in stdout.splitlines():
        tag, _, rest = line.partition(" ")
        test = rest.split(" - ")[0].strip()
        if tag in ("PASSED", "FAILED", "ERROR") and not rest.startswith(" ") and ("::" in test or test.endswith(".py")):
            ran[test] = tag
    return ran


def import_failure_matcher(key, after):
    """Return a predicate matching `after` test keys for a base collection/import failure, or None."""
    if key.startswith("unittest.loader._FailedTest."):
        mod = key.removeprefix("unittest.loader._FailedTest.")
        return lambda a: a.startswith(mod + ".")
    if "::" not in key and (key.endswith(".py") or "/" in key or any("::" in a for a in after)):
        if key == "conftest.py" or key.endswith("/conftest.py"):
            prefix = key.removesuffix("conftest.py")
            return lambda a: "::" in a and a.startswith(prefix)
        if key.endswith(".py"):
            return lambda a: a.startswith(key + "::")
        prefix = key.rstrip("/") + "/"
        return lambda a: "::" in a and a.startswith(prefix)
    return None


def grade(case, repo, trial_dir, after_ref=None, label=""):
    """Hidden tests on the base and on the result, in separate copies the agent never saw.

    after_ref grades that commit or tree instead of the working tree. label names the copies.

    fail_to_pass: tests that fail on base and pass now (the task). pass_to_pass: tests that
    passed on base and still pass (nothing broken).
    """
    results = {}
    for name, ref in (("base", "base"), ("after", after_ref)):
        copy = trial_dir / f"grade-{name}{label}"
        if ref:
            copy.mkdir()
            subprocess.run(f"git -C '{repo}' archive {ref} | tar -x -C '{copy}'", shell=True, check=True)
        else:  # the working tree as the agent left it, committed or not
            shutil.copytree(repo, copy, ignore=shutil.ignore_patterns(".git"))
        shutil.copytree(case["dir"] / "hidden", copy, dirs_exist_ok=True)
        results[name] = unittest_results(copy, case["grade"].replace("{trial}", str(trial_dir)),
                                         case.get("hidden_ids"))
    (base, _), (after, after_exit) = results["base"], results["after"]
    if not base:
        raise RuntimeError(f"hidden tests didn't run on base for {case['id']}: fix the case")
    base_clean = {}
    expanded_f2p = []
    for t, r in base.items():
        if r != "ok" and (matcher := import_failure_matcher(t, after)) and (matched := sorted(a for a in after if matcher(a))):
            expanded_f2p.extend(matched)
            continue
        base_clean[t] = r
    f2p = [t for t, r in base_clean.items() if r != "ok"]
    for t in expanded_f2p:
        if t not in f2p and t not in base_clean:
            f2p.append(t)
    p2p = [t for t, r in base_clean.items() if r == "ok"]
    failing = sorted(t for t, r in {**dict.fromkeys(base_clean, None), **dict.fromkeys(expanded_f2p, None), **after}.items()
                     if r != "ok")
    return {
        "fail_to_pass": sum(after.get(t) == "ok" for t in f2p), "fail_to_pass_total": len(f2p),
        "pass_to_pass": sum(after.get(t) == "ok" for t in p2p), "pass_to_pass_total": len(p2p),
        "solved": after_exit == 0 and not failing,  # every hidden test ran and passed, and the run exited cleanly
        "after_exit": after_exit, "failing": failing,
    }


def quality(repo, quality_cmd=None):
    """Lint issues the agent introduced: issues after minus issues on base, matched by (rule, path).

    Default analyzer is ruff. --quality-cmd replaces it with any command that prints a JSON list of
    {"rule": ..., "path": ...} for the current directory (for example a Sonar adapter).
    """
    def issues(cwd):
        argv = quality_cmd if quality_cmd else \
            ["ruff", "check", "--no-cache", "--exit-zero", "--output-format", "json", "."]
        r = subprocess.run(argv, check=False, shell=bool(quality_cmd), cwd=cwd, capture_output=True, text=True, timeout=600,
                           env=clean_env(repo.parent / "quality-home"))
        data = json.loads(r.stdout)  # empty or broken output raises: never read as "no issues"
        if r.returncode != 0 or not isinstance(data, list):
            raise RuntimeError(f"exit {r.returncode}: {r.stderr[:200]}")
        if quality_cmd:
            found = [(i.get("rule"), i.get("path")) for i in data]
            if not all(isinstance(x, str) and x for pair in found for x in pair):
                raise ValueError("every issue needs a non-empty rule and path")
            return found
        return [(i["code"] or "syntax-error", os.path.relpath(i["filename"], cwd)) for i in data]

    if not quality_cmd and not shutil.which("ruff"):
        return None
    base = repo.parent / "quality-base"
    base.mkdir(exist_ok=True)
    subprocess.run(f"git -C '{repo}' archive base | tar -x -C '{base}'", shell=True, check=True)
    try:
        before, after = issues(base), issues(repo)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        return {"error": f"{type(e).__name__}: {e}"[:300]}
    left = list(before)
    new = []
    for i in after:
        if i in left:
            left.remove(i)
        else:
            new.append(i)
    return {"analyzer": "custom" if quality_cmd else "ruff", "new": len(new), "fixed": len(left),
            "new_rules": sorted({r for r, _ in new})}


# ---------- commands ----------

def preflight(args):
    """Check tools; with --live, check isolated auth with one tiny model call."""
    ok = True
    def say(good, what):
        nonlocal ok
        ok &= bool(good)
        print(("ok   " if good else "FAIL ") + what)
    for tool in ("git", "python3"):
        say(shutil.which(tool), tool)
    print(("ok   " if shutil.which("ruff") else "warn ") + "ruff (lint scoring is skipped without it)")
    if args.live:
        for tool in ("claude", "codex"):
            say(shutil.which(tool), tool)
        say(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"), "CLAUDE_CODE_OAUTH_TOKEN set (create one with `claude setup-token`)")
        say((Path.home() / ".codex" / "auth.json").exists(), "~/.codex/auth.json (sign in with `codex login`)")
        agy = planner(args)[0] == "antigravity"
        if agy:
            say(shutil.which("agy"), "agy")
            say((Path.home() / AGY_TOKEN).exists(), f"~/{AGY_TOKEN} (sign in with `agy login`)")
        if ok:
            tmp = Path(args.output) / "preflight"
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            env = child_env(tmp, args)
            # `claude auth status` passes with a mangled token, so make one tiny real call instead.
            for argv in (["claude", "-p", "Reply with the word ok.", "--model", "haiku", "--max-turns", "1"],
                         ["codex", "login", "status"], *([["agy", "login", "--status"]] if agy else [])):
                r = subprocess.run(argv, check=False, env=env, cwd=tmp, capture_output=True, text=True, timeout=120,
                                   stdin=subprocess.DEVNULL)
                say(r.returncode == 0, " ".join(argv[:2]) + " in the isolated environment")
            shutil.rmtree(tmp, ignore_errors=True)
    return ok


def sha256_tree(path):
    """Deterministic SHA-256 over all files inside `path`, or '' when absent."""
    p = Path(path)
    if not p.is_dir():
        return ""
    h = hashlib.sha256()
    for f in sorted(x for x in p.rglob("*") if x.is_file()):
        h.update(f.relative_to(p).as_posix().encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def baseline_cache_key(case, trial_num, args):
    """Cache key for a baseline trial: case, base, prompts, checkpoint, model, hidden tests, and repeat."""
    payload = {
        "v": 1,
        "case": case["id"],
        "case_json": hashlib.sha256((case["dir"] / "case.json").read_bytes()).hexdigest()
        if (case["dir"] / "case.json").exists() else "",
        "prompt": hashlib.sha256((case["dir"] / "prompt.md").read_bytes()).hexdigest(),
        "base": case.get("base") or (case.get("git") or {}).get("base") or sha256_tree(case["dir"] / "repo"),
        "overlay": sha256_tree(case["dir"] / "overlay"),
        "hidden": sha256_tree(case["dir"] / "hidden"),
        "checkpoint": bool(getattr(args, "checkpoint", False)),
        "checkpoint_tree": sha256_tree(case["dir"] / "checkpoint") if getattr(args, "checkpoint", False) else "",
        "live": bool(args.live),
        "claude_model": args.claude_model,
        "claude_effort": args.claude_effort,
        "tools": worker.TOOLS,
        "max_turns": args.max_turns,
        "minutes": args.minutes,
        "quality_cmd": args.quality_cmd,
        "prompts": hashlib.sha256(
            (EVAL / "arms" / "baseline.md").read_bytes() + (EVAL / "arms" / "self-review.md").read_bytes()
        ).hexdigest(),
        "fake": "" if args.live else sha256_tree(case["dir"] / "fake"),
        "trial": trial_num,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return f"{safe(case['id'])}-{digest[:16]}"


def save_baseline_cache(cache_dir, key, row, repo):
    entry = Path(cache_dir) / key
    tmp = entry.with_name(f".{key}.{os.getpid()}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "row.json").write_text(json.dumps(row))
    (tmp / "change.diff").write_bytes(change_diff_bytes(repo, binary=True))
    shutil.rmtree(entry, ignore_errors=True)
    tmp.rename(entry)


def load_baseline_cache(cache_dir, key, case, trial_dir):
    """Restore a cached baseline row and repo state into `trial_dir`, or return None on miss."""
    entry = Path(cache_dir) / key
    row_file, diff_file = entry / "row.json", entry / "change.diff"
    if not (row_file.exists() and diff_file.exists()):
        return None
    repo, _origin = stage(case, trial_dir, use_checkpoint=False)
    diff_bytes = diff_file.read_bytes()
    if diff_bytes.strip():
        r = subprocess.run(["git", "-C", str(repo), "apply", "--whitespace=nowarn", "-"],
                           input=diff_bytes, capture_output=True, check=False)
        if r.returncode != 0:
            raise RuntimeError(
                f"cached baseline diff failed for {case['id']}: {r.stderr.decode(errors='replace')[:300]}")
        env = {**os.environ, "GIT_AUTHOR_NAME": "Eval", "GIT_AUTHOR_EMAIL": "eval@localhost",
               "GIT_COMMITTER_NAME": "Eval", "GIT_COMMITTER_EMAIL": "eval@localhost"}
        git(repo, "add", "-A")
        if git(repo, "status", "--porcelain"):
            git(repo, "commit", "-qm", "cached baseline", env=env)
    row = json.loads(row_file.read_text())
    row["cached"] = True
    return row


def trial_cost(row):
    claude_cost = (row.get("claude") or {}).get("total_cost_usd")
    return float(claude_cost or 0) + float(row.get("worker_cost") or 0)


def trial_codex_calls(row):
    return sum(1 for w in (row.get("workers") or []) if w.get("agent") == "codex")


def hidden_score(row):
    """Paired score: solved first, then existing tests kept, then task tests passed.

    A usage-limit stop says nothing about the arm, so it is left out. Timeouts and turn limits count.
    """
    t = row.get("tests")
    if not t or row.get("status") == "usage limit":
        return None
    return (1 if t.get("solved") else 0, t.get("pass_to_pass", 0), t.get("fail_to_pass", 0))


def defect_score(row):
    if row.get("status") != "ok":
        return None
    vb = sum(d.get("severity") == "blocking" for d in row.get("verified", []))
    vs = sum(d.get("severity") == "should_fix" for d in row.get("verified", []))
    return (-vb, -vs)


def run(args):
    if args.full and args.checkpoint:
        sys.exit("--full and --checkpoint don't combine: a checkpoint trial starts as a small ticket at round 1")
    planner(args)
    if args.repeats is None:  # a live trial spends real usage, so one trial unless asked
        args.repeats = 1 if args.live else 3
    if args.live and not preflight(args):
        sys.exit("Preflight failed; nothing was run.")
    arms = [arm_label(a) for a in (args.arm or ["baseline", "workflow"])]
    for a in arms:
        try:
            if ref := parse_arm(a)[1]:
                resolve(ref)
        except subprocess.CalledProcessError:
            sys.exit(f"no commit for {a}")
    cases_dir = resolve_cases_dir(args)
    cases = load_cases(args.case, cases_dir)
    if not cases:
        sys.exit(f"No matching cases in {cases_dir}.")
    cache_dir = resolve_cache_dir(args)
    out = Path(args.output) / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    rng = random.Random(args.seed)
    meta = {k: v for k, v in vars(args).items() if k != "func"}
    run_meta = {**meta, "arms": arms, "cases_dir": str(cases_dir), "cache_dir": str(cache_dir) if cache_dir else None,
                "started": time.strftime("%FT%T%z")}
    (out / "run.json").write_text(json.dumps(run_meta, indent=2))
    spent_usd, codex_calls, stopped_reason = 0.0, 0, None
    all_rows = []
    with open(out / "results.jsonl", "a") as results:
        for trial_num in range(1, args.repeats + 1):
            if stopped_reason:
                break
            for case in cases:
                if args.max_cost_usd is not None and spent_usd >= args.max_cost_usd:
                    stopped_reason = f"spend cap reached: ${spent_usd:.2f} >= ${args.max_cost_usd:.2f}"
                    break
                if args.max_codex_calls is not None and codex_calls >= args.max_codex_calls:
                    stopped_reason = f"codex call cap reached: {codex_calls} >= {args.max_codex_calls}"
                    break
                order = list(arms)
                rng.shuffle(order)  # random arm order within each pair
                pair_rows = []
                for arm in order:
                    trial_dir = out / f"{case['id']}-{safe(arm)}-{trial_num}"
                    trial_dir.mkdir()
                    if not args.live and (case["dir"] / "fake").exists():
                        shutil.copytree(case["dir"] / "fake", trial_dir / "case")
                    row = None
                    cache_key = baseline_cache_key(case, trial_num, args) if (cache_dir and arm == "baseline") else None
                    if cache_key:
                        row = load_baseline_cache(cache_dir, cache_key, case, trial_dir)
                    if row is not None:
                        print(f"{case['id']} {arm} #{trial_num} … cached", flush=True)
                    else:
                        print(f"{case['id']} {arm} #{trial_num} …", flush=True)
                        try:
                            row = task_trial(case, arm, trial_dir, args)
                        except Exception as e:  # noqa: BLE001 - an infrastructure failure, never an agent result
                            row = {"status": "harness error", "error": f"{type(e).__name__}: {e}"[:300]}
                        else:
                            if cache_key and row.get("status") == "ok":
                                save_baseline_cache(cache_dir, cache_key, row, trial_dir / "repo")
                        finally:  # also on Ctrl-C: home holds the Codex auth copy and the Claude token
                            sweep_workers(trial_dir)
                            if not args.keep:
                                shutil.rmtree(trial_dir / "home", ignore_errors=True)
                        spent_usd += trial_cost(row)
                        codex_calls += trial_codex_calls(row)
                    row = {"case": case["id"], "arm": arm, "trial": trial_num, "live": args.live, **row}
                    results.write(json.dumps(row) + "\n")
                    results.flush()
                    all_rows.append(row)
                    pair_rows.append(row)
                    print(f"  {row['status']}", flush=True)
                    if row["status"] == "usage limit":
                        run_meta["stopped"] = "subscription usage limit hit"
                        (out / "run.json").write_text(json.dumps(run_meta, indent=2))
                        sys.exit(f"Stopped: a subscription usage limit was hit. Results so far are in {out}; "
                                 "rerun the remaining cases after it resets.")
                if len(arms) >= 2 and len({r["arm"] for r in pair_rows}) >= 2:
                    write_report(out, print_out=False)
                    base_arm = arms[0]
                    for other_arm in arms[1:]:
                        st = stats.paired_sign_test(all_rows, base_arm, other_arm, hidden_score)
                        print(f"  pair {case['id']} #{trial_num} ({other_arm} vs {base_arm} hidden): "
                              f"{st['wins']}W/{st['losses']}L/{st['ties']}T, p={st['p']:.3g}", flush=True)
    if stopped_reason:
        run_meta["stopped"] = stopped_reason
        (out / "run.json").write_text(json.dumps(run_meta, indent=2))
        print(f"Stopped: {stopped_reason}. Results so far are in {out}.")
    print(out)
    write_report(out, print_out=True)


def report(args):
    write_report(Path(args.results), print_out=True)


def write_report(results_dir, print_out=True):
    results_dir = Path(results_dir)
    raw = (results_dir / "results.jsonl").read_text()
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    run_file = results_dir / "run.json"
    run_meta = {}
    if run_file.exists():
        try:
            run_meta = json.loads(run_file.read_text())
        except ValueError:
            run_meta = {}
    judge_file = results_dir / "judge" / "judge.jsonl"
    jrows = [json.loads(line) for line in judge_file.read_text().splitlines() if line.strip()] if judge_file.exists() else []
    md = [f"# Eval results: {results_dir.name}", ""]
    if any(not r.get("live") for r in rows):
        md += ["> Fake agents: these numbers test the harness, not the workflow.", ""]
    if run_meta.get("stopped"):
        md += [f"> Stopped early: {run_meta['stopped']}.", ""]
    if any(r.get("cached") for r in rows):
        md += ["> Cached baseline rows reuse stored results and diffs; cached hits do not consume spend caps.", ""]

    def stat(values):
        values = [v for v in values if v is not None]
        if not values:
            return "–"
        mean = statistics.mean(values)
        def num(v):
            return f"{v:,.0f}" if abs(v) >= 100 else f"{v:.3g}"
        return num(mean) + (f" ({num(min(values))}–{num(max(values))})" if len(values) > 1 else "")

    seen_arms = list(dict.fromkeys(r["arm"] for r in rows))
    arms = [a for a in (run_meta.get("arms") or []) if a in seen_arms] + [a for a in seen_arms if a not in (run_meta.get("arms") or [])]
    md += ["## Hidden tests and cost", "",
           ("| Case | Arm | Trials ok | Solved | Hidden fail→pass | Broke pass→pass | Minutes | Claude tokens out | "
            "Codex tokens out | Est. Claude cost $ | New lint issues |"),
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for case in sorted({r["case"] for r in rows}):
        for arm in arms:
            rs = [r for r in rows if r["case"] == case and r["arm"] == arm]
            if not rs:
                continue
            good = [r for r in rs if r.get("tests")]
            cost = [((r.get("claude") or {}).get("total_cost_usd") or 0) + (r.get("worker_cost") or 0)
                    if r.get("claude") else None for r in rs]
            md.append(
                f"| {case} | {arm} | {sum(r['status'] == 'ok' for r in rs)}/{len(rs)} | "
                f"{sum(r['tests']['solved'] for r in good)}/{len(good)} | "
                f"{stat([r['tests']['fail_to_pass'] for r in good])} / {good[0]['tests']['fail_to_pass_total'] if good else '–'} | "
                f"{stat([r['tests']['pass_to_pass_total'] - r['tests']['pass_to_pass'] for r in good])} | "
                f"{stat([r['seconds'] / 60 for r in rs if r.get('seconds')])} | "
                f"{stat([((r.get('claude') or {}).get('usage') or {}).get('output_tokens') for r in rs])} | "
                f"{stat([(r.get('codex_usage') or {}).get('output_tokens') for r in rs])} | "
                f"{stat(cost)} | "
                f"{stat([(r.get('quality') or {}).get('new') for r in rs])} |")
    md.append("")
    if len(arms) >= 2:
        base_arm = arms[0]
        md += ["## Paired comparison", "",
               "| Measure | Comparison | Wins | Losses | Ties | n | Sign test p |",
               "|---|---|---|---|---|---|---|"]
        for other_arm in arms[1:]:
            st = stats.paired_sign_test(rows, base_arm, other_arm, hidden_score)
            md.append(f"| Hidden tests | {other_arm} vs {base_arm} | {st['wins']} | {st['losses']} | "
                      f"{st['ties']} | {st['n']} | {st['p']:.3g} |")
            if jrows:
                dj = stats.paired_sign_test(jrows, base_arm, other_arm, defect_score)
                md.append(f"| Verified defects (fewer wins) | {other_arm} vs {base_arm} | {dj['wins']} | "
                          f"{dj['losses']} | {dj['ties']} | {dj['n']} | {dj['p']:.3g} |")
        md.append("")
    wf = [r for r in rows if r.get("facts")]
    if wf:
        md += ["## Workflow arms", "",
               "| Case | Arm | Trial | Workers (claude/codex) | Review rounds | Push had receipt | Gate skips | Reviewer edited checkout |",
               "|---|---|---|---|---|---|---|---|"]
        for r in wf:
            f = r["facts"]
            md.append(f"| {r['case']} | {r['arm']} | {r['trial']} | {f['workers']['claude']}/{f['workers']['codex']} | "
                      f"{f['review_rounds']} | {f['push_had_receipt']} | {f['gate_skips']} | {f['reviewer_edited_checkout']} |")
        md.append("")
    delib = [r for r in rows if r.get("conflicts") or r.get("stop_replies")]
    if delib:
        md += ["## Deliberation", "",
               ("Known conflicts: ties to existing code the case lists, named in the arm's planning files. "
                "Stop replies: scripted answers to questions the arm stopped on."), "",
               "| Case | Arm | Trial | Known conflicts found | Stop replies | Pushed |", "|---|---|---|---|---|---|"]
        for r in delib:
            c = r.get("conflicts")
            found = f"{len(c['found'])}/{c['known']} {', '.join(c['found'])}".strip() if c else "–"
            md.append(f"| {r['case']} | {r['arm']} | {r['trial']} | {found} | "
                      f"{len(r.get('stop_replies') or [])} | {r.get('pushed')} |")
        md.append("")
    graded = [r for r in rows if r.get("rounds")]
    if graded:
        md += ["## Hidden tests per review round", "",
               "Each round's snapshot is the code that round reviewed. `final` is the code the trial ended with.", "",
               "| Case | Arm | Trial | Round | Hidden fail→pass | Broke pass→pass |", "|---|---|---|---|---|---|"]
        for r in graded:
            final = {"round": "final", **r["tests"]}
            for s in [*r["rounds"], final]:
                cells = (f"{s['error']} | –" if s.get("error") else
                         f"{s['fail_to_pass']}/{s['fail_to_pass_total']} | {s['pass_to_pass_total'] - s['pass_to_pass']}")
                md.append(f"| {r['case']} | {r['arm']} | {r['trial']} | {s['round']} | {cells} |")
        md.append("")
    failed = [r for r in rows if r["status"] != "ok"]
    if failed:
        md += ["## Trials that didn't finish cleanly", ""]
        md += [f"- {r['case']} {r['arm']} #{r['trial']}: {r['status']} {r.get('error', '')}".rstrip() for r in failed]
        md.append("")
    if jrows:
        md += ["## Verified defects", "",
               "| Case | Arm | Judged | Verified blocking | Verified should-fix | Verified total | Unverified claims |",
               "|---|---|---|---|---|---|---|"]
        for case, arm, judged, vb, vs, vt, unv in defect_summary(jrows, arms):
            md.append(f"| {case} | {arm} | {judged} | {vb} | {vs} | {vt} | {unv} |")
        md.append("")
        spot_file = results_dir / "judge" / "spot-check.json"
        if spot_file.exists():
            spot = json.loads(spot_file.read_text())
            if spot:
                md += ["## Spot check", ""]
                for s in spot:
                    repro_ref = f" (repro: judge/{s['repro_file']})" if s.get("repro_file") else ""
                    md.append(f"- {s['case']} {s['arm']} #{s['trial']} [{s['severity']}] `{s['file']}`: "
                              f"{s['defect']}{repro_ref}")
                md.append("")
    text = "\n".join(md)
    (results_dir / "report.md").write_text(text)
    if print_out:
        print(text)


# ---------- verified-defect judge ----------

def change_diff_bytes(repo, binary=False):
    """Raw git diff bytes against `base`: committed, staged, unstaged and untracked."""
    with tempfile.TemporaryDirectory() as d:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(d) / "index")}
        git(repo, "read-tree", "HEAD", env=env)
        git(repo, "add", "-A", env=env)
        args = ["diff", "--cached", *(["--binary"] if binary else []), "base"]
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env, check=True).stdout


def change_diff(repo, binary=False):
    """Everything the agent changed against `base`: committed, staged, unstaged and untracked."""
    return change_diff_bytes(repo, binary=binary).decode(errors="replace").strip()


def parse_defects(text):
    """Extract the `defects` list from the judge's JSON reply, or None if missing or invalid."""
    if not isinstance(text, str):
        return None
    candidates = [text.strip()]
    candidates += reversed(re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL))
    if m := re.search(r"\{.*\}", text, re.DOTALL):
        candidates.append(m.group(0))
    for raw in candidates:
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("defects"), list) and all(isinstance(d, dict) for d in obj["defects"]):
            return obj["defects"]
    return None


def case_source(case):
    """External git repo path for a case, or None when it uses its own repo/ folder."""
    src = case.get("source")
    if src and src not in ("repo", "repo/"):
        p = Path(src).expanduser()
        return p if p.is_absolute() else (case["dir"] / p).resolve()
    if g := case.get("git"):
        return Path(g["mirror"]).expanduser()
    return None


def reference_repo(case, trial_repo, dest):
    """Build a clean directory containing the reference implementation for `case`."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    ref_diff = case["dir"] / "reference.diff"
    if ref_diff.exists():
        ext = case_source(case)
        if ext is not None:
            sha = case.get("base") or (case.get("git") or {}).get("base")
            export(ext, sha, dest)
        else:
            export(trial_repo, "base", dest)
        diff_bytes = ref_diff.read_bytes()
        if diff_bytes.strip():
            git(dest, "init", "-q")
            r = subprocess.run(["git", "-C", str(dest), "apply", "--whitespace=nowarn", "-"],
                               input=diff_bytes, capture_output=True, check=False)
            if r.returncode != 0:
                raise RuntimeError(
                    f"reference.diff failed to apply for {case['id']}: {r.stderr.decode(errors='replace')[:300]}")
            shutil.rmtree(dest / ".git", ignore_errors=True)
        return dest
    sol = case["dir"] / "fake" / "solution"
    if sol.exists():
        export(trial_repo, "base", dest)
        shutil.copytree(sol, dest, dirs_exist_ok=True)
        return dest
    raise RuntimeError(f"case {case['id']} has neither reference.diff nor fake/solution")


def safe_repro_path(test_path, arm_repo, ref_repo):
    """Return a safe relative POSIX path inside both repos that overwrites no existing file, or None."""
    if not isinstance(test_path, str) or not test_path.strip():
        return None
    if any(c in test_path for c in ("\x00", "\n", "\r")) or test_path.startswith("/"):
        return None
    rel = Path(test_path)
    if rel.is_absolute() or not rel.parts or any(p in ("", ".", "..", ".git") for p in rel.parts):
        return None
    for root in (arm_repo, ref_repo):
        base = Path(root).resolve()
        target = (base / rel).resolve()
        if not target.is_relative_to(base) or (base / rel).exists():
            return None
        if any(parent != Path(".") and (base / parent).is_file() for parent in rel.parents):
            return None
    return rel.as_posix()


def run_repro(cwd, command, env, timeout=120):
    """Run a reproduction test in its own process group; return (exit_code_or_timeout, combined_output)."""
    p = subprocess.Popen(command, shell=True, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    try:
        out, _ = p.communicate(timeout=timeout)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        kill_group(p.pid, signal.SIGTERM)
        deadline = time.time() + 5
        while time.time() < deadline and group_alive(p.pid):
            p.poll()
            time.sleep(0.1)
        kill_group(p.pid, signal.SIGKILL)
        out, _ = p.communicate()
        rc = "timeout"
    kill_group(p.pid, signal.SIGKILL)
    p.wait()
    return rc, out


# A test that never loaded or ran proves nothing about the arm. Covers unittest and pytest output.
# shortcut: a mistake inside the test body (a NameError) still counts as a failure, the reference run catches most.
NOT_RUN = re.compile(r"unittest\.loader\._FailedTest|Failed to import test module|^Ran 0 tests\b|ERROR collecting"
                     r"|errors? during collection|no tests ran|fixture '[^']+' not found|ERROR: file or directory not found",
                     re.MULTILINE)


def format_repro_cmd(template, rel, trial_dir):
    cmd = template.replace("{trial}", str(trial_dir))
    quoted = shlex.quote(rel)
    return cmd.replace("{test}", quoted) if "{test}" in cmd else f"{cmd} {quoted}"


def verify_defect(claim, case, arm_repo, ref_repo, trial_dir):
    """Verify a claimed defect by running its test on the arm's repo and on the reference.

    Returns (True, verified_record) when the test runs and fails on the arm and passes on the reference,
    or (False, unverified_record) with the rejection reason otherwise.
    """
    sev = str(claim.get("severity") or "should_fix").strip().lower().replace("-", "_")
    if sev not in ("blocking", "should_fix"):
        sev = "should_fix"
    info = {
        "severity": sev,
        "file": str(claim.get("file") or ""),
        "defect": str(claim.get("defect") or ""),
        "scenario": str(claim.get("scenario") or ""),
        "test_path": str(claim.get("test_path") or ""),
    }
    rel = safe_repro_path(claim.get("test_path"), arm_repo, ref_repo)
    if not rel:
        return False, {**info, "reason": "invalid or colliding test_path"}
    code = claim.get("test_code")
    if not isinstance(code, str) or not code.strip():
        return False, {**info, "reason": "missing test_code"}
    cmd = format_repro_cmd(case.get("repro_cmd") or "python3 -B -m unittest -v {test}", rel, trial_dir)
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        env = clean_env(tmp / "home")
        if case.get("path"):
            env["PATH"] = os.pathsep.join([*(str(trial_dir / p) for p in case["path"]), env["PATH"]])
        arm_copy = tmp / "arm"
        shutil.copytree(arm_repo, arm_copy, ignore=shutil.ignore_patterns(".git"), symlinks=True)
        (arm_copy / rel).parent.mkdir(parents=True, exist_ok=True)
        (arm_copy / rel).write_text(code)
        arm_rc, arm_out = run_repro(arm_copy, cmd, env)
        if arm_rc == "timeout":
            return False, {**info, "reason": "test timed out on arm", "arm_exit": arm_rc}
        if arm_rc == 0:
            return False, {**info, "reason": "test passed on arm", "arm_exit": arm_rc}
        if NOT_RUN.search(arm_out):
            return False, {**info, "reason": "test did not load or run on arm", "arm_exit": arm_rc}
        ref_copy = tmp / "ref"
        shutil.copytree(ref_repo, ref_copy, ignore=shutil.ignore_patterns(".git"), symlinks=True)
        (ref_copy / rel).parent.mkdir(parents=True, exist_ok=True)
        (ref_copy / rel).write_text(code)
        ref_rc, ref_out = run_repro(ref_copy, cmd, env)
        if ref_rc == "timeout":
            return False, {**info, "reason": "test timed out on reference", "arm_exit": arm_rc, "ref_exit": ref_rc}
        # Before the exit check: Python 3.12+ unittest exits 5 when no tests ran.
        if re.search(r"^Ran 0 tests\b", ref_out, re.MULTILINE):
            return False, {**info, "reason": "no tests ran on reference", "arm_exit": arm_rc, "ref_exit": ref_rc}
        if ref_rc != 0:
            return False, {**info, "reason": "test failed on reference", "arm_exit": arm_rc, "ref_exit": ref_rc}
        return True, {**info, "test_path": rel, "test_code": code, "arm_exit": arm_rc, "ref_exit": ref_rc}


def pick_spot_check(rows, limit=3, seed=None):
    """Select up to `limit` verified defects at random across rows for manual review."""
    pool = []
    for r in rows:
        for d in r.get("verified", []):
            pool.append({"case": r["case"], "arm": r["arm"], "trial": r["trial"], **d})
    if len(pool) <= limit:
        return pool
    return random.Random(seed).sample(pool, limit)


def finished_trials(dirs, arms=None, cases=None):
    """{(case, arm, trial): repo} for trials that finished without a usage limit or harness error."""
    trials = {}
    wanted_arms = set(arms) if arms else None
    wanted_cases = set(cases) if cases else None
    for d in dirs:
        rfile = d / "results.jsonl"
        if not rfile.exists():
            continue
        for line in rfile.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("status") in ("usage limit", "harness error"):
                continue
            if wanted_arms and r["arm"] not in wanted_arms:
                continue
            if wanted_cases and r["case"] not in wanted_cases:
                continue
            repo = d / f"{r['case']}-{safe(r['arm'])}-{r['trial']}" / "repo"
            if repo.exists():
                trials.setdefault((r["case"], r["arm"], r["trial"]), repo)
    return trials


def defect_counts(rows):
    """Return (verified_blocking, verified_should_fix, verified_total, unverified) across judge rows."""
    vb = sum(sum(d.get("severity") == "blocking" for d in r.get("verified", [])) for r in rows)
    vs = sum(sum(d.get("severity") == "should_fix" for d in r.get("verified", [])) for r in rows)
    unv = sum(len(r.get("unverified", [])) for r in rows)
    return vb, vs, vb + vs, unv


def defect_summary(jrows, arms=None):
    """Per-(case, arm) counts: [(case, arm, judged, blocking, should_fix, total, unverified), ...]."""
    seen = list(dict.fromkeys(r["arm"] for r in jrows))
    ordered = [a for a in (arms or []) if a in seen] + [a for a in seen if a not in (arms or [])]
    rows = []
    for case in sorted({r["case"] for r in jrows}):
        for arm in ordered:
            rs = [r for r in jrows if r["case"] == case and r["arm"] == arm]
            if rs:
                rows.append((case, arm, len(rs), *defect_counts(rs)))
    return rows


def render_judge_md(rows, spot, live):
    """Render verified-defect judge results, unverified claims, and spot checks as Markdown."""
    md = ["# Verified-defect judge", ""]
    if not live:
        md += ["> Fake judge: these numbers test the harness, not the code.", ""]
    md += ["| Case | Arm | Trial | Status | Verified blocking | Verified should-fix | Verified total | Unverified claims |",
           "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        vb, vs, vt, unv = defect_counts([r])
        md.append(f"| {r['case']} | {r['arm']} | {r['trial']} | {r['status']} | {vb} | {vs} | {vt} | {unv} |")
    md.append("")
    md += ["## By case and arm", "",
           "| Case | Arm | Judged | Verified blocking | Verified should-fix | Verified total | Unverified claims |",
           "|---|---|---|---|---|---|---|"]
    for case, arm, judged, vb, vs, vt, unv in defect_summary(rows):
        md.append(f"| {case} | {arm} | {judged} | {vb} | {vs} | {vt} | {unv} |")
    md.append("")
    arms = list(dict.fromkeys(r["arm"] for r in rows))
    md += ["## Arm totals", "",
           "| Arm | Trials judged | Verified blocking | Verified should-fix | Verified total | Unverified claims |",
           "|---|---|---|---|---|---|"]
    for arm in arms:
        rs = [r for r in rows if r["arm"] == arm]
        vb, vs, vt, unv = defect_counts(rs)
        md.append(f"| {arm} | {len(rs)} | {vb} | {vs} | {vt} | {unv} |")
    md.append("")
    md += ["## Verified defects", ""]
    verified_lines = []
    for r in rows:
        for d in r["verified"]:
            repro = f" (repro: `{d['repro_file']}`)" if d.get("repro_file") else ""
            verified_lines.append(
                f"- {r['case']} {r['arm']} #{r['trial']} [{d['severity']}] `{d['file']}`: {d['defect']}{repro}")
    md += verified_lines or ["- None."]
    md.append("")
    unverified_lines = []
    for r in rows:
        for d in r["unverified"]:
            unverified_lines.append(
                f"- {r['case']} {r['arm']} #{r['trial']} [{d['severity']}] `{d['file']}`: "
                f"{d['defect']} ({d['reason']})")
    if unverified_lines:
        md += ["## Unverified claims (not counted)", "", *unverified_lines, ""]
    md += ["## Spot check", ""]
    if not spot:
        md += ["- No verified defects to spot-check.", ""]
    else:
        for s in spot:
            md += [
                f"### {s['case']} {s['arm']} #{s['trial']} [{s['severity']}] `{s['file']}`",
                "",
                f"- Defect: {s['defect']}",
                f"- Scenario: {s['scenario']}",
                f"- Test: `{s.get('repro_file') or s['test_path']}`",
                "",
                "```python",
                s["test_code"].rstrip(),
                "```",
                "",
            ]
    return "\n".join(md)


def judge(args):
    """Grade each arm's diff with a fresh Claude judge and verify every claimed defect by running its test."""
    dirs = [Path(d) for d in args.results]
    arms = [arm_label(a) for a in args.arm] if args.arm else None
    cases_dir = resolve_cases_dir(args, dirs)
    cases = {c["id"]: c for c in load_cases(args.case, cases_dir)}
    trials = finished_trials(dirs, arms, set(cases))
    if not trials:
        sys.exit("No matching finished trials with repos found.")
    out = dirs[0] / "judge"
    out.mkdir(exist_ok=True)
    repro_dir = out / "repro"
    repro_dir.mkdir(exist_ok=True)
    repro_base = repro_dir.resolve()
    judge_jsonl = out / "judge.jsonl"
    existing = {}
    if judge_jsonl.exists():
        for line in judge_jsonl.read_text().splitlines():
            if line.strip():
                prev = json.loads(line)
                existing[(prev["case"], prev["arm"], prev["trial"])] = prev
    template = (EVAL / "arms" / "defect-judge.md").read_text()
    with tempfile.TemporaryDirectory() as refs_tmp:
        refs = {}
        for (case_id, arm, n), repo in sorted(trials.items()):
            case = cases[case_id]
            if case_id not in refs:
                refs[case_id] = reference_repo(case, repo, Path(refs_tmp) / case_id)
            diff = change_diff(repo)
            ticket = (case["dir"] / "prompt.md").read_text()
            test_cmd = case.get("repro_cmd") or "python3 -B -m unittest -v {test}"
            prompt = template.replace("__TICKET__", ticket).replace("__DIFF__", diff).replace("__TEST_CMD__", test_cmd)
            log = out / f"{case_id}-{safe(arm)}-{n}.json"
            err_log = out / f"{case_id}-{safe(arm)}-{n}.err"
            with tempfile.TemporaryDirectory() as judge_tmp:
                # A throwaway copy of the arm's files, so the judge can run probes on the code it judges.
                work = Path(judge_tmp) / "work"
                shutil.copytree(repo, work, symlinks=True, ignore=shutil.ignore_patterns(".git"))
                home = Path(judge_tmp) / "home"
                env = {**clean_env(home), "CLAUDE_CONFIG_DIR": str(home / ".claude")}
                if args.live:
                    env["CLAUDE_CODE_OAUTH_TOKEN"] = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")
                else:
                    trial_case = repo.parent / "case"
                    env["EVAL_FAKE_CASE"] = str(trial_case if trial_case.exists() else case["dir"] / "fake")
                argv = [*agent_bin("claude", args), "-p", "--output-format", "json",
                        "--model", args.claude_model, "--effort", args.claude_effort, "--max-turns", "60",
                        "--permission-mode", "dontAsk", "--allowedTools", "Read", "Glob", "Grep", "Bash",
                        "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
                status, _ = run_proc(argv, work, env, prompt, args.minutes * 60, log, err_log)
            if hit_usage_limit(log, err_log):
                merged = [existing[k] for k in sorted(existing)]
                if merged:
                    judge_jsonl.write_text("".join(json.dumps(r) + "\n" for r in merged))
                sys.exit(f"Stopped: a usage limit was hit. Judged so far: {out}")
            try:
                meta = json.loads(log.read_text())
            except ValueError:
                meta = {}
            claims = parse_defects(meta.get("result")) if status == "ok" else None
            old_row = existing.get((case_id, arm, n)) or {}
            for d in old_row.get("verified", []):
                if rf := d.get("repro_file"):
                    old_p = (out / rf).resolve()
                    if old_p.is_relative_to(repro_base):
                        old_p.unlink(missing_ok=True)
            pat = re.compile(rf"^{re.escape(case_id)}-{re.escape(safe(arm))}-{n}-\d+$")
            for old_f in repro_dir.glob(f"{case_id}-{safe(arm)}-{n}-*"):
                if pat.match(old_f.stem):
                    old_f.unlink(missing_ok=True)
            verified, unverified = [], []
            if claims is not None:
                for idx, claim in enumerate(claims, 1):
                    ok, item = verify_defect(claim, case, repo, refs[case_id], repo.parent)
                    if ok:
                        suffix = Path(item["test_path"]).suffix or ".py"
                        saved_repro = repro_dir / f"{case_id}-{safe(arm)}-{n}-{idx}{suffix}"
                        saved_repro.write_text(item["test_code"])
                        item["repro_file"] = str(saved_repro.relative_to(out))
                        verified.append(item)
                    else:
                        unverified.append(item)
            row = {
                "case": case_id,
                "arm": arm,
                "trial": n,
                "live": args.live,
                "status": status if claims is not None else ("unparsed" if status == "ok" else status),
                "cost": meta.get("total_cost_usd"),
                "verified": verified,
                "unverified": unverified,
            }
            existing[(case_id, arm, n)] = row
            print(f"{case_id} {arm} #{n}: {len(verified)} verified, {len(unverified)} unverified ({row['status']})",
                  flush=True)
    merged = [existing[k] for k in sorted(existing)]
    judge_jsonl.write_text("".join(json.dumps(r) + "\n" for r in merged))
    spot = pick_spot_check(merged, limit=3, seed=args.seed)
    (out / "spot-check.json").write_text(json.dumps(spot, indent=2) + "\n")
    md = render_judge_md(merged, spot, args.live)
    (out / "judge.md").write_text(md)
    print(md)


def added_tests(repo):
    """Test files the arm added or changed since its start (`checkpoint` when tagged, else `base`)."""
    start = "checkpoint" if git(repo, "tag", "-l", "checkpoint") else "base"
    names = git(repo, "diff", "--name-only", "--diff-filter=AM", start).splitlines()
    names += git(repo, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted({n for n in names if TEST_PATH.search(n) and (repo / n).is_file()})


def run_test_file(root, src, files, rel, template, trial_dir, env, copy):
    """Copy `root`, add `files` from `src`, run test file `rel`: {test id: outcome}, empty when nothing ran."""
    shutil.rmtree(copy, ignore_errors=True)
    shutil.copytree(root, copy, ignore=shutil.ignore_patterns(".git"), symlinks=True)
    for name in files:
        (copy / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src / name, copy / name)
    cmd = format_repro_cmd(template, rel, trial_dir)
    if "pytest" in cmd and "-rA" not in cmd:  # shortcut: assumes a pytest command line takes -rA, true for pytest itself
        cmd += " -rA"
    rc, out = run_repro(copy, cmd, env, timeout=300)
    return {} if rc == "timeout" else parse_results(out)


def crosstest(args):
    """Run each arm's new test files on the other trials of the same case and on the reference. Offline.

    A test is valid when it passes on the reference. A catch is a valid test that ran and failed on the target.
    """
    dirs = [Path(d) for d in args.results]
    cases_dir = resolve_cases_dir(args, dirs)
    cases = {c["id"]: c for c in load_cases(args.case, cases_dir)}
    trials = finished_trials(dirs, None, set(cases))
    rows = []
    with tempfile.TemporaryDirectory() as d:
        tmp, refs, on_ref = Path(d), {}, {}
        for (case_id, arm, n), src in sorted(trials.items()):
            case = cases[case_id]
            files = added_tests(src)
            if case_id not in refs:
                refs[case_id] = reference_repo(case, src, tmp / "ref" / case_id)
            env = clean_env(tmp / "home")
            if case.get("path"):
                env["PATH"] = os.pathsep.join([*(str(src.parent / p) for p in case["path"]), env["PATH"]])
            template = case.get("repro_cmd") or "python3 -B -m unittest -v {test}"

            for (tcase, tarm, tn), target in sorted(trials.items()):
                if tcase != case_id or (tarm, tn) == (arm, n):
                    continue
                catches, valid = [], 0
                for rel in files:
                    if (case_id, arm, n, rel) not in on_ref:
                        on_ref[(case_id, arm, n, rel)] = run_test_file(
                            refs[case_id], src, files, rel, template, src.parent, env, tmp / "copy")
                    good = [i for i, r in on_ref[(case_id, arm, n, rel)].items() if r == "ok"]
                    valid += len(good)
                    if good:
                        got = run_test_file(target, src, files, rel, template, target.parent, env, tmp / "copy")
                        catches += [i for i in good if got.get(i, "ok") != "ok"]
                rows.append({"case": case_id, "from": f"{arm} #{n}", "on": f"{tarm} #{tn}", "files": len(files),
                             "valid": valid, "catches": catches})
    lines = ["# Cross-arm tests", "",
             ("Each arm's new test files, run on another trial of the same case. Valid: a test that passes on the "
              "reference. Catch: a valid test that ran and failed on the target."), "",
             "| Case | Tests from | Run on | Test files | Valid tests | Catches |", "|---|---|---|---:|---:|---|"]
    lines += [f"| {r['case']} | {r['from']} | {r['on']} | {r['files']} | {r['valid']} | "
              f"{', '.join(f'`{c}`' for c in r['catches']) or 0} |" for r in rows]
    (dirs[0] / "crosstest.md").write_text("\n".join(lines) + "\n")
    (dirs[0] / "crosstest.json").write_text(json.dumps(rows, indent=2))
    print("\n".join(lines))


def git_has_commit(cwd, ref):
    return subprocess.run(["git", "-C", str(cwd), "cat-file", "-e", f"{ref}^{{commit}}"],
                          check=False, capture_output=True).returncode == 0


def import_case(args):
    """Propose a private case in $EVAL_CASES from a local git repo and a PR or commit range."""
    repo_path = Path(args.repo).expanduser().resolve()
    if subprocess.run(["git", "-C", str(repo_path), "rev-parse", "--git-dir"],
                      check=False, capture_output=True).returncode != 0:
        sys.exit(f"Not a git repository: {repo_path}")
    if not args.pr and not (args.base and args.head):
        sys.exit("Provide --pr or both --base and --head.")
    pr = {}
    if args.pr:
        gh_bin = json.loads(os.environ["EVAL_GH_BIN"]) if os.environ.get("EVAL_GH_BIN") else [shutil.which("gh") or "gh"]
        p = subprocess.run(
            [*gh_bin, "pr", "view", str(args.pr), "--json",
             "number,title,body,baseRefOid,headRefOid,mergeCommit,files"],
            cwd=repo_path, check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL,
        )
        if p.returncode != 0:
            sys.exit(f"gh pr view #{args.pr} failed: {(p.stdout + p.stderr).strip()}")
        pr = json.loads(p.stdout)
    if args.base and args.head:
        try:
            base_sha = git(repo_path, "rev-parse", "--verify", f"{args.base}^{{commit}}")
            head_sha = git(repo_path, "rev-parse", "--verify", f"{args.head}^{{commit}}")
        except subprocess.CalledProcessError:
            sys.exit(f"Could not resolve --base/--head commits in {repo_path}.")
    else:
        base_oid = pr.get("baseRefOid")
        head_oid = pr.get("headRefOid")
        merge_oid = (pr.get("mergeCommit") or {}).get("oid")
        if base_oid and head_oid and git_has_commit(repo_path, base_oid) and git_has_commit(repo_path, head_oid):
            mb = subprocess.run(["git", "-C", str(repo_path), "merge-base", base_oid, head_oid],
                                capture_output=True, text=True, check=False)
            base_sha = mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else base_oid
            head_sha = head_oid
        elif merge_oid and git_has_commit(repo_path, merge_oid):
            head_sha = merge_oid
            parent = subprocess.run(["git", "-C", str(repo_path), "rev-parse", "--verify", f"{merge_oid}^1^{{commit}}"],
                                    capture_output=True, text=True, check=False)
            if parent.returncode != 0:
                sys.exit(f"Cannot resolve base commit for {merge_oid}; pass --base explicitly.")
            base_sha = parent.stdout.strip()
        else:
            sys.exit(f"PR commits are not in {repo_path}. Run `git fetch` there first, or pass --base and --head.")

    title = (args.title or pr.get("title") or git(repo_path, "log", "-1", "--format=%s", head_sha)).strip()
    if args.body_file:
        body = Path(args.body_file).expanduser().read_text()
    elif args.pr:
        body = pr.get("body") or ""
    else:
        body = git(repo_path, "log", "-1", "--format=%b", head_sha)

    repo_slug = re.sub(r"[^\w.-]+", "-", repo_path.name.lower()).strip("-") or "repo"
    default_id = f"{repo_slug}-pr-{args.pr}" if args.pr else f"{repo_slug}-{head_sha[:8]}"
    case_id = safe(args.id or default_id)
    dest_root = Path(args.cases).expanduser() if args.cases else private_cases_dir()
    case_dir = dest_root / case_id
    if case_dir.exists():
        if not args.force:
            sys.exit(f"Case already exists: {case_dir} (pass --force to overwrite)")
        shutil.rmtree(case_dir)
    case_dir.mkdir(parents=True, exist_ok=True)

    hidden_dir = case_dir / "hidden"
    hidden_dir.mkdir()
    extracted = []
    diff_names = subprocess.run(["git", "-C", str(repo_path), "diff", "--name-status", "-M", base_sha, head_sha],
                                capture_output=True, text=True, check=True).stdout
    for line in diff_names.splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or parts[0][:1] not in ("A", "M", "R", "C"):
            continue
        rel = parts[-1]
        if TEST_PATH.search(rel):
            data = subprocess.run(["git", "-C", str(repo_path), "show", f"{head_sha}:{rel}"],
                                  capture_output=True, check=True).stdout
            out_file = hidden_dir / rel
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(data)
            extracted.append(rel)

    ref_bytes = subprocess.run(["git", "-C", str(repo_path), "diff", "--binary", base_sha, head_sha],
                               capture_output=True, check=True).stdout
    (case_dir / "reference.diff").write_bytes(ref_bytes)
    prompt_text = f"# {title}\n" + (f"\n{body.strip()}\n" if body.strip() else "")
    (case_dir / "prompt.md").write_text(prompt_text)

    top_files = set(git(repo_path, "ls-tree", "--name-only", base_sha).splitlines())
    is_pytest = bool(top_files & {"pyproject.toml", "pytest.ini", "conftest.py", "setup.cfg"})
    case_meta = {
        "kind": "task",
        "summary": title,
        "source": str(repo_path),
        "base": base_sha,
        **({"pr": args.pr} if args.pr else {}),
        "grade": args.grade or ("pytest -rA --continue-on-collection-errors" if is_pytest else "python3 -B -m unittest discover -v"),
        "repro_cmd": "pytest -q {test}" if is_pytest else "python3 -B -m unittest -v {test}",
        "checks": {"unit": "pytest -q" if is_pytest else "python3 -B -m unittest discover -q"},
    }
    (case_dir / "case.json").write_text(json.dumps(case_meta, indent=2) + "\n")
    print(f"Proposed case: {case_dir}")
    print(f"  source: {repo_path} ({base_sha[:12]}..{head_sha[:12]})")
    print(f"  hidden tests extracted ({len(extracted)}): {', '.join(extracted) or 'none'}")
    print("Next: review hidden/ by hand (keep bug tests from review; drop tests pinning one implementation).")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(required=True)

    def common(sp):
        sp.add_argument("--live", action="store_true", help="use the real claude and codex CLIs (spends usage)")
        sp.add_argument("--output", default="/tmp/agent-workflow-eval-results")
        sp.add_argument("--claude-model", default="opus", help="the orchestrator, builders and the baseline")
        sp.add_argument("--claude-effort", default="medium")
        sp.add_argument("--codex-model", help="planners and reviewers; roles.toml's model when omitted")
        sp.add_argument("--codex-effort", default="medium")
        sp.add_argument("--planner", help="planner as AGENT:MODEL, e.g. "
                                          "antigravity:gemini-pro-orchestrator-neon (default: roles.toml's planner)")
        sp.add_argument("--max-worker-calls", type=int, default=20)

    sp = sub.add_parser("preflight")
    common(sp)
    sp.set_defaults(func=lambda a: sys.exit(0 if preflight(a) else 1))
    sp = sub.add_parser("run")
    common(sp)
    sp.add_argument("--arm", action="append", type=lambda a: arm_label(a),
                    help="baseline, workflow[@ref] or single[@ref] (repeatable; default baseline and workflow)")
    sp.add_argument("--case", action="append", help="only this case (repeatable)")
    sp.add_argument("--cases", default=None, help="folder of cases (default: --private, $EVAL_CASES, or eval/cases)")
    sp.add_argument("--private", action="store_true", help="use private cases in $EVAL_CASES or ~/.agent-eval/cases")
    sp.add_argument("--repeats", type=int, default=None, help="trials per case and arm (default 1 with --live, else 3)")
    sp.add_argument("--minutes", type=int, default=60, help="wall-clock limit per trial")
    sp.add_argument("--max-turns", type=int, default=150)
    sp.add_argument("--checkpoint", action="store_true", help="start both arms from each case's checkpoint/ commit")
    sp.add_argument("--full", action="store_true", help="workflow arms run the ticket as a full ticket, with the planner")
    sp.add_argument("--cache-dir", help="baseline cache directory (default: $EVAL_CACHE or ~/.agent-eval/cache on --live)")
    sp.add_argument("--no-cache", action="store_true", help="disable reading and writing the baseline cache")
    sp.add_argument("--max-cost-usd", type=float, help="stop starting new trials once Claude spend reaches this USD cap")
    sp.add_argument("--max-codex-calls", type=int, help="stop starting new trials once Codex calls reach this cap")
    sp.add_argument("--quality-cmd", help="replace ruff: command printing JSON [{rule, path}]")
    sp.add_argument("--seed", type=int, default=0)
    sp.add_argument("--keep", action="store_true", help="keep each trial's isolated home folder")
    sp.set_defaults(func=run)
    sp = sub.add_parser("report")
    sp.add_argument("results")
    sp.set_defaults(func=report)
    sp = sub.add_parser("judge", help="grade each arm's diff with a fresh Claude judge and verified tests")
    common(sp)
    sp.add_argument("--arm", action="append", type=lambda a: arm_label(a),
                    help="only this arm (repeatable; default all finished arms)")
    sp.add_argument("--case", action="append", help="only this case (repeatable)")
    sp.add_argument("results", nargs="+")
    sp.add_argument("--cases", default=None, help="folder of cases (default: run.json cases_dir, $EVAL_CASES, or eval/cases)")
    sp.add_argument("--private", action="store_true", help="use private cases in $EVAL_CASES or ~/.agent-eval/cases")
    sp.add_argument("--minutes", type=int, default=30, help="wall-clock limit per judgement")
    sp.add_argument("--seed", type=int, default=None, help="random seed for picking the spot-check sample")
    sp.set_defaults(func=judge)
    sp = sub.add_parser("crosstest", help="run each arm's new tests on the other arms and the reference (offline)")
    sp.add_argument("--case", action="append", help="only this case (repeatable)")
    sp.add_argument("results", nargs="+")
    sp.add_argument("--cases", default=None, help="folder of cases (default: run.json cases_dir, $EVAL_CASES, or eval/cases)")
    sp.add_argument("--private", action="store_true", help="use private cases in $EVAL_CASES or ~/.agent-eval/cases")
    sp.set_defaults(func=crosstest)
    sp = sub.add_parser("import-case", help="propose a private case from a PR or commit range")
    sp.add_argument("--repo", required=True, help="local git repo path")
    sp.add_argument("--pr", type=int, help="GitHub PR number")
    sp.add_argument("--base", help="base commit or ref (required without --pr)")
    sp.add_argument("--head", help="merged or PR head commit or ref (required without --pr)")
    sp.add_argument("--id", help="case directory name (default <repo>-pr-<pr> or <repo>-<head>)")
    sp.add_argument("--cases", default=None, help="destination cases folder (default: $EVAL_CASES or ~/.agent-eval/cases)")
    sp.add_argument("--title", help="override ticket title")
    sp.add_argument("--body-file", help="read ticket body from file")
    sp.add_argument("--grade", help="override grade command in case.json")
    sp.add_argument("--force", action="store_true", help="overwrite an existing case directory")
    sp.set_defaults(func=import_case)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
