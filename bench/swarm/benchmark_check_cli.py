"""Compare complete warm check processes in a trusted, disposable checkout.

Run once per independent tip. Both binaries execute repository commands.
A fresh private store is primed by the baseline and copied before each trial.
Requires Python 3.11 or newer.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
import tomllib


def trial(repo, tool, selection, names, store):
    logs = list(store.glob("*/events.jsonl"))
    offset = logs[0].stat().st_size if logs else 0
    env = dict(os.environ, CAT_STORE=str(store), PYTHONDONTWRITEBYTECODE="1")
    start = perf_counter()
    result = subprocess.run(
        [tool, "check", *selection], cwd=repo, env=env, text=True,
        stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
    )
    seconds = perf_counter() - start
    if result.returncode:
        raise SystemExit(result.stdout or f"{tool} exited {result.returncode}")
    decisions = sorted(
        line.split()[:3] for line in result.stdout.splitlines()
        if line.startswith(("pass  ", "FAIL  "))
    )
    if sorted(row[2] for row in decisions) != sorted(names):
        raise SystemExit("missing or unexpected check results")
    log, = store.glob("*/events.jsonl")
    with log.open("rb") as stream:
        stream.seek(offset)
        events = sorted(
            (e["check"], e["key"], e["decision"], e["status"], e["unknown"])
            for e in map(json.loads, stream)
        )
    if {e[0] for e in events} != set(names):
        raise SystemExit("incomplete event log")
    return seconds, decisions, events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("names", nargs="*")
    parser.add_argument("--pairs", type=int, default=4)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("need at least one pair")
    checks = tomllib.loads((args.repo / "cat.toml").read_text())["check"]
    names = args.names or sorted(checks)
    if any(checks[name].get("out") for name in names):
        parser.error("use checks without output restores")
    tip = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=args.repo, text=True
    ).strip()
    tools = [args.baseline.resolve(), args.candidate.resolve()]
    samples = [[], []]
    reused = []
    with TemporaryDirectory() as folder:
        seed = Path(folder) / "seed"
        trial(args.repo, tools[0], args.names, names, seed)
        for pair in range(args.pairs):
            results = []
            for side in ((0, 1) if pair % 2 == 0 else (1, 0)):
                with TemporaryDirectory(dir=folder) as tmp:
                    store = shutil.copytree(seed, Path(tmp) / "store")
                    elapsed, decisions, events = trial(args.repo, tools[side], args.names, names, store)
                    samples[side].append(elapsed)
                    results.append((decisions, events))
            if results[0] != results[1]:
                raise SystemExit(f"pair {pair + 1} differs in decisions or event identities")
            reused.append(sum(row[1] == "reused" for row in decisions))
    print(json.dumps(dict(
        tip=tip, checks=len(names), reused=reused, baseline_s=samples[0],
        candidate_s=samples[1], speedup=median(samples[0]) / median(samples[1]),
    )))


if __name__ == "__main__":
    main()
