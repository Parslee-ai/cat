"""Find conflicting examples in staged test data before starting either build."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys


def scalar(value):
    # Python would otherwise equate True and 1. Avoid rounding exact prices.
    if type(value) not in (str, int, bool, type(None)):
        raise ValueError("expected a scalar with no floating point conversion")
    return type(value), value


def compare(drafts):
    seen = {}
    conflicts = []
    overlap = 0
    for author, rows in enumerate(drafts):
        if type(rows) is not list or not rows:
            raise ValueError("empty or invalid fixture")
        for index, row in enumerate(rows):
            if type(row) is not list or len(row) != 3:
                raise ValueError("expected [contract,input,expected]")
            scope, argument, answer = row
            if type(scope) is not str or not scope.strip():
                raise ValueError("missing contract")
            key = scope, scalar(argument)
            answer = scalar(answer)
            claims = seen.setdefault(key, {})
            if author in claims:
                raise ValueError("ambiguous example within one draft")
            for other, (position, previous) in claims.items():
                overlap += 1
                if previous != answer:
                    conflicts.append([[other, position], [author, index]])
            claims[author] = index, answer
    result = "disagreement" if conflicts else "overlap" if overlap else "disjoint"
    return dict(result=result, comparisons=overlap, conflicts=conflicts)


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], stderr=subprocess.PIPE)


def inspect(drafts):
    if any(
        name in os.environ
        for name in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_COMMON_DIR",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        )
    ):
        raise ValueError("redirected repository")
    roots = [Path(path).resolve() for path, _ in drafts]
    if not 2 <= len(roots) <= 32:
        raise ValueError("supply two to 32 drafts")
    if (
        len(
            {
                git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
                for root in roots
            }
        )
        != 1
    ):
        raise ValueError("different repositories")

    def pin():
        return [
            (
                git(root, "rev-parse", "HEAD").decode().strip(),
                git(root, "write-tree").decode().strip(),
            )
            for root in roots
        ]

    pinned = pin()
    if len({head for head, _ in pinned}) != 1 or len(
        {tree for _, tree in pinned}
    ) != len(roots):
        raise ValueError("need distinct drafts on the same parent")
    rows = []
    for root, (_, name), (_, tree) in zip(roots, drafts, pinned):
        if any(part in ("", ".", "..") for part in name.split("/")):
            raise ValueError("expected a repository relative path")
        rows.append(json.loads(git(root, "cat-file", "blob", tree + ":" + name)))
    result = compare(rows)
    if pin() != pinned:
        return dict(result="stale")
    return dict(result, base=pinned[0][0], trees=[t for _, t in pinned])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--draft",
        nargs=2,
        metavar=("WORKTREE", "FIXTURE"),
        action="append",
        required=True,
    )
    args = p.parse_args()
    try:
        result = inspect(args.draft)
    except (ValueError, OSError, subprocess.CalledProcessError, RecursionError):
        result = dict(result="inconclusive")
    print(json.dumps(result))
    sys.exit({"disagreement": 1, "overlap": 0, "disjoint": 0}.get(result["result"], 2))
