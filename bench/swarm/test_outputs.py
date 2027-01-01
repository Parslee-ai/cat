"""Bound physical compiler invocations across linked checkouts."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

from fixture import compiler
from replay import git


@unittest.skipUnless(os.environ.get("CAT_TEST_BINARY"), "requires a built cat-tool")
class CompilerWork(unittest.TestCase):
    def test_rust(self):
        self.exercise("rust", "lib.rs", "pub const N: u32 = %s;", "out/result.rmeta")

    def test_csharp(self):
        self.exercise(
            "csharp",
            "Api.cs",
            "public class Api { public const uint N = %s; }",
            "out/result.dll",
        )

    def exercise(self, language, source, template, output):
        tool = Path(os.environ["CAT_TEST_BINARY"]).resolve(strict=True)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        a, b, log = root / "a", root / "b", root / "calls"
        a.mkdir()
        git(a, "init", "-q")
        (a / source).write_text(template % 0)
        git(a, "add", source)
        git(
            a,
            "-c",
            "user.name=test",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "initial",
        )
        git(a, "worktree", "add", "-q", "--detach", str(b), "HEAD")

        # Both worktrees must produce identical bytes even on a fresh compile.
        cmd, _ = compiler(language)
        if language == "rust":
            build = shlex.join(cmd + ["-o", output]) + ' --remap-path-prefix="$PWD=."'
        else:
            flags = [arg for arg in cmd if not arg.endswith(".cs")]
            build = shlex.join(flags + ["-deterministic", "-out:" + output, source])
            build += ' -pathmap:"$PWD=."'
        script = 'mkdir -p out && echo compile >> "$LOG" && ' + build

        def request(tree, value, decision, count, shadow=False):
            (tree / source).write_text(template % value)
            artifact = tree / output
            artifact.unlink(missing_ok=True)
            result = subprocess.run(
                [
                    tool,
                    "run",
                    "test",
                    "--in",
                    source,
                    "--out",
                    "out",
                    *(["--shadow"] if shadow else []),
                    "--",
                    "sh",
                    "-c",
                    script,
                ],
                cwd=tree,
                env=dict(os.environ, CAT_STORE=str(root / "store"), LOG=str(log)),
                capture_output=True,
                text=True,
                timeout=60,
            )
            report = result.stdout + result.stderr
            self.assertEqual(result.returncode == 0, value != "UNDEFINED", report)
            self.assertEqual(len(log.read_text().splitlines()), count, report)
            (events,) = (root / "store").rglob("events.jsonl")
            event = json.loads(events.read_text().splitlines()[-1])
            self.assertEqual(event["decision"], decision, event)
            self.assertFalse(event["unknown"], event)
            if shadow:
                self.assertIs(event["agreed"], True, event)
            if value == "UNDEFINED":
                self.assertIn("UNDEFINED", report)
                self.assertFalse(artifact.exists())
                return
            return hashlib.sha256(artifact.read_bytes()).digest()

        hashes = [request(a, i, "ran", i + 1) for i in range(5)]
        self.assertEqual(len(set(hashes)), 5)
        self.assertEqual(request(b, 0, "ran", 6, shadow=True), hashes[0])
        for i, digest in enumerate(hashes):
            self.assertEqual(request(b, i, "reused", 6), digest)
        request(b, "UNDEFINED", "ran", 7)
