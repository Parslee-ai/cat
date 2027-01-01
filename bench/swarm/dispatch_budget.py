"""Compare early group warnings with the optimized three-author repair."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import resource
import sys
import tempfile
import time

import repair
from replay import batch, git, combine, check_tree, borrow_objects

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import assign  # noqa: E402
import delivery  # noqa: E402


def trial(root, language, ids, trees, conflict, early):
    if conflict and not early:
        return repair.trial(root, language, ids, trees, reuse=True)

    base, a, b, original, corrected = ids
    final = [a, b, corrected]
    receipts = root / ("early" if early else "ordinary")
    receipts.mkdir()
    command = [sys.executable, repair.__file__, "--oracle", language, str(receipts)]
    path = root / "plan.json"
    roster = ["a", "b", "c"]
    plan = [
        base,
        {"limits": [["pool", 5]]},
        [[0, 2]],
        [[0, 2]],
        [[0, 2 if conflict else 1]],
    ]
    path.write_text(json.dumps(plan))
    current = original if conflict else corrected
    start = time.monotonic()
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    notices = []
    if early:
        notices = delivery.dispatch(root.name, roster, path, root)
        if [n["to"] for n in notices] != (roster if conflict else []):
            raise ValueError("wrong recipients")
        if notices:
            revised = plan[:-1] + [[[0, 1]]]
            if assign.inspect(revised, base, plan)["result"] != "within-budget":
                raise ValueError("unresolved limit")
            current = corrected
    result = batch(root, base, [a, b, current], command)
    count = repair.verify(result, final, trees[1], None)
    calls = sorted(json.loads(p.read_text()) for p in receipts.iterdir())
    if count != 5 or calls != [
        [0, 0, 0, 0],
        [0, 0, 1, 0],
        [0, 2, 0, 0],
        [2, 0, 0, 0],
        [2, 2, 1, 0],
    ]:
        raise ValueError("missing control or changed final combination")
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(
        seconds=time.monotonic() - start,
        child_cpu=end.ru_utime + end.ru_stime - cpu.ru_utime - cpu.ru_stime,
        compiler_calls=calls,
        notices=notices,
        repaired=result,
    )


def first_failure(root, language, ids, trees):
    """Lower-overhead comparator for a known repair, without diagnosis."""
    receipts = root / "fast"
    receipts.mkdir()
    command = [sys.executable, repair.__file__, "--oracle", language, str(receipts)]
    base, a, b, c, fixed = ids
    start = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(2) as pool:
        repo = Path(tmp) / "repo"
        fmt = borrow_objects(repo, root)
        x, y, z = [combine(repo, base, h) for h in [a, b, c]]
        ab = combine(repo, x[0], b)
        bad = combine(repo, ab[0], c)

        def check(h):
            return check_tree(repo, h, command, 120, False, fmt=fmt)

        reports = list(pool.map(check, [base, x[0], y[0], z[0], bad[0]]))
        diagnostic = "E0080" if language == "rust" else "CS0020"
        if bad[1] != trees[0] or [r["verdict"] for r in reports] != ["pass"] * 4 + [
            "fail:" + diagnostic
        ]:
            raise ValueError("unexpected original gate")
        changed = combine(repo, base, fixed)
        good = combine(repo, ab[0], fixed)
        final = list(pool.map(check, [changed[0], good[0]]))
        if good[1] != trees[1] or any(r["verdict"] != "pass" for r in final):
            raise ValueError("unexpected repaired gate")
    calls = sorted(json.loads(p.read_text()) for p in receipts.iterdir())
    if calls != [
        [0, 0, 0, 0],
        [0, 0, 1, 0],
        [0, 0, 2, 0],
        [0, 2, 0, 0],
        [2, 0, 0, 0],
        [2, 2, 1, 0],
        [2, 2, 2, 1],
    ]:
        raise ValueError("wrong compiler receipts")
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(
        seconds=time.monotonic() - start,
        child_cpu=end.ru_utime + end.ru_stime - before.ru_utime - before.ru_stime,
        tree=good[1],
        compiler_calls=calls,
        results=reports + final,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=4)
    parser.add_argument(
        "--first-failure",
        action="store_true",
        help="compare with the seven-call repair on conflicts only",
    )
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("need at least one pair")
    for language in ("rust", "csharp"):
        for i in range(args.pairs):
            for conflict in (True,) if args.first_failure else (False, True):
                with tempfile.TemporaryDirectory() as folder:
                    root = Path(folder)
                    ids, trees = repair.scenario(root, language)
                    git(root, "checkout", "--detach", "base")
                    first = bool(i % 2) == conflict
                    arms = []
                    for early in (first, not first):
                        if args.first_failure and not early:
                            result = first_failure(root, language, ids, trees)
                        else:
                            result = trial(root, language, ids, trees, conflict, early)
                        arms.append(dict(early=early, **result))
                    if not args.first_failure and [
                        c["tree"] for c in arms[0]["repaired"]["cases"]
                    ] != [c["tree"] for c in arms[1]["repaired"]["cases"]]:
                        raise ValueError("different accepted control or landing tree")
                    print(
                        json.dumps(
                            dict(
                                language=language, pair=i, conflict=conflict, arms=arms
                            )
                        ),
                        flush=True,
                    )


if __name__ == "__main__":
    main()
