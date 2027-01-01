"""Audit one trusted batch prediction against a pinned landing and a fresh check."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench" / "swarm"))
from replay import borrow_objects, check_tree, git, snapshot  # noqa: E402


def audit(source, report, landing, command, timeout=120):
    heads = report["heads"]
    if (
        report["schema"] != 1
        or report["current"] is not True
        or report["result"] not in ("pass", "interaction")
        or type(report["objects"]) is not bool
        or not isinstance(heads, list)
        or not 2 <= len(heads) <= 8
        or len(set([report["base"], *heads])) != len(heads) + 1
    ):
        raise ValueError("expected a current batch observation")
    cases = report["cases"]
    controls = [[]] + [[h] for h in heads]
    for i, group in enumerate(controls):
        if cases[i]["heads"] != group or cases[i]["result"] != "pass":
            raise ValueError("missing control")
    whole = cases[len(controls)]
    interaction = report["result"] == "interaction"
    expected = "fail:" + report["diagnostic"] if interaction else "pass"
    if (
        whole["heads"] != heads
        or whole["result"] != expected
        or [r["verdict"] for r in whole["runs"]]
        != [expected] * (2 if interaction else 1)
    ):
        raise ValueError("inconsistent prediction")
    source = Path(source).resolve()
    oid = snapshot(source, landing)
    base = snapshot(source, oid + "^1")
    tree = git(source, "rev-parse", oid + "^{tree}").stdout.strip()
    result = dict(
        landing=oid,
        base=base,
        tree=tree,
        predicted_tree=whole["tree"],
        expected=expected,
    )
    expected_base = report["base"]
    if "landing_base" in report:
        # The fork was a control. The first parent must be the observed main.
        if (
            len(heads) != 2
            or report["landing_base"] != heads[0]
            or report["tracked"][0] != heads[0]
            or heads[1] not in report["tracked"][1:]
            or git(source, "merge-base", "--all", *heads).stdout.splitlines()
            != [report["base"]]
        ):
            raise ValueError("inconsistent divergence controls")
        expected_base = heads[0]
    if tree != whole["tree"] or base != expected_base:
        return dict(result, status="changed")
    with tempfile.TemporaryDirectory() as root:
        repo = Path(root) / "scratch"
        fmt = borrow_objects(repo, source)
        run = check_tree(repo, oid, command, timeout, report["objects"], fmt=fmt)
    observed = run["verdict"]
    status = "consistent" if observed == expected else "disagreement"
    if observed in ("timeout", "unknown"):
        status = "inconclusive"
    return dict(result, status=status, run=run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--landing", required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if not args.command or args.timeout < 1:
        parser.error("supply a trusted check and positive timeout")
    try:
        result = audit(
            args.repo,
            json.loads(args.report.read_text()),
            args.landing,
            args.command,
            args.timeout,
        )
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OSError,
        subprocess.CalledProcessError,
    ) as error:
        result = dict(status="inconclusive", error=type(error).__name__)
    print(json.dumps(result))
    # Even a reproduced failure must never become a successful check.
    if result["status"] == "consistent":
        return 0 if result["expected"] == "pass" else 1
    return 1 if result["status"] == "disagreement" else 2


if __name__ == "__main__":
    sys.exit(main())
