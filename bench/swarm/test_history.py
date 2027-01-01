from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from fixture import fixture, EDITS
from replay import ControlHistory, batch, check_tree, combined_commit, git, snapshot

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from integrate import observe  # noqa: E402
from landing import audit  # noqa: E402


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

    def test_surviving_branch_keeps_both_controls_and_audits_the_actual_parent(self):
        git(self.root, "branch", "main-tip", self.a)
        main, topic, fork = [snapshot(self.root, x) for x in (self.a, self.b, "base")]
        r = batch(self.root, "main-tip", [self.b], self.command, follow_base=True)
        self.assertEqual(r["tracked"], [main, topic])
        self.assertEqual(r["base"], fork)
        self.assertEqual(r["landing_base"], main)
        self.assertEqual(r["heads"], [main, topic])
        self.assertEqual(r["result"], "interaction")
        self.assertEqual([len(c["runs"]) for c in r["cases"]], [1, 1, 1, 2])
        tree = git(self.root, "merge-tree", "--write-tree", main, topic).stdout.strip()
        for first, second, status in [
            (main, topic, "consistent"),
            (topic, main, "changed"),
        ]:
            landing = combined_commit(self.root, first, second, tree)
            self.assertEqual(
                audit(self.root, r, landing, self.command)["status"], status
            )
        with self.assertRaises(ValueError):
            audit(self.root, dict(r, landing_base=topic), landing, self.command)

    def test_follow_transitions_and_no_duplicate_launches_for_unchanged_refs(self):
        git(self.root, "branch", "main-tip", "base")
        main = snapshot(self.root, self.a)
        with patch("integrate.time") as clock:
            clock.sleep.side_effect = [None, TimeoutError]
            events = observe(
                self.root,
                "main-tip",
                [self.a, self.b],
                self.command,
                jobs=2,
                objects=False,
                timeout=15,
                watch=1,
                follow_base=True,
            )
            first = next(events)
            self.assertEqual(first["result"], "interaction")
            git(self.root, "branch", "-f", "main-tip", self.a)
            self.assertEqual(next(events)["result"], "stale")
            r = next(events)
            self.assertEqual(r["result"], "interaction")
            self.assertEqual(r["landing_base"], main)
            self.assertEqual(r["tracked"], [main, *first["heads"]])
            with self.assertRaises(TimeoutError):
                next(events)

    def test_no_interaction_is_never_a_pass(self):
        for base, heads in [("base", [self.a]), (self.a, [self.a])]:
            self.history.passes["old"] = 1
            with patch("replay.check_tree") as check:
                r = batch(
                    self.root,
                    base,
                    heads,
                    self.command,
                    follow_base=True,
                    history=self.history,
                )
                check.assert_not_called()
            self.assertEqual(r["result"], "no-interaction-to-check")
            self.assertEqual(r["cases"], [])
            self.assertFalse(self.history.passes)
        with self.assertRaises(ValueError):
            batch(self.root, "base", [self.b], self.command)

    def test_move_during_survivor_check_withdraws_every_queued_launch(self):
        git(self.root, "branch", "main-tip", self.a)
        script = f"""import subprocess
subprocess.run(['git','-C',{str(self.root)!r},'branch','-f','main-tip','base'], check=True)
print('PASS')"""

        with patch("replay.check_tree", wraps=check_tree) as run:
            r = batch(
                self.root,
                "main-tip",
                [self.a, self.b],
                [sys.executable, "-c", script],
                follow_base=True,
                jobs=1,
            )
            self.assertEqual(run.call_count, 1)
        self.assertEqual(r["result"], "stale")
        self.assertFalse(r["current"])

    def test_follow_keeps_testing_the_combination_when_controls_match(self):
        git(self.root, "branch", "main-tip", "base")
        for policy in ("reuse", "audit"):
            history = ControlHistory(policy)
            for tip, expected in [("base", 4), (self.a, 1 if policy == "reuse" else 4)]:
                git(self.root, "branch", "-f", "main-tip", tip)
                r = batch(
                    self.root,
                    "main-tip",
                    [self.a, self.c],
                    self.command,
                    follow_base=True,
                    history=history,
                )
                self.assertEqual(r["result"], "pass")
                self.assertEqual(sum(len(c["runs"]) for c in r["cases"]), expected)
                self.assertEqual(len(r["cases"][-1]["runs"]), 1)
            self.assertEqual(r["controls"]["eligible"], 3)

    def test_follow_never_assumes_a_squash_is_an_ancestor(self):
        tree = git(self.root, "rev-parse", self.a + "^{tree}").stdout.strip()
        other = git(
            self.root,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "commit-tree",
            tree,
            "-p",
            "base",
            "-m",
            "squash",
        ).stdout.strip()
        report = batch(
            self.root, other, [self.a, self.b], self.command, follow_base=True
        )
        self.assertEqual(report["base"], other)
        self.assertEqual(
            report["heads"], [snapshot(self.root, h) for h in (self.a, self.b)]
        )
        self.assertEqual(report["result"], "inconclusive-controls")

    def test_follow_declines_a_criss_cross_without_a_unique_fork(self):
        a, b = [snapshot(self.root, h) for h in (self.a, self.b)]
        tree = git(self.root, "merge-tree", "--write-tree", a, b).stdout.strip()
        left = combined_commit(self.root, a, b, tree)
        right = combined_commit(self.root, b, a, tree)
        with self.assertRaisesRegex(ValueError, "unique fork"):
            batch(self.root, left, [right], self.command, follow_base=True)
