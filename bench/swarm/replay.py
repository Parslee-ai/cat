"""Replay trusted committed changes. Every report is advisory, never a gate receipt."""

import argparse
import concurrent.futures
import itertools
import json
import os
from pathlib import Path
import resource
import subprocess
import tempfile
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


def check_tree(repo, oid, command, timeout, objects):
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=repo.parent) as scratch:
        # Only run trusted inputs. Keep each check's index, files and outputs private.
        env = os.environ.copy()
        for key in ("CAT_REPLAY_GIT_DIR", "CAT_REPLAY_COMMIT"):
            env.pop(key, None)
        if objects:
            env.update(CAT_REPLAY_GIT_DIR=str(repo), CAT_REPLAY_COMMIT=oid)
        else:
            git(repo, "worktree", "add", "--quiet", "--detach", scratch, oid)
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
        finally:
            if not objects:
                git(repo, "worktree", "remove", "--force", scratch)
    return dict(
        commit=oid, verdict=verdict, exit=code, seconds=time.monotonic() - start
    )


def replay(
    source, base, heads, command, jobs=2, timeout=120, share=True, objects=False
):
    start = time.monotonic()
    cpu = resource.getrusage(resource.RUSAGE_CHILDREN)
    source = Path(source).resolve()
    base = snapshot(source, base)
    heads = [snapshot(source, h) for h in heads]
    if not 2 <= len(heads) <= 8 or len(set([base, *heads])) != len(heads) + 1:
        raise ValueError("supply two to eight distinct heads different from base")
    if jobs < 1 or timeout <= 0 or not command:
        raise ValueError("positive jobs and timeout and an oracle command required")
    with tempfile.TemporaryDirectory() as root:
        repo = Path(root) / "scratch"
        # Historical PR tips may still exist locally after their refs disappear.
        # Read objects directly, write every synthetic tree only in scratch.
        object_dir = git(
            source, "rev-parse", "--path-format=absolute", "--git-path", "objects"
        ).stdout.removesuffix("\n")
        if "\n" in object_dir:
            raise ValueError("unsupported object path")
        fmt = git(source, "rev-parse", "--show-object-format").stdout.strip()
        git(root, "init", "--quiet", "--bare", "--object-format=" + fmt, str(repo))
        (repo / "objects/info/alternates").write_text(object_dir + "\n")
        for head in heads:
            git(repo, "merge-base", "--is-ancestor", base, head)
        cases, runs, claims = [], [], {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:

            def request(oid, fresh=False):
                if fresh or not share or oid not in claims:
                    ix = len(runs)
                    runs.append(
                        pool.submit(check_tree, repo, oid, command, timeout, objects)
                    )
                    if not fresh:
                        claims[oid] = ix
                    return ix
                return claims[oid]

            for a, b in itertools.combinations(heads, 2):
                if git(repo, "merge-base", "--all", a, b).stdout.splitlines() != [base]:
                    raise ValueError("heads must fork from the specified common base")
                merged = git(repo, "merge-tree", "--write-tree", a, b, check=False)
                case = dict(heads=[a, b])
                cases.append(case)
                if merged.returncode == 1:
                    case["result"] = "merge-conflict"
                    continue
                merged.check_returncode()
                tree = merged.stdout.strip()
                # Give the combination a real detached HEAD in the disposable clone.
                commit = git(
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
                case.update(
                    tree=tree, checks=[request(x) for x in (base, a, b, commit)]
                )
            for case in cases:
                if "checks" not in case:
                    continue
                results = [runs[ix].result() for ix in case["checks"]]
                if any(r["verdict"] != "pass" for r in results[:3]):
                    case["result"] = "inconclusive-controls"
                    continue
                last = results[-1]
                outcome = last["verdict"]
                if outcome.startswith("fail:"):
                    ix = request(last["commit"], fresh=True)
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
    parser.add_argument("--independent", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    print(
        json.dumps(
            replay(
                args.repo,
                args.base,
                args.head,
                command,
                args.jobs,
                args.timeout,
                not args.independent,
                args.objects,
            )
        )
    )
