"""Run a balanced, paired mechanism check. Includes setup of the scratch clone."""

import json
import random
import sys
from fixture import trial


def main():
    rng = random.Random(42)
    for lang in ("rust", "csharp"):
        order = [True, False] * 3
        rng.shuffle(order)
        for pair, first in enumerate(order):
            for shared in (first, not first):
                report = trial(lang, shared)
                expected = 8 if shared else 13
                if len(report["runs"]) != expected:
                    sys.exit("unexpected execution count")
                print(json.dumps(dict(language=lang, pair=pair, **report)), flush=True)


if __name__ == "__main__":
    main()
