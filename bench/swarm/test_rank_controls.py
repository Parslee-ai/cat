"""Screen only demanded heads and never rely on partial merge-tree output."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fixture import fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import rank


class ControlTests(unittest.TestCase):
    def test_stream_status_and_paths(self):
        for record, clean in [
            (b"1\0" + b"a" * 40 + b"\0\0", True),
            (b"0\0" + b"b" * 64 + b"\0a\nb\0\xff\0\0", False),
            (b"1\0not-a-tree\0\0", None),
            (b"2\0" + b"a" * 40 + b"\0\0", None),
            (b"1\0" + b"a" * 40 + b"\0", None),
        ]:
            reader, writer = os.pipe()
            with os.fdopen(reader, "rb") as stream:
                with os.fdopen(writer, "wb") as send:
                    send.write(record)
                if clean is None:
                    with self.assertRaises(rank.BatchUnavailable):
                        rank.read_control(stream)
                else:
                    self.assertIs(rank.read_control(stream), clean)

    def test_git_exits_before_first_request(self):
        popen = subprocess.Popen

        def unsupported(cmd, **kwargs):
            proc = popen([sys.executable, "-c", "raise SystemExit(129)"], **kwargs)
            proc.wait()
            return proc

        with patch.object(rank.subprocess, "Popen", unsupported):
            with self.assertRaises(rank.BatchUnavailable):
                with rank.batch_controls(".", "a" * 40) as check:
                    check("b" * 40)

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
            def broken(repo, base):
                def check(head):
                    seen.append(head)
                    return head != heads[0]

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
