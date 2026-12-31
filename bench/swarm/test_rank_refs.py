"""Compare the batched ranking inputs with Git's per-ref and per-head answers."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from replay import git, snapshot

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import rank


class RankRefTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "test")
        self.tree = git(self.repo, "write-tree").stdout.strip()
        self.root = self.commit("root")
        self.a = self.commit("a", self.root)
        self.b = self.commit("b", self.root)

    def commit(self, name, *parents):
        args = [arg for parent in parents for arg in ("-p", parent)]
        return git(
            self.repo, "commit-tree", self.tree, *args, "-m", name
        ).stdout.strip()

    def test_peel_and_refresh_refs_without_per_ref_processes(self):
        git(self.repo, "tag", "-a", "release", "-m", "tag", self.a)
        refs = ["release", "topic", "release~1", self.b[:12]]
        for tip in (self.b, self.a):
            git(self.repo, "update-ref", "refs/heads/topic", tip)
            expected = [snapshot(self.repo, ref) for ref in refs]
            with patch.object(
                rank, "snapshot", side_effect=AssertionError("slow path")
            ):
                self.assertEqual(rank.snapshots(self.repo, refs), expected)
        for invalid in ("missing", "topic\nrelease", self.tree):
            with self.assertRaises(subprocess.CalledProcessError):
                rank.snapshots(self.repo, ["release", invalid])

    def test_distinct_forks_stacks_and_merges_in_one_walk(self):
        base = self.commit("main", self.a)
        branch = self.commit("branch", self.a)
        sibling = self.commit("sibling", self.a)
        merged = self.commit("merged", branch, sibling)
        heads = [merged, self.b, branch, self.commit("latest", base)]
        expected = [
            (git(self.repo, "merge-base", "--all", base, h).stdout.strip(), h)
            for h in heads
        ]
        with patch.object(rank, "git", wraps=git) as calls:
            self.assertEqual(rank.fork_pairs(self.repo, base, heads), expected)
            self.assertEqual(calls.call_count, 1)
        self.assertEqual(rank.fork_pairs(self.repo, base, heads, limit=1), expected)

    def test_multiple_entries_can_have_one_best_base_or_two(self):
        first = self.commit("first", self.a, self.b)
        second = self.commit("second", self.b, self.a)
        self.assertEqual(rank.fork_pairs(self.repo, self.a, [first]), [(self.a, first)])
        self.assertEqual(
            len(
                git(self.repo, "merge-base", "--all", first, second).stdout.splitlines()
            ),
            2,
        )
        for invalid in (second, self.a, self.commit("unrelated")):
            with self.assertRaisesRegex(ValueError, "one fork point"):
                rank.fork_pairs(self.repo, first, [invalid])

    def test_screen_walk_matches_per_head_git_across_merge_and_gap(self):
        gap = self.commit("gap", self.a)
        merge = self.commit("merge", gap, self.b)
        heads = [self.b, merge, self.a, self.commit("child", merge)]
        expected = {
            i: set(
                git(self.repo, "rev-list", head, "--not", self.root).stdout.splitlines()
            ).intersection(heads)
            for i, head in enumerate(heads)
        }
        with patch.object(rank, "git", wraps=git) as calls:
            self.assertEqual(rank.head_ancestors(self.repo, self.root, heads), expected)
            self.assertEqual(calls.call_count, 1)
        rows = [dict(pair=pair) for pair in ([0, 3], [1, 2], [0, 2])]
        actual = rank.screen(self.repo, self.root, heads, rows, 1)
        self.assertEqual(actual["stacked"], [[0, 3], [1, 2]])
        self.assertEqual(actual["candidates"], rows[-1:])
        with patch.object(rank, "branch_history", return_value=None):
            self.assertEqual(rank.screen(self.repo, self.root, heads, rows, 1), actual)
