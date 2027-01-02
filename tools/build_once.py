"""Build one trusted test bundle for ready callers, then test private copies."""

import argparse
import errno
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import threading
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from admit import fingerprint
import exact
from replay import borrow_objects


def requests(data, follow=None, open_pr=None):
    if not isinstance(data, list) or not 1 <= len(data) <= 1024:
        raise ValueError("expected a nonempty list of requests")
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("expected a request")
        if "share_group" in item and "joint_group" in item:
            raise ValueError("choose exact sharing or a joint verdict")
        for field in ("share_group", "joint_group"):
            if field in item and (
                not isinstance(item[field], str)
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,96}", item[field])
            ):
                raise ValueError("expected a nonempty test sharing group")
        if "pr_head" in item and (
            not open_pr
            or not isinstance(item["pr_head"], str)
            or not re.fullmatch("[a-f0-9]{40}", item["pr_head"])
            or item.get("head", item["pr_head"]) != item["pr_head"]
        ):
            raise ValueError("expected the requested PR head and --open-pr")
        extra = set(item) - {"id", "tests", "share_group", "joint_group", "pr_head"}
        if not {"id", "tests"} <= set(item):
            raise ValueError("expected id and tests")
        if extra and (
            follow is None
            or extra not in ({"ref", "head"}, {"ref", "head", "base_ref", "tree"})
        ):
            raise ValueError("expected id and tests with optional branch pins")
        for field in extra:
            value = item[field]
            pattern = (
                r"refs/(?:heads|remotes)/[A-Za-z0-9._/-]+"
                if field in ("ref", "base_ref")
                else r"[a-f0-9]{40}(?:[a-f0-9]{24})?"
            )
            if not isinstance(value, str) or not re.fullmatch(pattern, value):
                raise ValueError("expected a full branch ref or object ID")
        if "tree" in extra and len(item["tree"]) != len(item["head"]):
            raise ValueError("mixed object formats")
        key, names = item["id"], item["tests"]
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,96}", key)
            or key in seen
            or not isinstance(names, list)
            or not all(isinstance(n, str) for n in names)
            or not exact.valid_selection(names)
        ):
            raise ValueError("need unique request IDs and exact test names")
        seen.add(key)
    if len({item["tree"] for item in data if "tree" in item}) > 1:
        raise ValueError("one build requires one expected tree")
    if open_pr is not None and (
        not re.fullmatch(
            r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*/[1-9][0-9]*", open_pr
        )
        or len({item["pr_head"] for item in data if "pr_head" in item}) != 1
    ):
        raise ValueError("expected owner/repo/number and one requested PR head")
    return data


def pr_admission(pr, head):
    """Read the current state for callers following one open PR."""
    repo, number = pr.rsplit("/", 1)
    try:
        row = json.loads(
            subprocess.check_output(
                [
                    "gh",
                    "api",
                    "--hostname",
                    "github.com",
                    f"repos/{repo}/pulls/{number}",
                ],
                stderr=subprocess.PIPE,
                timeout=10,
            )
        )
        state, current = row["state"], row["head"]["sha"]
        if (
            type(row["number"]) is int
            and row["number"] == int(number)
            and row["base"]["repo"]["full_name"].lower() == repo.lower()
            and state in ("open", "closed")
            and re.fullmatch("[a-f0-9]{40}", current)
        ):
            if state == "open" and current == head:
                return None
            return dict(status="stale", pr=pr, state=state, current=current)
    except (
        OSError,
        subprocess.SubprocessError,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        pass
    return dict(status="inconclusive", pr=pr)


class Projections:
    """Share only the Git calculation for immutable commits in this batch."""

    def __init__(self, source):
        self.source = source
        self.trees = {}
        self.lock = threading.Lock()

    def tree(self, base, head):
        with self.lock:
            if (base, head) not in self.trees:
                if any(
                    name in os.environ
                    for name in (
                        "GIT_DIR",
                        "GIT_COMMON_DIR",
                        "GIT_WORK_TREE",
                        "GIT_OBJECT_DIRECTORY",
                        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                        "GIT_INDEX_FILE",
                    )
                ):
                    raise ValueError("use a clean Git environment")
                with tempfile.TemporaryDirectory() as folder:
                    repo = Path(folder) / "scratch"
                    borrow_objects(repo, self.source.resolve())
                    result = subprocess.run(
                        ["git", "-C", repo, "merge-tree", "--write-tree", base, head],
                        capture_output=True,
                        timeout=15,
                    )
                    if result.returncode not in (0, 1):
                        raise ValueError("cannot project merge")
                    oid = result.stdout.partition(b"\n")[0].decode("ascii")
                    if len(oid) != len(head) or not re.fullmatch("[0-9a-f]+", oid):
                        raise ValueError("missing merge tree")
                    self.trees[base, head] = oid if result.returncode == 0 else None
            return self.trees[base, head]


def tips(root, item):
    refs = [item["ref"]]
    if "base_ref" in item:
        refs.append(item["base_ref"])
    ids = subprocess.check_output(
        [
            "git",
            "--git-dir",
            str(root / ".git"),
            "show-ref",
            "--verify",
            "--hash",
            *refs,
        ],
        text=True,
        stderr=subprocess.PIPE,
        timeout=5,
    ).splitlines()
    if len(ids) != len(refs) or any(
        len(oid) != len(item["head"]) or not re.fullmatch("[a-f0-9]+", oid)
        for oid in ids
    ):
        raise ValueError("unavailable branch")
    return ids


def obsolete(args, item):
    if "ref" not in item:
        return None
    try:
        ids = tips(args.follow, item)
        if ids[0] != item["head"]:
            return dict(**item, status="stale", current=ids[0])
        if "base_ref" in item:
            projected = args.projections.tree(ids[1], ids[0])
            if tips(args.follow, item) != ids:
                return dict(**item, status="inconclusive")
            if projected is None:
                return dict(**item, status="merge-conflict", base=ids[1])
            if projected != item["tree"]:
                return dict(**item, status="stale", base=ids[1], projected=projected)
    except (OSError, subprocess.SubprocessError, ValueError):
        return dict(**item, status="inconclusive")
    return None


def observe(args, digest, names):
    try:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "bundle"
            shutil.copytree(args.root, root, symlinks=True)
            if fingerprint(root) != digest:
                return dict(status="stale")
            rows = exact.execute(
                args.language, root / args.artifact, names, args.timeout
            )
            if fingerprint(root) != digest or fingerprint(args.root) != digest:
                return dict(status="stale")
            if sorted(n for n, _ in rows) != sorted(names):
                raise ValueError("wrong test selection")
            failed = [n for n, ok in rows if not ok]
            return dict(status="failed" if failed else "observed-pass", failed=failed)
    except (OSError, ValueError, KeyError, ET.ParseError, subprocess.SubprocessError):
        return dict(status="inconclusive")


def check_group(args, digest, group):
    # A queued consumer can expire independently of its peers. No chosen
    # leader owns the observation or supplies another request's branch pins.
    current, results = local_admission(args, group)
    if current:
        first = current[0]
        if "joint_group" in first:
            # Only live obligations contribute. A peer failure blocks the
            # entire joint verdict, even for callers with disjoint names.
            names = list(dict.fromkeys(n for item in current for n in item["tests"]))
            evidence = observe(args, digest, names)
            evidence.update(attempt=first["id"], joint_tests=names)
        else:
            evidence = observe(args, digest, first["tests"])
            if "share_group" in first:
                evidence["attempt"] = first["id"]
        results.extend((item, dict(**item, **evidence)) for item in current)
    return results


def require_empty(root):
    if root.is_symlink() or (root.exists() and any(root.iterdir())):
        raise ValueError("use a fresh output directory")


def local_admission(args, items):
    # Only share a live decision within this admission. Keep IDs, test
    # selections and PR lifetimes out of the shared result.
    decisions = {}
    ready, rejected = [], []
    for item in items:
        if "ref" in item:
            pin = {k: item[k] for k in ("ref", "head", "base_ref", "tree") if k in item}
            key = tuple(pin.items())
            if key not in decisions:
                decisions[key] = obsolete(args, pin)
            if result := decisions[key]:
                rejected.append((item, {**item, **result}))
                continue
        ready.append(item)
    return ready, rejected


def partition(args, items, *, check_pr):
    ready, dropped = local_admission(args, items)
    rejected = [row for _, row in dropped]
    head = next((item["pr_head"] for item in ready if "pr_head" in item), None)
    if check_pr and head:
        if rejection := pr_admission(args.open_pr, head):
            rejected.extend(
                dict(**item, **rejection) for item in ready if "pr_head" in item
            )
            ready = [item for item in ready if "pr_head" not in item]
        # The network read can outlive any local pin, including a peer's.
        ready, dropped = local_admission(args, ready)
        rejected.extend(row for _, row in dropped)
    return ready, rejected


def lock_owner(file):
    # Only the submitter keeps this descriptor open. Launchers do not inherit
    # it, and process exit releases it even on an unhandled signal.
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def require_owner(folder):
    with (folder / "owner").open("r+b") as file:
        try:
            lock_owner(file)
        except BlockingIOError:
            return
        except PermissionError as error:
            if os.name == "nt" and error.errno == errno.EACCES:
                return
            raise
    raise SystemExit("CAT submitter exited before build dispatch")


def dispatch(folder, command):
    # The queue must invoke us exactly once in the original workspace.
    with (folder / "started").open("x"):
        pass
    require_owner(folder)
    data = json.loads((folder / "input").read_bytes())
    if Path.cwd() != Path(data["cwd"]):
        raise ValueError("queue changed working directory")
    follow = Path(data["follow"]) if data["follow"] else None
    args = argparse.Namespace(
        root=Path(data["root"]),
        follow=follow,
        projections=Projections(follow),
        open_pr=data["pr"],
    )
    require_empty(args.root)
    ready, rejected = partition(args, data["items"], check_pr=True)
    (folder / "rejected").write_text(json.dumps(rejected))
    if ready:
        # A branch projection or network query can outlive the submitter.
        require_owner(folder)
        subprocess.run(command, check=True, stdout=sys.stderr)
    (folder / "finished").touch()


def queued_build(args, command, items):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        data = dict(
            items=items,
            cwd=str(Path.cwd()),
            root=str(args.root),
            follow=str(args.follow) if args.follow else None,
            pr=args.open_pr,
        )
        (folder / "input").write_text(json.dumps(data))
        with (folder / "owner").open("x+b") as owner:
            lock_owner(owner)
            launcher = subprocess.run(
                [
                    *args.queue,
                    sys.executable,
                    Path(__file__).resolve(),
                    "--dispatch",
                    folder,
                    *command,
                ],
                stdout=sys.stderr,
            )
        # A failed compiler does not undo an earlier admission decision.
        rejected = json.loads((folder / "rejected").read_bytes())
        yield from rejected
        launcher.check_returncode()
        if not (folder / "finished").is_file():
            raise ValueError("queue returned without completing the build")
        return rejected


def run(args, command, items):
    require_empty(args.root)
    if any("base_ref" in item for item in items):
        args.projections = Projections(args.follow)
    queue = getattr(args, "queue", None)
    ready, rejected = partition(args, items, check_pr=not queue)
    yield from rejected
    if not ready:
        return
    if queue:
        # A fixed reviewer still needs the slot. Only spend an extra read
        # when it could eliminate the whole ticket. Dispatch remains final.
        if getattr(args, "screen_pr", False) and all("pr_head" in r for r in ready):
            result = pr_admission(args.open_pr, ready[0]["pr_head"])
            if result and result["status"] == "stale":
                for item in ready:
                    yield dict(**item, **result)
                return
        rejected = yield from queued_build(args, command, ready)
        dropped = {row["id"] for row in rejected}
        ready = [item for item in ready if item["id"] not in dropped]
        if not ready:
            return
    else:
        subprocess.run(command, check=True, stdout=sys.stderr)
    digest = fingerprint(args.root)
    if not (args.root / args.artifact).is_file():
        raise ValueError("build did not produce the requested executable")
    groups = {}
    for item in ready:
        if "joint_group" in item:
            key = ("joint", item["joint_group"])
        elif "share_group" in item:
            key = ("exact", item["share_group"], tuple(item["tests"]))
        else:
            key = item["id"]
        groups.setdefault(key, []).append(item)
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        jobs = [
            pool.submit(check_group, args, digest, group) for group in groups.values()
        ]
        for job in as_completed(jobs):
            for item, row in job.result():
                if row["status"] == "observed-pass":
                    if changed := obsolete(args, item):
                        if "attempt" in row:
                            changed["attempt"] = row["attempt"]
                        row = changed
                yield dict(bundle=digest, **row)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=("rust", "csharp"))
    parser.add_argument("root", type=Path)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("requests", type=Path)
    parser.add_argument(
        "--follow", type=Path, help="trusted checkout with consumer branch refs"
    )
    parser.add_argument(
        "--open-pr",
        help="check OWNER/REPO/NUMBER on GitHub at dispatch for pr_head callers",
    )
    parser.add_argument(
        "--screen-pr",
        action="store_true",
        help="skip queue entry if every remaining request has already expired on GitHub",
    )
    parser.add_argument("--queue", help="trusted local launcher prefix as a JSON array")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument(
        "--timeout", type=int, default=120, help="seconds per test process"
    )
    if "--" not in argv or argv[-1] == "--":
        parser.error("append -- and a trusted build command")
    split = argv.index("--")
    args = parser.parse_args(argv[:split])
    if args.screen_pr and not (args.queue and args.open_pr):
        parser.error("--screen-pr requires --queue and --open-pr")
    if (
        args.artifact.is_absolute()
        or ".." in args.artifact.parts
        or min(args.jobs, args.timeout) < 1
    ):
        parser.error("use a relative artifact and positive limits")
    try:
        if args.queue is not None:
            args.queue = json.loads(args.queue)
            if (
                not isinstance(args.queue, list)
                or not args.queue
                or not all(isinstance(word, str) and word for word in args.queue)
            ):
                raise ValueError("invalid queue prefix")
        items = requests(
            json.loads(args.requests.read_bytes()), args.follow, args.open_pr
        )
        outcomes = set()
        for result in run(args, argv[split + 1 :], items):
            print(json.dumps(result), flush=True)
            outcomes.add(result["status"])
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as error:
        print(f"No build evidence ({type(error).__name__})", file=sys.stderr)
        return 2
    if outcomes - {"failed", "observed-pass"}:
        return 2
    return int("failed" in outcomes)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--dispatch"]:
        dispatch(Path(sys.argv[2]), sys.argv[3:])
    else:
        sys.exit(main(sys.argv[1:]))
