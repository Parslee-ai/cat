"""Measure a complete three-author collision and repair, with a fresh final check."""

import argparse
from collections import Counter
import itertools
import json
from pathlib import Path
import resource
import sys
import tempfile
import time

from fixture import branches, capacity, oracle
from replay import ControlHistory, batch, git, snapshot


def reservations(language):
    files, edits = capacity(language)
    # Reserve 2 + 2 + 2 against a limit of 5. The final reservation can
    # shrink to 1 but must not disappear from the accepted tree.
    files = {k: v.replace("<= 2", "<= 5") for k, v in files.items()}
    edits = {
        k: v.replace("<= 2", "<= 5").replace("= 1;", "= 2;") for k, v in edits.items()
    }
    return files, edits


def scenario(root, language):
    files, edits = reservations(language)
    branches(root, files, edits)
    last = list(edits)[-1]
    expected = []
    for cost in (2, 1):
        for name, value in edits.items():
            (root / name).write_text(
                value if name != last else value.replace("= 2;", f"= {cost};")
            )
        git(root, "add", ".")
        expected.append(git(root, "write-tree").stdout.strip())
    git(root, "restore", "--staged", "--worktree", *list(edits)[:-1])
    git(
        root,
        "-c",
        "user.name=Trial",
        "-c",
        "user.email=trial@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Reduce third reservation",
    )
    return [snapshot(root, name) for name in ["base", *edits, "HEAD"]], expected


def compile_reservations(language, receipts):
    # Count actual compiler calls by the source checked out, independently of
    # which calls the scheduler says it made.
    files, edits = reservations(language)
    costs = []
    for name, contents in files.items():
        text = Path(name).read_text()
        if name in edits:
            costs.append(
                [contents, edits[name].replace("= 2;", "= 1;"), edits[name]].index(text)
            )
        elif text != contents:
            raise ValueError("changed budget")
    code = oracle(language, three=True)
    with tempfile.NamedTemporaryFile(dir=receipts, delete=False, mode="w") as f:
        json.dump([*costs, code], f)
    return code


def check_receipts(folder, reuse):
    # Every subset once, plus a second rejection of the over-budget group.
    expected = Counter(
        (*costs, int(sum(costs) > 5)) for costs in itertools.product((0, 2), repeat=3)
    )
    expected[(2, 2, 2, 1)] += 1
    expected.update([(0, 0, 1, 0), (2, 2, 1, 0)])
    if not reuse:
        expected.update([(0, 0, 0, 0), (2, 0, 0, 0), (0, 2, 0, 0)])
    observed = Counter(tuple(json.loads(p.read_text())) for p in folder.iterdir())
    if observed != expected:
        raise ValueError(f"compiler receipts differ: {observed} vs {expected}")
    return sorted(observed.elements())


def verify(report, heads, tree, diagnostic, reuse=False):
    groups = [[], *[[h] for h in heads], heads]
    if diagnostic:
        groups.extend([h for h in heads if h != removed] for removed in heads)
    cases = report["cases"]
    if (
        not report["current"]
        or report["heads"] != heads
        or report["result"] != ("interaction" if diagnostic else "pass")
        or cases[4]["tree"] != tree
        or [c["heads"] for c in cases] != groups
        or (diagnostic and report["reproducing_heads"] != heads)
    ):
        raise ValueError("wrong combination or attribution")
    count = 0
    for i, case in enumerate(cases):
        verdict = "fail:" + diagnostic if i == 4 and diagnostic else "pass"
        reused = reuse and i < 3
        expected = [] if reused else [verdict] * (2 if verdict != "pass" else 1)
        if (
            case["result"] != verdict
            or [run["verdict"] for run in case["runs"]] != expected
            or case.get("reused_round") != (1 if reused else None)
        ):
            raise ValueError(f"wrong evidence for group {i}")
        count += len(expected)
    return count


def trial(root, language, ids, trees, reuse):
    base, first, second, third, repaired = ids
    receipts = root / ("reuse" if reuse else "fresh")
    receipts.mkdir()
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--oracle",
        language,
        str(receipts),
    ]
    history = ControlHistory("reuse") if reuse else None
    start = time.monotonic()
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    bad = batch(root, base, [first, second, third], cmd, history=history)
    before = verify(
        bad, ids[1:4], trees[0], "E0080" if language == "rust" else "CS0020"
    )
    good = batch(root, base, [first, second, repaired], cmd, history=history)
    after = verify(good, [first, second, repaired], trees[1], None, reuse)
    calls = check_receipts(receipts, reuse)
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    if any(a["tree"] != b["tree"] for a, b in zip(bad["cases"][:3], good["cases"][:3])):
        raise ValueError("unchanged controls moved")
    return dict(
        reuse=reuse,
        seconds=time.monotonic() - start,
        child_cpu=end.ru_utime + end.ru_stime - cpu.ru_utime - cpu.ru_stime,
        checks=[before, after],
        compiler_calls=calls,
        original=bad,
        repaired=good,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=4)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("need at least one pair")
    for language in ("rust", "csharp"):
        counts = [0, 0]
        totals = [0.0, 0.0]
        cpu = [0.0, 0.0]
        for pair in range(args.pairs):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                ids, trees = scenario(root, language)
                order = (True, False) if pair % 2 else (False, True)
                arms = [trial(root, language, ids, trees, reuse) for reuse in order]
                for arm in arms:
                    counts[arm["reuse"]] += len(arm["compiler_calls"])
                    totals[arm["reuse"]] += arm["seconds"]
                    cpu[arm["reuse"]] += arm["child_cpu"]
                print(
                    json.dumps(
                        dict(language=language, pair=pair, trees=trees, arms=arms)
                    ),
                    flush=True,
                )

        print(
            f"{language} ({args.pairs} pairs) | checks per pair {counts[0] // args.pairs} → {counts[1] // args.pairs} | elapsed {totals[0]:.2f} → {totals[1]:.2f} s | child CPU {cpu[0]:.2f} → {cpu[1]:.2f} s",
            file=sys.stderr,
        )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--oracle"]:
        sys.exit(compile_reservations(*sys.argv[2:]))
    main()
