"""Replay trusted committed changes. Every report is advisory, never a gate receipt."""

import argparse
import concurrent.futures
import itertools
import json
import os
from pathlib import Path
import resource
import re
import subprocess
import tempfile
import threading
import time


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", repo, *args],
        check=check,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def snapshot(repo, ref):
    return git(
        repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"
    ).stdout.strip()


def check_tree(repo, oid, command, timeout, objects, tree=None, *, fmt):
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=repo.parent) as scratch:
        # Only run trusted inputs. Keep each check's index, files and outputs private.
        env = os.environ.copy()
        for key in ("CAT_REPLAY_GIT_DIR", "CAT_REPLAY_COMMIT", "CAT_REPLAY_TREE"):
            env.pop(key, None)
        if objects:
            env["CAT_REPLAY_GIT_DIR"] = str(repo)
            if tree is None:
                env["CAT_REPLAY_COMMIT"] = oid
            else:
                env["CAT_REPLAY_TREE"] = tree
        else:
            # Give each concurrent checkout its own Git metadata. Only the
            # object database is shared, read-only through alternates.
            git(scratch, "init", "--quiet", "--object-format=" + fmt)
            (Path(scratch) / ".git/objects/info/alternates").write_text(
                str(repo.resolve() / "objects") + "\n"
            )
            git(scratch, "checkout", "--quiet", "--detach", oid)
        try:
            result = subprocess.run(
                command, cwd=scratch, env=env, capture_output=True, timeout=timeout
            )
            code = result.returncode
            # A caller-controlled oracle emits one stable failure ID on stdout.
            # Compiler crashes and ordinary command errors are not evidence.
            lines = result.stdout.splitlines()
            verdict = "unknown"
            if code == 0 and lines == [b"PASS"]:
                verdict = "pass"
            elif code == 1 and len(lines) == 1 and lines[0].startswith(b"FAIL "):
                key = lines[0][5:].decode("ascii", "replace")
                if (
                    key
                    and len(key) <= 80
                    and all(c.isascii() and (c.isalnum() or c in "._-") for c in key)
                ):
                    verdict = "fail:" + key
        except subprocess.TimeoutExpired:
            code, verdict = None, "timeout"
    run = dict(commit=oid, verdict=verdict, exit=code, seconds=time.monotonic() - start)
    if tree is not None:
        run["tree"] = tree
    return run


def borrow_objects(repo, source):
    # Historical PR tips may still exist locally after their refs disappear.
    # Read objects directly, write every synthetic tree only in scratch.
    # Every private checkout borrows from this same object store. Read
    # its storage format once, without splitting paths on whitespace.
    fmt, object_dir = (
        git(
            source,
            "rev-parse",
            "--show-object-format",
            "--path-format=absolute",
            "--git-path",
            "objects",
        )
        .stdout.removesuffix("\n")
        .split("\n", 1)
    )
    if "\n" in object_dir:
        raise ValueError("unsupported object path")
    git(repo.parent, "init", "--quiet", "--bare", "--object-format=" + fmt, str(repo))
    (repo / "objects/info/alternates").write_text(object_dir + "\n")
    return fmt


def combine(repo, a, b):
    merged = git(repo, "merge-tree", "--write-tree", a, b, check=False)
    if merged.returncode == 1:
        return None
    merged.check_returncode()
    tree = merged.stdout.strip()
    return combined_commit(repo, a, b, tree), tree


def combined_commit(repo, a, b, tree):
    """Preserve both parents for the next merge of an already computed tree."""
    return git(
        repo,
        "-c",
        "user.name=Replay",
        "-c",
        "user.email=replay@example.invalid",
        "commit-tree",
        tree,
        "-p",
        a,
        "-p",
        b,
        "-m",
        "combined",
    ).stdout.strip()


class ControlHistory:
    """One immutable execution scope. Retain only the previous round's passes."""

    def __init__(self, policy):
        if policy not in ("audit", "reuse"):
            raise ValueError("unknown control policy")
        self.policy = policy
        self.passes = {}
        self.disabled = False
        self.round = 0


def batch(
    source,
    base,
    heads,
    command,
    jobs=2,
    timeout=120,
    objects=False,
    history=None,
    stop_on_conflict=False,
    follow_base=False,
):
    """Check a proposed landing order, with independent controls on the same base."""
    start = time.monotonic()
    source = Path(source).resolve()
    refs = [base, *heads]

    def pin():
        # Full object IDs cannot expand to ranges. Require each to resolve
        # to itself, including at the end of the run. Keep symbolic names
        # and annotated tags on the existing individual verification path.
        if all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", x) for x in refs):
            resolved = git(
                source,
                "rev-parse",
                "--revs-only",
                "--end-of-options",
                *(x + "^{commit}" for x in refs),
            ).stdout.splitlines()
            if resolved == refs:
                return resolved
        return [snapshot(source, x) for x in refs]

    pinned = pin()
    base, *heads = pinned
    if follow_base:
        if not 1 <= len(heads) <= 8 or len(set(heads)) != len(heads):
            raise ValueError("supply one to eight distinct heads")
    elif not 2 <= len(heads) <= 8 or len(set(pinned)) != len(pinned):
        raise ValueError("supply two to eight distinct heads different from base")
    if jobs < 1 or timeout <= 0 or not command:
        raise ValueError("positive jobs and timeout and an oracle command required")
    report = dict(schema=1, base=base, heads=heads, objects=objects, cases=[])
    with tempfile.TemporaryDirectory() as root:
        repo = Path(root) / "scratch"
        fmt = borrow_objects(repo, source)
        remaining = []
        for head in heads:
            # Only ancestry proves that this exact tip is already included.
            forks = git(repo, "merge-base", "--all", base, head).stdout.splitlines()
            if forks == [head]:
                if not follow_base:
                    raise ValueError("head already included in the proposed base")
            else:
                remaining.append((head, forks))
        if follow_base:
            report["tracked"] = pinned
            heads = [head for head, _ in remaining]
            if len(heads) == 1:
                head, forks = remaining[0]
                if len(forks) != 1:
                    raise ValueError("no unique fork for the remaining branch")
                if forks[0] != base:
                    # Controls must isolate both sides of the divergence.
                    # Continue watching the original refs even after this pivot.
                    report["landing_base"] = base
                    base, heads = forks[0], [base, head]
            report.update(base=base, heads=heads)
            if len(heads) < 2:
                if history is not None:
                    history.passes.clear()
                current = pin() == pinned
                return dict(
                    report,
                    current=current,
                    result="no-interaction-to-check" if current else "stale",
                    elapsed=time.monotonic() - start,
                )
        # When the fork is the base, Git would return the tip's tree.
        # Preserve both synthetic parents for later merges and object checks.
        direct = heads if "landing_base" in report else [
            h for h, forks in remaining if forks == [base]
        ]
        names = [oid + "^{tree}" for oid in [base, *direct]]
        trees = git(repo, "rev-parse", *names)
        first, *tips = trees.stdout.splitlines()
        cache = {(): (base, first)}
        for head, tree in zip(direct, tips, strict=True):
            cache[(head,)] = (combined_commit(repo, base, head, tree), tree)

        def compose(group):
            if group not in cache:
                prefix = compose(group[:-1])
                cache[group] = combine(repo, prefix[0], group[-1]) if prefix else None
            return cache[group]

        # A worker may have waited behind a long build. Resolve all moving
        # names in one Git call per launch. Once stale, never resume this
        # batch, even if the original tips later reappear.
        stale = threading.Event()
        moving = [
            (ref + "^{commit}", oid) for ref, oid in zip(refs, pinned) if ref != oid
        ]

        def withdrawn():
            if history is not None:
                history.passes.clear()
            return dict(
                report,
                cases=[],
                result="stale",
                current=False,
                elapsed=time.monotonic() - start,
            )

        def obsolete():
            if stale.is_set():
                return True
            if moving:
                names, expected = zip(*moving)
                live = git(
                    source,
                    "rev-parse",
                    "--revs-only",
                    "--end-of-options",
                    *names,
                    check=False,
                )
                if live.returncode or live.stdout.splitlines() != list(expected):
                    stale.set()
            return stale.is_set()

        def check(group):
            case = dict(heads=list(group))
            candidate = compose(group)
            if candidate is None:
                case["result"] = "merge-conflict"
                return case
            commit, tree = candidate
            if obsolete():
                return dict(case, result="stale")
            run = check_tree(repo, commit, command, timeout, objects, fmt=fmt)
            case.update(tree=tree, result=run["verdict"], runs=[run])
            if run["verdict"].startswith("fail:") and len(group) > 1:
                if obsolete():
                    return dict(case, result="stale")
                repeat = check_tree(repo, commit, command, timeout, objects, fmt=fmt)
                case["runs"].append(repeat)
                if repeat["verdict"] != run["verdict"]:
                    case["result"] = "inconclusive-repeat"
            return case

        group = tuple(heads)
        controls = [()] + [(x,) for x in heads]
        # Populate the prefix cache serially. Only oracle executions run in parallel.
        for part in [*controls, group]:
            compose(part)
        # An advisory watcher can report an impossible landing without
        # consuming compiler slots. Audit rounds always run every control.
        if stop_on_conflict and (history is None or history.policy != "audit"):
            blocked = [part for part in controls if cache[part] is None]
            if blocked or cache[group] is None:
                if history is not None:
                    history.passes.clear()
                if obsolete():
                    return withdrawn()
                return dict(
                    report,
                    result="inconclusive-controls" if blocked else "merge-conflict",
                    current=True,
                    conflicting_controls=[part[0] for part in blocked],
                    group_conflict=cache[group] is None,
                    elapsed=time.monotonic() - start,
                )
        pending = [*controls, group]
        prior = {}
        keys = {}
        if history is not None:
            history.round += 1
            for part in controls:
                if cache[part] is None:
                    continue
                tree = cache[part][1]
                key = (source, base, part, tree, tuple(command), objects, timeout)
                keys[part] = key
                if not history.disabled and key in history.passes:
                    prior[part] = history.passes[key]
            # Do not even submit followers to the worker queue.
            if history.policy == "reuse":
                pending = [part for part in pending if part not in prior]
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            measured = dict(zip(pending, pool.map(check, pending)))
            # Never attribute an interaction using a remembered control.
            if prior and not stale.is_set() and measured[group]["result"] != "pass":
                refresh = [part for part in prior if part not in measured]
                measured.update(zip(refresh, pool.map(check, refresh)))
        if stale.is_set():
            return withdrawn()
        if history is not None:
            disagreements = []
            for part, origin in prior.items():
                if part in measured:
                    measured[part]["audited_round"] = origin
                    if measured[part]["result"] != "pass":
                        disagreements.append(list(part))
                else:
                    measured[part] = dict(
                        heads=list(part),
                        tree=cache[part][1],
                        result="pass",
                        runs=[],
                        reused_round=origin,
                    )
            if disagreements:
                history.disabled = True
            report["controls"] = dict(
                policy=history.policy,
                round=history.round,
                eligible=len(prior),
                disabled=history.disabled,
                disagreements=disagreements,
            )
        cases = [measured[part] for part in [*controls, group]]
        report["cases"] = cases
        outcome = cases[-1]["result"]
        if any(c["result"] != "pass" for c in cases[:-1]):
            outcome = "inconclusive-controls"
        elif outcome.startswith("fail:"):
            # Shrink only on a stable matching failure. A passing batch never
            # implies its subsets pass. Keep order, and never blame one author.
            for member in heads:
                if len(group) <= 2:
                    break
                smaller = tuple(x for x in group if x != member)
                trial = check(smaller)
                if stale.is_set():
                    return withdrawn()
                cases.append(trial)
                if trial["result"] == outcome:
                    group = smaller
            report["reproducing_heads"] = list(group)
            report["diagnostic"] = outcome[5:]
            outcome = "interaction"
        report["result"] = outcome
    try:
        current = pin() == pinned
    except subprocess.CalledProcessError:
        current = False
    if history is not None:
        history.passes = {
            key: measured[part].get("reused_round", history.round)
            for part, key in keys.items()
            if current and not history.disabled and measured[part]["result"] == "pass"
        }
    report["current"] = current
    if not current:
        report["previous_result"] = report["result"]
        report["result"] = "stale"
    report["elapsed"] = time.monotonic() - start
    return report


def landing_controls(repo, base, heads):
    """Apply each branch to the landing base before testing interactions."""
    controls = {}
    ancestry = {}
    for head in heads:
        git(repo, "merge-base", base, head)
        history = git(repo, "rev-list", head, "--not", base).stdout.splitlines()
        if not history:
            raise ValueError("head already included in the proposed base")
        ancestry[head] = set(heads).intersection(history) - {head}
        controls[head] = combine(repo, base, head)
    return controls, ancestry


def replay(
    source,
    base,
    heads,
    command,
    jobs=2,
    timeout=120,
    share=True,
    objects=False,
    all_subsets=False,
    onto=False,
    share_trees=False,
):
    if share_trees and not (objects and share):
        raise ValueError("tree sharing requires a shared object-only check")
    start = time.monotonic()
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    source = Path(source).resolve()
    base = snapshot(source, base)
    heads = [snapshot(source, h) for h in heads]
    limit = 16 if onto else 8
    if not 2 <= len(heads) <= limit or len(set([base, *heads])) != len(heads) + 1:
        raise ValueError(f"supply 2 to {limit} distinct heads different from base")
    if all_subsets and len(heads) > 4:
        raise ValueError("subset audits support at most four heads")
    if jobs < 1 or timeout <= 0 or not command:
        raise ValueError("positive jobs and timeout and an oracle command required")
    with tempfile.TemporaryDirectory() as root:
        repo = Path(root) / "scratch"
        fmt = borrow_objects(repo, source)
        if onto:
            controls, ancestry = landing_controls(repo, base, heads)
        else:
            for head in heads:
                git(repo, "merge-base", "--is-ancestor", base, head)
        cases, runs, claims = [], [], {}
        trees = {}
        if share_trees and onto:
            trees.update(c for c in controls.values() if c)
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:

            def request(oid, fresh=False):
                if share_trees and oid not in trees:
                    trees[oid] = git(repo, "rev-parse", oid + "^{tree}").stdout.strip()
                identity = trees.get(oid, oid)
                if fresh or not share or identity not in claims:
                    ix = len(runs)
                    runs.append(
                        pool.submit(
                            check_tree,
                            repo,
                            oid,
                            command,
                            timeout,
                            objects,
                            trees.get(oid),
                            fmt=fmt,
                        )
                    )
                    if not fresh:
                        claims[identity] = ix
                    return ix
                return claims[identity]

            merged = {}
            for size in range(2, (len(heads) if all_subsets else 2) + 1):
                for group in itertools.combinations(heads, size):
                    case = dict(heads=list(group))
                    cases.append(case)
                    if onto:
                        if any(ancestry[h].intersection(group) for h in group):
                            case["result"] = "stacked"
                            continue
                        if any(controls[h] is None for h in group):
                            case["result"] = "base-conflict"
                            continue
                        individuals = [controls[h][0] for h in group]
                    else:
                        individuals = group
                        if size == 2 and git(
                            repo, "merge-base", "--all", *group
                        ).stdout.splitlines() != [base]:
                            raise ValueError(
                                "heads must fork from the specified common base"
                            )
                    # Append the original tip, as in batch(), preserving input order.
                    first = individuals[0] if size == 2 else merged[group[:-1]]
                    result = combine(repo, first, group[-1]) if first else None
                    merged[group] = result[0] if result else None
                    if result is None:
                        case["result"] = "merge-conflict"
                        continue
                    commit, tree = result
                    if share_trees:
                        trees[commit] = tree
                        case["commits"] = [base, *individuals, commit]
                    case.update(
                        tree=tree,
                        checks=[request(x) for x in (base, *individuals, commit)],
                    )
            for case in cases:
                if "checks" not in case:
                    continue
                results = [runs[ix].result() for ix in case["checks"]]
                if any(r["verdict"] != "pass" for r in results[:-1]):
                    case["result"] = "inconclusive-controls"
                    continue
                last = results[-1]
                outcome = last["verdict"]
                if outcome.startswith("fail:"):
                    ix = request(
                        case["commits"][-1] if share_trees else last["commit"],
                        fresh=True,
                    )
                    case["repeat"] = ix
                    outcome = (
                        "interaction"
                        if runs[ix].result()["verdict"] == outcome
                        else "inconclusive-repeat"
                    )
                case["result"] = outcome
        end = resource.getrusage(resource.RUSAGE_CHILDREN)
        return dict(
            child_cpu_seconds=end.ru_utime + end.ru_stime - cpu.ru_utime - cpu.ru_stime,
            schema=1,
            base=base,
            shared=share,
            share_trees=share_trees,
            onto=onto,
            control_trees={h: c[1] if c else None for h, c in controls.items()}
            if onto
            else {},
            objects=objects,
            cases=cases,
            runs=[f.result() for f in runs],
            elapsed=time.monotonic() - start,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", action="append", required=True)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument(
        "--objects",
        action="store_true",
        help="run a Git-aware oracle in an empty directory",
    )
    parser.add_argument(
        "--batch",
        action="store_true",
        help="check all heads in order against the supplied landing base",
    )
    parser.add_argument(
        "--all-subsets",
        action="store_true",
        help="check every ordered subset of two to four siblings in input order",
    )
    parser.add_argument(
        "--onto",
        action="store_true",
        help="apply up to 16 tips separately and together to the proposed base",
    )
    parser.add_argument("--independent", action="store_true")
    parser.add_argument(
        "--share-trees",
        action="store_true",
        help="use CAT_REPLAY_TREE instead of CAT_REPLAY_COMMIT for a pure source check",
    )
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if args.share_trees and (args.batch or args.independent or not args.objects):
        parser.error(
            "--share-trees requires --objects without --independent or --batch"
        )
    if args.batch and (args.independent or args.all_subsets or args.onto):
        parser.error(
            "--batch cannot be combined with --independent, --onto or --all-subsets"
        )
    common = (args.repo, args.base, args.head, command, args.jobs, args.timeout)
    report = (
        batch(*common, objects=args.objects)
        if args.batch
        else replay(
            *common,
            share=not args.independent,
            objects=args.objects,
            all_subsets=args.all_subsets,
            onto=args.onto,
            share_trees=args.share_trees,
        )
    )
    print(json.dumps(report))
