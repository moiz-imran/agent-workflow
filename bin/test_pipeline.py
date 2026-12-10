#!/usr/bin/env python3
"""Self-check for pipeline.py: walks one ticket through every phase on a throwaway repo.

Run: python3 -I ~/agent-workflow/bin/test_pipeline.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pipeline as P
import ticket as T


def main():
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

            assert phase() == (0, "plan"), phase()
            plan_lines = P.plan(ticket, folder, s, False)[4]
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
            (folder / "demo-repo-round-3-expected.json").unlink()
            (folder / "demo-repo-round-2.tree").unlink()
            if tmp_t.exists():
                shutil.rmtree(tmp_t)

            row = lambda n, st: f"2026-11-28,{ticket},demo-repo,{n},{tree[:12]},1,0,0,0,0,{st},,\n"
            (folder / "demo-repo-review-ledger.md").write_text("## Round 1\n**F1 Blocking** bad\n")
            (folder / "outcomes.csv").write_text(row(1, "FINDINGS"))
            code, ph, _, _, out = P.plan(ticket, folder, s, False)
            assert (code, ph) == (0, "repair") and "--to dispatch:b1" in out[0] and (folder / "briefs" / "repair-demo-repo-r1.md").exists(), out

            # status makes the same decision but writes nothing; board hides shipped and stale tickets
            (folder / "briefs" / "repair-demo-repo-r1.md").unlink()
            (folder / "pipeline.json").write_text(json.dumps(s))
            st = P.status(folder)
            assert (st["verdict"], st["phase"], st["shipped"]) == ("NEXT", "repair", False), st
            assert st["repos"] == [{"repo": "demo-repo", "path": st["repos"][0]["path"], "builder": None, "rounds": [{"n": 1, "status": "FINDINGS", "blocking": 1, "should_fix": 0}], "human": None}]
            assert Path(st["repos"][0]["path"]).name == "demo-repo"
            assert not (folder / "briefs" / "repair-demo-repo-r1.md").exists()
            assert [t["ticket"] for t in P.board(root=Path(d))] == [ticket]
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
            with open(folder / "outcomes.csv", "a") as f:
                f.write(row(4, "CLEAN"))
            (folder / "demo-repo-round-4.tree").write_text(tree)  # a CLEAN round saves its tree first
            assert phase() == (3, "accept")
            code, ph, _, name, lines = P.plan(ticket, folder, s2, False)
            assert (code, ph, name) == (0, "build", "build-other-repo") and f"Checkout: {other}" in lines \
                and f"Related: {repo}" in lines and f"Checkout: {repo}" not in lines \
                and "demo-repo already passed review" in lines[-1], lines
            cmd = P.start(Path("b.md"), "t", P.role("builder"), s2, where=f"path:{other}")
            assert f"--worktree path:{other}" in cmd, cmd

            # a Minor/Nit polish after CLEAN keeps the repo done once review-gate.py wrote its receipt
            P.RECEIPTS = Path(d) / "receipts"
            P.RECEIPTS.mkdir()
            clean_checks = (folder / "checks" / "demo-repo-result.json").read_text()
            (repo / "a.py").write_text("x = 2  # nit\n")
            polished = T.working_tree(repo)
            (folder / "checks" / "demo-repo-result.json").write_text(json.dumps({"tree": polished, "ok": True}))
            assert phase() == (2, "not-ready"), phase()  # no receipt yet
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
            ss = {"base": base_sha, "repos": [str(s_dir)], "related": [], "small": False, "slices": {str(s_dir): ["s1", "s2"]}}
            (sf / "pipeline.json").write_text(json.dumps(ss))
            c, ph, _, nm, bl = P.plan("SLC-1", sf, ss, False)
            assert (c, ph, nm) == (0, "build s1", "build-sliced-repo-s1") and f"Base: {base_sha}" in bl and "Slice: s1 (1/2)" in bl, (c, ph, bl)
            ss["builders"] = {str(s_dir): "dispatch:sb1"}
            (s_dir / "a.py").write_text("x = 10\n")
            t1 = T.working_tree(s_dir)
            (sf / "checks" / "sliced-repo-result.json").write_text(json.dumps({"tree": t1, "ok": True}))
            (sf / "sliced-repo-round-1.tree").write_text(t1)
            c, ph, _, _, rl = P.plan("SLC-1", sf, ss, False)
            assert (c, ph) == (0, "review r1") and "Slice: s1 (1/2)" in rl and "Review type: full" in rl, (c, ph, rl)
            (sf / "outcomes.csv").write_text(f"2026-12-10,SLC-1,sliced-repo,1,{t1[:12]},0,0,0,0,0,CLEAN,,,,\n")
            assert P.plan("SLC-1", sf, ss, False)[:2] == (2, "slice-done s1"), P.plan("SLC-1", sf, ss, False)[:3]
            # advance-slice refuses uncommitted changes, then succeeds once committed
            (sf / "pipeline.json").write_text(json.dumps(ss))
            try:
                P.advance_slice("SLC-1", s_dir, sf)
                raise AssertionError("uncommitted slice should fail")
            except SystemExit as e:
                assert "commit slice s1" in str(e), e
            sg("add", "-A"), sg("commit", "-qm", "feat: slice s1")
            c1 = sg("rev-parse", "HEAD").stdout.strip()
            assert P.advance_slice("SLC-1", s_dir, sf) == 0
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

            # .local.toml overlay: nested dict override and deduplicated list extension
            ov = Path(d) / "ov"
            ov.mkdir()
            (ov / "roles.toml").write_text('[planner]\nagent = "codex"\nmodel = "m1"\neffort = "medium"\nefforts = ["low"]\n')
            (ov / "roles.local.toml").write_text('[planner]\nmodel = "m2"\neffort = ""\nefforts = ["low", "high"]\n[host]\nstart = "custom {brief}"\n')
            merged = P.load_toml(ov / "roles.toml")
            assert merged == {
                "planner": {"agent": "codex", "model": "m2", "effort": "", "efforts": ["low", "high"]},
                "host": {"start": "custom {brief}"},
            }, merged
    finally:
        if tmp_t.exists():
            shutil.rmtree(tmp_t)
    print("ok")


if __name__ == "__main__":
    main()
