"""Measure concurrent exact test requests on one fixed, trusted test artifact."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import random
import re
import resource
import subprocess
import tempfile
import time
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from exact import rust_rows, dotnet_rows  # noqa: E402


def digest(path):
    with path.open("rb") as f:
        h = hashlib.sha256()
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
        return h.hexdigest()


def rust_results(output):
    return [name for name, _ in rust_rows(output, 0)]


def dotnet_results(trx, artifact):
    return [name for name, _ in dotnet_rows(trx, artifact, 0)]


def execute(language, artifact, names, start, timeout):
    admitted = time.monotonic() - start
    with tempfile.TemporaryDirectory() as folder:
        if language == "rust":
            cmd = [
                str(artifact),
                "--exact",
                "--test-threads=1",
                "--format=pretty",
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
        result = subprocess.run(
            cmd, check=True, capture_output=True, text=True, timeout=timeout
        )
        passed = (
            rust_results(result.stdout)
            if language == "rust"
            else dotnet_results(Path(folder) / "run.trx", artifact)
        )
        if not passed or Counter(names) != Counter(passed):
            raise ValueError(f"expected {names}, executed {passed}")
    return dict(passed=passed, admitted=admitted, finished=time.monotonic() - start)


def cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


def measure(language, artifact, requests, joined, jobs, timeout):
    # All requests are ready at the boundary. No synthetic interarrival estimates.
    start = time.monotonic()
    before = cpu()
    groups = [list(dict.fromkeys(requests))] if joined else [[s] for s in requests]
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [
            pool.submit(execute, language, artifact, group, start, timeout)
            for group in groups
        ]
        runs = [f.result() for f in futures]
    links = [0 if joined else i for i in range(len(requests))]
    return dict(
        joined=joined,
        elapsed=time.monotonic() - start,
        child_cpu=cpu() - before,
        request_seconds=sum(runs[i]["finished"] for i in links),
        runs=runs,
        request_to_run=links,
    )


def compare(language, artifact, requests, pairs=6, jobs=2, timeout=120):
    if not requests or not all(
        re.fullmatch(r"[a-zA-Z_]\w*(?:(?:\.|::)\w+)*", n) for n in requests
    ):
        raise ValueError("supply exact, non-parameterized test names")
    if language not in ("rust", "csharp") or min(jobs, pairs, timeout) < 1:
        raise ValueError("expected rust or csharp and positive limits")
    artifact = artifact.resolve(strict=True)
    identity = digest(artifact)
    order = [i % 2 == 0 for i in range(pairs)]
    random.Random(42).shuffle(order)
    for pair, first in enumerate(order):
        arms = []
        for joined in (first, not first):
            arms.append(measure(language, artifact, requests, joined, jobs, timeout))
            if digest(artifact) != identity:
                raise ValueError("artifact changed")
        yield dict(
            schema=1,
            language=language,
            sha256=identity,
            requests=requests,
            jobs=jobs,
            pair=pair,
            arms=arms,
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("language", choices=["rust", "csharp"])
    p.add_argument("artifact", type=Path)
    p.add_argument("requests", nargs="+")
    p.add_argument("--pairs", type=int, default=6)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--timeout", type=int, default=120)
    for row in compare(**vars(p.parse_args())):
        print(json.dumps(row), flush=True)
