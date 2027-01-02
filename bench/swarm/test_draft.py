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

    def test_reviewed_case_inventory(self):
        import json
        import hashlib
        from exact import case_inventory

        path = self.path / "cases.json"
        digest = hashlib.sha256(self.file.read_bytes()).hexdigest()
        a = ["S.M", "one", "S.M(x: 1)"]
        b = ["S.M", "two", "S.M(x: 2)"]
        for bad in [
            [],
            [a, a],
            [a, b[:2]],
            [a, ["S.M", "two", "Other"]],
            [a, ["S.N", "two", "S.N"]],
        ]:
            path.write_text(json.dumps(dict(sha256=digest, cases=bad)))
            with self.assertRaises(ValueError):
                case_inventory(path, self.file, ["S.M"])
        path.write_text(json.dumps(dict(sha256=digest, cases=[a, b])))
        self.assertEqual(
            case_inventory(path, self.file, ["S.M"]),
            {"one": ("S.M", a[2]), "two": ("S.M", b[2])},
        )
        with self.assertRaises(ValueError):
            case_inventory(path, self.file, ["S.M", "S.N"])
        self.file.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            case_inventory(path, self.file, ["S.M"])

    def test_integrated_selection_keeps_the_combination_failure(self):
        import hashlib
        import json
        import subprocess

        src = self.path / "suite.rs"
        src.write_text("""
#[test] fn first() {}
#[test] fn second() {}
#[test] fn together() { panic!("combination") }
""")
        subprocess.run(["rustc", "--test", src, "-o", self.file], check=True)
        plan = self.path / "plan.json"
        plan.write_text(
            json.dumps(
                dict(
                    language="rust",
                    sha256=hashlib.sha256(self.file.read_bytes()).hexdigest(),
                    tests=["second", "together"],
                )
            )
        )
        command = ["rust", str(self.file), "first", "second"]
        self.assertEqual(main(command), 0)
        self.assertEqual(main(command + ["--integrated", str(plan)]), 1)

    def test_integrated_plan_is_pinned_and_checked_before_and_after(self):
        import hashlib
        import json

        plan = self.path / "plan.json"
        valid = dict(
            language="rust",
            sha256=hashlib.sha256(self.file.read_bytes()).hexdigest(),
            tests=["shared", "interaction"],
        )
        command = ["rust", str(self.file), "own", "shared", "--integrated", str(plan)]
        with patch("exact.execute") as run:
            for change in [
                dict(sha256="0" * 64),
                dict(language="csharp"),
                dict(tests=[]),
                dict(tests=["wrong*"]),
                dict(tests=["a", "a"]),
                dict(tests="a"),
                dict(extra=True),
            ]:
                plan.write_text(json.dumps({**valid, **change}))
                self.assertEqual(main(command), 2)
            plan.write_text('{"tests":["lost"],' + json.dumps(valid)[1:])
            self.assertEqual(main(command), 2)
            plan.write_text(json.dumps(valid))
            self.assertEqual(main(command + ["--integrated", str(plan)]), 2)
            run.assert_not_called()
            run.return_value = [("own", True), ("shared", True)]
            self.assertEqual(main(command), 2)
            run.assert_called_once_with(
                "rust", self.file, ["own", "shared", "interaction"], 120, None
            )
            run.return_value.append(("interaction", True))
            self.assertEqual(main(command), 0)

            def move(*args):
                self.file.write_text("replacement")
                return run.return_value

            run.side_effect = move
            self.assertEqual(main(command), 2)

    def test_join_reviewed_inventories_before_vstest(self):
        import hashlib
        import json

        a = self.path / "a.json"
        b = self.path / "b.json"
        digest = hashlib.sha256(self.file.read_bytes()).hexdigest()
        x = ["S.M", "x", "S.M(1)"]
        y = ["S.M", "y", "S.M(2)"]
        z = ["S.N", "z", "S.N"]
        a.write_text(json.dumps(dict(sha256=digest, cases=[x, y])))
        command = [
            "csharp", str(self.file), "S.M", "S.N",
            "--cases", str(a), "--cases", str(b),
        ]
        with patch("exact.execute") as run:
            for rows, sha in [
                ([x, y, z], "wrong-assembly"),
                ([x, z], digest),
                ([x, y, ["S.M", "w", "S.M(3)"], z], digest),
                ([x, ["S.M", "y", "S.M(9)"], z], digest),
                ([["S.N", "x", "S.N"]], digest),
                ([x, y], digest),
                ([], digest),
            ]:
                b.write_text(json.dumps(dict(sha256=sha, cases=rows)))
                self.assertEqual(main(command), 2)
            run.assert_not_called()
            b.write_text(json.dumps(dict(sha256=digest, cases=[y, z, x])))
            run.return_value = [("S.M", True), ("S.N", True), ("S.M", True)]
            self.assertEqual(main(command), 0)
            run.assert_called_once_with(
                "csharp", self.file, ["S.M", "S.N"], 120,
                {key: (method, label) for method, key, label in [x, y, z]},
            )

    def test_combined_csharp_plan_needs_all_case_rows(self):
        import hashlib
        import json

        plan = self.path / "selection.json"
        inventory = self.path / "cases.json"
        digest = hashlib.sha256(self.file.read_bytes()).hexdigest()
        plan.write_text(
            json.dumps(dict(language="csharp", sha256=digest, tests=["S.N"]))
        )
        command = [
            "csharp",
            str(self.file),
            "S.M",
            "--integrated",
            str(plan),
            "--cases",
            str(inventory),
        ]
        cases = [["S.M", "id1", "S.M"]]
        with patch("exact.execute") as run:
            inventory.write_text(json.dumps(dict(sha256=digest, cases=cases)))
            self.assertEqual(main(command), 2)
            cases.extend([["S.N", "id2", "S.N(1)"], ["S.N", "id3", "S.N(2)"]])
            inventory.write_text(json.dumps(dict(sha256=digest, cases=cases)))
            self.file.write_text("changed")
            self.assertEqual(main(command), 2)
            run.assert_not_called()
            self.file.write_text("bundle")
            run.return_value = [("S.M", True), ("S.N", True)]
            self.assertEqual(main(command), 2)
            run.return_value.append(("S.N", False))
            self.assertEqual(main(command), 1)

    def test_case_results_match_ids_labels_methods_and_executions(self):
        cases = {"a": ("S.M", "S.M(1)"), "b": ("S.M", "S.M(2)")}
        xml = f"""<TestRun><TestDefinitions>
<UnitTest id="a" name="S.M(1)"><Execution id="x"/><TestMethod className="S" name="M" codeBase="{self.file}"/></UnitTest>
<UnitTest id="b" name="S.M(2)"><Execution id="y"/><TestMethod className="S" name="M" codeBase="{self.file}"/></UnitTest>
</TestDefinitions><Results>
<UnitTestResult testId="b" testName="S.M(2)" executionId="y" outcome="Passed"/>
<UnitTestResult testId="a" testName="S.M(1)" executionId="x" outcome="Passed"/>
</Results><ResultSummary outcome="Completed"><Counters total="2" executed="2" passed="2" failed="0"/></ResultSummary></TestRun>"""
        path = self.path / "run.trx"
        path.write_text(xml)
        with patch.object(
            Path, "resolve", autospec=True, side_effect=Path.resolve
        ) as resolve:
            self.assertEqual(
                dotnet_rows(path, self.file, 0, cases), [("S.M", True)] * 2
            )
            resolve.assert_called_once_with(self.file)
        with self.assertRaises(ValueError):
            dotnet_rows(path, self.file, 0)
        with self.assertRaises(ValueError):
            dotnet_rows(path, self.file, 0, {"a": cases["a"]})
        for bad in [
            xml.replace('testId="a"', 'testId="b"'),
            xml.replace(str(self.file), str(self.path / "other.dll"), 1),
            xml.replace(
                "</Results>", '<TestResultAggregation outcome="Failed"/></Results>'
            ),
            xml.replace(
                "</ResultSummary>",
                '<RunInfos><RunInfo outcome="Error"/></RunInfos></ResultSummary>',
            ),
            xml.replace(
                'outcome="Passed"/>',
                'outcome="Passed"><Output><ErrorInfo/></Output></UnitTestResult>',
                1,
            ),
            xml.replace('executionId="y"', 'executionId="x"'),
            xml.replace("S.M(2)", "S.M(3)"),
            xml.replace('className="S"', 'className="T"'),
            xml.replace('outcome="Passed"', 'outcome="NotExecuted"'),
            xml.replace('failed="0"', 'failed="0" error="1"'),
            xml.replace("</TestRun>", "<Results/></TestRun>"),
            xml.replace(xml.splitlines()[4], ""),
        ]:
            path.write_text(bad)
            with self.assertRaises(ValueError):
                dotnet_rows(path, self.file, 0, cases)
        path.write_text(
            xml.replace("Passed", "Failed", 1)
            .replace("Completed", "Failed")
            .replace('passed="2" failed="0"', 'passed="1" failed="1"')
        )
        self.assertEqual(
            dotnet_rows(path, self.file, 1, cases), [("S.M", False), ("S.M", True)]
        )

    def test_trx(self):
        xml = f"""<TestRun><TestDefinitions><UnitTest id="one" name="Sample.Peer"><Execution id="x"/>
        <TestMethod codeBase="{self.file}" className="Sample" name="Peer"/>
        </UnitTest></TestDefinitions>
        <Results><UnitTestResult executionId="x" testId="one" outcome="Failed" testName="Sample.Peer"/></Results>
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
