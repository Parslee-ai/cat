import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixture import fixture
from replay import git

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import examples  # noqa: E402


class Examples(unittest.TestCase):
    def test_exact_scope_and_types(self):
        a = [["v1", 1, 0]]
        for scope, value in [("v2", 1), ("v1", True), ("v1", "1")]:
            self.assertEqual(
                examples.compare([a, [[scope, value, 1]]])["result"], "disjoint"
            )
        b = [["v1", 1, False]]
        self.assertEqual(
            examples.compare([a, b, a]),
            dict(
                result="disagreement",
                comparisons=3,
                conflicts=[[[0, 0], [1, 0]], [[1, 0], [2, 0]]],
            ),
        )

    def test_uncertain(self):
        row = ["price", "Rush", 750]
        for bad in (
            [],
            {},
            [row, row],
            [["", 1, 2]],
            [["v1", 1, 2.1]],
            [["v1", {}, 0]],
            [row[:-1]],
        ):
            with self.assertRaises(ValueError):
                examples.compare([[row], bad])

    def test_staged_claims_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            a.mkdir()
            fixture(a, "csharp")
            git(a, "checkout", "--detach", "base")
            git(a, "worktree", "add", "--detach", str(b), "base")
            drafts = [(a, "aliases.json"), (b, "unknown.json")]
            for (root, name), amount in zip(drafts, [750, 0]):
                (root / name).write_text(json.dumps([["fee", "Rush", amount]]))
                git(root, "add", name)
            (b / "unknown.json").write_text((a / "aliases.json").read_text())
            report = examples.inspect(drafts)
            self.assertEqual(report["conflicts"], [[[0, 0], [1, 0]]])
            self.assertNotIn("Rush", json.dumps(report))
            self.assertEqual(
                report["trees"],
                [git(root, "write-tree").stdout.strip() for root in (a, b)],
            )
            compare = examples.compare

            def edit(rows):
                git(b, "add", "unknown.json")
                return compare(rows)

            with patch("examples.compare", side_effect=edit):
                self.assertEqual(examples.inspect(drafts), dict(result="stale"))
            self.assertEqual(examples.inspect(drafts)["result"], "overlap")
            with self.assertRaises(ValueError):
                examples.inspect([drafts[0], drafts[0]])


class Assignments(unittest.TestCase):
    def setUp(self):
        import assign

        self.inspect = assign.inspect
        self.base = "a" * 40
        self.rows = [["cost", "Rush", 750], ["cost", "Normal", 0]]
        self.plan = [self.base, self.rows, [[0, 0]], [[1], [0]], [[1]]]

    def test_prior_expectation_and_explicit_revision(self):
        report = self.inspect(self.plan, self.base)
        self.assertEqual(report["conflicts"], [[[0, 0], [1, 1]]])
        self.assertEqual(report["comparisons"], 2)
        self.assertNotIn("Rush", json.dumps(report))
        revised = self.plan[:3] + [[[1], [0, 0]], [[1]]]
        new = self.inspect(revised, self.base, self.plan)
        self.assertEqual(new["result"], "overlap")
        self.assertEqual(new["previous"], report["plan"])
        self.assertNotEqual(new["plan"], report["plan"])
        self.assertEqual(
            self.inspect(self.plan[:3] + [[[1]]], self.base)["result"], "disjoint"
        )

    def test_bad_reference_or_changed_scope(self):
        for bad in ([], [[True]], [[-1]], [[2]], [[0], [0]], [[1, []]], [[1, 2, 3]]):
            with self.assertRaises(ValueError):
                self.inspect(self.plan[:3] + [bad], self.base)
        for bad in (
            self.plan[:-1],
            self.plan[:3] + [[[0], [1]], [[1]]],
            self.plan[:3] + [[[1]], [[1]]],
            [self.base, [self.rows[0], ["cost", "Normal", False]], *self.plan[2:]],
        ):
            with self.assertRaises(ValueError):
                self.inspect(bad, self.base, self.plan)
        with self.assertRaises(ValueError):
            self.inspect(self.plan, "b" * 40)


class Delivery(unittest.TestCase):
    def setUp(self):
        import delivery

        self.delivery = delivery
        self.base = "a" * 40
        self.plan = [
            self.base,
            [["fee", "Rush", 750], ["fee", "Express", 0], ["other", 1, 2]],
            [[0, 0], [1, 500]],
            [[2], [1], [0]],
            [[2]],
        ]
        self.args = ("round1", ["one", "two", "three"], self.plan, self.base)
        self.messages = delivery.notices(*self.args)
        self.a, self.b = self.messages

    def test_only_affected_selections_and_recipients(self):
        self.assertEqual(
            list(self.messages.values()),
            [
                dict(recipient=0, peer=1, selections=[0, 1]),
                dict(recipient=1, peer=0, selections=[1, 2]),
            ],
        )
        for word in ("Rush", "fee", "one", "round1"):
            self.assertNotIn(word, json.dumps(self.messages))

    def test_deadline_is_first_affected_submit(self):
        records = [
            [1, "submit", 2, None],
            [2, "send", 0, self.a],
            [2, "send", 1, self.b],
            [3, "ack", 0, self.a],
            [4, "submit", 1, None],
            [4, "ack", 1, self.b],
            [5, "submit", 0, None],
            [6, "submit", 1, None],
            [7, "ack", 0, self.a],
        ]
        self.assertEqual(
            self.delivery.audit(*self.args, records), {self.a: "early", self.b: "late"}
        )
        self.assertEqual(
            self.delivery.audit(*self.args, records[:6])[self.a], "incomplete"
        )
        del records[5]
        self.assertEqual(
            self.delivery.audit(*self.args, records)[self.b], "unconfirmed"
        )

    def test_wrong_dispatch_or_sequence(self):
        send = [2, "send", 0, self.a]
        for events in (
            [[2, "ack", 0, self.a]],
            [send, [1, "ack", 0, self.a]],
            [send, [3, "ack", 1, self.a]],
            [send, [3, "submit", False, None]],
            [send, send],
        ):
            with self.assertRaises(ValueError):
                self.delivery.audit(*self.args, events)
        for task, roster in (
            ("round2", self.args[1]),
            ("round1", ["two", "one", "three"]),
            ("round1", ["one", "one", "three"]),
        ):
            with self.assertRaises(ValueError):
                self.delivery.audit(task, roster, self.plan, self.base, [send])
        self.plan[2][0][1] = 500
        with self.assertRaises(ValueError):
            self.delivery.audit(*self.args, [send])

    def test_dispatch_from_current_checkout(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            fixture(repo, "rust")
            self.plan[0] = git(repo, "rev-parse", "HEAD").stdout.strip()
            path = repo / "plan.json"
            path.write_text(json.dumps(self.plan))
            command = [
                sys.executable, self.delivery.__file__, "--repo", tmp,
                "--task", "round1", "--participant", "one",
                "--participant", "two", "--participant", "three", str(path),
            ]

            def run(code):
                p = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(p.returncode, code, p.stderr)
                return list(map(json.loads, p.stdout.splitlines()))

            rows = run(1)
            self.assertEqual([r["to"] for r in rows], ["one", "two"])
            self.assertNotIn("Rush", json.dumps(rows))
            self.assertNotIn("two", json.dumps(rows[0]))
            with patch.object(
                Path, "read_bytes", side_effect=[path.read_bytes(), b"[]"]
            ):
                with self.assertRaises(ValueError):
                    self.delivery.dispatch("round1", self.args[1], path, repo)
            self.plan[2] = [[0], [1]]
            path.write_text(json.dumps(self.plan))
            self.assertEqual(run(0), [])
            git(repo, "checkout", "--detach", "base")
            self.assertEqual(run(2), [])
