"""Time complete ranking processes against a separate unmodified CAT checkout."""

import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter

from replay import git, snapshot


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("tip")
    parser.add_argument("baseline", type=Path, help="trusted CAT checkout")
    parser.add_argument(
        "--screen", action="store_true", help="also verify stacked pairs"
    )
    args = parser.parse_args()
    tip = snapshot(args.repo, args.tip)
    ids = git(args.repo, "rev-list", "--first-parent", "-65", tip).stdout.splitlines()
    if len(ids) != 65:
        parser.error("need 65 first-parent commits")
    roots = [args.baseline, Path(__file__).resolve().parents[2]]
    print(json.dumps(dict(tip=tip, oldest=ids[-1])), flush=True)

    with tempfile.TemporaryDirectory() as directory:

        def compare(label, base, heads, reverse=False):
            options = ["rust", "--repo", args.repo, "--base", base, "--top", "496"]
            if args.screen:
                options.append("--screen")
            for head in heads:
                options.extend(["--head", head])
            outputs = {}
            times = [0, 0]
            for arm in [1, 0] if reverse else [0, 1]:
                env = dict(
                    os.environ,
                    CAT_STORE=str(Path(directory) / str(arm)),
                    PYTHONDONTWRITEBYTECODE="1",
                )
                cmd = [sys.executable, roots[arm] / "tools/rank.py", *options]
                start = perf_counter()
                result = subprocess.run(cmd, capture_output=True, env=env, check=True)
                times[arm] = perf_counter() - start
                if result.stderr:
                    raise RuntimeError(result.stderr.decode())
                outputs[arm] = result.stdout
            report = json.loads(outputs[0])
            if (
                outputs[0] != outputs[1]
                or report["base"] != base
                or report["heads"] != heads
                or len(report["stacked" if args.screen else "candidates"]) != 496
            ):
                raise RuntimeError("CLI output mismatch")
            print(
                json.dumps(dict(batch=label, baseline=times[0], candidate=times[1])),
                flush=True,
            )
            return times

        def summary(label, samples):
            old, new = map(median, zip(*samples))
            print(
                json.dumps(
                    dict(median=label, baseline=old, candidate=new, speedup=old / new)
                ),
                flush=True,
            )

        compare("cold", ids[32], ids[:32])
        summary(
            "warm", [compare("warm", ids[32], ids[:32], i % 2 == 0) for i in range(7)]
        )
        compare("seed", ids[64], ids[32:64], True)
        summary(
            "rolling",
            [
                compare("rolling", ids[64], ids[i : i + 32], i % 16 == 0)
                for i in (24, 16, 8, 0)
            ],
        )


if __name__ == "__main__":
    main()
