"""Collect seven-day review evidence for one integrated tree on first-parent main."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

WEEK = 7 * 24 * 3600


def git(repo, *args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", repo, *args], stderr=subprocess.PIPE
    )


def history(repo, landing, tip):
    raw = git(
        repo,
        "log",
        "--first-parent",
        "--diff-merges=first-parent",
        "--raw",
        "-z",
        "--no-abbrev",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--format=record%x00%H%x00%T%x00%ct%x00%B",
        landing + "^1.." + tip,
        "--",
    )
    fields = iter(raw.rstrip(b"\0").split(b"\0"))
    rows = []
    for token in fields:
        if token == b"record":
            oid = next(fields).decode()
            tree = next(fields).decode()
            stamp = int(next(fields))
            refs = re.findall(
                rb"(?im)^This reverts commit ([a-f0-9]{40}|[a-f0-9]{64})(?=[.,\s]|$)",
                next(fields),
            )
            rows.append((oid, tree, stamp, {r.decode().lower() for r in refs}, {}))
        else:
            meta = token.lstrip(b"\n")
            if not rows or not meta.startswith(b":"):
                raise ValueError("unexpected history format")
            left, right, old, new, _ = meta[1:].split()
            rows[-1][-1][next(fields)] = ((left, old), (right, new))
    rows.reverse()
    if not rows or rows[0][0] != landing or rows[-1][0] != tip:
        raise ValueError("missing first-parent landing")
    return rows


def review(repo, landing, expected_tree, tip):
    def resolve(ref):
        return (
            git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
            .decode()
            .strip()
        )

    landing, tip = resolve(landing), resolve(tip)
    rows = history(repo, landing, tip)
    _, tree, start, _, changes = rows[0]
    if tree != expected_tree or not changes:
        raise ValueError("wrong tree or empty landing")
    deadline = start + WEEK
    restored = set()
    touches = []
    reverts = []
    maximum = 0
    returned = None
    previous = start
    for oid, _, stamp, refs, edits in rows[1:]:
        if stamp < previous:
            raise ValueError("nonmonotonic commit times")
        previous = stamp
        if stamp > deadline:
            continue
        if landing in refs:
            reverts.append(oid)
        affected = edits.keys() & changes.keys()
        if not affected:
            continue
        touches.append(oid)
        for name in affected:
            if edits[name][1] == changes[name][0]:
                restored.add(name)
            else:
                restored.discard(name)
        maximum = max(maximum, len(restored))
        if not returned and len(restored) == len(changes):
            returned = dict(commit=oid, intervening=touches[:-1])
    return dict(
        status="review" if previous >= deadline else "pending",
        landing=landing,
        tree=tree,
        tip=tip,
        landed_at=start,
        through=previous,
        deadline=deadline,
        paths=len(changes),
        touches=touches,
        max_restored=maximum,
        restoration=returned,
        revert_footers=reverts,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, default=Path.cwd())
    p.add_argument("--landing", required=True)
    p.add_argument("--expected-tree", required=True)
    p.add_argument("--tip", required=True)
    try:
        report = review(**vars(p.parse_args()))
    except (OSError, ValueError, StopIteration, subprocess.CalledProcessError):
        report = dict(status="inconclusive")
    print(json.dumps(report))
    if report["status"] != "review":
        sys.exit(2)
    sys.exit(int(bool(report["restoration"] or report["revert_footers"])))
