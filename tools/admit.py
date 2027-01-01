"""One trusted host, one immutable test bundle, overlapping advisory requests."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import itertools
import json
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench" / "swarm"))
from cohort import cpu, digest, execute  # noqa: E402
import exact  # noqa: E402


def fingerprint(root):
    h = hashlib.sha256()

    def entries(folder):
        for path in sorted(folder.iterdir()):
            yield path
            if path.is_dir() and not path.is_symlink():
                yield from entries(path)

    if root.is_symlink():
        raise ValueError("bundle root changed")
    for path in entries(root):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError("use a regular, self-contained bundle")
        entry = (
            str(path.relative_to(root)),
            path.stat().st_mode,
            None if path.is_dir() else digest(path),
        )
        h.update(json.dumps(entry).encode())
    return h.hexdigest()


def listed_names(args):
    artifact = args.root / args.artifact
    if args.language == "csharp":
        expected, cases = exact.read_inventory(args.root / args.cases)
        if digest(artifact) != expected:
            raise ValueError("inventory belongs to another assembly")
        return {method for method, _ in cases.values()}
    with tempfile.TemporaryDirectory() as folder:
        output = subprocess.run(
            [str(artifact), "--list"],
            cwd=folder,
            text=True,
            capture_output=True,
            check=True,
            timeout=args.timeout,
        ).stdout
    lines = output.strip().splitlines()
    tests = [line[:-6] for line in lines if line.endswith(": test")]
    benches = sum(line.endswith(": benchmark") for line in lines)
    if (
        not tests
        or len(set(tests)) != len(tests)
        or len(lines) != len(tests) + benches + 2
        or lines[-2] != ""
        or not re.fullmatch(rf"{len(tests)} tests?, {benches} benchmarks?", lines[-1])
    ):
        raise ValueError("incomplete libtest listing")
    return set(tests)


def checkout_head(root):
    # A removed worktree must not silently resolve to its enclosing repository.
    try:
        return subprocess.check_output(
            [
                "git",
                "--git-dir",
                str(root / ".git"),
                "rev-parse",
                "--verify",
                "HEAD^{commit}",
            ],
            text=True,
            stderr=subprocess.PIPE,
            timeout=5,
        ).strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


class Admission:
    def __init__(
        self,
        bundle,
        limit,
        emit,
        *,
        independent=False,
        recheck=None,
        listed=None,
        checkouts=None,
    ):
        self.checkouts = checkouts
        self.pins = {}
        self.fields = {"id", "test", "bundle"}
        if checkouts:
            self.fields.update(("checkout", "head"))
        self.listed = listed
        self.recheck = None if independent else recheck
        self.passes = {}
        self.independent = independent
        self.bundle = bundle
        self.limit = limit
        self.emit = emit
        self.seen = set()
        self.pending = {}
        self.running = {}
        self.ids = itertools.count(1)
        self.disabled = False

    def request(self, event):
        # The host may already have several selections before the first slot
        # opens. Queue the whole line before serve() starts any of its tests.
        if isinstance(event, dict) and set(event) == {"ready"}:
            items = event["ready"]
            if (
                not isinstance(items, list)
                or not 1 <= len(items) <= 1024
                or any(
                    not isinstance(item, dict) or set(item) != self.fields
                    for item in items
                )
            ):
                return self.emit(status="invalid")
            # No member of a ready submission runs until its names are
            # checked. A corrected request must still prove the whole set.
            missing = self.listed is not None and any(
                isinstance(item["test"], str)
                and item["bundle"] == self.bundle
                and item["test"] not in self.listed
                for item in items
            )
            for item in items:
                self.single(item, hold=missing)
            return
        self.single(event)

    def single(self, event, *, hold=False):
        if not isinstance(event, dict):
            return self.emit(status="invalid")
        key = event.get("id")
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", key):
            return self.emit(status="invalid")
        if set(event) == {"id", "withdraw"} and event["withdraw"] is True:
            for members in [self.pending, *(r[1] for r in self.running.values())]:
                if members.pop(key, None) is not None:
                    self.pins.pop(key, None)
                    return self.emit(id=key, status="withdrawn")
            return self.emit(id=key, status="absent")
        if key in self.seen:
            return self.emit(id=key, status="duplicate-id")
        self.seen.add(key)
        name = event.get("test")
        if (
            set(event) != self.fields
            or not isinstance(name, str)
            or len(name) > 512
            or not re.fullmatch(r"[a-zA-Z_]\w*(?:(?:\.|::)\w+)*", name)
        ):
            return self.emit(id=key, status="invalid")
        if self.disabled or event["bundle"] != self.bundle:
            return self.emit(id=key, status="stale")
        if self.listed is not None and name not in self.listed:
            return self.emit(id=key, test=name, status="unlisted")
        if hold:
            return self.emit(id=key, test=name, status="not-admitted")
        if self.checkouts:
            label, head = event["checkout"], event["head"]
            if (
                not isinstance(label, str)
                or label not in self.checkouts
                or not isinstance(head, str)
                or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", head)
            ):
                return self.emit(id=key, status="invalid")
            self.pins[key] = self.checkouts[label], head
        for run, (names, members) in self.running.items():
            if not self.independent and name in names:
                members[key] = name
                return self.emit(id=key, status="joined", run=run)
        self.pending[key] = name
        self.emit(id=key, status="queued")

    def check_members(self, members, *, final=False):
        # Read each consumer checkout once at this boundary. A moved
        # consumer cannot invalidate the bundle or cancel anybody else's work.
        if not self.checkouts:
            return
        current = {}
        for key in list(members):
            root, head = self.pins[key]
            if root not in current:
                current[root] = checkout_head(root)
            if current[root] != head:
                del members[key]
                del self.pins[key]
                self.emit(id=key, status="stale" if current[root] else "inconclusive")
            elif final:
                del self.pins[key]

    def start(self):
        if self.independent:
            key = next(iter(self.pending))
            members = {key: self.pending[key]}
            names = [self.pending[key]]
        else:
            names = list(dict.fromkeys(self.pending.values()))[: self.limit]
            selected = set(names)
            members = {k: v for k, v in self.pending.items() if v in selected}
        for k in members:
            del self.pending[k]
        self.check_members(members)
        if not members:
            return None
        names = list(dict.fromkeys(members.values()))
        run = next(self.ids)
        self.running[run] = (names, members)
        self.emit(run=run, status="admitted", tests=names, requests=list(members))
        return run, names

    def invalidate(self):
        self.disabled = True
        self.passes.clear()
        for key in self.pending:
            self.pins.pop(key, None)
            self.emit(id=key, status="stale")
        self.pending.clear()

    def reuse_pending(self):
        # Never assemble a combined pass out of separate successful runs.
        if not self.passes or not self.pending:
            return False
        names = tuple(dict.fromkeys(self.pending.values()))
        run = self.passes.get(names)
        if run is None:
            return False
        try:
            current = self.recheck()
        except (OSError, ValueError):
            current = None
        if current != self.bundle:
            self.invalidate()
            return True
        self.check_members(self.pending, final=True)
        for key, name in self.pending.items():
            self.emit(id=key, test=name, run=run, status="observed-pass", reused=True)
        self.pending.clear()
        return True

    def finish(self, run, status, **metrics):
        names, members = self.running.pop(run)
        if status == "stale":
            self.invalidate()
        if self.disabled:
            status = "stale"
        if self.recheck is not None:
            if status == "observed-pass":
                self.passes[tuple(names)] = run
            else:
                # A contradictory or incomplete observation ends reuse for
                # this session. Later passes cannot silently re-enable it.
                self.passes.clear()
                self.recheck = None
        self.emit(run=run, status="finished", outcome=status, tests=names, **metrics)
        self.check_members(members, final=True)
        for key, name in members.items():
            self.emit(id=key, test=name, run=run, status=status)


def bundle_key(args):
    tree = fingerprint(args.root)
    if args.cases is None:
        return tree
    # A bundle can hold several assemblies and inventories. Bind the
    # selection as well as the contents to the worker's advertised key.
    identity = [tree, str(args.artifact), str(args.cases)]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def verify(args, bundle, names):
    if bundle_key(args) != bundle:
        return "stale"
    artifact = args.root / args.artifact
    try:
        if args.cases is None:
            execute(args.language, artifact, names, time.monotonic(), args.timeout)
            result = "observed-pass"
        else:
            cases = exact.case_inventory(
                args.root / args.cases, artifact, names, subset=True
            )
            rows = exact.execute("csharp", artifact, names, args.timeout, cases)
            if sorted(name for name, _ in rows) != sorted(
                name for name, _ in cases.values()
            ):
                raise ValueError("missing or unexpected cases")
            result = "observed-pass" if all(ok for _, ok in rows) else "nonzero"
    except subprocess.CalledProcessError:
        result = "nonzero"
    except Exception:
        result = "inconclusive"
    return result if bundle_key(args) == bundle else "stale"


def measured(args, bundle, names, started):
    # One task at a time in each process. A thread pool would count other
    # workers' children in these deltas, sometimes several times.
    begin = time.monotonic()
    before = cpu()
    driver = time.process_time()
    status = verify(args, bundle, names)
    return status, dict(
        started=begin - started,
        ended=time.monotonic() - started,
        child_cpu=cpu() - before,
        worker_cpu=time.process_time() - driver,
    )


def available(events, limit):
    # Block only for the first event. Bound the drain even under a steady
    # stream, and handle completions before accepting any later subscribers.
    kind, value = events.get()
    yield kind, value
    if limit == 1:
        return
    for _ in range(63):
        if kind != "request" or isinstance(value, dict) and "ready" in value:
            return
        try:
            kind, value = events.get_nowait()
        except queue.Empty:
            return
        yield kind, value


def serve(args):
    started = time.monotonic()
    # When the caller already knows the build, verify() still reads the
    # entire bundle immediately before execution and again at completion.
    bundle = args.expected_bundle or bundle_key(args)
    listed = listed_names(args) if getattr(args, "screen_names", False) else None
    events = queue.Queue()

    def emit(**fields):
        print(
            json.dumps(dict(seconds=time.monotonic() - started, **fields)), flush=True
        )

    state = Admission(
        bundle,
        args.limit,
        emit,
        independent=args.independent,
        listed=listed,
        checkouts=getattr(args, "checkouts", None),
        recheck=(lambda: bundle_key(args)) if args.reuse_passes else None,
    )

    def read():
        try:
            for line in sys.stdin:
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    event = None
                events.put(("request", event))
        finally:
            events.put(("end", None))

    threading.Thread(target=read, daemon=True).start()
    emit(
        status="ready",
        bundle=bundle,
        metered=args.meter,
        independent=args.independent,
        **({"expected_only": True} if args.expected_bundle else {}),
    )
    ended = False
    if args.meter:
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor

        executor = ProcessPoolExecutor(
            max_workers=args.jobs, mp_context=multiprocessing.get_context("spawn")
        )
    else:
        executor = ThreadPoolExecutor(max_workers=args.jobs)
    with executor as pool:
        while not ended or state.running or state.pending:
            for kind, value in available(events, args.limit):
                if kind == "end":
                    ended = True
                elif kind == "request":
                    state.request(value)
                else:
                    run, future = value
                    if future.exception():
                        state.finish(run, "stale")
                    elif args.meter:
                        status, metrics = future.result()
                        state.finish(run, status, **metrics)
                    else:
                        state.finish(run, future.result())
            while state.pending:
                if state.reuse_pending() or len(state.running) >= args.jobs:
                    break
                selection = state.start()
                if selection is None:
                    continue
                run, names = selection
                if args.meter:
                    task = pool.submit(measured, args, bundle, names, started)
                else:
                    task = pool.submit(verify, args, bundle, names)
                task.add_done_callback(lambda f, r=run: events.put(("done", (r, f))))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("language", choices=["rust", "csharp"])
    p.add_argument("root", type=Path)
    p.add_argument("artifact", type=Path)
    p.add_argument(
        "--cases", type=Path, help="reviewed C# inventory relative to the bundle"
    )
    p.add_argument(
        "--screen-names",
        action="store_true",
        help="isolate unlisted requests using libtest or reviewed C# cases",
    )
    p.add_argument(
        "--follow",
        nargs=2,
        action="append",
        metavar=("LABEL", "ROOT"),
        help="require each request to follow a named checkout HEAD",
    )
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("--limit", type=int, default=1)
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument(
        "--meter", action="store_true", help="measure CPU in isolated worker processes"
    )
    p.add_argument(
        "--independent",
        action="store_true",
        help="run each request separately for comparison",
    )
    p.add_argument(
        "--reuse-passes",
        action="store_true",
        help="reuse an identical passing group in this immutable session after rechecking inputs",
    )
    p.add_argument(
        "--expected-bundle",
        help="use a known bundle digest for routing, verify before running any test",
    )
    args = p.parse_args()
    args.checkouts = {}
    for label, folder in args.follow or []:
        if label in args.checkouts or not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", label):
            p.error("supply distinct checkout labels")
        args.checkouts[label] = Path(folder).absolute()
    if args.expected_bundle is not None and not re.fullmatch(
        r"[0-9a-f]{64}", args.expected_bundle
    ):
        p.error("expected a lowercase SHA-256 bundle digest")
    if args.independent and args.reuse_passes:
        p.error("independent requests require fresh executions")
    if args.independent and args.limit != 1:
        p.error("independent requests require --limit 1")
    args.root = args.root.resolve(strict=True)
    if args.cases is not None and (
        args.language != "csharp"
        or args.cases.is_absolute()
        or ".." in args.cases.parts
        or not (args.root / args.cases).is_file()
    ):
        p.error("--cases requires a C# inventory inside the bundle")
    if (
        args.artifact.is_absolute()
        or ".." in args.artifact.parts
        or not (args.root / args.artifact).is_file()
        or not 1 <= args.limit <= 64
        or min(args.jobs, args.timeout) < 1
    ):
        p.error(
            "supply a relative test artifact, positive limits and batch size 1 to 64"
        )
    if args.screen_names and (
        args.expected_bundle or (args.language == "csharp" and args.cases is None)
    ):
        p.error("--screen-names requires startup hashing and reviewed cases for C#")
    try:
        serve(args)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        p.error(f"worker failed ({type(error).__name__})")
