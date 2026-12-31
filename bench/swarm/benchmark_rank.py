"""Compare direct and indexed ranking on adjacent first-parent changes."""

import argparse
import json
import os
from pathlib import Path
from statistics import median
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

from replay import git, snapshot

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import rank
import rank_index


def measure(repo, pairs, indexed):
    start = perf_counter()
    changes = rank.collect(repo, pairs, "rust", indexed)
    rows = rank.rank(changes)
    return perf_counter() - start, changes, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("tip")
    args = parser.parse_args()
    repo = args.repo
    tip = snapshot(repo, args.tip)
    ids = git(repo, "rev-list", "--first-parent", "-91", tip).stdout.splitlines()
    if len(ids) != 91:
        parser.error("need 91 first-parent commits")
    pairs = list(zip(ids[1:], ids[:-1]))[::-1]
    print(json.dumps(dict(tip=tip, oldest=ids[-1], changes=len(pairs))), flush=True)
    with tempfile.TemporaryDirectory() as folder:
        os.environ["CAT_STORE"] = folder
        with patch.object(rank_index, "direct", wraps=rank_index.direct) as direct:

            def compare(batch, label, first=False):
                results = {}
                for indexed in (first, not first):
                    direct.reset_mock()
                    results[indexed] = measure(repo, batch, indexed)
                    if indexed and direct.called:
                        raise RuntimeError("index fell back")
                if results[True][1:] != results[False][1:]:
                    raise RuntimeError("feature or ranking mismatch")
                times = [results[i][0] for i in (False, True)]
                print(
                    json.dumps(
                        dict(
                            batch=label,
                            direct=times[0],
                            indexed=times[1],
                            pairs=len(results[True][2]),
                        )
                    ),
                    flush=True,
                )
                return times

            compare(pairs, "cold")
            compare(pairs, "warm", True)
            print("index bytes", rank_index.location(repo).stat().st_size, flush=True)
            os.environ["CAT_STORE"] = str(Path(folder) / "rolling")
            compare(pairs[:34], "seed")
            samples = [
                compare(pairs[i : i + 34], i, i % 16 == 8) for i in range(8, 57, 8)
            ]
            baseline, indexed = map(median, zip(*samples))
            print(
                json.dumps(
                    dict(
                        median_direct=baseline,
                        median_indexed=indexed,
                        speedup=baseline / indexed,
                    )
                )
            )


if __name__ == "__main__":
    main()
