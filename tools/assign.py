"""Compare planned changes and regression coverage before authors start."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from examples import compare


def inspect(plan, base, original=None):
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", base):
        raise ValueError("expected a full base ID")
    if type(plan) is not list or not 4 <= len(plan) <= 34 or plan[0] != base:
        raise ValueError("need two to 32 assignments on this base")
    if type(plan[1]) is dict:
        report = check_limits(plan)
    else:
        report = check_examples(plan)
    if original is not None:
        previous = inspect(original, base)

        # Only answers may change. Preserve typed baseline, participants,
        # coverage and row order so notices remain addressable.
        def scope(value):
            return json.dumps(value[:2] + [[r[0] for r in a] for a in value[2:]])

        if scope(original) != scope(plan):
            raise ValueError("assignment scope changed")
        report["previous"] = previous["plan"]
    encoded = json.dumps(plan, separators=(",", ":")).encode()
    return dict(report, base=base, plan=hashlib.sha256(encoded).hexdigest())


def check_examples(plan):
    fixture = plan[1]
    compare([fixture])  # Verify the baseline even for unselected examples.
    drafts = []
    for assignment in plan[2:]:
        if type(assignment) is not list:
            raise ValueError("expected a list of selections")
        rows = []
        for selection in assignment:
            if type(selection) is not list or len(selection) not in (1, 2):
                raise ValueError("expected [index] or [index, new answer]")
            i = selection[0]
            if type(i) is not int or not 0 <= i < len(fixture):
                raise ValueError("unknown example")
            row = fixture[i]
            rows.append(row if len(selection) == 1 else row[:2] + selection[1:])
        drafts.append(rows)
    return compare(drafts)


def check_limits(plan):
    """Sum additional reservations against the remaining capacity on this base."""
    header = plan[1]
    if (
        set(header) != {"limits"}
        or type(header["limits"]) is not list
        or not header["limits"]
    ):
        raise ValueError("need a nonempty table of remaining limits")
    limits = []
    names = set()
    for row in header["limits"]:
        if type(row) is not list or len(row) != 2:
            raise ValueError("expected [resource, remaining]")
        name, value = row
        if (
            type(name) is not str
            or not name.strip()
            or name in names
            or type(value) is not int
            or value < 0
        ):
            raise ValueError("need distinct resources with nonnegative integer limits")
        names.add(name)
        limits.append(value)

    contributors = [[] for _ in limits]
    totals = [0] * len(limits)
    for actor, rows in enumerate(plan[2:]):
        if type(rows) is not list or not rows:
            raise ValueError("missing reservations")
        seen = set()
        for index, row in enumerate(rows):
            if type(row) is not list or len(row) != 2:
                raise ValueError("expected [resource index, units]")
            key, units = row
            if (
                type(key) is not int
                or not 0 <= key < len(limits)
                or key in seen
                or type(units) is not int
                or units < 0
            ):
                raise ValueError("invalid or duplicate reservation")
            seen.add(key)
            if units:
                contributors[key].append([actor, index])
                totals[key] += units
    overages = [
        dict(resource=k, excess=totals[k] - limit, contributors=contributors[k])
        for k, limit in enumerate(limits)
        if totals[k] > limit
    ]
    return dict(
        result="over-budget" if overages else "within-budget", overages=overages
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--original", type=Path)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    try:
        old = json.loads(args.original.read_bytes()) if args.original else None
        if args.original and old is None:
            raise ValueError("missing original")
        result = inspect(json.loads(args.plan.read_bytes()), args.base, old)
    except (ValueError, OSError, RecursionError):
        result = dict(result="inconclusive")
    print(json.dumps(result))
    sys.exit(
        {
            "over-budget": 1,
            "within-budget": 0,
            "disagreement": 1,
            "overlap": 0,
            "disjoint": 0,
        }.get(result["result"], 2)
    )
