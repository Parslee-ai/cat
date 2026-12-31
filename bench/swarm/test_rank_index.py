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
        expected = index.collect(self.repo, self.pairs, "rust", False)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [
                pool.submit(index.collect, self.repo, self.pairs, "rust")
                for _ in range(3)
            ]
            for future in futures:
                self.assertEqual(future.result(), expected)
        with patch.object(
            index, "missing_tokens", side_effect=AssertionError("reparsed")
        ):
            self.checked(self.repo, self.pairs)

    def test_pathspec_override_cannot_poison_index(self):
        with patch.dict(os.environ, GIT_LITERAL_PATHSPECS="1"):
            self.assertEqual(
                index.collect(self.repo, self.pairs, "rust"), [(set(), set())]
            )
        self.checked(self.repo, self.pairs)
