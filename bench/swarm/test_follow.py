import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from follow import WEEK, review  # noqa: E402


class Follow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git("init", "-q")
        self.a = self.repo / "a.rs"
        self.b = self.repo / "space name.cs"
        self.c = self.repo / "mode"
        self.a.write_text("old")
        self.b.write_text("old")
        self.c.write_text("old")
        self.parent = self.commit(-1)
        self.a.write_text("next")
        self.b.unlink()
        self.c.chmod(0o755)
        (self.repo / "added").write_text("new")
        self.landing = self.commit(0)
        self.tree = self.git("rev-parse", "HEAD^{tree}")

    def git(self, *args, offset=0):
        date = f"@{1700000000 + offset} +0000"
        return subprocess.check_output(
            [
                "git",
                "-C",
                self.repo,
                "-c",
                "user.name=test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "core.fileMode=true",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            env=dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date),
            text=True,
        ).strip()

    def commit(self, offset, message="step"):
        self.git("add", "-A")
        self.git("commit", "--allow-empty", "-qm", message, offset=offset)
        return self.git("rev-parse", "HEAD")

    def check(self, tip):
        return review(self.repo, self.landing, self.tree, tip)

    def test_collect_intervening_edits_and_first_full_return(self):
        self.a.write_text("second change")
        second = self.commit(1)
        self.a.write_text("old")
        self.b.write_text("old")
        partial = self.commit(2)
        r = self.check(partial)
        self.assertEqual(
            (r["status"], r["max_restored"], r["restoration"]), ("pending", 2, None)
        )
        self.c.chmod(0o644)
        (self.repo / "added").unlink()
        (self.repo / "unrelated").write_text("other")
        restored = self.commit(WEEK, "This reverts commit " + self.landing + ".")
        self.a.write_text("outside")
        r = self.check(self.commit(WEEK + 1))
        self.assertEqual(r["status"], "review")
        self.assertEqual(r["revert_footers"], [restored])
        self.assertEqual(r["touches"], [second, partial, restored])
        self.assertEqual(
            r["restoration"], dict(commit=restored, intervening=[second, partial])
        )
        self.assertEqual(r["max_restored"], 4)

    def test_wrong_identity_clock_and_side_branch(self):
        with self.assertRaises(ValueError):
            review(self.repo, self.landing, "wrong", self.landing)
        with self.assertRaises(ValueError):
            self.check(self.commit(-1))
        self.git("checkout", "--detach", self.parent)
        side = self.commit(10)
        self.git("merge", "--no-ff", "-qm", "integrate", self.landing, offset=11)
        with self.assertRaises(ValueError):
            self.check("HEAD")
        self.assertNotEqual(side, self.landing)

    def test_separate_restorations_do_not_add_up(self):
        self.a.write_text("old")
        self.commit(1)
        self.a.write_text("updated")
        self.b.write_text("old")
        self.c.chmod(0o644)
        (self.repo / "added").unlink()
        r = self.check(self.commit(WEEK))
        self.assertEqual(r["max_restored"], 3)
        self.assertIsNone(r["restoration"])
