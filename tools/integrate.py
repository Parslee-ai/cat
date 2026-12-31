"""Notify a local consumer when committed changes fail together on the proposed base."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench" / "swarm"))
from replay import batch, snapshot  # noqa: E402


def observe(repo, base, heads, command, *, jobs, objects, timeout, watch):
    """Emit one JSON replacement per state change. Never queue obsolete snapshots."""
    previous = None
    refs = [base, *heads]
    while True:
        try:
            live = [snapshot(repo, ref) for ref in refs]
        except subprocess.CalledProcessError:
            live = None
        if live is None:
            if previous != "unavailable":
                yield dict(result="unavailable", current=False, refs=refs)
            previous = "unavailable"
        elif live != previous:
            if previous is not None and previous != "unavailable":
                yield dict(
                    result="stale", current=False, refs=refs, superseded=previous
                )
            try:
                result = batch(
                    repo,
                    base,
                    heads,
                    command,
                    jobs=jobs,
                    objects=objects,
                    timeout=timeout,
                )
            except (subprocess.CalledProcessError, OSError, ValueError) as error:
                yield dict(
                    result="inconclusive",
                    current=False,
                    refs=refs,
                    error=type(error).__name__,
                )
                previous = live
            else:
                previous = (
                    [result["base"], *result["heads"]] if result["current"] else None
                )
                yield dict(refs=refs, **result)
        if watch is None:
            return
        time.sleep(watch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", dest="heads", action="append", required=True)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--objects", action="store_true")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--watch", type=int, metavar="SECONDS")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if (
        not args.command
        or not 2 <= len(args.heads) <= 8
        or min(args.jobs, args.timeout) < 1
    ):
        parser.error("supply two to eight heads, positive limits and a trusted oracle")
    if args.watch is not None and args.watch < 1:
        parser.error("watch interval must be at least one second")
    for event in observe(**vars(args)):
        print(json.dumps(event), flush=True)
        if args.watch is None:
            return {"pass": 0, "interaction": 1, "merge-conflict": 1}.get(
                event["result"], 2
            )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
