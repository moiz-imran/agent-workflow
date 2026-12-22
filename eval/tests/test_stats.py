import importlib.util
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("stats", Path(__file__).resolve().parents[1] / "stats.py")
stats = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stats)


class Stats(unittest.TestCase):
    def test_counts(self):
        rows = "\n".join([  # noqa: FLY002 - a list keeps one commented row per line
            "2026-01-01,T1,app,1,aaa,1,1,0,0,0,NEEDS_BUILDER,,",
            "2026-01-01,T1,app,1,aaa,1,1,0,0,0,NEEDS_BUILDER,,",   # exact duplicate: dropped
            "2026-01-01,T1,app,1b,aaa,1,1,0,0,0,INCOMPLETE,,",     # same snapshot: findings counted once
            "2026-01-02,T1,app,2,bbb,0,0,2,0,0,CLEAN,,",
            "2026-01-03,T1,app,human,bbb,,,,,,APPROVED,2,1",
            "2026-01-03,X1,app,1,ccc,5,5,0,0,0,BLOCK,,",           # excluded below
        ])
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write(rows + "\n")
        s = stats.summarize(stats.load([f.name], exclude="^X"))
        self.assertEqual((s["internal_rounds"], s["incomplete_rounds"], s["reached_clean"]), (3, 1, 1))
        self.assertEqual((s["blocking"], s["should_fix"], s["optional_accepted"]), (1, 1, 2))
        self.assertEqual((s["human_reviews"], s["human_changes"], s["human_bugs"]), (1, 2, 1))
        self.assertIn("2 of 3 (67%)", stats.markdown(s))

    def test_sign_test(self):
        self.assertEqual(stats.sign_test(0, 0), {"wins": 0, "losses": 0, "ties": 0, "n": 0, "p": 1.0})
        self.assertEqual(stats.sign_test(1, 0), {"wins": 1, "losses": 0, "ties": 0, "n": 1, "p": 1.0})
        self.assertAlmostEqual(stats.sign_test(3, 0)["p"], 0.25)
        self.assertAlmostEqual(stats.sign_test(6, 0)["p"], 0.03125)
        self.assertEqual(stats.sign_test(3, 3)["p"], 1.0)
        res = stats.sign_test(8, 1, ties=4)
        self.assertEqual((res["n"], res["ties"]), (9, 4))
        self.assertAlmostEqual(res["p"], 20 / 512)

    def test_paired_sign_test(self):
        rows = [
            {"case": "c1", "trial": 1, "arm": "baseline", "score": 0},
            {"case": "c1", "trial": 1, "arm": "workflow", "score": 1},
            {"case": "c2", "trial": 1, "arm": "baseline", "score": 1},
            {"case": "c2", "trial": 1, "arm": "workflow", "score": 1},
            {"case": "c3", "trial": 1, "arm": "baseline", "score": 1},
            {"case": "c3", "trial": 1, "arm": "workflow", "score": 0},
            {"case": "c4", "trial": 1, "arm": "baseline", "score": 0},
            {"case": "c4", "trial": 1, "arm": "workflow", "score": 1},
            {"case": "c5", "trial": 1, "arm": "baseline", "score": 0},  # unpaired: ignored
            {"case": "c6", "trial": 1, "arm": "baseline", "score": None},  # None score: ignored
            {"case": "c6", "trial": 1, "arm": "workflow", "score": 1},
        ]
        res = stats.paired_sign_test(rows, "baseline", "workflow", lambda r: r["score"])
        self.assertEqual((res["wins"], res["losses"], res["ties"], res["n"]), (2, 1, 1, 3))
        self.assertAlmostEqual(res["p"], 1.0)
