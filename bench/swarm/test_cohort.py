import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cohort import compare, dotnet_results, rust_results


class Cohort(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.artifact = Path(folder.name).resolve() / "suite"
        self.artifact.write_bytes(b"fixture")

    def test_summary_is_not_a_test_id(self):
        summary = "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured;"
        with self.assertRaises(ValueError):
            rust_results(summary)
        output = "test different ... ok\n" + summary
        with patch(
            "cohort.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=output),
        ):
            with self.assertRaisesRegex(ValueError, "expected"):
                list(compare("rust", self.artifact, ["missing"], pairs=1))

    def test_vstest_requires_exact_counts_and_assembly(self):
        trx = self.artifact.with_suffix(".trx")
        valid = f"""<TestRun xmlns="urn:trial">
<Results><UnitTestResult testId="1" testName="Suite.A" outcome="Passed"/></Results>
<TestDefinitions><UnitTest id="1"><TestMethod className="Suite" name="A" codeBase="{self.artifact}"/></UnitTest></TestDefinitions>
<ResultSummary outcome="Completed"><Counters total="1" executed="1" passed="1" failed="0"/></ResultSummary>
</TestRun>"""
        trx.write_text(valid)
        self.assertEqual(dotnet_results(trx, self.artifact), ["Suite.A"])
        for bad in (
            valid.replace("Suite.A", "Suite.B"),
            valid.replace('failed="0"', 'failed="1"'),
            valid.replace("Passed", "NotExecuted"),
            valid.replace("Completed", "Aborted"),
            valid.replace('executed="1"', 'executed="0"'),
            valid.replace(str(self.artifact), "another.dll"),
        ):
            trx.write_text(bad)
            with self.assertRaises(ValueError):
                dotnet_results(trx, self.artifact)

    def test_repeated_consumers_and_changed_binary(self):
        def fake(language, artifact, names, start, timeout):
            return dict(passed=names, admitted=0, finished=1)

        with patch("cohort.execute", side_effect=fake):
            row = next(compare("rust", self.artifact, ["a", "b", "a"], pairs=1))
            joined, independent = row["arms"]
            self.assertEqual(joined["request_to_run"], [0, 0, 0])
            self.assertEqual(joined["runs"][0]["passed"], ["a", "b"])
            self.assertEqual(independent["request_to_run"], [0, 1, 2])

        def change(*args):
            self.artifact.write_bytes(b"changed")
            return fake(*args)

        with patch("cohort.execute", side_effect=change):
            with self.assertRaisesRegex(ValueError, "artifact changed"):
                next(compare("rust", self.artifact, ["a"], pairs=1))

    def test_rejects_filter_expression(self):
        with self.assertRaises(ValueError):
            next(compare("csharp", self.artifact, ["A|B"]))
