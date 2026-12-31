"""Run existing checks and one reviewed peer regression on a trusted draft build."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from admit import fingerprint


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


def assess(language, root, artifact, bundle, regular, peer, timeout):
    root = Path(root).resolve()
    path = (root / artifact).resolve()
    names = [*regular, peer]
    if (
        not regular
        or len(names) != len(set(names))
        or timeout < 1
        or not path.is_relative_to(root)
        or not path.is_file()
        or language not in ("rust", "csharp")
        or not all(re.fullmatch(r"[a-zA-Z_]\w*(?:(?:\.|::)\w+)*", n) for n in names)
    ):
        raise ValueError("invalid bundle path or test selection")
    runs = []

    def finish(status):
        return dict(status=status, peer=peer, bundle=bundle, runs=runs)

    for selected in (names, [peer]):
        if fingerprint(root) != bundle:
            return finish("stale")
        rows = execute(language, path, selected, timeout)
        if fingerprint(root) != bundle:
            return finish("stale")
        if sorted(n for n, _ in rows) != sorted(selected):
            return finish("inconclusive")
        results = dict(rows)
        runs.append(results)
        if any(not passed for n, passed in rows if n != peer):
            return finish("existing-failure")
        if results[peer]:
            return finish("observed-pass" if len(runs) == 1 else "unstable")
    return finish("peer-test-failed-twice")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=["rust", "csharp"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--regular", action="append", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    try:
        report = assess(**vars(args))
    except (
        KeyError,
        ValueError,
        OSError,
        ET.ParseError,
        subprocess.SubprocessError,
    ) as e:
        report = dict(status="inconclusive", error=type(e).__name__)
    print(json.dumps(report))
    return {"observed-pass": 0, "existing-failure": 1, "peer-test-failed-twice": 1}.get(
        report["status"], 2
    )


if __name__ == "__main__":
    raise SystemExit(main())
