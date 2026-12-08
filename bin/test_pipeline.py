#!/usr/bin/env python3
"""Self-check for pipeline.py: walks one ticket through every phase on a throwaway repo.

Run: python3 -I ~/agent-workflow/bin/test_pipeline.py
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pipeline as P
import ticket as T


def main():
    with tempfile.TemporaryDirectory() as d:
        repo, folder = Path(d) / "demo-repo", Path(d) / "TST-1"
        repo.mkdir(), folder.mkdir()
        for c in (["init", "-q"], ["remote", "add", "origin", "git@github.com:o/demo-repo.git"]):
            subprocess.run(["git", "-C", repo, *c], check=True)
        (repo / "a.py").write_text("x = 1\n")
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "init", "--allow-empty"], check=True)
        (repo / "a.py").write_text("x = 2\n")
        s = {"base": "main", "repos": [str(repo)], "related": [], "small": False}
        phase = lambda **k: P.plan("TST-1", folder, s, k.get("final", False))[:2]

        assert phase() == (0, "investigate"), phase()
        (folder / "map.md").write_text("- [ ] writer foo\n")
        assert phase() == (2, "map")
        (folder / "map.md").write_text("- [x] writer foo\n")
        (folder / "map-fieldrefs.md").write_text("- [ ] reader foo\n")
        assert phase() == (2, "map")
        (folder / "map-fieldrefs.md").write_text("- [x] reader foo\n")
        assert phase() == (2, "plan-review")
        (folder / "plan-review.md").write_text("ok\n")
        assert phase() == (0, "build")
        lines = P.plan("TST-1", folder, s, False)[4]
        assert P.READ["builder"] in lines and P.READ_ALL not in lines and "failure-modes.md" in lines[-1], lines
        s["builder"] = "dispatch:b1"  # pre-split state still covers every repo
        assert phase() == (2, "not-ready")

        # a second repo waits: its builder starts only after the first repo is CLEAN
        other = Path(d) / "other-repo"
        other.mkdir()
        for c in (["init", "-q"], ["remote", "add", "origin", "git@github.com:o/other-repo.git"]):
            subprocess.run(["git", "-C", other, *c], check=True)
        s2 = {"base": "main", "repos": [str(repo), str(other)], "related": [], "small": False,
              "builders": {str(repo): "dispatch:b1"}}
        assert P.plan("TST-1", folder, s2, False)[:2] == (2, "not-ready")

        tree = T.working_tree(repo)
        (folder / "checks").mkdir()
        (folder / "checks" / "demo-repo-result.json").write_text(json.dumps({"tree": tree, "ok": True}))
        (folder / "demo-repo-round-1.tree").write_text(tree)
        code, ph, _, name, lines = P.plan("TST-1", folder, s, False)
        assert (code, ph) == (0, "review r1") and "Final: yes" not in lines and f"Checkout: {repo}" in lines, lines

        row = lambda n, st: f"2026-11-28,TST-1,demo-repo,{n},{tree[:12]},1,0,0,0,0,{st},,\n"
        (folder / "demo-repo-review-ledger.md").write_text("## Round 1\n**F1 Blocking** bad\n")
        (folder / "outcomes.csv").write_text(row(1, "FINDINGS"))
        code, ph, _, _, out = P.plan("TST-1", folder, s, False)
        assert (code, ph) == (0, "repair") and "--to dispatch:b1" in out[0] and (folder / "briefs" / "repair-demo-repo-r1.md").exists(), out

        # status makes the same decision but writes nothing; board hides shipped and stale tickets
        (folder / "briefs" / "repair-demo-repo-r1.md").unlink()
        (folder / "pipeline.json").write_text(json.dumps(s))
        st = P.status(folder)
        assert (st["verdict"], st["phase"], st["shipped"]) == ("NEXT", "repair", False), st
        assert st["repos"] == [{"repo": "demo-repo", "path": st["repos"][0]["path"], "builder": None, "rounds": [{"n": 1, "status": "FINDINGS", "blocking": 1, "should_fix": 0}], "human": None}]
        assert Path(st["repos"][0]["path"]).name == "demo-repo"
        assert not (folder / "briefs" / "repair-demo-repo-r1.md").exists()
        assert [t["ticket"] for t in P.board(root=Path(d))] == ["TST-1"]
        assert P.board(root=Path(d), now=st["updated"] + 15 * 86400) == []
        with open(folder / "outcomes.csv", "a") as f:
            f.write("2026-11-29,TST-1,demo-repo,human,,,,,,,APPROVED,0,0,10\n")
        assert P.status(folder)["shipped"] and P.board(root=Path(d)) == []
        with open(folder / "outcomes.csv", "a") as f:  # a late round row on the approval's day: still shipped
            f.write(row(2, "CLEAN"))
        assert P.status(folder)["shipped"]
        with open(folder / "outcomes.csv", "a") as f:  # a round on a later day: the PR was reopened
            f.write(row(3, "CLEAN").replace("2026-11-28", "2026-11-30", 1))
        st = P.status(folder)
        assert not st["shipped"] and st["repos"][0]["human"] is None, st
        with open(folder / "outcomes.csv", "a") as f:  # rows for a repo no longer in pipeline.json are ignored
            f.write("2026-11-29,TST-1,other-repo,human,,,,,,,CHANGES_REQUESTED,0,0,10\n")
            f.write("2026-11-30,TST-1,demo-repo,human,,,,,,,APPROVED,0,0,10\n")
        assert P.status(folder)["shipped"]
        (folder / "outcomes.csv").write_text(row(1, "FINDINGS"))
        P.plan("TST-1", folder, s, False)  # restore the brief for the steps below

        with open(folder / "outcomes.csv", "a") as f:
            f.write(row(2, "DELTA_PASS"))
        code, ph, _, _, lines = P.plan("TST-1", folder, s, False)
        assert ph == "review r3" and "Final: yes" in lines, (ph, lines)
        with open(folder / "outcomes.csv", "a") as f:
            f.write(row(3, "NEEDS_DECISION"))
        assert phase() == (2, "decide")
        with open(folder / "outcomes.csv", "a") as f:
            f.write(row(4, "CLEAN"))
        (folder / "demo-repo-round-4.tree").write_text(tree)  # a CLEAN round saves its tree first
        assert phase() == (3, "accept")
        code, ph, _, name, lines = P.plan("TST-1", folder, s2, False)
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
    print("ok")


if __name__ == "__main__":
    main()
