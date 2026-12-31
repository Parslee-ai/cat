"""Prioritize cross-change checks using shared identifiers in changed Rust or C# lines."""

import argparse
from collections import Counter
from contextlib import ExitStack, contextmanager
import itertools
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench" / "swarm"))
from replay import borrow_objects, combine, git, snapshot  # noqa: E402
from rank_index import collect, direct as features  # noqa: E402,F401


def rank(changes):
    frequency = Counter(token for _, tokens in changes for token in tokens)
    rows = []
    for i, j in itertools.combinations(range(len(changes)), 2):
        a, b = changes[i], changes[j]
        common = a[1] & b[1]
        # An identifier seen in just two diffs is more selective than a keyword.
        score = sum(
            (2 / frequency[t]) ** 2
            for t in sorted(common)
            if frequency[t] < len(changes) or len(changes) == 2
        )
        paths = len(a[0] & b[0])
        rows.append(
            dict(
                pair=[i, j],
                paths=paths,
                identifiers=len(common),
                score=round(paths + score, 6),
            )
        )
    return sorted(rows, key=lambda r: -r["score"])


def branch_history(repo, base, heads, limit=4096):
    """Return a complete child-first walk outside base, or request pairwise fallback."""
    result = git(
        repo,
        "rev-list",
        "--parents",
        "--topo-order",
        f"--max-count={limit + 1}",
        *heads,
        "--not",
        base,
        check=False,
    )
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) > limit:
        return None
    return lines


def head_ancestors(repo, base, heads):
    # Screen in the scratch repository. Its visible ancestry can differ from
    # the source (e.g. shallow boundaries and local replacement refs).
    lines = branch_history(repo, base, heads)
    if lines is None:
        return {}
    wanted = set(heads)
    reached = {}
    for line in reversed(lines):
        node, *parents = line.split()
        matches = {node} if node in wanted else set()
        for parent in parents:
            matches.update(reached.get(parent, ()))
        reached[node] = matches
    return {i: reached.get(head, set()) for i, head in enumerate(heads)}


class BatchUnavailable(Exception):
    """The installed Git could not provide a complete merge-tree stream."""


def read_control(stream):
    # --stdin --no-messages --name-only emits status, tree and optional paths.
    # Paths may contain newlines, but not NUL. A second NUL ends the record.
    record = bytearray()
    while not record.endswith(b"\0\0"):
        if not select.select([stream], [], [], 5)[0]:
            raise BatchUnavailable
        chunk = os.read(stream.fileno(), 65536)
        if not chunk:
            raise BatchUnavailable
        record.extend(chunk)
    status, tree, *paths = record[:-2].split(b"\0")
    if (
        status not in (b"0", b"1")
        or not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", tree)
        or not all(paths)
        or (status == b"1" and paths)
    ):
        raise BatchUnavailable
    # The stream uses 1 for clean, opposite to the single command's exit code.
    return status == b"1"


@contextmanager
def batch_controls(repo, base):
    cmd = [
        "git",
        "-C",
        repo,
        "merge-tree",
        "--write-tree",
        "--stdin",
        "--no-messages",
        "--name-only",
    ]
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as proc:

        def clean(head):
            try:
                # Unbuffered so a closed pipe cannot fail again during teardown.
                request = f"{base} {head}\n".encode()
                if proc.stdin.write(request) != len(request):
                    raise BatchUnavailable
                return read_control(proc.stdout)
            except (OSError, ValueError) as exc:
                raise BatchUnavailable from exc

        try:
            yield clean
            try:
                extra, _ = proc.communicate(timeout=5)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise BatchUnavailable from exc
            if proc.returncode or extra:
                raise BatchUnavailable
        finally:
            if proc.poll() is None:
                proc.kill()


def screen(source, base, heads, rows, limit, distinct_trees=False):
    """Check only enough candidates to fill the budget. Keep control failures visible."""
    try:
        return _screen(
            source, base, heads, rows, limit, distinct_trees, not distinct_trees
        )
    except BatchUnavailable:
        # Discard every streamed decision, including any used to skip a pair.
        print("rank: retrying merge controls individually", file=sys.stderr)
        return _screen(source, base, heads, rows, limit, distinct_trees, False)


def _screen(source, base, heads, rows, limit, distinct_trees, batch):
    decisions = {}
    selected = []
    stacked = []
    repeats = []
    merged = {}
    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        check = None
        repo = Path(folder) / "scratch"
        borrow_objects(repo, Path(source).resolve())
        ancestors = head_ancestors(repo, base, heads)
        if distinct_trees:
            baseline = git(repo, "rev-parse", base + "^{tree}").stdout.strip()

        def repeats_control(i, j):
            # An apparently empty merge still changes ancestry. Confirm both
            # orders against the other control before saving a speculative slot.
            if merged[i][1] != baseline:
                i, j = j, i
            if merged[i][1] != baseline:
                return False
            expected = merged[j][1]
            for a, b in ((i, j), (j, i)):
                result = git(
                    repo,
                    "merge-tree",
                    "--write-tree",
                    merged[a][0],
                    heads[b],
                    check=False,
                )
                if result.returncode not in (0, 1):
                    result.check_returncode()
                if result.returncode or result.stdout.strip() != expected:
                    return False
            repeats.append(dict(pair=sorted([i, j]), control=j, tree=expected))
            return True

        for row in rows:
            i, j = row["pair"]
            if any(decisions.get(x) == "base-conflict" for x in (i, j)):
                continue
            for x in (i, j):
                if x not in ancestors:
                    history = git(
                        repo, "rev-list", heads[x], "--not", base
                    ).stdout.splitlines()
                    ancestors[x] = set(history).intersection(heads)
            if heads[i] in ancestors[j] or heads[j] in ancestors[i]:
                stacked.append([i, j])
                continue
            for x in (i, j):
                if x not in decisions:
                    if distinct_trees:
                        merged[x] = combine(repo, base, heads[x])
                        clean = merged[x] is not None
                    elif batch:
                        if check is None:
                            check = stack.enter_context(batch_controls(repo, base))
                        clean = check(heads[x])
                    else:
                        result = git(
                            repo,
                            "merge-tree",
                            "--write-tree",
                            base,
                            heads[x],
                            check=False,
                        )
                        if result.returncode not in (0, 1):
                            result.check_returncode()
                        clean = result.returncode == 0
                    decisions[x] = "clean" if clean else "base-conflict"
                if decisions[x] == "base-conflict":
                    break
            else:
                if distinct_trees and repeats_control(i, j):
                    continue
                selected.append(row)
                if len(selected) == limit:
                    break
    report = dict(candidates=selected, stacked=stacked, controls=decisions)
    if distinct_trees:
        report["repeated_controls"] = repeats
    return report


def snapshots(repo, refs):
    """Peel all revisions to commits in order, without caching moving names."""
    if all("\n" not in ref and "\r" not in ref for ref in refs):
        result = subprocess.run(
            [
                "git",
                "-C",
                repo,
                "cat-file",
                "--batch-check=%(objectname) %(objecttype)",
            ],
            input="".join(ref + "^{commit}\n" for ref in refs),
            text=True,
            capture_output=True,
        )
        lines = result.stdout.splitlines()
        if (
            result.returncode == 0
            and len(lines) == len(refs)
            and all(
                re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64}) commit", line)
                for line in lines
            )
        ):
            return [line.split()[0] for line in lines]
    return [snapshot(repo, ref) for ref in refs]


def fork_pairs(repo, base, heads, limit=4096):
    """Identify single entry points into base history in one bounded walk."""
    lines = branch_history(repo, base, heads, limit)
    forks = {}
    if lines is not None:
        # Parents precede children in reverse topological order. In a complete
        # walk, a parent outside the walk is reachable from base. If every
        # path enters base history at the same commit, it is the unique best
        # common ancestor. Propagate uncertainty through merges and roots.
        for line in reversed(lines):
            node, *parents = line.split()
            candidates = {forks.get(p, p) for p in parents}
            forks[node] = candidates.pop() if len(candidates) == 1 else None

    pairs = []
    for head in heads:
        fork = forks.get(head)
        if fork is None:
            # A truncated walk, landed head, unrelated root, or multiple
            # entry points needs Git's full pairwise ancestry decision.
            result = git(repo, "merge-base", "--all", base, head, check=False)
            if result.returncode not in (0, 1):
                result.check_returncode()
            bases = result.stdout.splitlines()
            if len(bases) != 1 or bases[0] == head:
                raise ValueError("need one fork point and an unlanded change per head")
            fork = bases[0]
        pairs.append((fork, head))
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=["rust", "csharp"])
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", dest="heads", action="append", required=True)
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument(
        "--screen",
        action="store_true",
        help="skip stacked pairs and branches that conflict with the base",
    )
    parser.add_argument(
        "--no-index", action="store_true", help="read every diff directly"
    )
    parser.add_argument(
        "--distinct-trees",
        action="store_true",
        help="with --screen, omit source-only pairs repeating one control in both orders",
    )
    args = parser.parse_args()
    if args.distinct_trees and not args.screen:
        parser.error("--distinct-trees needs --screen")
    if not 2 <= len(args.heads) <= 128 or args.top < 1:
        parser.error("supply 2 to 128 distinct heads and a positive limit")
    base, *heads = snapshots(args.repo, [args.base, *args.heads])
    if len(set([base, *heads])) != len(heads) + 1:
        parser.error("repeated commit")
    try:
        pairs = fork_pairs(args.repo, base, heads)
    except ValueError as exc:
        parser.error(str(exc))
    changes = collect(args.repo, pairs, args.language, not args.no_index)
    rows = rank(changes)
    report = (
        screen(args.repo, base, heads, rows, args.top, args.distinct_trees)
        if args.screen
        else dict(candidates=rows[: args.top])
    )
    print(json.dumps(dict(base=base, heads=heads, pairs=len(rows), **report)))


if __name__ == "__main__":
    main()
