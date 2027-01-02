"""Require a fresh passing result for every named test before CAT can reuse a pass."""

import argparse
import hashlib
import json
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


def read_inventory(path):
    # Each reviewed row pins a method, VSTest ID and display name. A method
    # alone cannot tell us whether all of its data rows were discovered.
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or set(data) != {"sha256", "cases"}
        or not isinstance(data["cases"], list)
        or not data["cases"]
    ):
        raise ValueError("invalid case inventory")
    cases = {}
    for row in data["cases"]:
        if (
            not isinstance(row, list)
            or len(row) != 3
            or not all(isinstance(v, str) and v.strip() for v in row)
        ):
            raise ValueError("invalid case row")
        method, key, label = row
        if key in cases or not (label == method or label.startswith(method + "(")):
            raise ValueError("ambiguous case identity")
        cases[key] = (method, label)
    return data["sha256"], cases


def artifact_digest(artifact):
    digest = hashlib.sha256()
    with artifact.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def integrated_selection(path, language, artifact):
    def unique_fields(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate selection field")
        return dict(pairs)

    data = json.loads(path.read_bytes(), object_pairs_hook=unique_fields)
    if (
        not isinstance(data, dict)
        or set(data) != {"language", "sha256", "tests"}
        or data["language"] != language
        or not isinstance(data["tests"], list)
        or not all(isinstance(t, str) for t in data["tests"])
        or not valid_selection(data["tests"])
        or data["sha256"] != artifact_digest(artifact)
    ):
        raise ValueError("expected an integrated selection for this artifact")
    return data


def case_inventory(path, artifact, names, *, subset=False, additional=()):
    digest = artifact_digest(artifact)
    cases = {}
    methods = {}
    for source in (path, *additional):
        expected, rows = read_inventory(source)
        if digest != expected:
            raise ValueError("inventory belongs to another assembly")
        # A shared method must mean the same complete set to every caller.
        # Simply unioning two incomplete lists could hide a disagreement.
        groups = {}
        for key, (method, label) in rows.items():
            groups.setdefault(method, {})[key] = label
            if key in cases and cases[key] != (method, label):
                raise ValueError("conflicting case identity")
        for method, group in groups.items():
            if method in methods and methods[method] != group:
                raise ValueError("conflicting cases for the same method")
            methods[method] = group
        cases.update(rows)
    if subset:
        # Validate the entire inventory before filtering. A duplicate ID
        # across methods must invalidate even a single-method request.
        selected = set(names)
        cases = {key: row for key, row in cases.items() if row[0] in selected}
    if {method for method, _ in cases.values()} != set(names):
        raise ValueError("inventory does not cover the selected methods")
    return cases


def dotnet_rows(trx, artifact, code, cases=None):
    root = ET.parse(trx).getroot()

    def one(parent, tag):
        children = parent.findall("{*}" + tag)
        if len(children) != 1:
            raise ValueError("need one " + tag)
        return children[0]

    def entries(parent, tag):
        rows = parent.findall("{*}" + tag)
        if len(rows) != len(parent):
            raise ValueError("unsupported TRX entry")
        return rows

    definitions = one(root, "TestDefinitions")
    results = one(root, "Results")
    summary = one(root, "ResultSummary")
    counts = one(summary, "Counters")
    pending = {}
    executions = set()
    # Resolve each distinct spelling once within this immutable report.
    sources = set()
    for unit in entries(definitions, "UnitTest"):
        method = one(unit, "TestMethod")
        source = method.attrib["codeBase"]
        if source not in sources:
            if Path(source).resolve() != artifact:
                raise ValueError("unexpected test assembly")
            sources.add(source)
        key = unit.get("id")
        execution = one(unit, "Execution").get("id")
        name = method.attrib["className"] + "." + method.attrib["name"]
        label = unit.get("name")
        if (
            not key
            or key in pending
            or not execution
            or execution in executions
            or (cases is None and label != name)
            or (cases is not None and cases.get(key) != (name, label))
        ):
            raise ValueError("unexpected test definition")
        pending[key] = (name, label, execution)
        executions.add(execution)
    if cases is not None and (not cases or pending.keys() != cases.keys()):
        raise ValueError("incomplete case definitions")
    rows = []
    for test in entries(results, "UnitTestResult"):
        definition = pending.pop(test.get("testId"), None)
        status = test.get("outcome")
        if status == "Passed" and test.find("{*}Output/{*}ErrorInfo") is not None:
            raise ValueError("passing test contains error details")
        if (
            definition is None
            or definition[1:] != (test.get("testName"), test.get("executionId"))
            or status not in ("Passed", "Failed")
            or test.find("{*}InnerResults") is not None
        ):
            raise ValueError("need one explicit result per test")
        rows.append((definition[0], status == "Passed"))
    if pending:
        raise ValueError("missing test results")
    failed = sum(not ok for _, ok in rows)
    # VSTest also writes run errors for ordinary failed tests. Keep their
    # named failures, but never turn an error into an all-clear.
    if not failed and (
        summary.find("{*}Output/{*}ErrorInfo") is not None
        or any(
            info.get("outcome") not in ("Warning", "Passed", "Completed")
            for info in summary.findall("{*}RunInfos/{*}RunInfo")
        )
    ):
        raise ValueError("passing run contains error details")
    expected = dict(
        total=len(rows), executed=len(rows), passed=len(rows) - failed, failed=failed
    )
    if (
        code != int(bool(failed))
        or summary.get("outcome") != ("Failed" if failed else "Completed")
        or any(counts.get(k) != str(v) for k, v in expected.items())
        or any(
            value != "0" for key, value in counts.attrib.items() if key not in expected
        )
    ):
        raise ValueError("inconsistent VSTest result")
    return rows


def execute(language, artifact, names, timeout, cases=None):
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
        return dotnet_rows(Path(folder) / "run.trx", artifact, run.returncode, cases)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=["rust", "csharp"])
    parser.add_argument("artifact", type=Path)
    parser.add_argument("names", nargs="+")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument(
        "--cases",
        type=Path,
        action="append",
        help="reviewed C# inventory for this assembly (repeat for compatible callers)",
    )
    parser.add_argument(
        "--integrated",
        type=Path,
        action="append",
        help="also require the exact selection from the combined source tree",
    )
    args = parser.parse_args(argv)
    if args.cases and args.language != "csharp":
        parser.error("--cases requires csharp")
    if not valid_selection(args.names) or args.timeout < 1:
        parser.error("supply distinct exact test names and a positive timeout")
    try:
        artifact = args.artifact.resolve(strict=True)
        if args.integrated:
            if len(args.integrated) != 1:
                raise ValueError("supply one combined selection")
            plan = integrated_selection(args.integrated[0], args.language, artifact)
            args.names = list(dict.fromkeys([*args.names, *plan["tests"]]))
        cases = (
            case_inventory(
                args.cases[0], artifact, args.names, additional=args.cases[1:]
            )
            if args.cases
            else None
        )
        rows = execute(args.language, artifact, args.names, args.timeout, cases)
        if args.integrated and artifact_digest(artifact) != plan["sha256"]:
            raise ValueError("artifact changed during execution")
    except (
        KeyError,
        ValueError,
        OSError,
        ET.ParseError,
        subprocess.SubprocessError,
    ) as e:
        print(f"Cannot verify test execution ({type(e).__name__})", file=sys.stderr)
        return 2
    expected = [name for name, _ in cases.values()] if cases else args.names
    if sorted(name for name, _ in rows) != sorted(expected):
        print("Test results do not match the requested names", file=sys.stderr)
        return 2
    for name, passed in rows:
        print("PASS" if passed else "FAIL", name)
    return 0 if all(passed for _, passed in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
