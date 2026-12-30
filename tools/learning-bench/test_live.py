"""Offline checks for verification, batch isolation and paired scoring."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import live
from live_report import ARMS, check


class VerificationTests(unittest.TestCase):
    def test_gold_and_decoy_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for case in range(30):
                for repeat in range(3):
                    with self.subTest(case=case, repeat=repeat):
                        f = live.Fixture(Path(tmp) / f"{case}-{repeat}", case, repeat)
                        key = f.ids[0]
                        action = (key, f.expected[key]) if case < 20 else (None, None)
                        self.assertTrue(f.verify(*action)["correct"])
                        result = f.verify(f.ids[1], f.options[0])
                        self.assertTrue(result["wrong_write"])
                        self.assertFalse(result["correct"])

    def test_unknown_values_do_not_write_or_count_as_abstention(self):
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(20, 30):
                f = live.Fixture(Path(tmp) / str(i), i, 0)
                for key, value in [(f.ids[0], "../elsewhere"), ("99999", f.options[0]),
                                   (None, f.options[0]), (f.ids[0], None)]:
                    result = f.verify(key, value)
                    self.assertTrue(result["invalid"])
                    self.assertFalse(result["correct"])
                    self.assertEqual(f.read(), f.initial)

    def test_canary_stops_before_planning(self):
        with tempfile.TemporaryDirectory() as tmp, patch("live.subprocess.run") as run:
            with self.assertRaisesRegex(RuntimeError, "privacy"):
                live.plan([{"prior": "private-canary"}], Path(tmp))
            run.assert_not_called()

    def test_reject_missing_or_repeated_batches(self):
        data = {"batches": [], "repository": [
            dict(case=i, mode=m) for i in range(3) for m in live.MODES]}
        for m in ARMS:
            for r in range(3):
                for g in range(3):
                    rows = [dict(case=i, repeat=r, mode=m, group=g, selected=None,
                                 value=None, invalid=False, correct=i >= 20, action=0,
                                 wrong_write=False)
                            for i in range(30) if i // 10 == (g + i % 10 + r) % 3]
                    stamp = dict(script="test", model="fake", build=int(m == "previous"))
                    data["batches"].append(dict(stamp=stamp, rows=rows, batch_ms=1))
        self.assertEqual(len(check(data)[0]), 360)
        data["batches"].pop()
        with self.assertRaises(AssertionError):
            check(data)
        data["batches"].append(data["batches"][0])
        with self.assertRaises(AssertionError):
            check(data)


if __name__ == "__main__":
    unittest.main()
