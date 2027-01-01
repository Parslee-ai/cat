"""Compare two warm worktrees with and without a common store on a POSIX host."""

import argparse
import json
import os
import resource
import shlex
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fixture import FILES, EDITS, compiler, git


def cpu():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def pair(root, lang, n, mode, tool, out):
    cmd, error = compiler(lang)
    files = FILES[lang]
    edits = list(EDITS[lang].items())
    a, b, c = [root / x for x in "abc"]
    a.mkdir()
    git(a, "init", "-q")
    config = ""
    for name in ["common", "local", "warm"]:
        (a / name).mkdir()
        for f, v in files.items():
            (a / name / f).write_text(v)
        shell = f'echo {name} >> "$LOG"; cd {name} && ' + shlex.join(cmd)
        config += f'[check.{name}]\nin={json.dumps([name+"/"+f for f in files])}\nrun={json.dumps(shell)}\n'
    (a / "cat.toml").write_text(config)
    git(a, "add", ".")
    git(
        a,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )
    git(a, "worktree", "add", "--detach", str(b))

    def run(tree, store, prefix):
        log = root / (prefix + tree.name + ".log")
        report = out / (f"{lang}-{n}-" + prefix + tree.name + ".json")
        subprocess.run(
            [tool, "check", "--jobs", "1", "--report", report],
            cwd=tree,
            env=dict(os.environ, CAT_STORE=str(root / store), LOG=str(log)),
            check=True,
            stdout=subprocess.DEVNULL,
        )
        return log, report

    run(a, "seed", "prime")

    for i, tree in enumerate([a, b]):
        f, v = edits[i]
        (tree / "local" / f).write_text(v)
        f, v = edits[2]
        if n != 0:
            (tree / "common" / f).write_text(v)
    for arm in (["shared", "local"] if n % 2 else ["local", "shared"]):
        for suffix in ("ab" if arm == "local" else "a"):
            shutil.copytree(root / "seed", root / (arm + suffix))
        # Neither arm inherits compiler output from the other.
        for tree in (a, b):
            for path in tree.glob("*/*"):
                if path.suffix in (".rmeta", ".dll"):
                    path.unlink()
        with ThreadPoolExecutor(2 if mode == "concurrent" else 1) as pool:
            start = time.perf_counter()
            cost = cpu()
            runs = list(
                pool.map(
                    lambda t: run(t, arm + ("a" if arm == "shared" else t.name), arm),
                    [a, b],
                )
            )
            finish = time.perf_counter()
            paircpu = cpu() - cost
        shutil.copytree(a / "local", c)
        f, v = edits[1]
        (c / f).write_text((b / "local" / f).read_text())
        fail = subprocess.run(cmd, cwd=c, capture_output=True, text=True)
        if not fail.returncode or error not in fail.stderr + fail.stdout:
            raise RuntimeError(fail)
        (c / f).write_text(
            v.replace("price();", "price(1);").replace("Price();", "Price(1);")
        )
        subprocess.run(cmd, cwd=c, check=True, capture_output=True)
        end = time.perf_counter()
        totalcpu = cpu() - cost
        shutil.rmtree(c)
        starts = sorted(x for log, _ in runs for x in log.read_text().splitlines())
        reports = [json.loads(p.read_text()) for _, p in runs]
        expected = ["common"] * (0 if not n else 1 if arm == "shared" else 2) + [
            "local"
        ] * 2
        if starts != expected:
            raise RuntimeError((starts, expected))
        for (log, _), report in zip(runs, reports):
            checks = report["checks"]
            if set(checks) != {"warm", "common", "local"} or not all(
                row["passed"] and row["event"] and not row["event"]["unknown"]
                for row in checks.values()
            ):
                raise RuntimeError(report)
            if sorted(
                k for k, v in checks.items() if v["event"]["decision"] == "ran"
            ) != sorted(log.read_text().splitlines()):
                raise RuntimeError(report)
        for name in ("warm", "common", "local"):
            keys = {r["checks"][name]["event"]["key"] for r in reports}
            if len(keys) != (2 if name == "local" else 1):
                raise RuntimeError((name, keys))
        print(
            json.dumps(
                dict(
                    mode=mode,
                    lang=lang,
                    n=n,
                    arm=arm,
                    starts=starts,
                    ms=sum(r["elapsed_ms"] for r in reports),
                    wall=finish - start,
                    cpu=paircpu,
                    total=end - start,
                    totalcpu=totalcpu,
                    error=error,
                )
            ),
            flush=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--smoke", action="store_true", help="run one concurrent pair per language"
    )
    args = parser.parse_args()
    args.output.mkdir()
    for mode in (["concurrent"] if args.smoke else ["concurrent", "handoff"]):
        out = args.output.resolve() / mode
        out.mkdir()
        for n in ([1] if args.smoke else range(5)):
            for lang in ["rust", "csharp"]:
                with tempfile.TemporaryDirectory() as root:
                    pair(Path(root).resolve(), lang, n, mode, args.tool.resolve(), out)


if __name__ == "__main__":
    main()
