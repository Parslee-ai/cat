import itertools
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from assign import inspect  # noqa: E402
from delivery import audit, notices  # noqa: E402


class GroupLimits(unittest.TestCase):
    def setUp(self):
        self.base = "a" * 40
        self.header = {"limits": [["private-resource", 5], ["independent", 9]]}
        self.claims = [[[0, 2]], [[1, 3], [0, 2]], [[0, 2]], [[0, 0], [1, 6]]]
        self.plan = [self.base, self.header, *self.claims]
        self.args = ["task", ["a", "b", "c", "d"], self.plan, self.base]

    def test_every_pair_fits_and_group_does_not(self):
        for pair in itertools.combinations(self.claims, 2):
            self.assertEqual(
                inspect([self.base, self.header, *pair], self.base)["result"],
                "within-budget",
            )
        result = inspect(self.plan, self.base)
        self.assertEqual(result["result"], "over-budget")
        self.assertEqual(
            result["overages"],
            [dict(resource=0, excess=1, contributors=[[0, 0], [1, 1], [2, 0]])],
        )
        self.assertNotIn("private-resource", json.dumps(result))
        revised = self.plan[:4] + [[[0, 1]], self.claims[3]]
        ok = inspect(revised, self.base, self.plan)
        self.assertEqual(ok["result"], "within-budget")
        self.assertEqual(ok["previous"], result["plan"])
        self.assertEqual(notices("fixed", self.args[1], revised, self.base), {})

    def test_no_silent_coverage_or_limit_changes(self):
        for bad in (
            self.plan[:-1],
            self.plan[:3] + [[[0, 2]]] + self.plan[4:],
            [
                self.base,
                {"limits": [["private-resource", 6], ["independent", 9]]},
                *self.claims,
            ],
        ):
            with self.assertRaises(ValueError):
                inspect(bad, self.base, self.plan)

    def test_invalid_reservations(self):
        for rows in (
            [],
            [[0]],
            [[0, True]],
            [[1, 1.5]],
            [[1, -1]],
            [[True, 1]],
            [[2, 0]],
            [[0, 1], [0, 2]],
        ):
            with self.assertRaises(ValueError):
                inspect(self.plan[:-1] + [rows], self.base)
        for limits in (None, [], [["x", -1]], [["x", True]], [["x", 1], ["x", 2]]):
            with self.assertRaises(ValueError):
                inspect([self.base, {"limits": limits}, *self.claims], self.base)

    def test_notices_use_first_affected_submission(self):
        messages = notices(*self.args)
        self.assertEqual(
            list(messages.values()),
            [
                dict(recipient=i, members=[0, 1, 2], selections=[pos])
                for i, pos in enumerate([0, 1, 0])
            ],
        )
        a, b, c = messages
        records = [
            [0, "submit", 3, None],
            [1, "send", 0, a],
            [1, "send", 1, b],
            [1, "send", 2, c],
            [2, "ack", 0, a],
            [3, "submit", 2, None],
            [3, "ack", 1, b],
            [4, "submit", 0, None],
            [5, "submit", 1, None],
        ]
        self.assertEqual(
            audit(*self.args, records), {a: "early", b: "late", c: "unconfirmed"}
        )
        self.assertEqual(set(audit(*self.args, records[:-1]).values()), {"incomplete"})
        self.claims[1][1][1] = 3
        with self.assertRaises(ValueError):
            audit(*self.args, records)

    def test_separate_overages_keep_separate_members(self):
        self.claims[1][0][1] = 5
        rows = list(notices(*self.args).values())
        self.assertEqual(len(rows), 5)
        self.assertEqual(
            rows[-2:],
            [
                dict(recipient=1, members=[1, 3], selections=[0]),
                dict(recipient=3, members=[1, 3], selections=[1]),
            ],
        )
