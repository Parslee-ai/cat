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


def reservation_plan(root, base, conflict):
    path = root / "plan.json"
    plan = [
        base,
        {"limits": [["pool", 5]]},
        [[0, 2]],
        [[0, 2]],
        [[0, 2 if conflict else 1]],
    ]
    path.write_text(json.dumps(plan))
    return path, plan


def warn(root, path, plan, conflict):
    roster = ["a", "b", "c"]
    notices = delivery.dispatch(root.name, roster, path, root)
    if [n["to"] for n in notices] != (roster if conflict else []):
        raise ValueError("wrong recipients")
    if notices:
        revised = plan[:-1] + [[[0, 1]]]
        if assign.inspect(revised, plan[0], plan)["result"] != "within-budget":
            raise ValueError("unresolved limit")
    return notices


def trial(root, language, ids, trees, conflict, early):
    if conflict and not early:
        return repair.trial(root, language, ids, trees, reuse=True)

    base, a, b, original, corrected = ids
    final = [a, b, corrected]
    receipts = root / ("early" if early else "ordinary")
    receipts.mkdir()
    command = [sys.executable, repair.__file__, "--oracle", language, str(receipts)]
    current = original if conflict else corrected
    path, plan = reservation_plan(root, base, conflict)
    start = time.monotonic()
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    notices = warn(root, path, plan, conflict) if early else []
    if notices:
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


def first_failure(root, language, ids, trees, case="visible", early=False):
    """Lower-overhead comparator for a known repair, without diagnosis."""
    receipts = root / ("fast-early" if early else "fast")
    receipts.mkdir()
    command = [sys.executable, repair.__file__, "--oracle", language, str(receipts)]
    base, a, b, original, fixed = ids
    path, plan = reservation_plan(root, base, case == "visible")
    start = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    notices = warn(root, path, plan, case == "visible") if early else []
    c = fixed if case == "compatible" or notices else original
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(2) as pool:
        repo = Path(tmp) / "repo"
        fmt = borrow_objects(repo, root)
        x, y, z = [combine(repo, base, h) for h in [a, b, c]]
        ab = combine(repo, x[0], b)
        initial = combine(repo, ab[0], c)

        def check(h):
            return check_tree(repo, h, command, 120, False, fmt=fmt)

        reports = list(pool.map(check, [base, x[0], y[0], z[0], initial[0]]))
        final = initial
        required = reports
        if c == original:
            diagnostic = "E0080" if language == "rust" else "CS0020"
            if initial[1] != trees[0] or [r["verdict"] for r in reports] != [
                "pass"
            ] * 4 + ["fail:" + diagnostic]:
                raise ValueError("unexpected original gate")
            changed = combine(repo, base, fixed)
            final = combine(repo, ab[0], fixed)
            required = list(pool.map(check, [changed[0], final[0]]))
            reports.extend(required)
        if final[1] != trees[1] or any(r["verdict"] != "pass" for r in required):
            raise ValueError("unexpected final gate")
    calls = sorted(json.loads(p.read_text()) for p in receipts.iterdir())
    expected = [[0, 0, 0, 0], [0, 0, 1, 0], [0, 2, 0, 0], [2, 0, 0, 0], [2, 2, 1, 0]]
    if case == "missed" or (case == "visible" and not early):
        expected.extend([[0, 0, 2, 0], [2, 2, 2, 1]])
    if calls != sorted(expected):
        raise ValueError("wrong compiler receipts")
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(
        seconds=time.monotonic() - start,
        child_cpu=end.ru_utime + end.ru_stime - before.ru_utime - before.ru_stime,
        tree=final[1],
        notices=notices,
        compiler_calls=calls,
        results=reports,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=4)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--matched",
        action="store_true",
        help="same first-failure repair in both arms, including missed conflicts",
    )
    modes.add_argument(
        "--first-failure",
        action="store_true",
        help="compare with the seven-call repair on conflicts only",
    )
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("need at least one pair")
    for language in ("rust", "csharp"):
        for i in range(args.pairs):
            cases = ["visible"]
            if not args.first_failure:
                cases.append("compatible")
            if args.matched:
                cases.append("missed")
            for case in cases:
                conflict = case != "compatible"
                with tempfile.TemporaryDirectory() as folder:
                    root = Path(folder)
                    ids, trees = repair.scenario(root, language)
                    git(root, "checkout", "--detach", "base")
                    first = bool(i % 2) == conflict
                    arms = []
                    for early in (first, not first):
                        if args.matched:
                            result = first_failure(
                                root, language, ids, trees, case, early
                            )
                        elif args.first_failure and not early:
                            result = first_failure(root, language, ids, trees)
                        else:
                            result = trial(root, language, ids, trees, conflict, early)
                        arms.append(dict(early=early, **result))
                    if not (args.first_failure or args.matched) and [
                        c["tree"] for c in arms[0]["repaired"]["cases"]
                    ] != [c["tree"] for c in arms[1]["repaired"]["cases"]]:
                        raise ValueError("different accepted control or landing tree")
                    print(
                        json.dumps(
                            dict(
                                language=language,
                                pair=i,
                                case=case,
                                conflict=conflict,
                                arms=arms,
                            )
                        ),
                        flush=True,
                    )


if __name__ == "__main__":
    main()
