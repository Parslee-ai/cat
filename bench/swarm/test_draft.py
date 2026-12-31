import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from draft import assess, fingerprint, rust_rows, dotnet_rows  # noqa: E402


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
