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
    report = compare(drafts)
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
    sys.exit({"disagreement": 1, "overlap": 0, "disjoint": 0}.get(result["result"], 2))
