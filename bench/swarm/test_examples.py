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
