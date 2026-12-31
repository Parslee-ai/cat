"""Check both directions of non-monotonic failure with real compilers."""

from pathlib import Path
import json
import sys
import tempfile

import fixture
from replay import replay


def trial(language, masking, share):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        fixture.fixture(root, language, three=True, masking=masking)
        report = replay(
            root,
            "base",
            list(fixture.EDITS[language]),
            [
                sys.executable,
                str(Path(fixture.__file__).resolve()),
                language,
                "capacity-oracle",
            ],
            share=share,
            all_subsets=True,
        )
        expected = ["pass"] * 4
        expected[0 if masking else 3] = "interaction"
        if [c["result"] for c in report["cases"]] != expected or len(
            report["runs"]
        ) != (9 if share else 18):
            raise RuntimeError(report)
        return dict(language=language, masking=masking, **report)


if __name__ == "__main__":
    for language in ("rust", "csharp"):
        for masking in (False, True):
            for share in (masking, not masking):
                print(json.dumps(trial(language, masking, share)), flush=True)
