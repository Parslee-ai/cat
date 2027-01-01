"""Check a group of trusted worktrees before their staged changes are committed."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench" / "swarm"))
from replay import batch, borrow_objects, git, snapshot  # noqa: E402


def read_index(path):
    head = snapshot(path, "HEAD")
    # Binary patch keeps paths and blob data out of process arguments and logs.
    patch = subprocess.run(
        [
            "git",
            "-C",
            path,
            "diff",
            "--cached",
            "--binary",
            "--full-index",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--no-relative",
            "--submodule=short",
            "--ignore-submodules=none",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            head,
            "--",
        ],
        capture_output=True,
        check=True,
    ).stdout
    if git(path, "ls-files", "--unmerged").stdout or snapshot(path, "HEAD") != head:
        raise ValueError("unmerged or moving worktree")
    return head, patch


def materialize(repo, head, patch):
    if not patch:
        return head
    git(repo, "read-tree", head)
    subprocess.run(
        [
            "git",
            "-C",
            repo,
            "apply",
            "--cached",
            "--binary",
            "--whitespace=nowarn",
            "-",
        ],
        input=patch,
        capture_output=True,
        check=True,
    )
    tree = git(repo, "write-tree").stdout.strip()
    return git(
        repo,
        "-c",
        "user.name=Trial",
        "-c",
        "user.email=trial@example.invalid",
        "commit-tree",
        tree,
        "-p",
        head,
        "-m",
        "staged snapshot",
    ).stdout.strip()


def inspect_group(paths, base, command, **options):
    # A hook can export its real index. Never let read-tree or apply inherit it.
    if any(
        k in os.environ
        for k in (
            "GIT_DIR",
            "GIT_COMMON_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_NAMESPACE",
        )
    ):
        raise ValueError("run outside a Git hook or redirected repository")
    started = time.monotonic()
    roots = [
        Path(git(p, "rev-parse", "--show-toplevel").stdout.rstrip("\n")).resolve()
        for p in paths
    ]
    common = {
        git(p, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout
        for p in roots
    }
    if len(common) != 1 or len(set(roots)) != len(roots) or not 2 <= len(roots) <= 8:
        raise ValueError("supply two to eight distinct worktrees of one repository")

    def capture():
        return snapshot(roots[0], base), [read_index(p) for p in roots]

    pinned, inputs = capture()
    with tempfile.TemporaryDirectory() as d:
        repo = Path(d) / "scratch"
        borrow_objects(repo, roots[0])
        heads = [materialize(repo, *item) for item in inputs]
        sources = [
            dict(
                parent=parent,
                staged=bool(patch),
                tree=git(repo, "rev-parse", h + "^{tree}").stdout.strip(),
            )
            for h, (parent, patch) in zip(heads, inputs)
        ]
        if len({s["tree"] for s in sources}) != len(sources):
            raise ValueError("duplicate participant trees")
        result = batch(repo, pinned, heads, command, **options)
    try:
        fresh = capture() == (pinned, inputs)
    except (ValueError, OSError, subprocess.CalledProcessError):
        fresh = False
    if not fresh:
        result = dict(result="stale", current=False, base=pinned)
    return dict(result, sources=sources, total_seconds=time.monotonic() - started)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--worktree", dest="paths", type=Path, action="append", required=True
    )
    p.add_argument("--base", required=True)
    p.add_argument(
        "--stop-on-conflict",
        action="store_true",
        help="skip advisory checks if Git cannot compose the group or a control (except during audit)",
    )
    p.add_argument("--objects", action="store_true")
    p.add_argument("--timeout", type=int, default=120)
    p.add_argument("--jobs", type=int, default=2)
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = p.parse_args()
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if not args.command or min(args.jobs, args.timeout) < 1:
        p.error("supply a trusted check and positive limits")
    try:
        result = inspect_group(**vars(args))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        result = dict(result="inconclusive", current=False, error=type(error).__name__)
    print(json.dumps(result))
    return {"pass": 0, "interaction": 1, "merge-conflict": 1}.get(result["result"], 2)


if __name__ == "__main__":
    sys.exit(main())
