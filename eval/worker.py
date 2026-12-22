#!/usr/bin/env python3
"""The eval's host for workers: what `[host] start` and `send` in roles.toml run during a trial.

  python3 <eval>/worker.py start --agent claude|codex|antigravity --model M [--effort E] --worktree path:<dir>|current
                                 --task-title T [--deps JSON] --spec-file BRIEF
  python3 <eval>/worker.py send --to dispatch:<id> --subject S --body-file BRIEF

start runs one child to the end and prints its id (`dispatch id: wN`) and its final message.
send resumes a Claude or Antigravity (agy) child by id with a follow-up brief. Every call is logged to
$EVAL_RUN/logs/workers.jsonl with its agent, seconds, exit, usage and whether a Codex or agy child
changed the checkout. The trial's call limit is $EVAL_MAX_WORKER_CALLS.
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Full Bash: a narrower list blocked venv pythons and cat, so builders could not run tests.
TOOLS = ["Read", "Edit", "Write", "Glob", "Grep", "Bash"]


def claude_argv(model, effort, resume=None, env=None, tools=TOOLS):
    """Fixed flags for every Claude child. Shared with run.py so the orchestrator uses the same ones."""
    env = os.environ if env is None else env
    argv = [*json.loads(env.get("EVAL_CLAUDE_BIN", '["claude"]')), "-p", "--output-format", "stream-json", "--verbose",
            "--model", model, "--permission-mode", "dontAsk", "--allowedTools", *tools,
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    if effort:
        argv += ["--effort", effort]
    return argv + (["--resume", resume] if resume else [])


def codex_argv(cwd, model, effort, out, env=None):
    env = os.environ if env is None else env
    # workspace-write: reviewers and planners write their files to /tmp/<ticket>. The log records repo edits.
    argv = [*json.loads(env.get("EVAL_CODEX_BIN", '["codex"]')), "-a", "never", "exec", "--json",
            "-s", "workspace-write", "-C", str(cwd), "-o", str(out), "-m", model]
    if effort:
        argv += ["-c", f'model_reasoning_effort="{effort}"']
    return argv + ["-"]


def agy_argv(model, effort, brief, resume=None, env=None):
    """Antigravity takes the brief as -p's value, not on stdin. Planners write to /tmp/<ticket>, which agy allows."""
    env = os.environ if env is None else env
    argv = [*json.loads(env.get("EVAL_AGY_BIN", '["agy"]')), "-p", brief, "--model", model,
            "--dangerously-skip-permissions", "--output-format", "stream-json"]
    if effort:
        argv += ["--effort", effort]
    return argv + (["--conversation", resume] if resume else [])


def agy_final(text):
    """(conversation id, result) from agy's stream-json: init and result events carry the id."""
    conv, result = None, None
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            body = e.get(e.get("event")) if isinstance(e.get(e.get("event")), dict) else {}
            conv = body.get("conversation_id") or conv
            if e.get("event") == "result":
                result = body
    return conv, result


def codex_usage(text):
    """Token usage summed over every turn.completed event; None when there were none."""
    total = None
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") == "turn.completed" and isinstance(e.get("usage"), dict):
            total = total or {}
            for k, v in e["usage"].items():
                if isinstance(v, int):
                    total[k] = total.get(k, 0) + v
    return total


def claude_final(text):
    """(session id, result event) from a stream-json log; Nones when the run ended without a result."""
    session, result = None, None
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict):
            session = e.get("session_id") or session
            if e.get("type") == "result":
                result = e
    return session, result


def state(cwd):
    """Tree hash of the checkout's files, tracked and untracked, to see whether a child edited them.

    A commit of the same files keeps the hash, so the orchestrator committing during a review is not an edit.
    """
    with tempfile.TemporaryDirectory() as d:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(d) / "index")}

        def git(*a):
            return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, check=False,
                                  env=env).stdout
        git("read-tree", "HEAD")
        git("add", "-A")
        return git("write-tree")


def child_env(env, trial):
    """env plus the trial's Claude token: run.py writes it to <trial>/home because Claude Code's Bash drops it."""
    tok = trial / "home" / "claude-token"
    if env.get("CLAUDE_CODE_OAUTH_TOKEN") or not tok.exists():
        return dict(env)
    return {**env, "CLAUDE_CODE_OAUTH_TOKEN": tok.read_text().strip()}


def run(argv, cwd, brief, logs, n):
    start = time.time()
    with open(logs / f"worker-{n}.jsonl", "w") as out, open(logs / f"worker-{n}.err", "w") as err:
        p = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=out, stderr=err, text=True,
                             start_new_session=True, env=child_env(os.environ, Path(__file__).resolve().parents[1]))
        # Its own session escapes the trial's process group, so the harness sweeps it by this id.
        (logs / f"worker-{n}.pgid").write_text(str(p.pid))
        try:
            p.communicate(brief, timeout=int(os.environ.get("EVAL_WORKER_TIMEOUT", "1800")))
            code = p.returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        p.wait()
        (logs / f"worker-{n}.pgid").unlink(missing_ok=True)
    return code, round(time.time() - start, 1)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("cmd", choices=["start", "send"])
    p.add_argument("--agent")
    p.add_argument("--model")
    p.add_argument("--effort")
    p.add_argument("--worktree", default="current")
    p.add_argument("--task-title", default="")
    p.add_argument("--deps")
    p.add_argument("--spec-file", "--body-file", dest="brief", type=Path, required=True)
    p.add_argument("--to")
    p.add_argument("--subject", default="")
    a = p.parse_args()

    logs = Path(os.environ["EVAL_RUN"]) / "logs"
    log, ids = logs / "workers.jsonl", logs / "workers.json"
    calls = log.read_text().splitlines() if log.exists() else []
    if len(calls) >= int(os.environ.get("EVAL_MAX_WORKER_CALLS", "20")):
        sys.exit(f"Worker call limit reached ({len(calls)}). Finish with what you have.")
    known = json.loads(ids.read_text()) if ids.exists() else {}
    n = len(calls) + 1
    if a.cmd == "send":
        w = known.get((a.to or "").removeprefix("dispatch:"))
        if not w:
            sys.exit(f"no worker {a.to}; known: {', '.join(known) or 'none'}")
        if w["agent"] not in ("claude", "antigravity"):
            sys.exit("send works only for Claude and Antigravity workers")
        agent, model, effort, cwd, resume = w["agent"], w["model"], w["effort"], w["cwd"], w["session"]
    else:
        if a.agent not in ("claude", "codex", "antigravity") or not a.model:
            sys.exit("start needs --agent claude|codex|antigravity and --model")
        agent, model, effort, resume = a.agent, a.model, a.effort, None
        cwd = a.worktree.removeprefix("path:") if a.worktree.startswith("path:") else os.getcwd()
    brief = a.brief.read_text()
    name = (a.to or "").removeprefix("dispatch:") if a.cmd == "send" else f"w{n}"
    busy = logs / f"{name}.busy"
    while busy.exists() and alive(int(busy.read_text() or 0)):  # a send waits for the same worker's earlier run
        time.sleep(5)
    done = logs / f"worker-{n}.done"
    def finish():
        try:
            out = call(a, logs, n, name, busy, agent, model, effort, cwd, resume, brief)
        except Exception as e:  # noqa: BLE001 - the caller waits for the done file, so it must appear
            out = (f"worker.py failed: {e!r}", 1)
        tmp = done.with_suffix(".tmp")
        tmp.write_text(json.dumps(out))
        tmp.replace(done)
    detach(finish)
    while not done.exists():
        time.sleep(2)
    text, code = json.loads(done.read_text())
    done.unlink()
    print(text)
    sys.exit(code)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError, ValueError):
        return False


def detach(fn):
    """Run fn in a grandchild that launchd or init adopts. Claude Code stops a background command by killing
    its process tree, which took a 10-minute builder with it: the worker now finishes and logs on its own."""
    pid = os.fork()
    if pid == 0:
        try:
            os.setsid()
            if os.fork() == 0:
                null = os.open(os.devnull, os.O_RDWR)  # the caller's pipes stay open until every holder closes them
                for fd in (0, 1, 2):
                    os.dup2(null, fd)
                fn()
        finally:
            os._exit(0)
    os.waitpid(pid, 0)


def call(a, logs, n, name, busy, agent, model, effort, cwd, resume, brief):
    """Run one worker call to the end and log it. Returns the caller's output and exit code."""
    busy.write_text(str(os.getpid()))
    log, ids = logs / "workers.jsonl", logs / "workers.json"
    result = logs / f"worker-{n}.md"
    before = state(cwd)
    argv = (claude_argv(model, effort, resume) if agent == "claude" else agy_argv(model, effort, brief, resume)
            if agent == "antigravity" else codex_argv(cwd, model, effort, result))
    code, seconds = run(argv, cwd, "" if agent == "antigravity" else brief, logs, n)
    text = (logs / f"worker-{n}.jsonl").read_text()
    row = {"n": n, "cmd": a.cmd, "agent": agent, "model": model, "title": a.task_title or a.subject,
           "exit": code, "seconds": seconds}
    if agent in ("claude", "antigravity"):
        session, final = claude_final(text) if agent == "claude" else agy_final(text)
        known = json.loads(ids.read_text()) if ids.exists() else {}  # read again: other calls may have ended meanwhile
        known[name] = {"agent": agent, "model": model, "effort": effort, "cwd": cwd, "session": session or resume}
        ids.write_text(json.dumps(known))
        final = final or {}
        row.update(usage=final.get("usage"), cost=final.get("total_cost_usd"), turns=final.get("num_turns"))
        if agent == "antigravity":  # agy reports no USD cost; a status other than SUCCESS is a failed run
            row.update(status=final.get("status"), edited_checkout=state(cwd) != before)
            if code == 0 and final.get("status") != "SUCCESS":
                code = f"agy status {final.get('status')}"
                row["exit"] = code
        message = final.get("result") or final.get("response") or ""
    else:
        row.update(usage=codex_usage(text), edited_checkout=state(cwd) != before)
        message = result.read_text() if result.exists() else ""
    with open(log, "a") as f:
        f.write(json.dumps(row) + "\n")
    busy.unlink(missing_ok=True)
    return f"task id: {name}\ndispatch id: {name}\nexit: {code}\n\n{message}", 0 if code == 0 else 1


if __name__ == "__main__":
    main()
