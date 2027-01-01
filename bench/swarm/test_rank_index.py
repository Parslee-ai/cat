from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fixture import fixture
from replay import git, snapshot
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import rank_index as index


class IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.store = self.root / "store"
        env = patch.dict(
            os.environ,
            CAT_STORE=str(self.store),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
        )
        env.start()
        self.addCleanup(env.stop)
        fixture(self.repo, "rust")
        self.base = snapshot(self.repo, "base")
        self.head = snapshot(self.repo, "api.rs")
        self.pairs = [(self.base, self.head)]

    def checked(self, repo, pairs, language="rust"):
        expected = index.collect(repo, pairs, language, False)
        with patch.object(
            index, "direct", side_effect=AssertionError("unexpected fallback")
        ):
            self.assertEqual(index.collect(repo, pairs, language), expected)

    def test_worktrees_share_and_other_repos_do_not(self):
        other = self.root / "other"
        git(self.repo, "worktree", "add", "--detach", str(other), self.head)
        self.checked(self.repo, self.pairs)
        with patch.object(
            index, "missing_tokens", side_effect=AssertionError("reparsed")
        ):
            self.checked(other, self.pairs)
            self.checked(other, self.pairs, "csharp")
        separate = self.root / "clone"
        git(self.repo, "clone", "-q", str(self.repo), str(separate))
        self.assertNotEqual(index.location(separate), index.location(other))

    def test_new_head_only_reads_changed_blob_pairs(self):
        self.checked(self.repo, self.pairs)
        git(self.repo, "checkout", "--detach", self.head)
        name = "more [1].rs"
        (self.repo / name).write_text("fn additional() {}")
        (self.repo / "other.rs").unlink()
        (self.repo / "test.cs").write_text("class Additional {}")
        git(self.repo, "add", "-A")
        git(
            self.repo,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "extend",
        )
        new = snapshot(self.repo, "HEAD")
        pairs = [(self.base, new)]
        with patch.object(
            index, "missing_tokens", wraps=index.missing_tokens
        ) as misses:
            self.checked(self.repo, pairs)
            self.assertEqual(set(misses.call_args.args[-1]), {name, "other.rs"})
        self.checked(self.repo, pairs, "csharp")
        self.checked(self.repo, [(new, self.base)])

    def test_bad_row_rebuilt_and_unreadable_database_bypassed(self):
        self.checked(self.repo, self.pairs)
        path = index.location(self.repo)
        db = sqlite3.connect(path)
        with db:
            db.execute("UPDATE entries SET data=?", (b"[]",))
        db.close()
        self.checked(self.repo, self.pairs)
        path.write_bytes(b"broken database" * 100)
        self.assertEqual(
            index.collect(self.repo, self.pairs, "rust"),
            index.collect(self.repo, self.pairs, "rust", False),
        )

    def test_attribute_change_after_warmup(self):
        self.checked(self.repo, self.pairs)
        (self.repo / ".gitattributes").write_text("*.rs -diff\n")
        self.assertEqual(
            index.collect(self.repo, self.pairs, "rust"), [({"api.rs"}, set())]
        )

    def test_concurrent_cold_requests(self):
        pairs = self.pairs + [(self.base, snapshot(self.repo, "caller.rs"))]
        expected = index.collect(self.repo, pairs, "rust", False)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [
                pool.submit(index.collect, self.repo, pairs, "rust") for _ in range(3)
            ]
            for future in futures:
                self.assertEqual(future.result(), expected)
        with patch.object(
            index, "missing_tokens", side_effect=AssertionError("reparsed")
        ):
            self.checked(self.repo, pairs)

    def test_pathspec_override_cannot_poison_index(self):
        with patch.dict(os.environ, GIT_LITERAL_PATHSPECS="1"):
            self.assertEqual(
                index.collect(self.repo, self.pairs, "rust"), [(set(), set())]
            )
        self.checked(self.repo, self.pairs)

    def test_batch_uses_explicit_forks_and_keeps_empty_changes_in_order(self):
        # A merge with two parents must be compared to the supplied fork.
        caller = snapshot(self.repo, "caller.rs")
        tree = git(self.repo, "rev-parse", self.head + "^{tree}").stdout.strip()
        merge = git(
            self.repo,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "commit-tree",
            tree,
            "-p",
            self.head,
            "-p",
            caller,
            "-m",
            "merge",
        ).stdout.strip()
        pairs = [
            (self.base, merge),
            (self.head, merge),
            (caller, merge),
            (self.head, self.base),
            (self.base, caller),
        ]
        with (
            patch.object(
                index, "manifest", side_effect=AssertionError("individual manifest")
            ),
            patch.object(
                index, "missing_tokens", side_effect=AssertionError("individual diff")
            ),
        ):
            self.checked(self.repo, pairs)
        with (
            patch.object(
                index, "cold_changes", side_effect=AssertionError("cold again")
            ),
            patch.object(
                index, "missing_tokens", side_effect=AssertionError("missed cache")
            ),
        ):
            self.checked(self.repo, pairs[::-1])

    def test_csharp_batch_and_unusual_paths(self):
        git(self.repo, "checkout", "--detach", self.base)
        name = "CAT: space [one].cs"
        (self.repo / name).write_text("class BatchToken {}")
        git(self.repo, "add", "--", name)
        git(
            self.repo,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "csharp",
        )
        head = snapshot(self.repo, "HEAD")
        self.checked(
            self.repo,
            [(self.base, self.head), (self.base, head), (head, self.base)],
            "csharp",
        )

    def test_truncated_batch_retries_without_publishing(self):
        pairs = self.pairs + [(self.base, snapshot(self.repo, "caller.rs"))]
        expected = index.collect(self.repo, pairs, "rust", False)
        original = index.subprocess.run

        def truncated(cmd, **kwargs):
            result = original(cmd, **kwargs)
            if "diff-tree" in cmd:
                result.stdout = result.stdout.rsplit("\0\0CAT:", 1)[0]
            return result

        with patch.object(index.subprocess, "run", side_effect=truncated):
            self.assertEqual(index.collect(self.repo, pairs, "rust"), expected)
        db = sqlite3.connect(index.location(self.repo))
        try:
            self.assertEqual(
                db.execute("select count(*) from entries").fetchone(), (0,)
            )
        finally:
            db.close()
        self.checked(self.repo, pairs)

    def test_subdirectory_does_not_seed_root_index(self):
        sub = self.repo / "nested"
        sub.mkdir()
        pairs = self.pairs + [(self.head, self.base)]
        self.assertEqual(
            index.collect(sub, pairs, "rust"), [(set(), set()), (set(), set())]
        )
        self.checked(self.repo, pairs)
