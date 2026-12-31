from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from fixture import fixture, EDITS
from replay import ControlHistory, batch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from integrate import observe  # noqa: E402


class History(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        fixture(self.root, "rust")
        self.a, self.b, self.c = list(EDITS["rust"])
        self.history = ControlHistory("reuse")
        self.script = self.root / "oracle.py"
        self.script.write_text("""from pathlib import Path
if Path("caller.rs").read_text() and "currency" in Path("api.rs").read_text():
    print("FAIL caller")
    exit(1)
print("PASS")
""")
        self.command = [sys.executable, str(self.script)]

    def check(self, *heads):
        return batch(self.root, "base", heads, self.command, history=self.history)

    def test_change_one_rechecks_it_and_repeats_interaction(self):
        first = self.check(self.a, self.c)
        self.assertEqual(first["result"], "pass")
        warm = self.check(self.c, self.a)
        self.assertEqual([len(x["runs"]) for x in warm["cases"]], [0, 0, 0, 1])
        r = self.check(self.a, self.b)
        self.assertEqual(r["result"], "interaction")
        self.assertEqual([len(x["runs"]) for x in r["cases"]], [1, 1, 1, 2])
        self.assertEqual(
            [x.get("audited_round") for x in r["cases"]], [1, 1, None, None]
        )
        self.command = [sys.executable, "-c", "print('PASS')"]
        self.assertEqual(self.check(self.a, self.b)["controls"]["eligible"], 0)

    def test_disagreement_disables_history(self):
        self.history = ControlHistory("audit")
        self.check(self.a, self.c)
        self.script.write_text("print('FAIL drift');exit(1)")
        r = self.check(self.a, self.b)
        self.assertEqual(r["result"], "inconclusive-controls")
        self.assertTrue(r["controls"]["disabled"])
        self.assertEqual(len(r["controls"]["disagreements"]), 2)
        self.script.write_text("print('PASS')")
        self.check(self.a, self.c)
        self.assertFalse(self.history.passes)

    def test_input_change_alone_retracts_and_runs_every_control(self):
        with patch("integrate.time.sleep"):
            events = observe(
                self.root,
                "base",
                [self.a, self.c],
                self.command,
                jobs=2,
                objects=False,
                timeout=15,
                watch=1,
                control_policy="reuse",
                control_input=[self.script],
            )
            self.assertEqual(next(events)["result"], "pass")
            self.script.write_text("print('FAIL changed');exit(1)")
            self.assertEqual(next(events)["result"], "stale")
            r = next(events)
            self.assertEqual(r["controls"]["eligible"], 0)
            self.assertEqual(r["result"], "inconclusive-controls")

    def test_stale_batch_retries_even_if_original_tips_return(self):
        with (
            patch("integrate.time.sleep", side_effect=[None]),
            patch(
                "integrate.batch",
                side_effect=[
                    dict(result="stale", current=False),
                    dict(
                        result="pass", current=True, base="base", heads=[self.a, self.c]
                    ),
                ],
            ),
        ):
            events = observe(
                self.root,
                "base",
                [self.a, self.c],
                self.command,
                jobs=1,
                objects=False,
                timeout=15,
                watch=1,
            )
            self.assertEqual(next(events)["result"], "stale")
            self.assertEqual(next(events)["result"], "pass")

    def test_failed_control_never_reused(self):
        self.script.write_text("print('FAIL bad');exit(1)")
        self.check(self.a, self.b)
        self.assertFalse(self.history.passes)
