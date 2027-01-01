"""Suggest redundant substring terms within one scoped VSTest sweep."""

import json
import re
import sys

PREFIX = "FullyQualifiedName~"
SUFFIX = ")&Category!=Integration"


def expression(terms):
    return "(" + "|".join(PREFIX + term for term in terms) + SUFFIX


def parse(value):
    if (
        not isinstance(value, str)
        or not value.startswith("(" + PREFIX)
        or not value.endswith(SUFFIX)
    ):
        raise ValueError("expected a scoped VSTest substring filter")
    terms = value[len(PREFIX) + 1 : -len(SUFFIX)].split("|" + PREFIX)
    if not all(re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,255}", t) for t in terms):
        raise ValueError("only simple ASCII identifiers are supported")
    return terms


def plan(filters):
    if not isinstance(filters, list) or not filters:
        raise ValueError("expected an ordered array of scoped filters")
    earlier = {}
    lengths = set()
    proposed = []
    covered = []
    for chunk, value in enumerate(filters):
        keep = []
        removed = []
        sizes = sorted(lengths)
        for term in parse(value):
            # A match for the longer substring necessarily matches the shorter.
            # Use literal spelling even when the adapter ignores case.
            witness = next(
                (
                    term[i : i + n]
                    for n in sizes
                    for i in range(len(term) - n + 1)
                    if term[i : i + n] in earlier
                ),
                None,
            )
            if witness is None:
                keep.append(term)
            else:
                removed.append(
                    dict(
                        chunk=chunk,
                        term=term,
                        earlier=earlier[witness],
                        witness=witness,
                    )
                )
        # Never delete a whole invocation or emit an empty expression.
        if not keep:
            proposed.append(value)
            continue
        proposed.append(expression(keep))
        covered.extend(removed)
        for term in keep:
            earlier.setdefault(term, chunk)
            lengths.add(len(term))
    return dict(proposed=proposed, covered=covered)


if __name__ == "__main__":
    try:
        print(json.dumps(plan(json.load(sys.stdin))))
    except (ValueError, RecursionError) as error:
        sys.exit(f"inconclusive: {error}")
