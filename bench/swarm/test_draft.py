import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from draft import assess, fingerprint  # noqa: E402
from exact import main, rust_rows, dotnet_rows  # noqa: E402


class Draft(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name).resolve()
        self.file = self.path / "tests"
        self.file.write_text("bundle")
        self.args = (
            "rust",
            self.path,
            "tests",
            fingerprint(self.path),
            ["original"],
            "peer",
            30,
        )

    def test_repeat_only_failed_peer(self):
        initial = [("original", True), ("peer", False)]
        for repeat, want in [(False, "peer-test-failed-twice"), (True, "unstable")]:
            with patch(
                "draft.execute", side_effect=[initial, [("peer", repeat)]]
            ) as call:
                self.assertEqual(assess(*self.args)["status"], want)
                self.assertEqual(
                    [c.args[2] for c in call.call_args_list],
                    [["original", "peer"], ["peer"]],
                )

    def test_no_missing_or_duplicate_results(self):
        for results, status in [
            ([("original", True), ("peer", True)], "observed-pass"),
            ([("original", False), ("peer", False)], "existing-failure"),
            ([("original", False), ("peer", True)], "existing-failure"),
            ([("original", True)], "inconclusive"),
            ([("peer", True), ("peer", True)], "inconclusive"),
            ([("original", True), ("unknown", True)], "inconclusive"),
        ]:
            with patch("draft.execute", return_value=results) as call:
                self.assertEqual(assess(*self.args)["status"], status)
                call.assert_called_once()

    def test_change_during_repeat(self):
        def run(language, path, names, timeout):
            if names == ["peer"]:
                self.file.write_text("changed")
            return [(n, n != "peer") for n in names]

        with patch("draft.execute", side_effect=run) as call:
            self.assertEqual(assess(*self.args)["status"], "stale")
            self.assertEqual(assess(*self.args)["status"], "stale")
            self.assertEqual(call.call_count, 2)

    def test_bad_selection(self):
        for peer in ["original", "--ignored", "a|b"]:
            with self.assertRaises(ValueError):
                assess(*self.args[:-2], peer, 30)

    def test_libtest(self):
        text = "test original ... ok\ntest peer ... FAILED\ntest result: FAILED. 1 passed; 1 failed; 0 ignored; 0 measured; 2 filtered out"
        self.assertEqual(rust_rows(text, 101), [("original", True), ("peer", False)])
        for output, code in [
            (text, 0),
            (text.replace("1 failed", "0 failed"), 101),
            (text.replace("0 ignored", "1 ignored"), 101),
        ]:
            with self.assertRaises(ValueError):
                rust_rows(output, code)

    def test_trx(self):
        xml = f"""<TestRun><TestDefinitions><UnitTest id="one">
        <TestMethod codeBase="{self.file}" className="Sample" name="Peer"/>
        </UnitTest></TestDefinitions>
        <Results><UnitTestResult testId="one" outcome="Failed" testName="Sample.Peer"/></Results>
        <ResultSummary outcome="Failed"><Counters total="1" executed="1" passed="0" failed="1"/></ResultSummary></TestRun>"""
        trx = self.path / "result.trx"
        trx.write_text(xml)
        self.assertEqual(dotnet_rows(trx, self.file, 1), [("Sample.Peer", False)])
        for changed in [
            xml.replace("Sample.Peer", "Other"),
            xml.replace('failed="1"', 'failed="0"'),
            xml.replace("Failed", "NotExecuted"),
            xml.replace("tests", "other"),
        ]:
            trx.write_text(changed)
            with self.assertRaises(ValueError):
                dotnet_rows(trx, self.file, 1)

    def test_exact_cli_requires_one_pass_per_name(self):
        for language in ["rust", "csharp"]:
            for rows, code in [
                ([], 2),
                ([("other", True)], 2),
                ([("peer", True), ("peer", True)], 2),
                ([("peer", False)], 1),
                ([("peer", True)], 0),
            ]:
                with patch("exact.execute", return_value=rows):
                    self.assertEqual(main([language, str(self.file), "peer"]), code)

    def test_success_without_fresh_trx_is_inconclusive(self):
        from subprocess import CompletedProcess

        with patch("exact.subprocess.run", return_value=CompletedProcess([], 0)):
            self.assertEqual(main(["csharp", str(self.file), "Suite.Peer"]), 2)

    def test_two_worktrees_cannot_share_empty_success(self):
        import os
        import shutil
        import subprocess

        tool = os.environ.get("CAT_TEST_BINARY")
        if not tool:
            self.skipTest("set CAT_TEST_BINARY to the installed cat-tool")
        a, b = self.path / "a", self.path / "b"
        a.mkdir()

        def run(*cmd):
            subprocess.run(cmd, cwd=a, check=True, capture_output=True)

        run("git", "init", "-q")
        run(
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-qm",
            "base",
        )
        run("git", "worktree", "add", "--detach", str(b))
        (a / "suite.rs").write_text("#[test] fn present() {}")
        run("rustc", "--test", "suite.rs", "-o", "suite")
        # Reproduce a discovery failure that VSTest reports with exit status zero.
        (self.path / "dotnet").write_text(
            '#!/bin/sh\necho "No test is available"\nexit 0\n'
        )
        (self.path / "dotnet").chmod(0o755)
        env = dict(
            os.environ,
            CAT_STORE=str(self.path / "store"),
            PATH=str(self.path) + os.pathsep + os.environ["PATH"],
        )
        for tree in (a, b):
            shutil.copy(Path(__file__).resolve().parents[2] / "tools/exact.py", tree)
            if tree == b:
                shutil.copy(a / "suite", b)
            (tree / "cat.toml").write_text("""
[check.empty]
run = "echo empty >> ../calls && python3 exact.py rust suite missing"
in = ["exact.py", "suite"]
[check.discovery]
run = "echo discovery >> ../calls && python3 exact.py csharp suite Suite.Missing"
in = ["exact.py", "suite"]
[check.valid]
run = "echo valid >> ../calls && python3 exact.py rust suite present"
in = ["exact.py", "suite"]
""")
            for key in ("empty", "discovery", "valid"):
                result = subprocess.run(
                    [tool, "check", key],
                    env=env,
                    cwd=tree,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode == 0, key == "valid", result)
                self.assertEqual(
                    "reused " + key in result.stdout,
                    tree == b and key == "valid",
                    result,
                )
        self.assertEqual(
            (self.path / "calls").read_text().splitlines(),
            ["empty", "discovery", "valid", "empty", "discovery"],
        )
