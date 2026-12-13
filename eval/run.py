#!/usr/bin/env python3
"""Evaluate the agent workflow against one agent with a self-review, on the same tickets.

  preflight [--live]                 check tools and (with --live) isolated auth, without spending usage
  run [--arm A ...]                  run trials; fake agents unless --live
  report <results-dir>               summarise results.jsonl as Markdown
  judge <results-dir> [...]          blind A/B review of each case's diffs from two arms

Arms:
  baseline        one Claude agent; after it implements, one more prompt asks it to review its own diff
  workflow@REF    this repo's workflow at git ref REF (default HEAD), installed into the trial HOME
                  the way README.md's setup steps say. REF "." is this checkout with its uncommitted
                  edits. Workers start through eval/worker.py.

Workflow vs no workflow is `--arm baseline --arm workflow`. An A/B test of a workflow change is
`--arm workflow@main --arm workflow@my-branch`.

Every trial runs in its own folder with its own HOME, Claude config and Codex home, and a local bare
origin. See eval/README.md and eval/REDESIGN.md.
"""
import argparse
import json
import os
import random
import re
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
import worker  # shared agent flags and log parsing

# Anything that could switch billing to an API key or leak a credential into a trial.
SECRET = re.compile(r"API_KEY|TOKEN|SECRET|PASSWORD|^ANTHROPIC_|^OPENAI_|^AWS_|^GH_|^GITHUB_|^CLAUDE_|^CODEX_", re.IGNORECASE)
PASS_THROUGH = {"CLAUDE_CODE_OAUTH_TOKEN"}
SCRATCH = Path("/tmp")  # the workflow's scripts keep ticket folders and receipts here
TEST_LINE = re.compile(r"^(test\w*) \(([\w.]+)\)(?:\n.*?)? \.\.\. (ok|FAIL|ERROR|skipped.*|expected failure|unexpected success)$",
                       re.MULTILINE)


def parse_arm(arm):
    """'baseline' -> ('baseline', None); 'workflow' -> ('workflow', 'HEAD'); 'workflow@x' -> ('workflow', 'x')."""
    kind, _, ref = arm.partition("@")
    if kind == "baseline" and not ref:
        return kind, None
    if kind == "workflow":
        return kind, ref or "HEAD"
    raise argparse.ArgumentTypeError(f"unknown arm {arm!r}: use baseline or workflow[@ref]")


def arm_label(arm):
    kind, ref = parse_arm(arm)
    return kind if not ref else f"{kind}@{ref}"


def safe(label):
    return re.sub(r"[^\w.@-]", "_", label)


# ---------- staging ----------

def git(cwd, *args, env=None, check=True):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env,
                          check=check).stdout.strip()


def load_cases(only=None, root=CASES):
    cases = []
    for d in sorted(Path(root).iterdir()):
        if (d / "case.json").exists():
            c = json.loads((d / "case.json").read_text())
            if c.get("kind", "task") == "task" and (not only or d.name in only):
                cases.append({**c, "id": d.name, "dir": d})
    return cases


def stage(case, trial_dir):
    """Base commit (tagged `base`) and a bare origin named after the case."""
    repo = trial_dir / "repo"
    src = case.get("git")  # {"mirror", "base"}: a real repo's snapshot, without its history
    if src:
        repo.mkdir(parents=True)
        export(src["mirror"], src["base"], repo)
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
    aw = home / "agent-workflow"
    aw.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", sha, "--", ".", ":(exclude)eval", ":(exclude)clients"],
                             capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(aw)], input=archive, check=True)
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
    send = f"python3 {launcher} send " + '--to {builder} --subject "{subject}" --body-file {brief}'
    roles = ["[host]", f"start = {toml_value(start)}", f"send = {toml_value(send)}"]
    for section, model, effort in (("orchestrator", args.claude_model, args.claude_effort),
                                   ("builder", args.claude_model, args.claude_effort),
                                   ("planner", args.codex_model, args.codex_effort),
                                   ("investigator", args.codex_model, args.codex_effort),
                                   ("reviewer", args.codex_model, args.codex_effort)):
        roles += [f"[{section}]", *([f"model = {toml_value(model)}"] if model else []), f"effort = {toml_value(effort)}"]
    (aw / "bin" / "roles.local.toml").write_text("\n".join(roles) + "\n")
    checks = case.get("checks") or {}
    (aw / "bin" / "checks.local.toml").write_text(
        "\n".join([f"[{case['id']}]", *(f"{k} = {toml_value(v)}" for k, v in checks.items())]) + "\n")
    return sha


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
    (trial_dir / "logs").mkdir(exist_ok=True)
    (trial_dir / "bin").mkdir(exist_ok=True)
    shutil.copy(EVAL / "worker.py", trial_dir / "bin" / "worker.py")
    env.update({
        "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"), "CODEX_HOME": str(home / ".codex"),
        "EVAL_RUN": str(trial_dir), "EVAL_MAX_WORKER_CALLS": str(args.max_worker_calls),
        "EVAL_CLAUDE_BIN": json.dumps(agent_bin("claude", args)), "EVAL_CODEX_BIN": json.dumps(agent_bin("codex", args)),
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
    return text + f"\n- Limits: {args.minutes} minutes of wall-clock time and {args.max_turns} turns. Commit and push before either runs out.\n"


def orchestrator_argv(args, system, resume=None, env=None):
    return [*worker.claude_argv(args.claude_model, args.claude_effort, resume, env), "--max-turns", str(args.max_turns),
            "--append-system-prompt", system]


def task_trial(case, arm, trial_dir, args):
    repo, origin = stage(case, trial_dir)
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


def trial(case, arm, trial_dir, args, repo, origin):
    kind, ref = parse_arm(arm)
    env = child_env(trial_dir, args)
    if case.get("path"):  # tools the case needs, such as its virtualenv's python3
        env["PATH"] = os.pathsep.join([*(str(trial_dir / d) for d in case["path"]), env["PATH"]])
    logs, prompt = trial_dir / "logs", (case["dir"] / "prompt.md").read_text()
    deadline = time.time() + args.minutes * 60
    row = {}
    if kind == "workflow":
        # The workflow's scripts keep ticket folders in /tmp/<ticket>, so each trial gets its own ticket id.
        ticket = f"EVAL-{time.time_ns() // 1000 % 10**12}"
        row.update(ref=ref, sha=install(ref, Path(env["HOME"]), trial_dir, case, args), ticket=ticket)
        # The marker keeps archive(), the Ticket Board and stats.py in your own sessions away from this folder.
        # It is in place before the folder gets its ticket name, so no sweep sees the folder unmarked.
        folder = Path(tempfile.mkdtemp(dir=SCRATCH))
        (folder / ".eval-trial").write_text("eval/run.py trial: not a real ticket\n")
        folder.rename(SCRATCH / ticket)
        system = system_prompt("workflow.md", args, TICKET=ticket)
        status, seconds = run_proc(orchestrator_argv(args, system, env=env), repo, env, f"{ticket}: {prompt}",
                                   args.minutes * 60, logs / "claude.jsonl", logs / "claude.err")
        results = [claude_result((logs / "claude.jsonl").read_text())]
    else:
        system = system_prompt("baseline.md", args)
        status, seconds = run_proc(orchestrator_argv(args, system, env=env), repo, env, prompt,
                                   args.minutes * 60, logs / "claude.jsonl", logs / "claude.err")
        results = [claude_result((logs / "claude.jsonl").read_text())]
        session = worker.claude_final((logs / "claude.jsonl").read_text())[0]
        if status == "ok" and session and time.time() < deadline:
            status, more = run_proc(orchestrator_argv(args, system, session, env), repo, env,
                                    (EVAL / "arms" / "self-review.md").read_text(), max(1, deadline - time.time()),
                                    logs / "claude-review.jsonl", logs / "claude-review.err")
            seconds += more
            results.append(claude_result((logs / "claude-review.jsonl").read_text()))
    sweep_workers(trial_dir)
    result = merge_results(results)
    if status == "ok" and not result:
        status = "no result"
    elif status == "ok" and (result.get("is_error") or result.get("subtype") != "success"):
        status = f"agent stopped: {result.get('subtype')}"  # e.g. error_max_turns; still graded below
    if hit_usage_limit(*logs.glob("claude*.jsonl"), *logs.glob("worker-*.jsonl")):
        status = "usage limit"  # not an agent result; the run stops after this trial
    calls = worker_calls(trial_dir)
    row.update(seconds=seconds, status=status, claude=result, workers=calls,
               codex_usage=sum_usage(c.get("usage") for c in calls if c["agent"] == "codex"),
               worker_cost=sum(c.get("cost") or 0 for c in calls if c["agent"] == "claude"))
    if kind == "workflow":
        folder = SCRATCH / row["ticket"]
        if folder.exists():
            shutil.copytree(folder, logs / "scratch-final", dirs_exist_ok=True)
            shutil.rmtree(folder, ignore_errors=True)
    row["tests"] = grade(case, repo, trial_dir)
    row["quality"] = quality(repo, args.quality_cmd)
    row["pushed"] = git(origin, "rev-parse", "main") != git(repo, "rev-parse", "base")
    if kind == "workflow":
        row["facts"] = workflow_facts(trial_dir, repo, origin)
    return row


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
    overrides = trial_dir / "home" / "agent-workflow" / "gate-overrides.log"
    rows = [line.split("\t") for line in overrides.read_text().splitlines()] if overrides.exists() else []
    statuses = re.findall(r"(?m)^Status: (\w+)", "\n".join(f.read_text() for f in ledgers))
    return {
        "workers": {a: sum(c["agent"] == a for c in calls) for a in ("claude", "codex")},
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
    Cost is cumulative, so the last one holds the total; `usage` is per segment, so it is summed.
    """
    results = []
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") == "result":
            results.append(e)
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
        ran = {}
        for line in out.stdout.splitlines():
            for tag in ("PASSED", "FAILED", "ERROR"):
                if line.startswith(tag + " "):
                    ran[line.split(" ", 1)[1].split(" - ")[0]] = tag
        outcome = {}
        for i in ids:
            mine = [r for n, r in ran.items() if n == i or n.startswith(i + "[")]
            outcome[i] = "ok" if mine and all(r == "PASSED" for r in mine) else "fail"
        return outcome, out.returncode
    # Python 3.11+ prints "test_x (pkg.mod.Class.test_x)"; older versions omit the method name.
    return {m[1] if m[1].endswith("." + m[0]) else f"{m[1]}.{m[0]}": m[2]
            for m in TEST_LINE.findall(out.stderr + out.stdout)}, out.returncode


def grade(case, repo, trial_dir):
    """Hidden tests on the base and on the result, in separate copies the agent never saw.

    fail_to_pass: tests that fail on base and pass now (the task). pass_to_pass: tests that
    passed on base and still pass (nothing broken).
    """
    results = {}
    for name, ref in (("base", "base"), ("after", None)):
        copy = trial_dir / f"grade-{name}"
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
    f2p = [t for t, r in base.items() if r != "ok"]
    p2p = [t for t, r in base.items() if r == "ok"]
    failing = sorted(t for t, r in {**dict.fromkeys(base, None), **after}.items() if r != "ok")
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
        if ok:
            tmp = Path(args.output) / "preflight"
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            env = child_env(tmp, args)
            # `claude auth status` passes with a mangled token, so make one tiny real call instead.
            for argv in (["claude", "-p", "Reply with the word ok.", "--model", "haiku", "--max-turns", "1"],
                         ["codex", "login", "status"]):
                r = subprocess.run(argv, check=False, env=env, cwd=tmp, capture_output=True, text=True, timeout=120,
                                   stdin=subprocess.DEVNULL)
                say(r.returncode == 0, " ".join(argv[:2]) + " in the isolated environment")
            shutil.rmtree(tmp, ignore_errors=True)
    return ok


def run(args):
    if args.live and not preflight(args):
        sys.exit("Preflight failed; nothing was run.")
    arms = [arm_label(a) for a in (args.arm or ["baseline", "workflow"])]
    for a in arms:
        try:
            if ref := parse_arm(a)[1]:
                resolve(ref)
        except subprocess.CalledProcessError:
            sys.exit(f"no commit for {a}")
    out = Path(args.output) / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    cases = load_cases(args.case, args.cases)
    if not cases:
        sys.exit("No matching cases.")
    rng = random.Random(args.seed)
    meta = {k: v for k, v in vars(args).items() if k != "func"}
    (out / "run.json").write_text(json.dumps({**meta, "arms": arms, "started": time.strftime("%FT%T%z")}, indent=2))
    with open(out / "results.jsonl", "a") as results:
        for case in cases:
            for trial in range(1, args.repeats + 1):
                order = list(arms)
                rng.shuffle(order)  # random arm order per trial
                for arm in order:
                    trial_dir = out / f"{case['id']}-{safe(arm)}-{trial}"
                    trial_dir.mkdir()
                    if not args.live and (case["dir"] / "fake").exists():
                        shutil.copytree(case["dir"] / "fake", trial_dir / "case")
                    print(f"{case['id']} {arm} #{trial} …", flush=True)
                    try:
                        row = task_trial(case, arm, trial_dir, args)
                    except Exception as e:  # noqa: BLE001 - an infrastructure failure, never an agent result
                        row = {"status": "harness error", "error": f"{type(e).__name__}: {e}"[:300]}
                    row = {"case": case["id"], "arm": arm, "trial": trial, "live": args.live, **row}
                    results.write(json.dumps(row) + "\n")
                    results.flush()
                    print(f"  {row['status']}", flush=True)
                    if row["status"] == "usage limit":
                        sys.exit(f"Stopped: a subscription usage limit was hit. Results so far are in {out}; "
                                 "rerun the remaining cases after it resets.")
                    if not args.keep:
                        shutil.rmtree(trial_dir / "home", ignore_errors=True)  # holds the auth copy
    print(out)
    report(argparse.Namespace(results=out))


def report(args):
    rows = [json.loads(line) for line in (Path(args.results) / "results.jsonl").read_text().splitlines()]
    md = [f"# Eval results: {Path(args.results).name}", ""]
    if any(not r.get("live") for r in rows):
        md += ["> Fake agents: these numbers test the harness, not the workflow.", ""]

    def stat(values):
        values = [v for v in values if v is not None]
        if not values:
            return "–"
        mean = statistics.mean(values)
        def num(v):
            return f"{v:,.0f}" if abs(v) >= 100 else f"{v:.3g}"
        return num(mean) + (f" ({num(min(values))}–{num(max(values))})" if len(values) > 1 else "")

    arms = list(dict.fromkeys(r["arm"] for r in rows))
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
    failed = [r for r in rows if r["status"] != "ok"]
    if failed:
        md += ["## Trials that didn't finish cleanly", ""]
        md += [f"- {r['case']} {r['arm']} #{r['trial']}: {r['status']} {r.get('error', '')}".rstrip() for r in failed]
        md.append("")
    text = "\n".join(md)
    (Path(args.results) / "report.md").write_text(text)
    print(text)


# ---------- blind A/B judge ----------
# shortcut: the side-by-side judge stays until the verified-defect judge (REDESIGN.md step 2) replaces it.

TRIAL_DIR = re.compile(r"^(.+?)-(baseline|workflow(?:@[\w.@-]+)?)-(\d+)$")


def change_diff(repo):
    """Everything the agent changed against `base`: committed, staged, unstaged and untracked."""
    with tempfile.TemporaryDirectory() as d:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(d) / "index")}
        git(repo, "read-tree", "HEAD", env=env)
        git(repo, "add", "-A", env=env)
        return git(repo, "diff", "--cached", "base", env=env)


def parse_verdict(text):
    m = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        v = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    return v if isinstance(v, dict) and isinstance(v.get("A"), list) and isinstance(v.get("B"), list) else None


def unblind(verdict, order, arms=("baseline", "workflow")):
    """order "fwd": A was arms[0], B arms[1]; "rev": the reverse."""
    arm = dict(zip("AB", arms if order == "fwd" else arms[::-1]))
    return {arm["A"]: verdict["A"], arm["B"]: verdict["B"],
            "prefer": arm.get(verdict.get("prefer"), "tie"), "why": verdict.get("why")}


def finished_trials(dirs, arms=("baseline", "workflow")):
    """{(case, n): {arm: repo}} for trials of both arms that finished without a usage limit or harness error."""
    pairs = {}
    for d in dirs:
        rows = [json.loads(line) for line in (d / "results.jsonl").read_text().splitlines()]
        bad = {(r["case"], safe(r["arm"]), r["trial"]) for r in rows if r["status"] in ("usage limit", "harness error")}
        for t in sorted(d.iterdir()):
            m = TRIAL_DIR.match(t.name)
            if m and m[2] in arms and (t / "repo").exists() and (m[1], m[2], int(m[3])) not in bad:
                pairs.setdefault((m[1], int(m[3])), {}).setdefault(m[2], t / "repo")
    return {k: v for k, v in pairs.items() if len(v) == 2}


def judge(args):
    """Blind A/B review of each case's diffs from two arms, twice with the labels swapped."""
    dirs, arms = [Path(d) for d in args.results], tuple(safe(arm_label(a)) for a in args.arms)
    cases = {c["id"]: c for c in load_cases(None, args.cases)}
    pairs = {k: v for k, v in finished_trials(dirs, arms).items() if k[0] in cases}
    if not pairs:
        sys.exit(f"No case has a finished {arms[0]} and {arms[1]} trial with its repo.")
    out = dirs[0] / f"judge-{arms[0]}-vs-{arms[1]}"
    out.mkdir(exist_ok=True)
    template = (EVAL / "arms" / "judge.md").read_text()
    rows = []
    for (case_id, n), repos in sorted(pairs.items()):
        diffs = {arm: change_diff(repo) for arm, repo in repos.items()}
        ticket = (cases[case_id]["dir"] / "prompt.md").read_text()
        with tempfile.TemporaryDirectory() as base:  # the code before either change, for context
            export(repos[arms[0]], "base", base)
            for order in ("fwd", "rev"):
                a, b = (diffs[arms[0]], diffs[arms[1]]) if order == "fwd" else (diffs[arms[1]], diffs[arms[0]])
                prompt = template.replace("__TICKET__", ticket).replace("__A__", a).replace("__B__", b)
                log = out / f"{case_id}-{n}-{order}.json"
                if args.live:
                    home = out / "home"
                    env = {**clean_env(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"),
                           "CLAUDE_CODE_OAUTH_TOKEN": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "")}
                    argv = [shutil.which("claude") or "claude", "-p", "--output-format", "json",
                            "--model", args.claude_model, "--effort", args.claude_effort, "--max-turns", "60",
                            "--permission-mode", "dontAsk", "--allowedTools", "Read", "Glob", "Grep",
                            "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
                    status, _ = run_proc(argv, base, env, prompt, args.minutes * 60, log, out / "judge.err")
                    if hit_usage_limit(log):
                        sys.exit(f"Stopped: a usage limit was hit. Judged so far: {out}")
                    try:
                        meta = json.loads(log.read_text())
                    except ValueError:
                        meta = {}
                else:  # fake: no defects, a tie; tests the plumbing only
                    status, meta = "ok", {"result": '{"A": [], "B": [], "prefer": "tie", "why": "fake"}'}
                verdict = parse_verdict(meta.get("result"))
                row = {"case": case_id, "trial": n, "order": order, "status": status if verdict else "unparsed",
                       "cost": meta.get("total_cost_usd"), **(unblind(verdict, order, arms) if verdict else {})}
                rows.append(row)
                print(f"{case_id} #{n} {order}: {row.get('prefer', row['status'])}", flush=True)
    (out / "judge.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def count(r, arm, sev):
        return sum(f.get("severity") == sev for f in r.get(arm, []))
    x, y = arms
    md = ["# Blind A/B judge", "", (f"| Case | Trial | Order | {x} blocking / should-fix | "
          f"{y} blocking / should-fix | Prefers |"), "|---|---|---|---|---|---|"]
    md += [f"| {r['case']} | {r['trial']} | {r['order']} | {count(r, x, 'blocking')} / "
           f"{count(r, x, 'should_fix')} | {count(r, y, 'blocking')} / "
           f"{count(r, y, 'should_fix')} | {r.get('prefer', r['status'])} |" for r in rows]
    ok = [r for r in rows if "prefer" in r]
    md += ["", (f"Preferred: {y} {sum(r['prefer'] == y for r in ok)}, {x} "
           f"{sum(r['prefer'] == x for r in ok)}, tie {sum(r['prefer'] == 'tie' for r in ok)} "
           f"of {len(ok)} judgements. Defects are the judge's claims: check them before you cite them.")]
    if not args.live:
        md.insert(1, "\n> Fake judge: these numbers test the harness, not the code.")
    (out / "judge.md").write_text("\n".join(md) + "\n")
    print("\n".join(md))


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
        sp.add_argument("--max-worker-calls", type=int, default=20)

    sp = sub.add_parser("preflight")
    common(sp)
    sp.set_defaults(func=lambda a: sys.exit(0 if preflight(a) else 1))
    sp = sub.add_parser("run")
    common(sp)
    sp.add_argument("--arm", action="append", type=lambda a: arm_label(a),
                    help="baseline or workflow[@ref] (repeatable; default baseline and workflow)")
    sp.add_argument("--case", action="append", help="only this case (repeatable)")
    sp.add_argument("--cases", default=str(CASES), help="folder of cases, e.g. a private one outside the repo")
    sp.add_argument("--repeats", type=int, default=3)
    sp.add_argument("--minutes", type=int, default=60, help="wall-clock limit per trial")
    sp.add_argument("--max-turns", type=int, default=150)
    sp.add_argument("--quality-cmd", help="replace ruff: command printing JSON [{rule, path}]")
    sp.add_argument("--seed", type=int, default=0)
    sp.add_argument("--keep", action="store_true", help="keep each trial's isolated home folder")
    sp.set_defaults(func=run)
    sp = sub.add_parser("report")
    sp.add_argument("results")
    sp.set_defaults(func=report)
    sp = sub.add_parser("judge", help="blind A/B review of two arms' diffs; pairs trials across result dirs")
    common(sp)
    sp.add_argument("--arms", nargs=2, default=["baseline", "workflow"], metavar="ARM",
                    help="the two arms to compare (default: baseline workflow)")
    sp.add_argument("results", nargs="+")
    sp.add_argument("--cases", default=str(CASES))
    sp.add_argument("--minutes", type=int, default=30, help="wall-clock limit per judgement")
    sp.set_defaults(func=judge)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
