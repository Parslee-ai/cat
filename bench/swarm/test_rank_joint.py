"""Detect conflicting combinations without scheduling a replacement build."""

from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fixture import branches

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import rank


class JointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        # A newline must survive Git's NUL-delimited conflict output.
        self.path = "shared\nname.rs"
        branches(self.repo, {"other.rs": "base"}, {"other.rs": "unrelated"})
        for tag in ("left", "right"):
            rank.git(self.repo, "checkout", "--detach", "base")
            (self.repo / self.path).write_text(tag)
            rank.git(self.repo, "add", ".")
            rank.git(
                self.repo,
                "-c",
                "user.name=Example",
                "-c",
                "user.email=trial@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                tag,
            )
            rank.git(self.repo, "tag", tag)
        self.base, *self.heads = rank.snapshots(
            self.repo, ["base", "left", "right", "other.rs"]
        )
        self.rows = [dict(pair=[0, 1]), dict(pair=[0, 2])]

    def check(self, limit=1):
        return rank.screen(
            self.repo, self.base, self.heads, self.rows, limit, joint=True
        )

    def test_budget_and_paths(self):
        normal = rank.screen(self.repo, self.base, self.heads, self.rows, 1)
        self.assertEqual(normal["candidates"], self.rows[:1])
        self.assertNotIn("joint_issues", normal)
        report = self.check()
        self.assertEqual(report["controls"], {0: "clean", 1: "clean"})
        self.assertEqual(report["candidates"], [])
        (issue,) = report["joint_issues"]
        self.assertEqual(issue["reason"], "conflict")
        self.assertEqual(
            issue["orders"],
            [dict(order=x, tree=None, conflicts=[self.path]) for x in [[0, 1], [1, 0]]],
        )
        (ready,) = self.check(2)["candidates"]
        self.assertEqual(ready["pair"], [0, 2])
        self.assertRegex(ready["joint_tree"], r"^[a-f0-9]{40,64}$")

    def test_failed_stream_discards_every_decision(self):
        expected = self.check(2)
        # Force a failure at shutdown after valid replies were consumed.
        original = rank.batch_controls

        @contextmanager
        def bad_exit(repo):
            with original(repo) as merge:
                yield merge
            raise rank.BatchUnavailable

        with patch.object(rank, "batch_controls", bad_exit):
            self.assertEqual(self.check(2), expected)

    def test_order_sensitive_result(self):
        @contextmanager
        def scripted(repo):
            trees = iter(["a" * 40, "b" * 40, "c" * 40, "d" * 40])
            yield lambda *args: next(trees)

        with patch.object(rank, "batch_controls", scripted), patch.object(
            rank, "combined_commit", return_value="e" * 40
        ):
            report = self.check()
        self.assertFalse(report["candidates"])
        self.assertEqual(report["joint_issues"][0]["reason"], "order-sensitive")

    def test_requires_screen(self):
        p = subprocess.run(
            [
                sys.executable,
                rank.__file__,
                "rust",
                "--base",
                "base",
                "--head",
                "left",
                "--head",
                "right",
                "--joint",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, 2)
        self.assertIn("--joint needs --screen", p.stderr)
