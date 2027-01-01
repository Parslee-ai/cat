"""Measure concurrent synchronous callers of admit.py on a trusted bundle."""

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

from cohort import cpu

TOOLS = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
from waits import Waits  # noqa: E402


def measure(command, selections, together):
    """All selections are ready. Keep a distinct receipt per requested name."""
    started = time.monotonic()
    before = cpu()
    if not isinstance(selections, dict) or not 1 <= len(selections) <= 32:
        raise ValueError("expected 1 to 32 callers")
    meter = Waits(selections)
    groups = {}
    expected = {}
    for actor, names in selections.items():
        if not isinstance(names, list) or not names:
            raise ValueError("expected a nonempty selection")
        groups[actor] = []
        for name in names:
            if not isinstance(name, str) or not name:
                raise ValueError("expected a test name")
            key = str(len(expected))
            expected[key] = name
            groups[actor].append(key)
    if len(expected) > 1024:
        raise ValueError("too many requests for one ready list")

    replies = {key: Future() for key in expected}
    barrier = threading.Barrier(len(groups) + 1, timeout=15)

    def caller(actor):
        barrier.wait()
        with meter.waiting(actor):
            for key in groups[actor]:
                replies[key].result()

    runs = []
    passed = {}
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as worker, ThreadPoolExecutor(len(groups)) as pool:
        ready = json.loads(worker.stdout.readline())
        if ready["status"] != "ready":
            raise ValueError("worker unavailable")
        bundle = ready["bundle"]
        tasks = [pool.submit(caller, actor) for actor in groups]
        try:
            barrier.wait()
            for keys in ([list(expected)] if together else groups.values()):
                items = [dict(id=k, test=expected[k], bundle=bundle) for k in keys]
                print(json.dumps(dict(ready=items)), file=worker.stdin)
            worker.stdin.close()
            for line in worker.stdout:
                event = json.loads(line)
                status = event["status"]
                if status in ("queued", "joined", "admitted"):
                    continue
                if status == "finished":
                    run = event["run"]
                    if event["outcome"] != "observed-pass" or run in passed:
                        raise ValueError("invalid physical result")
                    passed[run] = event["tests"]
                    runs.append(event)
                    continue
                key = event["id"]
                if (
                    status != "observed-pass"
                    or event["test"] != expected[key]
                    or expected[key] not in passed[event["run"]]
                ):
                    raise ValueError("unexpected result for request " + key)
                replies[key].set_result(event["run"])
        finally:
            for reply in replies.values():
                if not reply.done():
                    reply.set_exception(ValueError("missing receipt"))
        for task in tasks:
            task.result()
        if worker.wait():
            raise ValueError("worker failed")
    return dict(
        bundle=bundle, together=together, elapsed=time.monotonic() - started,
        child_cpu=cpu() - before, runs=runs, requests=groups,
        receipts={key: f.result() for key, f in replies.items()}, **meter.report(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=["rust", "csharp"])
    parser.add_argument("root")
    parser.add_argument("artifact")
    parser.add_argument("selections", type=Path)
    parser.add_argument("--together", action="store_true")
    args = parser.parse_args()
    command = [
        sys.executable, TOOLS / "admit.py", args.language, args.root, args.artifact,
        "--jobs", "2", "--limit", "4",
    ]
    selections = json.loads(args.selections.read_text())
    print(json.dumps(measure(command, selections, args.together)))
