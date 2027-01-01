"""Compare two sequential demands for the same immutable test group."""

import argparse
import json
from pathlib import Path
import resource
import subprocess
import sys
import time

WORKER = Path(__file__).resolve().parents[2] / "tools" / "admit.py"


def cpu():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def demand(proc, bundle, names, wave, reuse):
    expected = {f"{wave}-{i}": name for i, name in enumerate(names)}
    items = [dict(id=k, test=v, bundle=bundle) for k, v in expected.items()]
    start = time.monotonic()
    print(json.dumps(dict(ready=items)), file=proc.stdin, flush=True)
    finished = 0
    while expected:
        event = json.loads(proc.stdout.readline())
        status = event["status"]
        if status in ("queued", "admitted"):
            continue
        if status == "finished":
            finished += 1
            if event["tests"] != names or event["outcome"] != "observed-pass":
                raise ValueError(event)
        elif (
            status != "observed-pass"
            or event.get("reused", False) != reuse
            or event["run"] != (1 if reuse else wave + 1)
            or expected.pop(event["id"]) != event["test"]
        ):
            raise ValueError(event)
    if finished != int(not reuse):
        raise ValueError("unexpected number of physical completions")
    return time.monotonic() - start, finished


def trial(args, reuse, pinned=False):
    cmd = [
        sys.executable,
        str(WORKER),
        args.language,
        args.root,
        args.artifact,
        "--jobs",
        "2",
        "--limit",
        str(len(args.names)),
    ]
    if reuse:
        cmd.append("--reuse-passes")
    if args.cases:
        cmd.extend(["--cases", args.cases])
    if pinned:
        cmd.extend(["--expected-bundle", args.compare_pin])
    before = cpu()
    start = time.monotonic()
    with subprocess.Popen(
        cmd, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        ready = json.loads(proc.stdout.readline())
        bundle = ready["bundle"]
        if ready.get("expected_only", False) != pinned or (
            args.compare_pin and bundle != args.compare_pin
        ):
            raise ValueError("unexpected build or routing mode")
        first, runs = demand(proc, bundle, args.names, 0, False)
        late, more = demand(proc, bundle, args.names, 1, reuse)
        proc.stdin.close()
        if proc.stdout.read() or proc.wait():
            raise ValueError("unexpected trailing output or worker failure")
    return dict(
        language=args.language,
        reuse=reuse,
        pinned=pinned,
        bundle=bundle,
        runs=runs + more,
        names=len(args.names),
        first=first,
        late=late,
        elapsed=time.monotonic() - start,
        cpu=cpu() - before,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("language", choices=["rust", "csharp"])
    p.add_argument("root")
    p.add_argument("artifact")
    p.add_argument("names", nargs="+")
    p.add_argument("--pairs", type=int, default=6)
    p.add_argument("--cases", help="reviewed C# case inventory relative to root")
    p.add_argument(
        "--compare-pin",
        help="compare startup scans with an existing bundle digest, with reuse in both arms",
    )
    args = p.parse_args()
    if (
        args.pairs < 1
        or len(set(args.names)) != len(args.names)
        or len(args.names) > 64
    ):
        p.error("use positive pairs and 1 to 64 distinct names")
    bundle = None
    for pair in range(args.pairs):
        for candidate in (False, True) if pair % 2 == 0 else (True, False):
            if args.compare_pin is None:
                result = trial(args, candidate)
            else:
                result = trial(args, True, pinned=candidate)
            if bundle is not None and bundle != result["bundle"]:
                raise ValueError("different bundles")
            bundle = result["bundle"]
            print(json.dumps(dict(pair=pair, **result)), flush=True)
