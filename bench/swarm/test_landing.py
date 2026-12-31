import sys
import tempfile
import unittest
from pathlib import Path

from fixture import fixture, EDITS
from replay import batch, git

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from landing import audit  # noqa: E402


class AuditTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        fixture(self.root, "rust")
        self.heads = list(EDITS["rust"])
        self.ok = [sys.executable, "-c", "print('PASS')"]
        self.report = batch(self.root, "base", self.heads, self.ok)
        git(self.root, "checkout", "--detach", "base")
        for h in self.heads:
            git(self.root, "checkout", h, "--", h)
        self.commit()

    def commit(self):
        git(
            self.root,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "landing",
        )

    def test_exact_tree_requires_fresh_observation(self):
        self.assertEqual(
            audit(self.root, self.report, "HEAD", self.ok)["status"], "consistent"
        )
        fail = [sys.executable, "-c", "print('FAIL new');exit(1)"]
        self.assertEqual(
            audit(self.root, self.report, "HEAD", fail)["status"], "disagreement"
        )
        self.assertEqual(
            audit(self.root, self.report, "HEAD", [sys.executable, "-V"])["status"],
            "inconclusive",
        )

    def test_integration_edit_with_same_parent_invalidates_prediction(self):
        git(self.root, "checkout", "--detach", "base")
        git(self.root, "checkout", self.heads[0], "--", self.heads[0])
        self.commit()
        self.assertEqual(
            audit(self.root, self.report, "HEAD", ["must-never-run"])["status"],
            "changed",
        )

    def test_retracted_and_reordered_reports_are_excluded(self):
        for report in (
            dict(self.report, current=False),
            dict(self.report, heads=self.heads[::-1]),
        ):
            with self.assertRaises(ValueError):
                audit(self.root, report, "HEAD", self.ok)

    def test_audits_full_failure_even_after_shrinking(self):
        command = [
            sys.executable,
            "-c",
            """from pathlib import Path
if Path('caller.rs').read_text() and 'currency' in Path('api.rs').read_text():
    print('FAIL caller');exit(1)
print('PASS')""",
        ]
        report = batch(self.root, "base", self.heads, command)
        self.assertEqual(len(report["reproducing_heads"]), 2)
        self.assertEqual(
            audit(self.root, report, "HEAD", command)["status"], "consistent"
        )
        self.assertEqual(
            audit(self.root, report, "HEAD", self.ok)["status"], "disagreement"
        )
