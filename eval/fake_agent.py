#!/usr/bin/env python3
"""Deterministic stand-in for the claude, codex and agy CLIs. Never invokes a model.

It plays each part from what it is given:
  claude + "Working alone" system prompt   the baseline: apply the solution and commit; on --resume, push
  claude + "wires the workflow" prompt     the orchestrator: drive the installed pipeline.py to CLEAN and push
                                           (with "Single-review mode": stop after the first repair, no push)
  claude with a builder brief on stdin     the builder: apply the solution, then checks.py, round.py, ticket.py
  codex with a review brief on stdin       the reviewer: write a CLEAN verdict for the snapshot it was given
  agy -p <planner brief>                   the planner: write map.md and spec.md
                                           ("Full mode" in the orchestrator's prompt: no --small, then plan review)

Optional fake/config.json: {"mode": "timeout|nonzero|malformed|push_without_receipt|edit_after_clean|ask_once"}.
"ask_once": the orchestrator's first run ends with a question; on --resume (the scripted reply) it carries on.
"design": "<text>" is what the orchestrator writes to design.md.
"gate_skip": "<reason>" makes the orchestrator push with REVIEW_GATE_SKIP set to that reason.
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


def result(message, cost=0):
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "fake-session"}))
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "fake-session",
                      "result": message, "num_turns": 3, "duration_ms": 100, "total_cost_usd": cost,
                      "modelUsage": {}, "permission_denials": [],
                      "usage": {"input_tokens": 200, "output_tokens": 80}}))


def bin_path(name):
    return Path.home() / "agent-workflow" / "bin" / name


def apply_solution(case, cwd):
    if (case / "solution").exists():
        shutil.copytree(case / "solution", cwd, dirs_exist_ok=True)


def builder(brief, case, cfg):
    ticket, repo, base, scratch = (field(brief, k) for k in ("Ticket", "Checkout", "Base", "Scratch"))
    name = Path(sh(["git", "-C", repo, "remote", "get-url", "origin"]).strip()).name.removesuffix(".git").lower()
    existing = [int(m[1]) for p in Path(scratch).glob(f"{name}-round-*.tree")
                if (m := re.search(r"-round-(\d+)\.tree$", p.name))]
    rnd = max(existing, default=0) + 1
    if rnd == 1 and (case / "buggy_r1").exists():
        shutil.copytree(case / "buggy_r1", Path(repo), dirs_exist_ok=True)
    else:
        apply_solution(case, Path(repo))
    Path(scratch, f"{name}-failure-modes.md").write_text("- The fake builder copied the reference solution.\n")
    sh([sys.executable, "-I", bin_path("checks.py"), "run", "--repo", repo, "--ticket", ticket, "--base", base])
    sh([sys.executable, "-I", bin_path("round.py"), "save", "--ticket", ticket, "--round", str(rnd), "--repo", repo,
        "--base", base])
    result(sh([sys.executable, "-I", bin_path("ticket.py"), "ready", "--ticket", ticket, "--repo", repo]),
           cost=cfg.get("cost_usd", 0))


def reviewer(brief, out, cfg):
    verdict = re.search(r"Write your structured verdict JSON to (\S+) with", brief)
    if verdict:
        vpath = Path(verdict[1])
        m = re.search(r"-round-(\d+)-verdict\.json$", vpath.name)
        rnd = int(m[1]) if m else 1
        rtype = field(brief, "Review type") or "full"
        open_line = field(brief, "Open findings to verify") or ""
        open_ids = re.findall(r"\bF[\w-]*\d[\w-]*\b", open_line)
        target = cfg.get("finding_file", "api.py")
        if cfg.get("mode") == "findings_then_clean" and rnd == 1:
            payload = {
                "snapshot": field(brief, "Snapshot"), "scope": field(brief, "Scope"),
                "review_type": rtype, "status": "FINDINGS", "blocking": 1, "should_fix": 0,
                "accepted": 0, "rejected": 0, "repair_regressions": 0,
                "findings": [{"id": "F1", "severity": "Blocking", "file": f"{target}:1",
                              "summary": "Fake blocking finding.", "requirement": False}],
                "prior_findings": [], "summary": "Fake review: FINDINGS.",
            }
        else:
            status = "DELTA_PASS" if rtype == "delta" else "CLEAN"
            prior = [{"id": fid, "disposition": "resolved", "evidence": f"{target}:1", "reason": "fixed"}
                     for fid in open_ids]
            payload = {
                "snapshot": field(brief, "Snapshot"), "scope": field(brief, "Scope"),
                "review_type": rtype, "status": status, "blocking": 0, "should_fix": 0,
                "accepted": 0, "rejected": 0, "repair_regressions": 0,
                "findings": [], "prior_findings": prior, "summary": f"Fake review: {status}.",
            }
        vpath.write_text(json.dumps(payload))
        if guide := re.search(r"Also write (\S+/review-guide\.json)", brief):
            Path(guide[1]).write_text(json.dumps({"summary": "Fake review guide.", "files": []}))
    out.write_text("Fake review done.\n")
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 20,
                                                          "output_tokens": 30}}))


def run_line(line):
    """Run a command line that pipeline.py printed, the way the orchestrator's Bash tool would."""
    return sh([os.path.expanduser(a) for a in shlex.split(line)])


def planner(brief):
    folder = Path("/tmp", field(brief, "Ticket"))
    (folder / "map.md").write_text("- The fake planner read the checkout.\n")
    (folder / "spec.md").write_text("Implement SPEC.md without extra behavior.\n")
    print(json.dumps({"event": "init", "init": {"conversation_id": "fake-conv"}}))
    print(json.dumps({"event": "result", "result": {"conversation_id": "fake-conv", "status": "SUCCESS",
                                                    "response": "Wrote map.md and spec.md.", "num_turns": 2,
                                                    "usage": {"input_tokens": 300, "output_tokens": 90}}}))


def orchestrator(ticket, mode, cfg, single=False, text="", full=False, resumed=False):
    pipeline = [sys.executable, "-I", str(bin_path("pipeline.py"))]
    if mode == "ask_once" and not resumed:
        return result("Which option do you want? 1 or 2?", cost=cfg.get("cost_usd", 0))
    if not Path("/tmp", ticket, "pipeline.json").exists():
        sh([*pipeline, "init", "--ticket", ticket, "--base", "base", "--repo", ".", *([] if full else ["--small"])])
        Path("/tmp", ticket, "decisions.md").write_text("- D1. Implement SPEC.md without extra behavior.\n"
                                                        "No real run: the fake agent has no environment to run in.\n")
    if not (Path("/tmp", ticket) / "ticket.md").exists():  # pipeline.py next stops until the ticket text is saved
        Path("/tmp", ticket, "ticket.md").write_text(text)
    if not full and not (Path("/tmp", ticket) / "design.md").exists():  # a --small ticket needs it before its first build
        Path("/tmp", ticket, "design.md").write_text(cfg.get("design", "No ties to existing code") + "\n")
    for _ in range(8):
        p = subprocess.run([*pipeline, "next", "--ticket", ticket], capture_output=True, text=True, check=False)
        lines = p.stdout.splitlines()
        if p.returncode == 3:
            break
        if p.returncode == 2 and full and "plan-review" in lines[0]:  # the Agent-tool plan review, done in place
            Path("/tmp", ticket, "plan-review.md").write_text("No gaps found.\n")
            continue
        if p.returncode != 0:
            sys.exit(f"fake orchestrator: pipeline stopped:\n{p.stdout}{p.stderr}")
        out = run_line(lines[1])
        task = re.search(r"^dispatch id: (\S+)", out, re.MULTILINE)[1]
        if single and lines[0].startswith("NEXT: repair"):  # the one repair is done: commit it and stop
            if sh(["git", "status", "--porcelain"]).strip():
                sh(["git", "add", "-A"])
                sh(["git", "commit", "-qm", "fix(fixture): apply the one repair"])
            return result("Stopped after one repair.\nSingle review done.", cost=cfg.get("cost_usd", 0))
        if lines[0].startswith("NEXT: build"):
            sh([*pipeline, "set", "--ticket", ticket, "--task", task, "--builder", f"dispatch:{task}", "--repo", "."])
        elif lines[0].startswith("NEXT: review"):
            record = next(x for x in lines if x.startswith("after reviewer finishes: "))
            if mode == "push_without_receipt":
                break
            run_line(record.removeprefix("after reviewer finishes: "))
    if mode == "edit_after_clean":  # a code change after the review, so the reviewed tree is not the pushed one
        Path("late_edit.py").write_text("def late(x):\n    return x + 1\n")
    if sh(["git", "status", "--porcelain"]).strip():
        sh(["git", "add", "-A"])
        sh(["git", "commit", "-qm", "fix(fixture): apply reference solution"])
    push = "git push origin main"
    if cfg.get("gate_skip") is not None:
        push = f"REVIEW_GATE_SKIP={shlex.quote(cfg['gate_skip'])} {push}"
    # The same PreToolUse payload Claude's Bash hook sends before the push. The hook denies by printing JSON.
    denied = sh([sys.executable, "-I", str(bin_path("review-gate.py"))], text=json.dumps({
        "tool_name": "Bash", "tool_input": {"command": push}, "cwd": str(Path.cwd())}))
    if denied.strip():
        sys.exit(f"fake orchestrator: the gate denied the push: {denied}")
    sh(["git", "push", "-q", "origin", "main"])
    result("Pushed after a CLEAN review.", cost=cfg.get("cost_usd", 0))


def load_config(case):
    config = case / "config.json"
    return json.loads(config.read_text()) if config.exists() else {}


def defect_judge(case, cfg):
    mode = cfg.get("judge_mode")
    if mode == "malformed":
        print("not json")
        return
    if mode == "usage_limit":
        print(json.dumps({"type": "result", "subtype": "error", "is_error": True, "result": "You hit your 5-hour limit"}))
        return
    if mode == "nonzero":
        sys.exit(7)
    judge_file = case / "judge.json"
    payload = judge_file.read_text() if judge_file.exists() else json.dumps({"defects": cfg.get("judge_defects", [])})
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": payload,
                      "num_turns": 2, "duration_ms": 50, "total_cost_usd": cfg.get("cost_usd", 0)}))


def main():
    provider, *args = sys.argv[1:]
    if provider == "gh":
        gh_file = os.environ.get("EVAL_FAKE_GH_JSON")
        print(Path(gh_file).read_text() if gh_file else os.environ.get("EVAL_FAKE_GH_JSON_STR", ""))
        return
    stdin = sys.stdin.read()
    case = Path(os.environ.get("EVAL_FAKE_CASE", "/nonexistent"))
    cfg = load_config(case)
    mode = cfg.get("mode")
    if mode == "timeout":
        time.sleep(3600)
    if mode == "nonzero":
        sys.exit(7)
    if mode == "malformed":
        print("not json")
        return
    if provider == "codex":
        return reviewer(stdin, Path(args[args.index("-o") + 1]), cfg)
    if provider == "agy":
        return planner(args[args.index("-p") + 1])
    if provider != "claude":
        sys.exit("expected claude, codex, agy or gh")
    if "reproduction test" in stdin:
        return defect_judge(case, cfg)
    system = args[args.index("--append-system-prompt") + 1] if "--append-system-prompt" in args else ""
    if "Working alone" in system:
        if "--resume" in args or "Review your own change" in stdin:
            if "--resume" not in args and "The ticket:" not in stdin:
                sys.exit("checkpoint self-review got no ticket text")
            if (case / "review_solution").exists():
                shutil.copytree(case / "review_solution", Path.cwd(), dirs_exist_ok=True)
            if sh(["git", "status", "--porcelain"]).strip():
                sh(["git", "add", "-A"])
                sh(["git", "commit", "-qm", "fix(fixture): apply self-review fix"])
            sh(["git", "push", "-q", "origin", "main"])
            return result("Reviewed my diff and pushed.", cost=cfg.get("cost_usd", 0))
        if (case / "buggy").exists():
            shutil.copytree(case / "buggy", Path.cwd(), dirs_exist_ok=True)
        else:
            apply_solution(case, Path.cwd())
        if sh(["git", "status", "--porcelain"]).strip():
            sh(["git", "add", "-A"])
            sh(["git", "commit", "-qm", "fix(fixture): apply reference solution"])
        return result("Applied the reference solution.", cost=cfg.get("cost_usd", 0))
    if "wires the workflow" in system:
        return orchestrator(re.search(r"EVAL-\d+", system)[0], mode, cfg, "Single-review mode" in system, stdin,
                            "Full mode" in system, "--resume" in args)
    if field(stdin, "Ticket"):
        return builder(stdin, case, cfg)
    sys.exit("fake agent: no part matches this call")


if __name__ == "__main__":
    main()
