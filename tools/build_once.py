"""Build one trusted test bundle for ready callers, then test private copies."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from admit import fingerprint
import exact


def requests(data):
    if not isinstance(data, list) or not 1 <= len(data) <= 1024:
        raise ValueError("expected a nonempty list of requests")
    seen = set()
    for item in data:
        if not isinstance(item, dict) or set(item) != {"id", "tests"}:
            raise ValueError("expected id and tests")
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
    return data


def check(args, digest, item):
    names = item["tests"]
    try:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "bundle"
            shutil.copytree(args.root, root, symlinks=True)
            if fingerprint(root) != digest:
                return dict(**item, status="stale")
            rows = exact.execute(
                args.language, root / args.artifact, names, args.timeout
            )
            if fingerprint(root) != digest or fingerprint(args.root) != digest:
                return dict(**item, status="stale")
            if sorted(n for n, _ in rows) != sorted(names):
                raise ValueError("wrong test selection")
            failed = [n for n, ok in rows if not ok]
            return dict(
                **item, status="failed" if failed else "observed-pass", failed=failed
            )
    except (OSError, ValueError, KeyError, ET.ParseError, subprocess.SubprocessError):
        return dict(**item, status="inconclusive")


def run(args, command, items):
    # Never let a successful no-op present an old executable as a new build.
    if args.root.is_symlink() or (args.root.exists() and any(args.root.iterdir())):
        raise ValueError("use a fresh output directory")
    subprocess.run(command, check=True, stdout=sys.stderr)
    digest = fingerprint(args.root)
    if not (args.root / args.artifact).is_file():
        raise ValueError("build did not produce the requested executable")
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        jobs = [pool.submit(check, args, digest, item) for item in items]
        for job in as_completed(jobs):
            yield dict(bundle=digest, **job.result())


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=("rust", "csharp"))
    parser.add_argument("root", type=Path)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("requests", type=Path)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument(
        "--timeout", type=int, default=120, help="seconds per test process"
    )
    if "--" not in argv or argv[-1] == "--":
        parser.error("append -- and a trusted build command")
    split = argv.index("--")
    args = parser.parse_args(argv[:split])
    if (
        args.artifact.is_absolute()
        or ".." in args.artifact.parts
        or min(args.jobs, args.timeout) < 1
    ):
        parser.error("use a relative artifact and positive limits")
    try:
        items = requests(json.loads(args.requests.read_bytes()))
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
    sys.exit(main(sys.argv[1:]))
