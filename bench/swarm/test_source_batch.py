from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from source_batch import source_batch  # noqa: E402


class SourceBatchTests(unittest.TestCase):
    def test_concurrent_callers_share_one_slot_and_completed_result(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def read(path, data, context):
            calls.append(path)
            if path == "large.cs":
                started.set()
                self.assertTrue(release.wait(10))
            return data

        with source_batch(read, jobs=2) as submit:
            try:
                with ThreadPoolExecutor(8) as pool:
                    replies = list(
                        pool.map(lambda _: submit("large.cs", b"A", b""), range(8))
                    )
                self.assertTrue(started.wait(5))
                # A second file must finish while every duplicate still waits.
                self.assertEqual(submit("small.cs", b"B", b"")(timeout=5), b"B")
            finally:
                release.set()
            self.assertEqual([reply() for reply in replies], [b"A"] * 8)
            self.assertEqual(submit("large.cs", b"A", b"")(), b"A")
            self.assertCountEqual(calls, ["large.cs", "small.cs"])
        with self.assertRaises(RuntimeError):
            submit("large.cs", b"A", b"")
        with source_batch(read, jobs=1) as submit:
            self.assertEqual(submit("large.cs", b"A", b"")(), b"A")
        self.assertEqual(calls.count("large.cs"), 2)

    def test_partial_class_depends_on_sibling_declarations(self):
        def runnable(path, data, context):
            return b"excluded" if b"Integration" in context else b"required"

        with source_batch(runnable, jobs=1) as submit:
            inputs = ("Test.cs", b"partial class Tests {}")
            plain = submit(*inputs, b"")
            other = submit(*inputs, b"Integration")
            self.assertEqual((plain(), other()), (b"required", b"excluded"))

    def test_read_the_supplied_snapshot_and_keep_rust_errors(self):
        calls = []

        def parse(path, data, edition):
            calls.append(path)
            with tempfile.TemporaryDirectory() as folder:
                subprocess.run(
                    [
                        "rustc",
                        "-",
                        "--crate-type=lib",
                        "--emit=metadata",
                        "--edition",
                        edition.decode(),
                        "-o",
                        "check.rmeta",
                    ],
                    input=data,
                    cwd=folder,
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
            return path.encode()

        with source_batch(parse, jobs=1) as submit:
            good = b"pub fn try_it() {}"
            bad = good.replace(b"try_it", b"try   ")
            a = submit("lib.rs", good, b"2021")
            b = submit("lib.rs", bad, b"2021")
            c = submit("lib.rs", bad, b"2021")
            self.assertEqual(a(), b"lib.rs")
            for reply in [b, c]:
                with self.assertRaises(subprocess.CalledProcessError) as failed:
                    reply()
                self.assertIn(b"try", failed.exception.stderr)
            self.assertEqual(submit("lib.rs", bad, b"2015")(), b"lib.rs")
            self.assertEqual(submit("other.rs", good, b"2021")(), b"other.rs")
        self.assertEqual(calls, ["lib.rs"] * 3 + ["other.rs"])

    def test_reject_mutable_inputs_and_results(self):
        with source_batch(lambda *_: bytearray(), jobs=1) as submit:
            for args in [("a", bytearray(), b""), ("a", b"", []), ("", b"", b"")]:
                with self.assertRaises((ValueError, TypeError)):
                    submit(*args)
            with self.assertRaises(TypeError):
                submit("a", b"", b"")()
