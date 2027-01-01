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
    parser.add_argument(
        "--independent",
        type=Path,
        help="JSON with 32 independent heads to screen against the supplied base tip",
    )
    parser.add_argument(
        "--distinct-trees",
        action="store_true",
        help="also compare both merge orders for repeated controls",
    )
    parser.add_argument(
        "--cold",
        action="store_true",
        help="use fresh indexes for eight independent cold/warm pairs",
    )
    args = parser.parse_args()
    if args.cold and not args.independent:
        parser.error("--cold needs --independent")
    if args.distinct_trees:
        args.screen = True
    tip = snapshot(args.repo, args.tip)
    if args.independent:
        refs = json.loads(args.independent.read_text())["heads"]
        heads = [snapshot(args.repo, ref) for ref in refs]
        if (
            len(heads) != 32
            or len(set(heads)) != 32
            or set(
                git(
                    args.repo, "merge-base", "--independent", *heads
                ).stdout.splitlines()
            )
            != set(heads)
        ):
            parser.error("need 32 distinct independent heads")
        for head in heads:
            bases = git(args.repo, "merge-base", "--all", tip, head).stdout.splitlines()
            if len(bases) != 1 or bases[0] == head:
                parser.error("need one fork point and an unlanded change per head")
        if not args.cold:
            args.screen = True
        print(json.dumps(dict(base=tip, heads=heads)), flush=True)
    else:
        ids = git(
            args.repo, "rev-list", "--first-parent", "-65", tip
        ).stdout.splitlines()
        if len(ids) != 65:
            parser.error("need 65 first-parent commits")
        print(json.dumps(dict(tip=tip, oldest=ids[-1])), flush=True)
    roots = [args.baseline, Path(__file__).resolve().parents[2]]

    with tempfile.TemporaryDirectory() as directory:

        def compare(label, base, heads, reverse=False, top=496, store=directory):
            options = ["rust", "--repo", args.repo, "--base", base, "--top", str(top)]
            if args.screen:
                options.append("--screen")
            if args.distinct_trees:
                options.append("--distinct-trees")
            for head in heads:
                options.extend(["--head", head])
            outputs = {}
            times = [0, 0]
            for arm in [1, 0] if reverse else [0, 1]:
                env = dict(
                    os.environ,
                    CAT_STORE=str(Path(store) / str(arm)),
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
                or report["pairs"] != 496
                or (args.independent and args.screen and report["stacked"])
                or (not args.screen and len(report["candidates"]) != 496)
                or (
                    not args.independent
                    and len(report["stacked" if args.screen else "candidates"]) != 496
                )
            ):
                raise RuntimeError("CLI output mismatch")
            print(
                json.dumps(
                    dict(
                        batch=label,
                        baseline=times[0],
                        candidate=times[1],
                        controls=len(report.get("controls", {})),
                        candidates=len(report["candidates"]),
                        repeated=len(report.get("repeated_controls", [])),
                    )
                ),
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

        if args.cold:
            cold, warm = [], []
            top = 5 if args.screen else 496
            for i in range(8):
                store = Path(directory) / str(i)
                cold.append(compare("cold", tip, heads, i % 2 == 1, top, store))
                warm.append(compare("warm", tip, heads, i % 2 == 0, top, store))
            summary("cold", cold)
            summary("warm", warm)
            return

        if args.independent:
            for top in (5, 496):
                compare(f"seed-{top}", tip, heads, top=top)
                label = f"warm-{top}"
                summary(
                    label,
                    [compare(label, tip, heads, i % 2 == 0, top) for i in range(7)],
                )
            return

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
