import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from waits import Waits  # noqa: E402


class CallerWaits(unittest.TestCase):
    @patch("waits.monotonic_ns", side_effect=range(0, 120, 10))
    def test_count_people_once_even_with_overlapping_requests(self, clock):
        waits = Waits(["a", "b"])
        with waits.waiting("a"):  # 0..90
            with waits.waiting("b"):  # 10..80
                with waits.waiting("a"):  # 20..70
                    with waits.working("a"):  # 30..60
                        with waits.working("a"):
                            pass
        with waits.waiting("a"):  # 100..110
            pass
        self.assertEqual(
            waits.report(),
            dict(by_participant_ns={"a": 70, "b": 70}, blocked_ns=140),
        )

    @patch("waits.monotonic_ns", side_effect=[1, 3, 7, 10])
    def test_timeout_counts_and_background_work_does_not(self, clock):
        waits = Waits(["a", "b"])
        with waits.working("b"):
            with self.assertRaises(TimeoutError):
                with waits.waiting("a"):
                    raise TimeoutError
        self.assertEqual(waits.report()["by_participant_ns"], {"a": 4, "b": 0})

    def test_missing_is_not_zero(self):
        for bad in ([], ["a", "a"], [""]):
            with self.assertRaises(ValueError):
                Waits(bad)
        waits = Waits(["a"])
        with self.assertRaises(ValueError):
            with waits.waiting("unknown"):
                pass
        with self.assertRaises(ValueError):
            waits.report()
        with waits.waiting("a"):
            with self.assertRaises(ValueError):
                waits.report()


class CallerTrial(unittest.TestCase):
    def test_overlapping_callers_keep_every_receipt(self):
        import subprocess
        import tempfile
        from callers import measure, TOOLS

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            src = root / "suite.rs"
            src.write_text("#[test] fn a() {} #[test] fn b() {} #[test] fn c() {}")
            subprocess.run(["rustc", "--test", src, "-o", root / "suite"], check=True)
            cmd = [
                sys.executable, TOOLS / "admit.py", "rust", root, "suite",
                "--jobs", "2", "--limit", "4",
            ]
            groups = {"first": ["a", "b"], "second": ["b", "c"]}
            ordinary = measure(cmd, groups, False)
            joined = measure(cmd, groups, True)
            self.assertEqual(ordinary["bundle"], joined["bundle"])
            self.assertEqual(len(ordinary["runs"]), 2)
            self.assertEqual(len(joined["runs"]), 1)
            self.assertEqual(joined["runs"][0]["tests"], ["a", "b", "c"])
            self.assertEqual(joined["receipts"], dict.fromkeys("0123", 1))
            self.assertEqual(set(joined["by_participant_ns"]), set(groups))
            with self.assertRaises(ValueError):
                measure(cmd, {"first": ["a"], "second": ["missing"]}, True)
