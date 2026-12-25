#!/usr/bin/env python3
"""Self-check for pipeline.py: walks one ticket through every phase on a throwaway repo.

Run from the repo root: python3 -I bin/test_pipeline.py (test files are not installed)
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pipeline as P
import ticket as T


def roles_file_fits_the_guard():
    """The Workflow Guard plugin (its own repo) reads roles.toml line by line, not with a TOML parser."""
    text = (Path(__file__).resolve().parent / "roles.toml").read_text()
    roles, cur = {}, None
    for line in (re.sub("#.*", "", raw).strip() for raw in text.splitlines()):
        if m := re.fullmatch(r"\[([\w.-]+)\]", line):
            cur = roles[m[1]] = {}
        elif m := re.fullmatch(r'(\w+)\s*=\s*(?:"([^"]*)"|(\[.*\]))', line):
            cur[m[1]] = re.findall(r'"([^"]*)"', m[3]) if m[3] else m[2]
    assert roles == tomllib.loads(text), "keep one-line values in roles.toml, or change the Workflow Guard parser too"


def main():
    roles_file_fits_the_guard()
    ticket = f"TST-{os.getpid()}"
    tmp_t = Path("/tmp") / ticket
    try:
        with tempfile.TemporaryDirectory() as d:
            repo, folder = Path(d) / "demo-repo", Path(d) / ticket
            repo.mkdir(), folder.mkdir()
            for c in (["init", "-q"], ["remote", "add", "origin", "git@github.com:o/demo-repo.git"]):
                subprocess.run(["git", "-C", repo, *c], check=True)
            (repo / "a.py").write_text("x = 1\n")
            subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "init", "--allow-empty"], check=True)
            (repo / "a.py").write_text("x = 2\n")
            s = {"base": "main", "repos": [str(repo)], "related": [], "small": False}
            phase = lambda **k: P.plan(ticket, folder, s, k.get("final", False))[:2]
            # a small ticket skips spec.md, so its first build waits for the design check
            (folder / "ticket.md").write_text("Add followers.\n")
            s["small"] = True
            assert phase() == (2, "design"), phase()
            (folder / "design.md").write_text("No ties to existing code\n")
            assert phase() == (0, "build") and f"Design check: {folder}/design.md" in P.plan(ticket, folder, s, False)[4]
            # a combination the ticket leaves open stops the build until the user answers it
            (folder / "design.md").write_text("- Ask 1: run the label strip before the citation strip? Recommend: keep them apart.\n")
            assert phase() == (2, "ask") and "Ask 1" in P.plan(ticket, folder, s, False)[2], phase()
            (folder / "decisions.md").write_text("- Ask 1: keep them apart.\n")  # no approval yet
            assert phase() == (2, "ask"), phase()
            (folder / "decisions.md").write_text("- Ask 1: keep them apart. Approved by user 2026-12-21\n")
            (folder / "plan-review.md").write_text("Ask 2 (reviewer): narrow the label grammar? Resolved by orchestrator as D1.\n")
            assert phase() == (2, "ask"), phase()  # the reviewer's own form still needs the user
            # renaming the Ask doesn't clear it: pipeline.json kept it
            (folder / "plan-review.md").write_text("Orchestrator note 2 (resolved as D1): narrow the label grammar?\n")
            assert phase() == (2, "ask") and "narrow the label grammar" in P.plan(ticket, folder, s, False)[2], phase()
            (folder / "decisions.md").write_text("- Ask 1: keep them apart. Approved by user 2026-12-21\n- Ask 2: no. Approved by user 2026-12-21\n")
            assert phase() == (0, "build"), phase()
            (folder / "decisions.md").unlink(), (folder / "plan-review.md").unlink()
            s.pop("asks")
            (folder / "design.md").unlink(), (folder / "ticket.md").unlink()
            s["small"] = False

            assert phase() == (2, "ticket"), phase()  # no worker starts before the ticket text is saved
            (folder / "ticket.md").write_text("Add followers.\n")
            assert phase() == (0, "plan"), phase()
            plan_lines = P.plan(ticket, folder, s, False)[4]
            assert f"Ticket text: {folder}/ticket.md (the requirements; read it first)" in plan_lines, plan_lines
            assert P.READ["planner"] in plan_lines and P.READ_ALL not in plan_lines and "spec.md" in plan_lines[-1], plan_lines
            assert "--agent" in P.role("planner") and P.ROLES["planner"]["model"] in P.role("planner")
            (folder / "map.md").write_text("- [ ] writer foo\n")
            (folder / "spec.md").write_text("# Spec\n")
            assert phase() == (2, "map")
            (folder / "map.md").write_text("- [x] writer foo\n")
            (folder / "map-fieldrefs.md").write_text("- [ ] reader foo\n")
            assert phase() == (2, "map")
            (folder / "map-fieldrefs.md").write_text("- [x] reader foo\n")
            assert phase() == (2, "plan-review"), phase()
            (folder / "plan-review.md").write_text("ok\n")
            assert phase() == (0, "build")
            # In-flight tickets that already have plan-review.md skip spec.md
            (folder / "spec.md").unlink()
            assert phase() == (0, "build")
            (folder / "spec.md").write_text("# Spec\n")
            lines = P.plan(ticket, folder, s, False)[4]
            assert P.READ["builder"] in lines and P.READ_ALL not in lines and "spec.md" in lines[-1] and "failure-modes.md" in lines[-1], lines
            assert "minor reversible UI wording" in "\n".join(lines), lines
            s["builder"] = "dispatch:b1"  # pre-split state still covers every repo
            assert phase() == (2, "not-ready")

            # a second repo waits: its builder starts only after the first repo is CLEAN
            other = Path(d) / "other-repo"
            other.mkdir()
            for c in (["init", "-q"], ["remote", "add", "origin", "git@github.com:o/other-repo.git"]):
                subprocess.run(["git", "-C", other, *c], check=True)
            s2 = {"base": "main", "repos": [str(repo), str(other)], "related": [], "small": False,
                  "builders": {str(repo): "dispatch:b1"}}
            assert P.plan(ticket, folder, s2, False)[:2] == (2, "not-ready")

            tree = T.working_tree(repo)
            (folder / "checks").mkdir()
            (folder / "checks" / "demo-repo-result.json").write_text(json.dumps({"tree": tree, "ok": True}))
            (folder / "demo-repo-round-1.tree").write_text(tree)
            code, ph, _, name, lines = P.plan(ticket, folder, s, False)
            assert (code, ph) == (0, "review r1") and "Final: yes" not in lines and f"Checkout: {repo}" in lines, lines
            assert "Review type: full" in lines and any("independent read-only reviewer" in l for l in lines), lines

            # record-review rejects delta CLEAN and CLEAN with findings, accepts valid FINDINGS
            bad_v = folder / "bad-verdict.json"
            bad_v.write_text(json.dumps({"snapshot": tree, "review_type": "delta", "status": "CLEAN", "blocking": 0, "should_fix": 0}))
            try:
                P.record_review(ticket, repo, 1, bad_v, folder)
                raise AssertionError("delta CLEAN should fail")
            except SystemExit as e:
                assert "delta review cannot establish CLEAN" in str(e), e
            bad_v.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "CLEAN", "blocking": 1, "should_fix": 0}))
            try:
                P.record_review(ticket, repo, 1, bad_v, folder)
                raise AssertionError("CLEAN with blocking should fail")
            except SystemExit as e:
                assert "zero Blocking/Should-fix" in str(e), e
            v1 = folder / "demo-repo-round-1-verdict.json"
            v1.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "FINDINGS",
                                      "blocking": 1, "should_fix": 0,
                                      "findings": [{"id": "F1", "severity": "Blocking", "file": "a.py:1", "summary": "bad"}],
                                      "summary": "found F1"}))
            if tmp_t.exists():
                shutil.rmtree(tmp_t)
            assert P.record_review(ticket, repo, 1, v1, folder) == 0
            assert (folder / "demo-repo-review-ledger.md").exists() and "**F1 Blocking**" in (folder / "demo-repo-review-ledger.md").read_text()
            # Idempotent retry of identical verdict does not duplicate ledger round
            ledger_before = (folder / "demo-repo-review-ledger.md").read_text()
            assert P.record_review(ticket, repo, 1, v1, folder) == 0
            assert (folder / "demo-repo-review-ledger.md").read_text() == ledger_before
            # Conflicting verdict for same round is rejected
            v1_conflict = folder / "v1-conflict.json"
            v1_conflict.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "NEEDS_DECISION", "blocking": 0, "should_fix": 0}))
            try:
                P.record_review(ticket, repo, 1, v1_conflict, folder)
                raise AssertionError("conflicting verdict should fail")
            except SystemExit as e:
                assert "conflicting verdict" in str(e), e
            # Omitted previously open finding F1 blocks CLEAN in round 2
            (folder / "demo-repo-round-2.tree").write_text(tree)
            v2_omit = folder / "v2-omit.json"
            v2_omit.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "CLEAN", "blocking": 0, "should_fix": 0}))
            try:
                P.record_review(ticket, repo, 2, v2_omit, folder)
                raise AssertionError("omitted open finding should fail")
            except SystemExit as e:
                assert "F1" in str(e) and "omitted" in str(e), e
            # prior_findings without evidence is rejected
            v2_noev = folder / "v2-noev.json"
            v2_noev.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "CLEAN", "blocking": 0, "should_fix": 0,
                                           "prior_findings": [{"id": "F1", "disposition": "resolved", "evidence": ""}]}))
            try:
                P.record_review(ticket, repo, 2, v2_noev, folder)
                raise AssertionError("missing evidence should fail")
            except SystemExit as e:
                assert "evidence" in str(e), e
            # Legacy `closed` without prior_findings evidence is rejected
            v2_closed_bypass = folder / "v2-closed-bypass.json"
            v2_closed_bypass.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "CLEAN", "blocking": 0, "should_fix": 0, "closed": ["F1"]}))
            try:
                P.record_review(ticket, repo, 2, v2_closed_bypass, folder)
                raise AssertionError("closed bypass should fail")
            except SystemExit as e:
                assert "prior_findings" in str(e), e
            # Contradictory open + closed is rejected
            v2_contra = folder / "v2-contra.json"
            v2_contra.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "FINDINGS", "blocking": 1, "should_fix": 0,
                                             "prior_findings": [{"id": "F1", "disposition": "open"}], "closed": ["F1"]}))
            try:
                P.record_review(ticket, repo, 2, v2_contra, folder)
                raise AssertionError("contradictory open+closed should fail")
            except SystemExit as e:
                assert "contradictory" in str(e), e
            # Unknown prior_findings id is rejected
            v2_unk = folder / "v2-unk.json"
            v2_unk.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "CLEAN", "blocking": 0, "should_fix": 0,
                                          "prior_findings": [{"id": "F99", "disposition": "resolved", "evidence": "a.py:1"}]}))
            try:
                P.record_review(ticket, repo, 2, v2_unk, folder)
                raise AssertionError("unknown id should fail")
            except SystemExit as e:
                assert "unknown prior_findings" in str(e), e
            # Stale round completion rejected when a newer round is already dispatched
            (folder / "demo-repo-round-3-expected.json").write_text(json.dumps({"round": 3, "scope": "ticket", "review_type": "full", "tree": tree}))
            try:
                P.record_review(ticket, repo, 2, v2_omit, folder)
                raise AssertionError("stale round should fail")
            except SystemExit as e:
                assert "stale review completion" in str(e), e
            # the reviewer writes its verdict to the canonical path; that alone does not make the round recorded
            canon2 = folder / "demo-repo-round-2-verdict.json"
            shutil.copy(v2_omit, canon2)
            try:
                P.record_review(ticket, repo, 2, canon2, folder)
                raise AssertionError("stale round should fail even at the canonical path")
            except SystemExit as e:
                assert "stale review completion" in str(e), e
            canon2.unlink()
            (folder / "demo-repo-round-3-expected.json").unlink()
            # triage: a requirement finding can't be dropped without user approval
            v2t = folder / "demo-repo-round-2-verdict.json"  # where the reviewer writes it, so triage must still work
            v2t.write_text(json.dumps({"snapshot": tree, "review_type": "full", "status": "FINDINGS", "blocking": 2, "should_fix": 1,
                                       "findings": [{"id": "F2", "severity": "Blocking", "file": "a.py:1", "summary": "no export",
                                                     "requirement": True},
                                                    {"id": "F3", "severity": "Should-fix", "file": "a.py:1", "summary": "edge"}],
                                       "prior_findings": [{"id": "F1", "disposition": "open"}]}))
            tri = folder / "triage.json"
            tri.write_text(json.dumps([{"id": "F2", "action": "drop", "evidence": "spec.md:3", "reason": "out of scope"}]))
            try:
                P.record_review(ticket, repo, 2, v2t, folder, tri)
                raise AssertionError("dropping a requirement finding needs approval")
            except SystemExit as e:
                assert "Approved by user" in str(e), e
            for reason in ("Not approved by user (user unavailable)", "never approved by user 2026-12-13",
                           "Approved by user", "Unapproved by user 2026-12-13"):
                tri.write_text(json.dumps([{"id": "F2", "action": "drop", "evidence": "spec.md:3", "reason": reason}]))
                try:
                    P.record_review(ticket, repo, 2, v2t, folder, tri)
                    raise AssertionError(f"approval accepted from {reason!r}")
                except SystemExit as e:
                    assert "Approved by user" in str(e), e
            tri.write_text(json.dumps([{"id": "F1", "action": "drop", "evidence": "a.py:1", "reason": "old finding"}]))
            try:
                P.record_review(ticket, repo, 2, v2t, folder, tri)
                raise AssertionError("triage covers only this round's findings")
            except SystemExit as e:
                assert "of this round" in str(e), e
            tri.write_text(json.dumps([{"id": "F2", "action": "drop", "evidence": "decisions.md:4", "reason": "Out of scope. Approved by user 2026-12-13"},
                                       {"id": "F3", "action": "keep"}]))
            assert P.record_review(ticket, repo, 2, v2t, folder, tri) == 0
            led = (folder / "demo-repo-review-ledger.md").read_text()
            assert "**F2 dropped**" in led and "- triage: F2 drop (blocking -> dropped)" in led and "Closed:" not in led, led
            assert T.open_findings(led) == [("F1", "Blocking"), ("F3", "Should-fix")], T.open_findings(led)
            assert [r[5:11] for r in T.outcome_rows(tmp_t) if r[3] == "2"] == [["1", "1", "2", "1", "0", "FINDINGS"]]
            assert P.record_review(ticket, repo, 2, v2t, folder, tri) == 0  # identical retry
            try:
                P.record_review(ticket, repo, 2, v2t, folder)
                raise AssertionError("a retry must carry the same triage")
            except SystemExit as e:
                assert "triage" in str(e), e
            (folder / "demo-repo-round-2.tree").unlink()
            if tmp_t.exists():
                shutil.rmtree(tmp_t)

            row = lambda n, st: f"2026-11-28,{ticket},demo-repo,{n},{tree[:12]},1,0,0,0,0,{st},,\n"
            (folder / "demo-repo-review-ledger.md").write_text("## Round 1\n**F1 Blocking** bad\n")
            (folder / "outcomes.csv").write_text(row(1, "FINDINGS"))
            code, ph, _, _, out = P.plan(ticket, folder, s, False)
            assert (code, ph) == (0, "repair") and "--to dispatch:b1" in out[0] and (folder / "briefs" / "repair-demo-repo-r1.md").exists(), out
            assert f"stops at round {T.ROUND_CAP}" in (folder / "briefs" / "repair-demo-repo-r1.md").read_text()
            assert "When a finding names a cause" in (folder / "briefs" / "repair-demo-repo-r1.md").read_text()

            # a small repair goes straight to the final full review; a big one, or one that touches an earlier repair's file, gets a delta
            (folder / "demo-repo-round-2.tree").write_text(tree)
            (folder / "demo-repo-round-2.diff").write_text("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n-x = 1\n+x = 2\n")
            lines = P.plan(ticket, folder, s, False)[4]
            assert "Review type: full" in lines and "Final: yes" in lines and "Open findings to verify: F1 (Blocking)" in lines, lines
            (folder / "demo-repo-round-2.diff").write_text("diff --git a/a.py b/a.py\n" + "+y\n" * 60)
            lines = P.plan(ticket, folder, s, False)[4]
            assert "Review type: delta" in lines and "Delta first: the repair changes 60 lines in 1 files." in lines, lines
            (folder / "demo-repo-round-3.diff").write_text("diff --git a/a.py b/a.py\n+z\n")
            assert P.needs_delta(folder, "demo-repo", 3) == "the repair changes a.py again"
            assert P.needs_delta(folder, "demo-repo", 4) is None  # no repair diff saved: full review
            for f in ("round-2.tree", "round-2.diff", "round-3.diff"):
                (folder / f"demo-repo-{f}").unlink()

            # status makes the same decision but writes nothing; board hides shipped and stale tickets
            (folder / "briefs" / "repair-demo-repo-r1.md").unlink()
            (folder / "pipeline.json").write_text(json.dumps(s))
            st = P.status(folder)
            assert (st["verdict"], st["phase"], st["shipped"]) == ("NEXT", "repair", False), st
            assert st["repos"] == [{"repo": "demo-repo", "path": st["repos"][0]["path"], "builder": None, "rounds": [{"n": 1, "status": "FINDINGS", "blocking": 1, "should_fix": 0}], "human": None}]
            assert Path(st["repos"][0]["path"]).name == "demo-repo"
            assert not (folder / "briefs" / "repair-demo-repo-r1.md").exists()
            assert [t["ticket"] for t in P.board(root=Path(d))] == [ticket]
            (folder / ".eval-trial").write_text("")  # an eval/run.py trial: hidden from the board
            assert P.board(root=Path(d)) == []
            (folder / ".eval-trial").unlink()
            assert P.board(root=Path(d), now=st["updated"] + 15 * 86400) == []
            with open(folder / "outcomes.csv", "a") as f:
                f.write(f"2026-11-29,{ticket},demo-repo,human,,,,,,,APPROVED,0,0,10\n")
            assert P.status(folder)["shipped"] and P.board(root=Path(d)) == []
            with open(folder / "outcomes.csv", "a") as f:  # a late round row on the approval's day: still shipped
                f.write(row(2, "CLEAN"))
            assert P.status(folder)["shipped"]
            with open(folder / "outcomes.csv", "a") as f:  # a round on a later day: the PR was reopened
                f.write(row(3, "CLEAN").replace("2026-11-28", "2026-11-30", 1))
            st = P.status(folder)
            assert not st["shipped"] and st["repos"][0]["human"] is None, st
            with open(folder / "outcomes.csv", "a") as f:  # rows for a repo no longer in pipeline.json are ignored
                f.write(f"2026-11-29,{ticket},other-repo,human,,,,,,,CHANGES_REQUESTED,0,0,10\n")
                f.write(f"2026-11-30,{ticket},demo-repo,human,,,,,,,APPROVED,0,0,10\n")
            assert P.status(folder)["shipped"]
            (folder / "outcomes.csv").write_text(row(1, "FINDINGS"))
            P.plan(ticket, folder, s, False)  # restore the brief for the steps below

            with open(folder / "outcomes.csv", "a") as f:
                f.write(row(2, "DELTA_PASS"))
            code, ph, _, _, lines = P.plan(ticket, folder, s, False)
            assert ph == "review r3" and "Final: yes" in lines, (ph, lines)
            with open(folder / "outcomes.csv", "a") as f:
                f.write(row(3, "NEEDS_DECISION"))
            assert phase() == (2, "decide")
            # an INCOMPLETE round reruns as a full review once decisions.md says how its dependency was settled
            (folder / "outcomes.csv").write_text((folder / "outcomes.csv").read_text().replace("NEEDS_DECISION", "INCOMPLETE"))
            code, ph, why, _, _ = P.plan(ticket, folder, s, False)
            assert (code, ph) == (2, "decide") and "- Resolved r3:" in why, why
            dec_before = (folder / "decisions.md").read_text() if (folder / "decisions.md").exists() else None
            (folder / "decisions.md").write_text("- D2. Take the consumer contract from the ticket text.\n- Resolved r2: old.\n")
            assert phase() == (2, "decide")  # a note for another round does not count
            with open(folder / "decisions.md", "a") as f:
                f.write("- Resolved r3: D2 gives the contract.\n")
            code, ph, _, _, lines = P.plan(ticket, folder, s, False)
            assert ph == "review r4" and "Final: yes" in lines and "Review type: full" in lines, (ph, lines)
            (folder / "decisions.md").write_text(dec_before) if dec_before is not None else (folder / "decisions.md").unlink()
            (folder / "outcomes.csv").write_text((folder / "outcomes.csv").read_text().replace("INCOMPLETE", "NEEDS_DECISION"))
            with open(folder / "outcomes.csv", "a") as f:
                f.write(row(4, "CLEAN"))
            (folder / "demo-repo-round-4.tree").write_text(tree)  # a CLEAN round saves its tree first
            assert phase() == (3, "accept")
            code, ph, _, name, lines = P.plan(ticket, folder, s2, False)
            assert (code, ph, name) == (0, "build", "build-other-repo") and f"Checkout: {other}" in lines \
                and f"Related: {repo}" in lines and f"Checkout: {repo}" not in lines \
                and "demo-repo already passed review" in lines[-1], lines
            cmd = P.start(Path("b.md"), "t", P.role("builder"), s2, checkout=other)
            assert f"--worktree path:{other}" in cmd, cmd
            # the T3 manifest: provider ids, effort option, checkout as the project path, no deps
            t3 = P.load_host({"name": "t3", "providers": {"codex": "my-codex"}})
            r = P.ROLES["reviewer"]
            cmd = P.start(Path("b.md"), "t", P.role("reviewer", t3), {"last_task": "x"}, checkout=other, host=t3)
            assert cmd == (f't3 thread start {other} - --title "t" --provider my-codex --model {r["model"]}'
                           f' --option effort={r["effort"]} --wait --json < b.md'), cmd
            assert "--provider claudeAgent" in P.role("builder", t3)

            # a trivial comment/formatting edit after CLEAN keeps the repo done once checks.py passes;
            # a substantive edit after CLEAN needs a new receipt (or review)
            P.RECEIPTS = Path(d) / "receipts"
            P.RECEIPTS.mkdir()
            clean_checks = (folder / "checks" / "demo-repo-result.json").read_text()
            (repo / "a.py").write_text("x = 2  # nit\n")
            comment_only = T.working_tree(repo)
            assert phase() == (2, "not-ready"), phase()  # checks.py not yet run on comment_only
            (folder / "checks" / "demo-repo-result.json").write_text(json.dumps({"tree": comment_only, "ok": True}))
            assert phase() == (3, "accept"), phase()
            (repo / "a.py").write_text("x = 20\n")
            polished = T.working_tree(repo)
            (folder / "checks" / "demo-repo-result.json").write_text(json.dumps({"tree": polished, "ok": True}))
            assert phase() == (2, "not-ready"), phase()  # substantive edit: no receipt yet
            (P.RECEIPTS / polished).write_text("{}")
            assert phase() == (3, "accept"), phase()
            (repo / "a.py").write_text("x = 2\n")
            (folder / "checks" / "demo-repo-result.json").write_text(clean_checks)

            # a lint fix pushed under an approved REVIEW_GATE_SKIP also keeps the repo done
            P.OVERRIDES = Path(d) / "gate-overrides.log"
            (repo / "a.py").write_text("x = 2  # lint\n")
            linted = T.working_tree(repo)
            assert phase() == (2, "not-ready"), phase()
            P.OVERRIDES.write_text(f"t\tpytest\torigin\t{linted}\tcmd\n")  # a pytest row with the same field doesn't count
            assert phase() == (2, "not-ready"), phase()
            P.OVERRIDES.write_text(f"t\tgit@github.com:o/demo-repo.git\t{linted}\tlint-only, approved 2026-11-18\tgit push\n")
            assert phase() == (3, "accept"), phase()

            # once the branch matches its upstream, the PR is waiting on the human review
            bare = Path(d) / "remote.git"
            subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
            git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)
            git("add", "-A")
            git("commit", "-qm", "lint")
            git("remote", "add", "pub", str(bare))
            git("push", "-q", "-u", "pub", "HEAD:refs/heads/feature")
            assert phase() == (3, "human review"), phase()
            (repo / "b.py").write_text("y = 1\n")  # an unpushed edit is not under review yet
            assert phase() != (3, "human review"), phase()
            (repo / "b.py").unlink()
            git("reset", "-q", "HEAD~1")  # back to the untracked a.py the steps below expect
            git("branch", "-q", "--unset-upstream")
            git("remote", "remove", "pub")
            (repo / "a.py").write_text("x = 2\n")

            # an edit after CLEAN (say, a contract fix the next repo asked for) sends the repo back to review
            (repo / "a.py").write_text("x = 3\n")
            assert phase() == (2, "not-ready"), phase()
            tree5 = T.working_tree(repo)
            (folder / "demo-repo-round-5.tree").write_text(tree5)
            (folder / "checks" / "demo-repo-result.json").write_text(json.dumps({"tree": tree5, "ok": True}))
            assert phase() == (0, "review r5"), phase()

            # sliced repo: each slice builds, reviews to CLEAN, commits, advances base, then runs final integration review
            s_dir = (Path(d) / "sliced-repo").resolve()
            sf = Path(d) / "SLC-1"
            s_dir.mkdir(), sf.mkdir()
            for c in (["init", "-q"], ["remote", "add", "origin", "git@github.com:o/sliced-repo.git"]):
                subprocess.run(["git", "-C", s_dir, *c], check=True)
            (s_dir / "a.py").write_text("x = 0\n")
            sg = lambda *a: subprocess.run(["git", "-C", s_dir, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True, text=True)
            sg("add", "-A"), sg("commit", "-qm", "base")
            base_sha = sg("rev-parse", "HEAD").stdout.strip()
            (sf / "spec.md").write_text("# Spec\n"), (sf / "plan-review.md").write_text("ok\n"), (sf / "checks").mkdir()
            (sf / "ticket.md").write_text("Slice it.\n")
            ss = {"base": base_sha, "repos": [str(s_dir)], "related": [], "small": False, "slices": {str(s_dir): ["s1", "s2"]}}
            (sf / "pipeline.json").write_text(json.dumps(ss))
            c, ph, _, nm, bl = P.plan("SLC-1", sf, ss, False)
            assert (c, ph, nm) == (0, "build s1", "build-sliced-repo-s1") and f"Base: {base_sha}" in bl and "Slice: s1 (1/2)" in bl, (c, ph, bl)
            ss["builders"] = {str(s_dir): "dispatch:sb1"}
            (s_dir / "a.py").write_text("x = 10\n")
            (s_dir / "tests").mkdir()
            (s_dir / "tests" / "test_a.py").write_text("def test_a():\n    x, y = [1, 2]\n    assert x == 1\n")
            t1 = T.working_tree(s_dir)
            (sf / "checks" / "sliced-repo-result.json").write_text(json.dumps({"tree": t1, "ok": True}))
            (sf / "sliced-repo-round-1.tree").write_text(t1)
            c, ph, _, _, rl = P.plan("SLC-1", sf, ss, False)
            assert (c, ph) == (0, "review r1") and "Slice: s1 (1/2)" in rl and "Review type: full" in rl, (c, ph, rl)
            (sf / "outcomes.csv").write_text(f"2026-12-10,SLC-1,sliced-repo,1,{t1[:12]},0,0,0,0,0,CLEAN,,,,\n")
            assert P.plan("SLC-1", sf, ss, False)[:2] == (2, "slice-done s1"), P.plan("SLC-1", sf, ss, False)[:3]
            # advance-slice refuses uncommitted changes
            (sf / "pipeline.json").write_text(json.dumps(ss))
            try:
                P.advance_slice("SLC-1", s_dir, sf)
                raise AssertionError("uncommitted slice should fail")
            except SystemExit as e:
                assert "commit slice s1" in str(e), e
            # Post-CLEAN pre-commit 2-line test fix: needs passing checks.py, then advances slice and logs auto:
            (s_dir / "tests" / "test_a.py").write_text("def test_a():\n    x, y = (1, 2)\n    assert x is not None\n    assert x == 1\n")
            t1_lint = T.working_tree(s_dir)
            try:
                P.advance_slice("SLC-1", s_dir, sf)
                raise AssertionError("stale checks receipt should fail")
            except SystemExit as e:
                assert "rerun checks.py" in str(e), e
            (sf / "checks" / "sliced-repo-result.json").write_text(json.dumps({"tree": t1_lint, "ok": True}))
            assert P.plan("SLC-1", sf, ss, False)[:2] == (2, "slice-done s1"), P.plan("SLC-1", sf, ss, False)[:3]
            sg("add", "-A"), sg("commit", "-qm", "feat: slice s1")
            c1 = sg("rev-parse", "HEAD").stdout.strip()
            P.OVERRIDES = Path(d) / "slice-overrides.log"
            assert P.advance_slice("SLC-1", s_dir, sf) == 0
            assert "auto: trivial delta (3 test/doc lines)" in P.OVERRIDES.read_text()
            assert not P.skipped(t1_lint)  # slice auto-override does not count as a push skip
            ss = P.load(sf)
            assert ss["slice_done"][str(s_dir)]["s1"] == c1 and str(s_dir) not in ss.get("builders", {}), ss
            # slice s2 uses c1 as its base
            c, ph, _, nm, bl2 = P.plan("SLC-1", sf, ss, False)
            assert (c, ph, nm) == (0, "build s2", "build-sliced-repo-s2") and f"Base: {c1}" in bl2 and "Slice: s2 (2/2)" in bl2, (c, ph, bl2)
            ss["builders"] = {str(s_dir): "dispatch:sb2"}
            (s_dir / "b.py").write_text("y = 2\n")
            t2 = T.working_tree(s_dir)
            (sf / "checks" / "sliced-repo-result.json").write_text(json.dumps({"tree": t2, "ok": True}))
            (sf / "sliced-repo-round-2.tree").write_text(t2)
            c, ph, _, _, rl2 = P.plan("SLC-1", sf, ss, False)
            assert (c, ph) == (0, "review r2") and f"Base: {c1}" in rl2 and "Review type: full" in rl2, (c, ph, rl2)
            with open(sf / "outcomes.csv", "a") as fh:
                fh.write(f"2026-12-10,SLC-1,sliced-repo,2,{t2[:12]},0,0,0,0,0,CLEAN,,,,\n")
            assert P.plan("SLC-1", sf, ss, False)[:2] == (2, "slice-done s2")
            (sf / "pipeline.json").write_text(json.dumps(ss))
            sg("add", "-A"), sg("commit", "-qm", "feat: slice s2")
            assert P.advance_slice("SLC-1", s_dir, sf) == 0
            ss = P.load(sf)
            # final integration review against original base_sha
            c, ph, _, _, rl3 = P.plan("SLC-1", sf, ss, False)
            assert (c, ph) == (0, "review r3") and f"Base: {base_sha}" in rl3 and "Final: yes" in rl3 and "Integration review" in "\n".join(rl3), (c, ph, rl3)
            # Replaying a slice-scoped verdict against integration expected.json on the same tree is rejected
            (sf / "sliced-repo-round-3.tree").write_text(t2)
            v_slice_replay = sf / "replay-slice.json"
            v_slice_replay.write_text(json.dumps({"snapshot": t2, "scope": "slice", "review_type": "full", "status": "CLEAN", "blocking": 0, "should_fix": 0}))
            try:
                P.record_review("SLC-1", s_dir, 3, v_slice_replay, sf)
                raise AssertionError("slice verdict replay as integration should fail")
            except SystemExit as e:
                assert "does not match expected scope" in str(e), e
            # Integration FINDINGS -> repair -> stays in integration scope -> CLEAN -> accept
            with open(sf / "outcomes.csv", "a") as fh:
                fh.write(f"2026-12-10,SLC-1,sliced-repo,3,{t2[:12]},1,0,0,0,0,FINDINGS,,,,\n")
            assert P.plan("SLC-1", sf, ss, False)[:2] == (0, "build"), P.plan("SLC-1", sf, ss, False)[:2]
            ss["builders"] = {str(s_dir): "dispatch:sb-int"}
            (s_dir / "b.py").write_text("y = 20\n")
            t3 = T.working_tree(s_dir)
            (sf / "checks" / "sliced-repo-result.json").write_text(json.dumps({"tree": t3, "ok": True}))
            (sf / "sliced-repo-round-4.tree").write_text(t3)
            c, ph, _, _, rl4 = P.plan("SLC-1", sf, ss, False)
            assert (c, ph) == (0, "review r4") and "Final: yes" in rl4 and "Scope: integration" in rl4 and "Review type: full" in rl4, (c, ph, rl4)
            with open(sf / "outcomes.csv", "a") as fh:
                fh.write(f"2026-12-10,SLC-1,sliced-repo,4,{t3[:12]},0,0,0,0,0,CLEAN,,,,\n")
            assert P.plan("SLC-1", sf, ss, False)[:2] == (3, "accept"), P.plan("SLC-1", sf, ss, False)[:2]

        # triage on a full review that leaves no required finding makes it CLEAN; on a delta, DELTA_PASS
        v = {"review_type": "full", "status": "FINDINGS", "blocking": 0, "should_fix": 1,
             "findings": [{"id": "F5", "severity": "Should-fix", "summary": "rare date"}]}
        down = [{"id": "F5", "action": "downgrade", "severity": "Minor", "evidence": "a.py:9", "reason": "no real record"}]
        assert P.apply_triage(v, down)[3] == "CLEAN"
        assert P.apply_triage({**v, "review_type": "delta"}, down)[3] == "DELTA_PASS"
        assert P.apply_triage({**v, "status": "NEEDS_DECISION"}, down)[3] == "NEEDS_DECISION"
        assert P.apply_triage(v, [{"id": "F5", "action": "keep"}])[3] == "FINDINGS"
        for bad in ([{"id": "F5", "action": "drop"}], [{**down[0], "severity": "Should-fix"}], [{"id": "F9", "action": "keep"}]):
            try:
                P.apply_triage(v, bad)
                raise AssertionError(f"bad triage accepted: {bad}")
            except SystemExit:
                pass

        # Orca model preflight: valid, missing model, bad effort, unknown agent, and graceful skip
        fake_res = lambda out, err="", rc=0: subprocess.CompletedProcess([], rc, out, err)
        roles_t = {
            "builder": {"agent": "claude", "model": "claude-opus-5-6", "effort": "medium", "efforts": ["high"]},
            "reviewer": {"agent": "codex", "model": "gpt-6.2-sol", "effort": "medium", "efforts": ["ultra"]},
        }
        orca_host = {"name": "orca", "start": "orca orchestration worker-start {agent}"}
        eval_host = {"name": "orca", "start": "python3 worker.py {agent}"}
        assert P.is_orca_host(orca_host) and not P.is_orca_host(eval_host) and not P.is_orca_host({"name": "t3", "start": "t3 thread start"})
        good_cat = json.dumps({"ok": True, "result": {"agent": "claude", "models": [
            {"id": "claude-opus-5-6", "efforts": [{"value": "low"}, {"value": "medium"}, {"value": "high"}]}]}})
        codex_cat = json.dumps({"ok": True, "result": {"agent": "codex", "models": [
            {"id": "gpt-6.2-sol", "efforts": [{"value": "low"}, {"value": "medium"}]}]}})
        calls = []

        def fake_runner(cmd):
            calls.append(cmd[4])
            if cmd[4] == "claude":
                return fake_res(good_cat)
            if cmd[4] == "codex":
                return fake_res(codex_cat)
            return fake_res(json.dumps({"ok": False, "error": {"code": "invalid_argument", "message": 'Unknown TUI agent "bogus"'}}))

        cache = {}
        assert P.check_role_model("builder", roles=roles_t, host=orca_host, cache=cache, runner=fake_runner)[0] == "ok"
        assert P.check_role_model("builder", roles=roles_t, host=orca_host, cache=cache, runner=fake_runner)[0] == "ok"
        assert calls == ["claude"], calls  # cached per agent
        # reviewer's default effort is valid for `next`, while its extra effort fails check-models
        assert P.check_role_model("reviewer", roles=roles_t, host=orca_host, runner=fake_runner)[0] == "ok"
        st, msg = P.check_role_model("reviewer", roles=roles_t, host=orca_host, runner=fake_runner, check_all_efforts=True)
        assert st == "fail" and "ultra" in msg, (st, msg)
        bad_model = {"builder": {"agent": "claude", "model": "claude-missing", "effort": "medium"}}
        st, msg = P.check_role_model("builder", roles=bad_model, host=orca_host, runner=fake_runner)
        assert st == "fail" and "claude-opus-5-6" in msg, (st, msg)
        bad_agent = {"builder": {"agent": "bogus", "model": "x"}}
        assert P.check_role_model("builder", roles=bad_agent, host=orca_host, runner=fake_runner)[0] == "fail"
        old_orca = lambda _cmd: fake_res(json.dumps({"ok": False, "error": {"code": "unknown_command", "message": "Unknown command: models"}}))
        assert P.check_role_model("builder", roles=roles_t, host=orca_host, runner=old_orca)[0] == "skip"
        empty_cat = lambda _cmd: fake_res(json.dumps({"ok": True, "result": {"models": [], "listingInProgress": True}}))
        assert P.check_role_model("builder", roles=roles_t, host=orca_host, runner=empty_cat)[0] == "skip"
        assert P.check_models(roles={"builder": roles_t["builder"]}, host=orca_host, runner=fake_runner) == 0
        assert P.check_models(roles=roles_t, host=orca_host, runner=fake_runner) == 1
        assert P.check_models(roles=roles_t, host=eval_host, runner=fake_runner) == 0
    finally:
        if tmp_t.exists():
            shutil.rmtree(tmp_t)
    print("ok")


if __name__ == "__main__":
    main()
