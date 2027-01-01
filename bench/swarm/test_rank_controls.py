"""Screen only demanded heads and never rely on partial merge-tree output."""

from contextlib import contextmanager
import itertools
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from fixture import fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import rank


class ControlTests(unittest.TestCase):
    def test_stream_status_and_paths(self):
        for record, expected in [
            (b"1\0" + b"a" * 40 + b"\0\0", "a" * 40),
            (b"0\0" + b"b" * 64 + b"\0a\nb\0\xff\0\0", None),
            (b"1\0not-a-tree\0\0", rank.BatchUnavailable),
            (b"2\0" + b"a" * 40 + b"\0\0", rank.BatchUnavailable),
            (b"1\0" + b"a" * 40 + b"\0", rank.BatchUnavailable),
        ]:
            reader, writer = os.pipe()
            with os.fdopen(reader, "rb") as stream:
                with os.fdopen(writer, "wb") as send:
                    send.write(record)
                if expected is rank.BatchUnavailable:
                    with self.assertRaises(rank.BatchUnavailable):
                        rank.read_control(stream)
                else:
                    self.assertEqual(rank.read_control(stream), expected)

    def test_git_exits_before_first_request(self):
        popen = subprocess.Popen

        def unsupported(cmd, **kwargs):
            proc = popen([sys.executable, "-c", "raise SystemExit(129)"], **kwargs)
            proc.wait()
            return proc

        with patch.object(rank.subprocess, "Popen", unsupported):
            with self.assertRaises(rank.BatchUnavailable):
                with rank.batch_controls(".") as check:
                    check("a" * 40, "b" * 40)

    def test_failure_after_last_reply_discards_every_decision(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            fixture(repo, "rust")
            base, *heads = rank.snapshots(
                repo, ["base", "api.rs", "caller.rs", "other.rs"]
            )
            rows = [dict(pair=[0, 1]), dict(pair=[1, 2])]
            seen = []

            @contextmanager
            def broken(repo):
                def check(left, head):
                    seen.append(head)
                    return "a" * 40 if head != heads[0] else None

                yield check
                raise rank.BatchUnavailable

            with patch.object(rank, "batch_controls", broken):
                report = rank.screen(repo, base, heads, rows, 1)
            self.assertEqual(seen, heads)
            self.assertEqual(report["candidates"], rows[:1])
            self.assertEqual(report["controls"], {0: "clean", 1: "clean"})

    def test_one_stream_stops_when_budget_is_filled(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            fixture(repo, "rust")
            base, *heads = rank.snapshots(
                repo, ["base", "api.rs", "caller.rs", "other.rs"]
            )
            rows = [dict(pair=[0, 1]), dict(pair=[0, 2])]
            with patch.object(rank, "read_control", wraps=rank.read_control) as reads:
                report = rank.screen(repo, base, heads, rows, 1)
            self.assertEqual(report["candidates"], rows[:1])
            self.assertEqual(reads.call_count, 2)

    def test_distinct_nonempty_controls_need_no_synthetic_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            fixture(repo, "rust")
            base, *heads = rank.snapshots(repo, ["base", "api.rs", "caller.rs"])
            rows = [dict(pair=[0, 1])]
            with patch.object(
                rank, "combined_commit", side_effect=AssertionError("unneeded commit")
            ):
                report = rank.screen(repo, base, heads, rows, 1, True)
            self.assertEqual(report["candidates"], rows)
            self.assertEqual(report["repeated_controls"], [])

    def test_retry_after_reverse_merge_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            fixture(repo, "rust")
            base, first, second = rank.snapshots(repo, ["base", "api.rs", "caller.rs"])
            tree = rank.git(repo, "rev-parse", base + "^{tree}").stdout.strip()
            empty = rank.git(
                repo,
                "-c",
                "user.name=test",
                "-c",
                "user.email=test@example.invalid",
                "commit-tree",
                tree,
                "-p",
                base,
                "-m",
                "empty",
            ).stdout.strip()
            heads = [empty, first, second]
            rows = [dict(pair=p) for p in ([0, 1], [0, 2], [1, 2])]
            original = rank.read_control
            calls = 0

            def interrupt(stream):
                nonlocal calls
                calls += 1
                if calls == 4:
                    raise rank.BatchUnavailable
                return original(stream)

            with patch.object(
                rank, "combined_commit", wraps=rank.combined_commit
            ) as commits:
                expected = rank.screen(repo, base, heads, rows, 1, True)
                self.assertEqual(commits.call_count, 3)
            self.assertEqual(expected["candidates"], rows[-1:])
            self.assertEqual(
                [r["pair"] for r in expected["repeated_controls"]], [[0, 1], [0, 2]]
            )
            with patch.object(rank, "read_control", side_effect=interrupt):
                self.assertEqual(
                    rank.screen(repo, base, heads, rows, 1, True), expected
                )
            self.assertEqual(calls, 4)

    def test_full_scan_preserves_order_and_retries_late_worker_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder)
            fixture(repo, "rust")
            base, *heads = rank.snapshots(repo, ["base", "api.rs", "caller.rs"])
            tree = rank.git(repo, "rev-parse", base + "^{tree}").stdout.strip()
            for i in range(5):
                heads.append(
                    rank.git(
                        repo,
                        "-c",
                        "user.name=test",
                        "-c",
                        "user.email=test@example.invalid",
                        "commit-tree",
                        tree,
                        "-p",
                        base,
                        "-m",
                        f"empty {i}",
                    ).stdout.strip()
                )
            rows = [
                dict(pair=list(pair))
                for pair in itertools.combinations(range(len(heads)), 2)
            ]
            rows.reverse()
            with patch.object(
                rank, "repeat_workers", side_effect=AssertionError("speculation")
            ):
                partial = rank.screen(
                    repo, base, heads, [rows[0], rows[-1], rows[1]], 1, True
                )
            self.assertEqual(partial["candidates"], rows[-1:])
            self.assertEqual(len(partial["repeated_controls"]), 1)
            self.assertEqual(set(partial["controls"]), {0, 1, 5, 6})

            expected = rank._screen(repo, base, heads, rows, len(rows), True, False)
            self.assertEqual(expected["candidates"], rows[-1:])
            self.assertEqual(len(expected["repeated_controls"]), len(rows) - 1)
            with patch.object(
                rank, "combined_commit", wraps=rank.combined_commit
            ) as commits:
                actual = rank.screen(repo, base, heads, rows, len(rows), True)
            self.assertEqual(actual, expected)
            self.assertEqual(commits.call_count, len(heads))

            # Each stream must close successfully before any result is returned.
            original = rank.batch_controls
            opened = set()

            @contextmanager
            def late_failure(repo):
                worker = threading.current_thread() is not threading.main_thread()
                if worker:
                    opened.add(threading.get_ident())
                with original(repo) as merge:
                    yield merge
                if worker:
                    raise rank.BatchUnavailable

            with (
                patch.object(rank, "batch_controls", late_failure),
                patch.object(rank, "_screen", wraps=rank._screen) as attempts,
            ):
                self.assertEqual(
                    rank.screen(repo, base, heads, rows, len(rows), True), expected
                )
                self.assertEqual(attempts.call_count, 2)
                self.assertGreater(len(opened), 0)
                self.assertLessEqual(len(opened), rank.REPEAT_WORKERS)
