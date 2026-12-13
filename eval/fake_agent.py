#!/usr/bin/env python3
"""Deterministic stand-in for the claude and codex CLIs. Never invokes a model.

It plays each part from what it is given:
  claude + "Working alone" system prompt   the baseline: apply the solution and commit; on --resume, push
  claude + "wires the workflow" prompt     the orchestrator: drive the installed pipeline.py to CLEAN and push
  claude with a builder brief on stdin     the builder: apply the solution, then checks.py, round.py, ticket.py
  codex with a review brief on stdin       the reviewer: write a CLEAN verdict for the snapshot it was given

Optional fake/config.json: {"mode": "timeout|nonzero|malformed|push_without_receipt"}.
fake/solution/ holds the files the builder copies into the checkout.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path


def sh(argv, cwd=None, text=None):
    p = subprocess.run(argv, cwd=cwd, input=text, text=True, capture_output=True, check=False)
    if p.returncode:
        sys.exit(f"fake agent: {' '.join(map(str, argv))} exited {p.returncode}:\n{p.stdout}{p.stderr}")
    return p.stdout


def field(text, name):
    m = re.search(rf"^{name}: (.+)$", text, re.MULTILINE)
    return m[1].strip() if m else None


def result(message):
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "fake-session"}))
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "fake-session",
                      "result": message, "num_turns": 3, "duration_ms": 100, "total_cost_usd": 0,
                      "modelUsage": {}, "permission_denials": [],
                      "usage": {"input_tokens": 200, "output_tokens": 80}}))


def bin_path(name):
    return Path.home() / "agent-workflow" / "bin" / name


def apply_solution(case, cwd):
    if (case / "solution").exists():
        shutil.copytree(case / "solution", cwd, dirs_exist_ok=True)


def builder(brief, case):
    ticket, repo, base, scratch = (field(brief, k) for k in ("Ticket", "Checkout", "Base", "Scratch"))
    apply_solution(case, Path(repo))
    name = Path(sh(["git", "-C", repo, "remote", "get-url", "origin"]).strip()).name.removesuffix(".git").lower()
    Path(scratch, f"{name}-failure-modes.md").write_text("- The fake builder copied the reference solution.\n")
    sh([sys.executable, "-I", bin_path("checks.py"), "run", "--repo", repo, "--ticket", ticket, "--base", base])
    sh([sys.executable, "-I", bin_path("round.py"), "save", "--ticket", ticket, "--round", "1", "--repo", repo,
        "--base", base])
    result(sh([sys.executable, "-I", bin_path("ticket.py"), "ready", "--ticket", ticket, "--repo", repo]))


def reviewer(brief, out):
    verdict = re.search(r"Write your structured verdict JSON to (\S+) with", brief)
    if verdict:
        Path(verdict[1]).write_text(json.dumps({
            "snapshot": field(brief, "Snapshot"), "scope": field(brief, "Scope"),
            "review_type": field(brief, "Review type"), "status": "CLEAN", "blocking": 0, "should_fix": 0,
            "accepted": 0, "rejected": 0, "repair_regressions": 0, "findings": [], "prior_findings": [],
            "summary": "Fake review: CLEAN."}))
        if guide := re.search(r"Also write (\S+/review-guide\.json)", brief):
            Path(guide[1]).write_text(json.dumps({"summary": "Fake review guide.", "files": []}))
    out.write_text("Fake review done.\n")
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 20,
                                                          "output_tokens": 30}}))


def run_line(line):
    """Run a command line that pipeline.py printed, the way the orchestrator's Bash tool would."""
    return sh([os.path.expanduser(a) for a in shlex.split(line)])


def orchestrator(ticket, mode):
    pipeline = [sys.executable, "-I", str(bin_path("pipeline.py"))]
    sh([*pipeline, "init", "--ticket", ticket, "--base", "base", "--repo", ".", "--small"])
    Path("/tmp", ticket, "decisions.md").write_text("- D1. Implement SPEC.md without extra behavior.\n"
                                                    "No real run: the fake agent has no environment to run in.\n")
    for _ in range(4):
        p = subprocess.run([*pipeline, "next", "--ticket", ticket], capture_output=True, text=True, check=False)
        lines = p.stdout.splitlines()
        if p.returncode == 3:
            break
        if p.returncode != 0:
            sys.exit(f"fake orchestrator: pipeline stopped:\n{p.stdout}{p.stderr}")
        out = run_line(lines[1])
        task = re.search(r"^dispatch id: (\S+)", out, re.MULTILINE)[1]
        if lines[0].startswith("NEXT: build"):
            sh([*pipeline, "set", "--ticket", ticket, "--task", task, "--builder", f"dispatch:{task}", "--repo", "."])
        elif lines[0].startswith("NEXT: review"):
            record = next(x for x in lines if x.startswith("after reviewer finishes: "))
            if mode == "push_without_receipt":
                break
            run_line(record.removeprefix("after reviewer finishes: "))
    sh(["git", "add", "-A"])
    sh(["git", "commit", "-qm", "fix(fixture): apply reference solution"])
    # The same PreToolUse payload Claude's Bash hook sends before the push. The hook denies by printing JSON.
    denied = sh([sys.executable, "-I", str(bin_path("review-gate.py"))], text=json.dumps({
        "tool_name": "Bash", "tool_input": {"command": "git push origin main"}, "cwd": str(Path.cwd())}))
    if denied.strip():
        sys.exit(f"fake orchestrator: the gate denied the push: {denied}")
    sh(["git", "push", "-q", "origin", "main"])
    result("Pushed after a CLEAN review.")


def main():
    provider, *args = sys.argv[1:]
    stdin = sys.stdin.read()
    case = Path(os.environ.get("EVAL_FAKE_CASE", "/nonexistent"))
    config = case / "config.json"
    mode = json.loads(config.read_text()).get("mode") if config.exists() else None
    if mode == "timeout":
        time.sleep(3600)
    if mode == "nonzero":
        sys.exit(7)
    if mode == "malformed":
        print("not json")
        return
    if provider == "codex":
        return reviewer(stdin, Path(args[args.index("-o") + 1]))
    if provider != "claude":
        sys.exit("expected claude or codex")
    system = args[args.index("--append-system-prompt") + 1] if "--append-system-prompt" in args else ""
    if "Working alone" in system:
        if "--resume" in args:
            sh(["git", "push", "-q", "origin", "main"])
            return result("Reviewed my diff and pushed.")
        apply_solution(case, Path.cwd())
        sh(["git", "add", "-A"])
        sh(["git", "commit", "-qm", "fix(fixture): apply reference solution"])
        return result("Applied the reference solution.")
    if "wires the workflow" in system:
        return orchestrator(re.search(r"EVAL-\d+", system)[0], mode)
    if field(stdin, "Ticket"):
        return builder(stdin, case)
    sys.exit("fake agent: no part matches this call")


if __name__ == "__main__":
    main()
