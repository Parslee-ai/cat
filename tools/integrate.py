"""Notify a local consumer when committed changes fail together on the proposed base."""

import argparse
import json
import hashlib
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench" / "swarm"))
from replay import batch, snapshot, ControlHistory  # noqa: E402


def observe(
    repo,
    base,
    heads,
    command,
    *,
    jobs,
    objects,
    timeout,
    watch,
    stop_on_conflict=False,
    control_policy="fresh",
    control_input=(),
    follow_base=False,
):
    """Emit one JSON replacement per state change. Never queue obsolete snapshots."""
    previous = None
    refs = [base, *heads]
    history = None if control_policy == "fresh" else ControlHistory(control_policy)

    def inputs():
        return tuple(
            hashlib.sha256(Path(p).read_bytes()).digest() for p in control_input
        )

    previous_inputs = None
    while True:
        try:
            scope = inputs()
            live = [snapshot(repo, ref) for ref in refs]
        except (OSError, subprocess.CalledProcessError):
            live = None
        if live is None:
            if previous != "unavailable":
                yield dict(result="unavailable", current=False, refs=refs)
            previous = "unavailable"
            if history is not None:
                history.passes.clear()
        elif live != previous or scope != previous_inputs:
            if history is not None and scope != previous_inputs:
                history.passes.clear()
            previous_inputs = scope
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
                    history=history,
                    follow_base=follow_base,
                    stop_on_conflict=stop_on_conflict,
                )
                if scope != inputs():
                    if history is not None:
                        history.passes.clear()
                    result = dict(result="stale", current=False)
            except (subprocess.CalledProcessError, OSError, ValueError) as error:
                if history is not None:
                    history.passes.clear()
                yield dict(
                    result="inconclusive",
                    current=False,
                    refs=refs,
                    error=type(error).__name__,
                )
                previous = live
            else:
                previous = None
                if result["current"]:
                    previous = result.get("tracked", [result["base"], *result["heads"]])
                yield dict(refs=refs, **result)
        if watch is None:
            return
        time.sleep(watch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", dest="heads", action="append", required=True)
    parser.add_argument(
        "--follow-base",
        action="store_true",
        help="keep checking a surviving branch against changes already on the base",
    )
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument(
        "--stop-on-conflict",
        action="store_true",
        help="skip advisory checks if Git cannot compose the group or a control (except during audit)",
    )
    parser.add_argument("--objects", action="store_true")
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--watch", type=int, metavar="SECONDS")
    parser.add_argument(
        "--control-policy", choices=["fresh", "audit", "reuse"], default="fresh"
    )
    parser.add_argument("--control-input", type=Path, action="append", default=[])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if (
        not args.command
        or not (1 if args.follow_base else 2) <= len(args.heads) <= 8
        or min(args.jobs, args.timeout) < 1
    ):
        parser.error(
            "supply two to eight heads (one allowed with --follow-base), positive limits and a trusted oracle"
        )
    if args.watch is not None and args.watch < 1:
        parser.error("watch interval must be at least one second")
    if args.control_policy != "fresh" and (not args.watch or not args.control_input):
        parser.error("audit and reuse require --watch and at least one --control-input")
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
