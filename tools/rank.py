"""Prioritize cross-change checks using shared identifiers in changed Rust or C# lines."""

import argparse
from collections import Counter
import itertools
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench" / "swarm"))
from replay import borrow_objects, git, snapshot  # noqa: E402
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


def screen(source, base, heads, rows, limit):
    """Check only enough candidates to fill the budget. Keep control failures visible."""
    decisions = {}
    ancestors = {}
    selected = []
    stacked = []
    with tempfile.TemporaryDirectory() as folder:
        repo = Path(folder) / "scratch"
        borrow_objects(repo, Path(source).resolve())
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
                    result = git(
                        repo, "merge-tree", "--write-tree", base, heads[x], check=False
                    )
                    if result.returncode not in (0, 1):
                        result.check_returncode()
                    decisions[x] = "base-conflict" if result.returncode else "clean"
                if decisions[x] == "base-conflict":
                    break
            else:
                selected.append(row)
                if len(selected) == limit:
                    break
    return dict(candidates=selected, stacked=stacked, controls=decisions)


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
    args = parser.parse_args()
    if not 2 <= len(args.heads) <= 128 or args.top < 1:
        parser.error("supply 2 to 128 distinct heads and a positive limit")
    base = snapshot(args.repo, args.base)
    heads = [snapshot(args.repo, x) for x in args.heads]
    if len(set([base, *heads])) != len(heads) + 1:
        parser.error("repeated commit")
    pairs = []
    for h in heads:
        bases = git(args.repo, "merge-base", "--all", base, h).stdout.splitlines()
        if len(bases) != 1 or bases[0] == h:
            parser.error("need one fork point and an unlanded change per head")
        pairs.append((bases[0], h))
    changes = collect(args.repo, pairs, args.language, not args.no_index)
    rows = rank(changes)
    report = (
        screen(args.repo, base, heads, rows, args.top)
        if args.screen
        else dict(candidates=rows[: args.top])
    )
    print(json.dumps(dict(base=base, heads=heads, pairs=len(rows), **report)))


if __name__ == "__main__":
    main()
