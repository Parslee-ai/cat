"""Require a fresh passing result for every named test before CAT can reuse a pass."""

import argparse
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import sys


def valid_selection(names):
    return (
        bool(names)
        and len(names) == len(set(names))
        and all(re.fullmatch(r"[a-zA-Z_]\w*(?:(?:\.|::)\w+)*", n) for n in names)
    )


def rust_rows(output, code):
    rows = re.findall(r"^test (\S+) \.\.\. (ok|FAILED)$", output, re.M)
    failures = sum(status == "FAILED" for _, status in rows)
    summaries = re.findall(
        r"^test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; 0 ignored; 0 measured;",
        output,
        re.M,
    )
    if code != (101 if failures else 0) or summaries != [
        ("FAILED" if failures else "ok", str(len(rows) - failures), str(failures))
    ]:
        raise ValueError("inconsistent libtest result")
    return [(name, status == "ok") for name, status in rows]


def dotnet_rows(trx, artifact, code):
    root = ET.parse(trx).getroot()
    definitions = {}
    for unit in root.findall("{*}TestDefinitions/{*}UnitTest"):
        method = unit.find("{*}TestMethod")
        key = unit.attrib["id"]
        if (
            method is None
            or key in definitions
            or Path(method.attrib["codeBase"]).resolve() != artifact
        ):
            raise ValueError("unexpected test definition")
        definitions[key] = method.attrib["className"] + "." + method.attrib["name"]
    rows = []
    for test in root.findall("{*}Results/{*}UnitTestResult"):
        status = test.attrib["outcome"]
        name = definitions[test.attrib["testId"]]
        if status not in ("Passed", "Failed") or test.attrib["testName"] != name:
            raise ValueError("need one explicit result per test")
        rows.append((name, status == "Passed"))
    failed = sum(not ok for _, ok in rows)
    summary = root.find("{*}ResultSummary")
    counts = root.find("{*}ResultSummary/{*}Counters")
    expected = dict(
        total=len(rows), executed=len(rows), passed=len(rows) - failed, failed=failed
    )
    if (
        code != int(bool(failed))
        or summary is None
        or counts is None
        or summary.get("outcome") != ("Failed" if failed else "Completed")
        or any(counts.get(k) != str(v) for k, v in expected.items())
    ):
        raise ValueError("inconsistent VSTest result")
    return rows


def execute(language, artifact, names, timeout):
    with tempfile.TemporaryDirectory() as folder:
        if language == "rust":
            cmd = [
                str(artifact),
                "--exact",
                "--format=pretty",
                "--test-threads=1",
                *names,
            ]
        else:
            expr = "|".join("FullyQualifiedName=" + n for n in names)
            cmd = [
                "dotnet",
                "vstest",
                str(artifact),
                "--TestCaseFilter:" + expr,
                "--Logger:trx;LogFileName=run.trx",
                "--ResultsDirectory:" + folder,
            ]
        run = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, cwd=folder
        )
        if language == "rust":
            return rust_rows(run.stdout, run.returncode)
        return dotnet_rows(Path(folder) / "run.trx", artifact, run.returncode)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=["rust", "csharp"])
    parser.add_argument("artifact", type=Path)
    parser.add_argument("names", nargs="+")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    if not valid_selection(args.names) or args.timeout < 1:
        parser.error("supply distinct exact test names and a positive timeout")
    try:
        artifact = args.artifact.resolve(strict=True)
        rows = execute(args.language, artifact, args.names, args.timeout)
    except (
        KeyError,
        ValueError,
        OSError,
        ET.ParseError,
        subprocess.SubprocessError,
    ) as e:
        print(f"Cannot verify test execution ({type(e).__name__})", file=sys.stderr)
        return 2
    if sorted(name for name, _ in rows) != sorted(args.names):
        print("Test results do not match the requested names", file=sys.stderr)
        return 2
    for name, passed in rows:
        print("PASS" if passed else "FAIL", name)
    return 0 if all(passed for _, passed in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
