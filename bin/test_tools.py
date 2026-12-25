"""Self-check for checks.py, round.py, outcomes.py, corpus-diff.py, raises.py, ticket.py and the review-gate.py hooks.

Run from the repo root: python3 -I bin/test_tools.py (test files are not installed)
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BIN = Path(__file__).resolve().parent
TICKET = f"TEST-TOOLS-{os.getpid()}"


def sh(*a, cwd, ok=True):
    p = subprocess.run(list(a), check=False, cwd=cwd, capture_output=True, text=True)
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
    assert rec["ok"] is False and rec["new_failures"] == 1 and len(rec["tree"]) == 40 and rec["partial"] is False, rec

    # checks.py --only: unknown check refuses; valid subset writes partial receipt without clobbering full receipt.
    out_empty = tool("checks.py", "run", "--ticket", TICKET, "--only", "nonexistent", "--config", str(cfg), cwd=repo, ok=False)
    assert out_empty.returncode != 0 and "matched no configured checks" in out_empty.stderr, out_empty.stderr
    tool("checks.py", "run", "--ticket", TICKET, "--only", "unit", "--base", base, "--config", str(cfg), cwd=repo, ok=False)
    prec = json.loads(Path(f"/tmp/{TICKET}/checks/demo-repo-partial-result.json").read_text())
    assert prec["partial"] is True, prec

    # checks.py .local.toml overlay: overrides keys inside an existing section, inherits others, adds new sections.
    ov_cfg = d / "overlay.toml"
    ov_local = d / "overlay.local.toml"
    ov_cfg.write_text('[demo-repo]\nlint = "echo base-lint"\nunit = "{python} report.py"\n')
    ov_local.write_text('[demo-repo]\nunit = "echo local-unit-ok"\n[extra-repo]\nlint = "echo extra"\n')
    out_ov = tool("checks.py", "run", "--ticket", TICKET, "--config", str(ov_cfg), cwd=repo)
    assert "lint: PASS" in out_ov.stdout and "unit: PASS" in out_ov.stdout and "local-unit-ok" in out_ov.stdout, out_ov.stdout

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
    # default_branch: origin/HEAD when it points at a branch that exists, else origin/main, else origin/master.
    db = Path(tempfile.mkdtemp())
    sh("git", "init", "-q", cwd=db)
    (db / "f").write_text("1\n")
    db_head = commit(db, "first")
    assert checks_mod.default_branch(db) == "origin/main"  # nothing to read: the old default
    sh("git", "update-ref", "refs/remotes/origin/master", db_head, cwd=db)
    assert checks_mod.default_branch(db) == "origin/master"
    sh("git", "update-ref", "refs/remotes/origin/main", db_head, cwd=db)
    assert checks_mod.default_branch(db) == "origin/main"
    sh("git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/develop", cwd=db)
    assert checks_mod.default_branch(db) == "origin/main"  # origin/HEAD points at a branch that is gone
    sh("git", "update-ref", "refs/remotes/origin/develop", db_head, cwd=db)
    assert checks_mod.default_branch(db) == "origin/develop"
    assert checks_mod.changed_files(db, None, python_only=False) == []  # merge-base with origin/develop
    shutil.rmtree(db)
    sel = Path(tempfile.mkdtemp())
    for f, body in {"tests/unit/api/test_routes.py": "from pkg.util import X\n", "tests/unit/test_other.py": "",
                    "src/pkg/util.py": "X = 1\n"}.items():
        (sel / f).parent.mkdir(parents=True, exist_ok=True); (sel / f).write_text(body)
    assert checks_mod.select_tests(sel, ["src/pkg/util.py"], "tests/unit") == ["tests/unit/api/test_routes.py"]
    assert len(checks_mod.select_tests(sel, ["tests/conftest.py"], "tests/unit")) == 2
    assert checks_mod.signatures("src/a.ts(12,5): error TS2322: Type x.\n\nsrc/b.tsx\n  3:1  error  Bad thing  no-any\n"
                                 "  4:1  warning  Meh  semi\n\nFAIL  src/a.test.ts > util > adds\n") == {
        "src/a.ts: TS2322: Type x.", "src/b.tsx: Bad thing [no-any]", "FAIL src/a.test.ts > util > adds"}
    (sel / "m.toml").write_text('[a]\nx = 1\ntags = ["one"]\n')
    (sel / "m.local.toml").write_text('[a]\nx = 2\ntags = ["one", "two"]\n[b]\ny = 3\n')
    assert checks_mod.load_toml(sel / "m.toml") == {"a": {"x": 2, "tags": ["one", "two"]}, "b": {"y": 3}}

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
    (repo / "extra.py").write_text("X = 1  # noqa: F401\n")  # untracked file counts
    checks()
    assert tool("round.py", "save", "--ticket", TICKET, "--round", "2", cwd=repo, ok=False).returncode  # round 1 unlogged
    tool("outcomes.py", "add", "--ticket", TICKET, "--round", "1", "--status", "FINDINGS", cwd=repo)
    tool("round.py", "save", "--ticket", TICKET, "--round", "2", cwd=repo)
    assert Path(f"/tmp/{TICKET}/demo-repo.origin").read_text().strip().endswith("client/Demo-Repo.git")
    diff2 = Path(f"/tmp/{TICKET}/demo-repo-round-2.diff").read_text()
    assert "extra.py" in diff2 and "match.py" not in diff2, diff2
    assert "match.py" in Path(f"/tmp/{TICKET}/demo-repo-baseline.diff").read_text()
    notes = Path(f"/tmp/{TICKET}/demo-repo-integrity.md").read_text()
    assert "`extra.py:1`: added `# noqa`" in notes, notes

    # round.integrity: added skips/suppressions with new-side lines, removed tests with base lines, deleted test files.
    sys.path.insert(0, str(BIN))
    from round import integrity
    diff = ("diff --git a/tests/test_x.py b/tests/test_x.py\n--- a/tests/test_x.py\n+++ b/tests/test_x.py\n"
            "@@ -3,3 +3,3 @@\n ctx\n-def test_old():\n+@pytest.mark.skip(reason='later')\n x = 1  # fine\n"
            "diff --git a/src/a.ts b/src/a.ts\n--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1 +1,2 @@\n a\n+// @ts-ignore\n"
            "diff --git a/src/b.py b/src/b.py\n--- a/src/b.py\n+++ b/src/b.py\n@@ -9 +9 @@\n-def test_not_a_test(): pass\n+y = 2\n"
            "diff --git a/web/c.spec.ts b/web/c.spec.ts\ndeleted file mode 100644\n--- a/web/c.spec.ts\n+++ /dev/null\n")
    got = integrity(diff)
    assert got == ["- `tests/test_x.py:4` (base): removed `def test_old():`",
                   "- `tests/test_x.py:4`: added `@pytest.mark.skip`",
                   "- `src/a.ts:2`: added `@ts-ignore`",
                   "- `web/c.spec.ts`: test file deleted"], got
    assert tool("round.py", "verify", "--ticket", TICKET, "--round", "2", cwd=repo).returncode == 0
    (repo / "extra.py").write_text("X = 2\n")
    assert tool("round.py", "verify", "--ticket", TICKET, "--round", "2", cwd=repo, ok=False).returncode == 1

    # outcomes.py: rejects a legacy label and a round number already logged, appends a valid row with the repo name.
    assert tool("outcomes.py", "add", "--ticket", TICKET, "--round", "2", "--status", "NOT_CLEAN", cwd=repo, ok=False).returncode
    dup = tool("outcomes.py", "add", "--ticket", TICKET, "--round", "1", "--status", "CLEAN", cwd=repo, ok=False)
    assert dup.returncode and "is round 2" in dup.stderr, dup.stderr
    tool("outcomes.py", "add", "--ticket", TICKET, "--round", "2", "--status", "FINDINGS", "--blocking", "2", cwd=repo)
    row = Path(f"/tmp/{TICKET}/outcomes.csv").read_text().strip().splitlines()[-1].split(",")
    assert row[1:4] == [TICKET, "demo-repo", "2"] and row[5] == "2" and row[10] == "FINDINGS", row
    assert re.fullmatch(r"[0-9a-f]{8}", row[14]), row  # workflow version
    assert tool("outcomes.py", "add", "--ticket", TICKET, "--round", "human", "--status", "APPROVED", cwd=repo, ok=False).returncode
    human = ("outcomes.py", "add", "--ticket", TICKET, "--round", "human", "--status", "APPROVED",
             "--human-changes", "1", "--human-bugs", "0", "--change", "Bug: retry drops the last page")
    assert tool(*human, cwd=repo, ok=False).returncode  # --pr-lines is required on a human row
    # One --change per requested change, each "<category>: <text>".
    assert "2 --change" in tool(*human, "--change", "naming: x", "--pr-lines", "240", cwd=repo, ok=False).stderr
    assert tool(*human[:-2], "--change", "no category", "--pr-lines", "240", cwd=repo, ok=False).returncode
    tool(*human, "--pr-lines", "240", cwd=repo)
    row = Path(f"/tmp/{TICKET}/outcomes.csv").read_text().strip().splitlines()[-1].split(",")
    assert len(row) == 15 and row[11:14] == ["1", "0", "240"], row
    asked = Path(f"/tmp/{TICKET}/human-changes.csv").read_text().strip().splitlines()
    assert len(asked) == 1 and asked[0].split(",")[1:] == [TICKET, "demo-repo", "bug", "retry drops the last page"], asked
    # A human row for an archived ticket whose /tmp folder is gone keeps the archived round rows.
    gone, home = f"{TICKET}-gone", d / "home"
    shutil.rmtree(f"/tmp/{gone}", ignore_errors=True)
    (home / ".ratified" / "clients" / "c" / "tickets" / gone).mkdir(parents=True)
    (home / ".ratified" / "clients" / "c" / "tickets" / gone / "outcomes.csv").write_text(f"2026-11-01,{gone},demo-repo,1,,,,,,,CLEAN,,,,\n")
    (home / ".ratified" / "clients" / "c" / "tickets" / gone / "human-changes.csv").write_text(f"2026-11-01,{gone},demo-repo,docs,old\n")
    add = [sys.executable, "-I", str(BIN / "outcomes.py"), "add", "--ticket", gone, *human[4:], "--pr-lines", "9"]
    assert subprocess.run(add, cwd=repo, check=False, capture_output=True, env={**os.environ, "HOME": str(home)}).returncode == 0
    assert [r.split(",")[3] for r in Path(f"/tmp/{gone}/outcomes.csv").read_text().splitlines()] == ["1", "human"]
    assert [r.split(",")[3] for r in Path(f"/tmp/{gone}/human-changes.csv").read_text().splitlines()] == ["docs", "bug"]
    shutil.rmtree(f"/tmp/{gone}")

    # corpus-diff.py: only " 7" changes between base and the working copy.
    corpus = d / "corpus.json"
    corpus.write_text('["7", " 7", "x"]')
    out = tool("corpus-diff.py", "--func", "match:classify", "--corpus", str(corpus), "--a", base, cwd=repo, ok=False)
    assert out.returncode == 1 and "1 of 3 inputs changed" in out.stdout, out.stdout
    assert '| 1 | " 7" | "word" | "num" |' in out.stdout, out.stdout
    # Without --a, the base is the merge-base with the origin's default branch, read from origin/HEAD.
    sh("git", "update-ref", "refs/remotes/origin/develop", base, cwd=repo)
    sh("git", "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/develop", cwd=repo)
    out = tool("corpus-diff.py", "--func", "match:classify", "--corpus", str(corpus), cwd=repo, ok=False)
    assert out.returncode == 1 and f"1 of 3 inputs changed ({base[:12]} -> " in out.stdout, out.stdout
    sh("git", "symbolic-ref", "--delete", "refs/remotes/origin/HEAD", cwd=repo)
    sh("git", "update-ref", "-d", "refs/remotes/origin/develop", cwd=repo)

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
    tool("round.py", "save", "--ticket", TICKET, "--round", "3", cwd=repo)
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo, ok=False)
    assert out.returncode == 1 and "failure-modes.md" in out.stdout, out.stdout
    Path(f"/tmp/{TICKET}/demo-repo-failure-modes.md").write_text("- input x: malformed -> skip and log; test_x\n")
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo)
    assert "READY" in out.stdout, out.stdout
    # recurring: one file cited by Blocking lines in two rounds in a row repeats, whatever the IDs;
    # a "Repeat r<n>:" decision clears it only with a dated user approval.
    sys.path.insert(0, str(BIN))
    import ticket as TK
    rep = Path(tempfile.mkdtemp())
    (rep / "x-review-ledger.md").write_text("## Round 1\n| N1 | Blocking | orderForm.ts:559 | a |\n"
                                           "## Round 2\n- M1 Blocking (orderForm.ts:12, other.ts:3)\n## Round 3\n- R1 Should-fix y\n")
    assert TK.recurring(rep) == ["orderForm.ts (findings in rounds 1 and 2)"], TK.recurring(rep)
    (rep / "y-review-ledger.md").write_text("## Round 1\n- **S1 Should-fix** (form.ts:5) a\n"
                                           "## Round 2\n- **S2 Should-fix** (form.ts:9) b\n- triage: S3 drop (blocking -> dropped): x (form.ts:9)\n")
    assert TK.recurring(rep) == ["orderForm.ts (findings in rounds 1 and 2)"], TK.recurring(rep)  # Should-fix and triage don't repeat
    (rep / "y-review-ledger.md").unlink()
    for unapproved in ("Repeat r2: redesign. Decided by orchestrator (user unavailable)\n",
                       "Repeat r2: redesign. Not approved by user 2026-12-20\n"):
        (rep / "decisions.md").write_text(unapproved)
        assert TK.recurring(rep) == ["orderForm.ts (findings in rounds 1 and 2)"], unapproved
    (rep / "decisions.md").write_text("Repeat r2: user chose a new helper. Approved by user 2026-12-20\n")
    assert TK.recurring(rep) == [], TK.recurring(rep)
    assert TK.approved_lines("Round cap 12: not approved by user 2026-12-02\nRound cap 11: Approved by user 2026-12-02\n",
                             "Round cap ") == [11]
    assert TK.open_findings("## Round 1\n- **F1 Blocking** bad\n- **F2 Should-fix** meh\n"
                            "## Round 2\nClosed: F1, F2\n") == []
    assert TK.open_findings("## Round 1\n- **F1 Blocking** the fixed price is stale\n") == [("F1", "Blocking")]
    rf = rep / "checks"
    rf.mkdir()
    (rf / "app-result.json").write_text(json.dumps({"tree": "abc", "ok": False, "tree_drifted": True}))
    assert "changed during checks.py" in TK.receipt_state(rep, "app", "abc")
    # ready: a round past the cap blocks until decisions.md raises the cap with the user's approval.
    scratch = Path(f"/tmp/{TICKET}")
    past = scratch / "demo-repo-round-11.tree"
    past.write_text((scratch / "demo-repo-round-3.tree").read_text())
    out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo, ok=False)
    assert out.returncode == 1 and "past the round cap of 10" in out.stdout, out.stdout
    (scratch / "decisions.md").write_text("D1 x\nRound cap 12: Approved by user 2026-12-02\n")
    assert "READY" in tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo).stdout
    past.unlink()
    # ready: a human CHANGES_REQUESTED review on the PR needs its outcomes row (bot reviews don't count).
    fake = d / "fakebin"
    fake.mkdir()
    (fake / "gh").write_text("#!/bin/sh\necho '" + json.dumps({"number": 7, "reviews": [
        {"state": "CHANGES_REQUESTED", "author": {"login": "alice"}},
        {"state": "CHANGES_REQUESTED", "author": {"login": "lint[bot]"}}, {"state": "APPROVED"}]}) + "'\n")
    (fake / "gh").chmod(0o755)
    path = os.environ["PATH"]
    os.environ["PATH"] = f"{fake}:{path}"
    try:
        out = tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo, ok=False)
        assert out.returncode == 1 and "PR #7 has 1 human CHANGES_REQUESTED" in out.stdout, out.stdout
        tool("outcomes.py", "add", "--ticket", TICKET, "--round", "human", "--status", "CHANGES_REQUESTED",
             "--human-changes", "3", "--human-bugs", "1", "--pr-lines", "90",
             "--change", "bug: a", "--change", "test: b", "--change", "naming: c", cwd=repo)
        assert "READY" in tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), cwd=repo).stdout
    finally:
        os.environ["PATH"] = path
    assert tool("ticket.py", "ready", "--ticket", TICKET, "--repo", str(repo), "--final", cwd=repo, ok=False).returncode
    out = tool("ticket.py", "status", "--ticket", TICKET, "--repo", str(repo), cwd=repo).stdout
    assert "open findings: F7 (Blocking)" in out and "rounds with no outcomes row: 3" in out, out

    # review-gate.py hook: a review brief is blocked until ticket.py ready passes; full pytest is blocked.
    gbin = Path(tempfile.mkdtemp()) / "bin"  # a copy with a fixed gates.toml, so local edits to the shipped one can't change the test
    shutil.copytree(BIN, gbin, ignore=shutil.ignore_patterns("__pycache__", "*.local.toml"))
    (gbin / "gates.toml").write_text('review_skills = ["review-loop"]\n')

    def hook(tool_name, tool_input):
        p = subprocess.run([sys.executable, "-I", str(gbin / "review-gate.py")], check=False, cwd=repo, capture_output=True, text=True,
                           input=json.dumps({"tool_name": tool_name, "tool_input": tool_input, "cwd": str(repo)}))
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if p.stdout.strip() else None
    brief = f"Run $review-loop, round 4.\nTicket: {TICKET}\nCheckout: {repo}\n"
    send = lambda text: f"orca orchestration send --to dispatch:x --subject s --body {shlex.quote(text)}"
    assert hook("mcp__t3-code__delegate_task", {"task": brief}) is None  # ready
    assert hook("Bash", {"command": send(brief)}) is None
    assert "real-run.md" in hook("mcp__t3-code__delegate_task", {"task": brief + "Final: yes\n"})
    assert "real-run.md" in hook("Bash", {"command": send(brief + "Final: yes\n")})
    (repo / "extra.py").write_text("X = 3\n")
    assert "not ready" in hook("mcp__t3-code__t3_thread_send", {"message": brief})
    assert "not ready" in hook("Bash", {"command": send(brief)})
    assert "Checkout:" in hook("mcp__t3-code__delegate_task", {"task": "Run review-loop round 4"})
    assert "Checkout:" in hook("Bash", {"command": send("Run review-loop round 4")})
    assert hook("mcp__t3-code__t3_thread_send", {"message": "Repair F7, then run checks.py"}) is None
    assert hook("Bash", {"command": send("Repair F7, then run checks.py")}) is None
    assert "Test gate" in hook("Bash", {"command": "cd tests && .venv/bin/python -m pytest -q -n 4 ."})
    assert "Test gate" in hook("exec_command", {"cmd": ["bash", "-lc", f"pytest {repo}/tests"]})  # Codex shape
    assert hook("Bash", {"command": "pytest tests/test_a.py"}) is None

    # usage.py: Codex keeps its last total (fresh = input - cached); Claude counts each response once.
    home = d / "home"
    cx = home / ".codex" / "sessions" / "2026" / "12" / "01"
    cl = home / ".claude" / "projects" / "-w-abc-12"
    cx.mkdir(parents=True)
    cl.mkdir(parents=True)
    tc = lambda i, c, o: json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
        "input_tokens": i, "cached_input_tokens": c, "output_tokens": o, "reasoning_output_tokens": 5}}}})
    (cx / "rollout-x.jsonl").write_text("\n".join([
        json.dumps({"type": "session_meta", "timestamp": "2026-12-01T00:00:00Z", "payload": {"cwd": "/w/abc-12-fix"}}),
        tc(100, 60, 10), tc(400, 300, 30)]) + "\n")
    msg = lambda mid, rid: json.dumps({"type": "assistant", "cwd": "/w/abc-12-fix", "timestamp": "2026-12-01T01:00:00Z",
                                       "requestId": rid, "message": {"id": mid, "usage": {
                                           "input_tokens": 2, "cache_creation_input_tokens": 50,
                                           "cache_read_input_tokens": 1000, "output_tokens": 7}}})
    (cl / "s.jsonl").write_text("\n".join([msg("m1", "r1"), msg("m1", "r1"), msg("m2", "r2")]) + "\n")
    p = subprocess.run([sys.executable, "-I", str(BIN / "usage.py"), "--ticket", "ABC-12", "--csv"],
                       check=False, capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert p.returncode == 0, p.stderr
    assert "/w/abc-12-fix,claude,2026-12-01,1,4,100,2000,14,0" in p.stdout, p.stdout
    assert "/w/abc-12-fix,codex,2026-12-01,1,100,0,300,30,5" in p.stdout, p.stdout
    # --save keeps the larger row: a rerun after the Claude transcript is deleted loses nothing.
    out = d / "usage.csv"
    save = lambda: subprocess.run([sys.executable, "-I", str(BIN / "usage.py"), "--ticket", "abc-12", "--save", "--out", str(out)],
                                  check=False, capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert save().returncode == 0
    (cl / "s.jsonl").write_text(msg("m1", "r1") + "\n")
    (cl / "t.jsonl").write_text(msg("m3", "r3") + "\n")  # now 2 sessions with less use: replaces the row
    save()
    rows = out.read_text().splitlines()
    assert rows[0] == "ticket,checkout,provider,first_day,sessions,fresh,cache_write,cache_read,output,reasoning", rows
    assert "ABC-12,/w/abc-12-fix,claude,2026-12-01,2,4,100,2000,14,0" in rows and len(rows) == 3, rows
    (cl / "t.jsonl").unlink()
    save()
    assert "ABC-12,/w/abc-12-fix,claude,2026-12-01,2,4,100,2000,14,0" in out.read_text().splitlines()  # fewer sessions: kept
    # usage.py --by-role classifies sessions
    p_role = subprocess.run([sys.executable, "-I", str(BIN / "usage.py"), "--ticket", "ABC-12", "--by-role", "--csv"],
                            check=False, capture_output=True, text=True, env={**os.environ, "HOME": str(home)})
    assert p_role.returncode == 0 and "checkout,role,provider,first_day" in p_role.stdout and ",reviewer,codex," in p_role.stdout, p_role.stdout

    # trivial_delta: safe non-behavioral prod edits + <=15 test/doc lines pass; runtime/schema/integrity edits fail.
    sys.path.insert(0, str(BIN))
    import ticket as TK
    td_repo = d / "trivial"
    td_repo.mkdir()
    sh("git", "init", "-q", cwd=td_repo)
    (td_repo / "app.py").write_text(
        "from typing import Any\nimport sys\nimport os\n\n"
        "class Model:\n    age: int = 1\n\n"
        "@route\ndef endpoint(x: int) -> int:\n    return x\n\n"
        "def helper(x: str | None):\n    y = [1, 2]\n    return x or str(y)\n\n"
        "def page(limit: int = 10):\n    return limit\n")
    (td_repo / "tests").mkdir()
    (td_repo / "tests" / "test_app.py").write_text(
        "def test_ok():\n    a, b = [x for x in (1, 2)]\n    assert a == 1\n")
    (td_repo / "README.md").write_text("# Doc\nline 1\n")
    (td_repo / "ui.ts").write_text(
        'import { b } from "./b";\nimport { a } from "./a";\n'
        'export const x = 1;\nexport const sep = ", ";\nexport class C {\n  #retries = 3;\n}\n'
        'export function f(a, b) {\n  return a - -b;\n}\nexport const re = /a b/g;\nexport const t = `x ${sep} y`;\n')
    (td_repo / "style.css").write_text("#a {}\n")
    (td_repo / "requirements.txt").write_text("fastapi==0.115.0\n")
    (td_repo / "cfg.yaml").write_text("retries: 3\n")
    commit(td_repo, "clean")
    clean_tree = TK.working_tree(td_repo)

    def reset_td():
        sh("git", "checkout", "-q", "--", ".", cwd=td_repo)
        sh("git", "clean", "-fdq", cwd=td_repo)

    # Prod formatting, comment, docstring, import order, typing import removal, undecorated return & local annotations pass
    (td_repo / "app.py").write_text(
        '"""Module doc."""\nimport os\nimport sys\n\n'
        "class Model:\n    age: int = 1\n\n"
        "@route\ndef endpoint(x: int) -> int:\n    return x\n\n"
        "def helper(x: str | None) -> str:\n    # lint fix\n    y: list[int] = [1, 2]\n    return x or str(y)\n\n"
        "def page(limit: int = 10):\n    return limit\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "formatting/comments/imports/annotations"
    reset_td()

    # Prod runtime logic edit fails
    (td_repo / "app.py").write_text((td_repo / "app.py").read_text().replace("return x or str(y)", "return str(y)"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Prod class-body AnnAssign (Pydantic/dataclass schema) fails
    (td_repo / "app.py").write_text((td_repo / "app.py").read_text().replace("age: int = 1", "age: str = 1"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Decorated function annotation (FastAPI route) fails
    (td_repo / "app.py").write_text((td_repo / "app.py").read_text().replace("def endpoint(x: int)", "def endpoint(x: str)"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Adding `from __future__ import annotations` fails (changes runtime annotation evaluation)
    (td_repo / "app.py").write_text("from __future__ import annotations\n" + (td_repo / "app.py").read_text())
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Adding a type-ignore or lint suppression fails integrity check even in tests
    (td_repo / "tests" / "test_app.py").write_text(
        (td_repo / "tests" / "test_app.py").read_text().replace("assert a == 1", "assert a == 1  # type: ignore"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # Tiny test fix (ruff genexpr + mypy assert is not None) passes
    (td_repo / "tests" / "test_app.py").write_text(
        "def test_ok():\n    a, b = (x for x in (1, 2))\n    assert a is not None\n    assert a == 1\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "3 test/doc lines"
    reset_td()

    # Test edit over 15 changed lines fails; deleted test fails; new file fails
    (td_repo / "tests" / "test_app.py").write_text(
        (td_repo / "tests" / "test_app.py").read_text() + "".join(f"    assert {i} == {i}\n" for i in range(16)))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()
    (td_repo / "tests" / "test_app.py").write_text("x = 1\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()
    (td_repo / "new.py").write_text("x = 1\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()

    # TS reformatting passes: whitespace, line breaks and comments outside strings, regexes and template text
    (td_repo / "ui.ts").write_text((td_repo / "ui.ts").read_text()
                                   .replace("export class C {\n  #retries = 3;\n}", "export class C { #retries = 3; }")
                                   .replace("return a - -b;", "return a - -b; /* note */")
                                   .replace("t = `x ${sep} y`", "t =\n  `x ${ sep } y`"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "formatting/comments/imports/annotations"
    reset_td()

    # TS // comment-only and YAML # comment-only edits pass; TS logic edit fails
    (td_repo / "ui.ts").write_text("// note\n" + (td_repo / "ui.ts").read_text())
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "formatting/comments/imports/annotations"
    reset_td()
    (td_repo / "ui.ts").write_text((td_repo / "ui.ts").read_text().replace("export const x = 1;", "export const x = 2;"))
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None
    reset_td()
    (td_repo / "cfg.yaml").write_text("# note\n" + (td_repo / "cfg.yaml").read_text())
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "formatting/comments/imports/annotations"
    reset_td()

    # Behavior changes that must not pass as trivial
    for label, rel, old, new in [
        ("ts string whitespace", "ui.ts", 'sep = ", "', 'sep = ","'),
        ("ts private field", "ui.ts", "#retries = 3", "#retries = 0"),
        ("ts return line break", "ui.ts", "return a - -b;", "return\n  a - -b;"),
        ("ts minus minus", "ui.ts", "a - -b", "a--b"),
        ("ts regex whitespace", "ui.ts", "/a b/g", "/ab/g"),
        ("ts template whitespace", "ui.ts", "`x ${sep} y`", "`x ${sep}y`"),
        ("css id selector", "style.css", "#a {}", "#b {}"),
        ("yaml slash comment", "cfg.yaml", "retries: 3\n", "// note\nretries: 3\n"),
        ("requirements.txt", "requirements.txt", "fastapi==0.115.0\n", "fastapi==0.110.0\nevil==1.0\n"),
        ("undecorated param annotation", "app.py", "def page(limit: int = 10):", "def page(limit: str = 10):"),
    ]:
        p = td_repo / rel
        before = p.read_text()
        after = before.replace(old, new, 1)
        assert after != before, label
        p.write_text(after)
        assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) is None, label
        reset_td()

    # Small doc edit passes
    (td_repo / "README.md").write_text("# Doc\nline 1\nline 2\n")
    assert TK.trivial_delta(td_repo, clean_tree, TK.working_tree(td_repo)) == "1 test/doc line"
    reset_td()

    shutil.rmtree(d)
    shutil.rmtree(f"/tmp/{TICKET}", ignore_errors=True)
    print("ok")


if __name__ == "__main__":
    main()
