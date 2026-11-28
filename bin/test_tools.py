"""Self-check for checks.py, round.py, outcomes.py, corpus-diff.py, raises.py, ticket.py and the review-gate.py hooks.

Run: python3 -I ~/agent-workflow/bin/test_tools.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BIN = Path(__file__).resolve().parent
TICKET = f"TEST-TOOLS-{os.getpid()}"


def sh(*a, cwd, ok=True):
    p = subprocess.run(list(a), cwd=cwd, capture_output=True, text=True)
    if ok and p.returncode:
        raise AssertionError(f"{a}: {p.stdout}{p.stderr}")
    return p


def tool(name, *a, cwd, ok=True):
    return sh(sys.executable, "-I", str(BIN / name), *a, cwd=cwd, ok=ok)


def commit(repo, msg):
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg, cwd=repo)
    return sh("git", "rev-parse", "HEAD", cwd=repo).stdout.strip()


def main():
    d = Path(tempfile.mkdtemp())
    repo = d / "work"
    (repo / ".venv" / "bin").mkdir(parents=True)
    os.symlink(sys.executable, repo / ".venv" / "bin" / "python")
    (repo / ".gitignore").write_text(".venv/\n")
    sh("git", "init", "-q", cwd=repo)
    sh("git", "remote", "add", "origin", "https://example.com/client/Demo-Repo.git", cwd=repo)

    # Version 1: one known failure, a matcher, a client.
    (repo / "report.py").write_text("print('FAILED tests/t.py::test_a - boom at 0x7f3a')\nraise SystemExit(1)\n")
    (repo / "match.py").write_text("def classify(s):\n    return 'num' if s.isdigit() else 'word'\n")
    (repo / "client.py").write_text(
        "class NotFound(Exception): pass\n"
        "def get(resp):\n"
        "    if resp.status == 404:\n        raise NotFound()\n"
        "    try:\n        return resp.json()\n"
        "    except ValueError:\n        return None\n")
    base = commit(repo, "v1")

    # Working copy: the known failure now has a new address, plus one new failure; matcher changed.
    (repo / "report.py").write_text(
        "print('FAILED tests/t.py::test_a - boom at 0x9c11')\nprint('FAILED tests/t.py::test_b - new')\nraise SystemExit(1)\n")
    (repo / "match.py").write_text("def classify(s):\n    return 'num' if s.strip().isdigit() else 'word'\n")
    cfg = d / "checks.toml"
    cfg.write_text('[demo-repo]\nunit = "{python} report.py"\n')

    # checks.py: test_a is BASELINE despite a different address, test_b is NEW.
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", base, "--config", str(cfg), cwd=repo, ok=False)
    assert out.returncode == 1, out.stdout
    assert "BASELINE: FAILED tests/t.py::test_a" in out.stdout, out.stdout
    assert "NEW: FAILED tests/t.py::test_b - new" in out.stdout, out.stdout
    assert "1 NEW FAILURE" in out.stdout, out.stdout
    rec = json.loads(Path(f"/tmp/{TICKET}/checks/demo-repo-result.json").read_text())
    assert rec["ok"] is False and rec["new_failures"] == 1 and len(rec["tree"]) == 40, rec

    # checks.py {tests}: only tests touching the change run; no touched tests means skipped.
    (repo / "pkg").mkdir()
    (repo / "pkg" / "__init__.py").write_text("")
    (repo / "pkg" / "util.py").write_text("X = 1\n")
    (repo / "pkg" / "other.py").write_text("Y = 1\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("from pkg import (\n    other,\n    util,\n)\n")
    (repo / "tests" / "test_b.py").write_text("import pkg.util\n")
    (repo / "tests" / "test_util.py").write_text("")
    (repo / "tests" / "test_c.py").write_text("from pkg import other\n")
    (repo / "runner.py").write_text("import sys\nprint('RAN', *sys.argv[1:])\n")
    scfg = d / "scoped.toml"
    scfg.write_text('[demo-repo]\ntest_root = "tests"\nunit = "{python} runner.py {tests}"\n')
    scoped_base = commit(repo, "scoped")
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", scoped_base, "--config", str(scfg), cwd=repo)
    assert "SKIPPED" in out.stdout, out.stdout
    (repo / "pkg" / "util.py").write_text("X = 2\n")
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", scoped_base, "--config", str(scfg), cwd=repo)
    log = Path(f"/tmp/{TICKET}/checks/head-unit.log").read_text()
    assert "Selected 3 test files" in out.stdout and "test_c" not in log, out.stdout + log
    assert all(t in log for t in ("tests/test_a.py", "tests/test_b.py", "tests/test_util.py")), log
    sh("git", "checkout", "-q", "pkg/util.py", cwd=repo)
    (repo / "tests" / "conftest.py").write_text("")
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", scoped_base, "--config", str(scfg), cwd=repo)
    assert "Selected 4 test files" in out.stdout, out.stdout
    (repo / "tests" / "conftest.py").unlink()

    # checks.py: tsc, eslint (default format) and vitest failures get signatures, so baselines compare.
    import importlib.util
    spec = importlib.util.spec_from_file_location("checks", BIN / "checks.py")
    checks_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks_mod)
    sel = Path(tempfile.mkdtemp())
    for f, body in {"tests/unit/api/test_routes.py": "from pkg.util import X\n", "tests/unit/test_other.py": "",
                    "src/pkg/util.py": "X = 1\n"}.items():
        (sel / f).parent.mkdir(parents=True, exist_ok=True); (sel / f).write_text(body)
    assert checks_mod.select_tests(sel, ["src/pkg/util.py"], "tests/unit") == ["tests/unit/api/test_routes.py"]
    assert len(checks_mod.select_tests(sel, ["tests/conftest.py"], "tests/unit")) == 2
    assert checks_mod.signatures("src/a.ts(12,5): error TS2322: Type x.\n\nsrc/b.tsx\n  3:1  error  Bad thing  no-any\n"
                                 "  4:1  warning  Meh  semi\n\nFAIL  src/a.test.ts > util > adds\n") == {
        "src/a.ts: TS2322: Type x.", "src/b.tsx: Bad thing [no-any]", "FAIL src/a.test.ts > util > adds"}

    # checks.py: a repo whose commands don't use {python} needs no .venv.
    js = d / "js"
    js.mkdir()
    sh("git", "init", "-q", cwd=js)
    sh("git", "remote", "add", "origin", "https://example.com/client/Web-App.git", cwd=js)
    (js / "a.js").write_text("1\n")
    js_base = commit(js, "js")
    jcfg = d / "js.toml"
    jcfg.write_text('[web-app]\nlint = "echo lint ok"\nunit = "{python_free} echo RAN {changed}"\n'.replace("{python_free} ", ""))
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", js_base, "--config", str(jcfg), cwd=js)
    assert "lint: PASS" in out.stdout and "unit: SKIPPED" in out.stdout and "RESULT: OK" in out.stdout, out.stdout
    # {changed} lists changed files; the base run sees the checkout's node_modules.
    (js / "node_modules").mkdir()
    (js / ".gitignore").write_text("node_modules/\n")
    (js / "a.js").write_text("2\n")
    (js / "b.js").write_text("new\n")
    jcfg.write_text('[web-app]\nunit = "ls node_modules {changed}"\n')
    out = tool("checks.py", "run", "--ticket", TICKET, "--base", js_base, "--config", str(jcfg), cwd=js)
    assert "unit: PASS" in out.stdout and "RESULT: OK" in out.stdout, out.stdout
    base_log = Path(f"/tmp/{TICKET}/checks/base-{js_base[:12]}-unit.log").read_text()
    assert "a.js" in base_log and "b.js" not in base_log, base_log  # b.js doesn't exist on the base

    # round.py: save round 1, change, save round 2 -> repair diff; verify detects drift.
    checks = lambda: tool("checks.py", "run", "--ticket", TICKET, "--base", scoped_base, "--config", str(scfg), cwd=repo)
    out = tool("round.py", "save", "--ticket", TICKET, "--round", "1", "--base", base, cwd=repo, ok=False)
    assert out.returncode and "other code" in out.stderr, out.stderr  # receipt predates removing conftest.py
    checks()
    tool("round.py", "save", "--ticket", TICKET, "--round", "1", "--base", base, cwd=repo)
    (repo / "extra.py").write_text("X = 1\n")  # untracked file counts
    checks()
    assert tool("round.py", "save", "--ticket", TICKET, "--round", "2", cwd=repo, ok=False).returncode  # round 1 unlogged
    tool("outcomes.py", "add", "--ticket", TICKET, "--round", "1", "--status", "FINDINGS", cwd=repo)
    tool("round.py", "save", "--ticket", TICKET, "--round", "2", cwd=repo)
    assert Path(f"/tmp/{TICKET}/demo-repo.origin").read_text().strip().endswith("client/Demo-Repo.git")
    diff2 = Path(f"/tmp/{TICKET}/demo-repo-round-2.diff").read_text()
    assert "extra.py" in diff2 and "match.py" not in diff2, diff2
    assert "match.py" in Path(f"/tmp/{TICKET}/demo-repo-baseline.diff").read_text()
    assert tool("round.py", "verify", "--ticket", TICKET, "--round", "2", cwd=repo).returncode == 0
    (repo / "extra.py").write_text("X = 2\n")
    assert tool("round.py", "verify", "--ticket", TICKET, "--round", "2", cwd=repo, ok=False).returncode == 1

    # outcomes.py: rejects a legacy label, appends a valid row with the repo name.
    assert tool("outcomes.py", "add", "--ticket", TICKET, "--round", "1", "--status", "NOT_CLEAN", cwd=repo, ok=False).returncode
    tool("outcomes.py", "add", "--ticket", TICKET, "--round", "1", "--status", "FINDINGS", "--blocking", "2", cwd=repo)
    row = Path(f"/tmp/{TICKET}/outcomes.csv").read_text().strip().splitlines()[-1].split(",")
    assert row[1:4] == [TICKET, "demo-repo", "1"] and row[5] == "2" and row[10] == "FINDINGS", row
    assert tool("outcomes.py", "add", "--ticket", TICKET, "--round", "human", "--status", "APPROVED", cwd=repo, ok=False).returncode

    # corpus-diff.py: only " 7" changes between base and the working copy.
    corpus = d / "corpus.json"
    corpus.write_text('["7", " 7", "x"]')
    out = tool("corpus-diff.py", "--func", "match:classify", "--corpus", str(corpus), "--a", base, cwd=repo, ok=False)
    assert out.returncode == 1 and "1 of 3 inputs changed" in out.stdout, out.stdout
    assert '| 1 | " 7" | "word" | "num" |' in out.stdout, out.stdout

    # raises.py: raise, swallowed handler and status code all show up.
    out = tool("raises.py", str(repo / "client.py"), cwd=repo).stdout
    assert "NotFound" in out and "ValueError → swallowed" in out and "| 404 |" in out, out

    # ticket.py: ready fails on a stale receipt, passes once checks and the round match; recurring findings warn.
    led = Path(f"/tmp/{TICKET}/demo-repo-review-ledger.md")
    led.write_text("## Round 1\n- **F7 Blocking** x\n- **F8 Should-fix** y\n## Round 2\n- **F7 Blocking** again\n"
                   "- F8 fixed\n## Round 3\n- **F7 Blocking** still\n")
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo, ok=False)
    assert out.returncode == 1 and "older code" in out.stdout and "F7 (rounds 1, 2, 3)" in out.stdout, out.stdout
    tool("checks.py", "run", "--ticket", TICKET, "--base", base, "--config", str(scfg), cwd=repo)
    tool("outcomes.py", "add", "--ticket", TICKET, "--round", "2", "--status", "FINDINGS", cwd=repo)
    tool("round.py", "save", "--ticket", TICKET, "--round", "3", cwd=repo)
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo)
    assert "READY" in out.stdout, out.stdout
    assert tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), "--final", cwd=repo, ok=False).returncode
    out = tool("ticket.py", "status", "--ticket", TICKET, "--repo", str(repo), cwd=repo).stdout
    assert "open findings: F7 (Blocking)" in out and "rounds with no outcomes row: 3" in out, out

    # review-gate.py hook: a review brief is blocked until ticket.py ready passes; full pytest is blocked.
    gbin = Path(tempfile.mkdtemp()) / "bin"  # a copy whose gates.toml gates every origin, as the shipped one only gates your-org
    shutil.copytree(BIN, gbin, ignore=shutil.ignore_patterns("__pycache__"))
    (gbin / "gates.toml").write_text('review_skills = ["review-loop"]\n')

    def hook(tool_name, tool_input):
        p = subprocess.run([sys.executable, "-I", str(gbin / "review-gate.py")], cwd=repo, capture_output=True, text=True,
                           input=json.dumps({"tool_name": tool_name, "tool_input": tool_input, "cwd": str(repo)}))
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if p.stdout.strip() else None
    brief = f"Run $review-loop, round 4.\nTicket: {TICKET}\nCheckout: {repo}\n"
    assert hook("mcp__t3-code__delegate_task", {"task": brief}) is None  # ready
    assert "real-run.md" in hook("mcp__t3-code__delegate_task", {"task": brief + "Final: yes\n"})
    (repo / "extra.py").write_text("X = 3\n")
    assert "not ready" in hook("mcp__t3-code__t3_thread_send", {"message": brief})
    assert "Checkout:" in hook("mcp__t3-code__delegate_task", {"task": "Run review-loop round 4"})
    assert hook("mcp__t3-code__t3_thread_send", {"message": "Repair F7, then run checks.py"}) is None
    assert "Test gate" in hook("Bash", {"command": "cd tests && .venv/bin/python -m pytest -q -n 4 ."})
    assert "Test gate" in hook("exec_command", {"cmd": ["bash", "-lc", f"pytest {repo}/tests"]})  # Codex shape
    assert hook("Bash", {"command": "pytest tests/test_a.py"}) is None

    shutil.rmtree(d)
    shutil.rmtree(f"/tmp/{TICKET}", ignore_errors=True)
    print("ok")


if __name__ == "__main__":
    main()
