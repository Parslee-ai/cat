"""Run existing checks and one reviewed peer regression on a trusted draft build."""

import argparse
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

from admit import fingerprint
from exact import execute, valid_selection


def assess(language, root, artifact, bundle, regular, peer, timeout):
    root = Path(root).resolve()
    path = (root / artifact).resolve()
    names = [*regular, peer]
    if (
        not regular
        or not valid_selection(names)
        or timeout < 1
        or not path.is_relative_to(root)
        or not path.is_file()
        or language not in ("rust", "csharp")
    ):
        raise ValueError("invalid bundle path or test selection")
    runs = []

    def finish(status):
        return dict(status=status, peer=peer, bundle=bundle, runs=runs)

    for selected in (names, [peer]):
        if fingerprint(root) != bundle:
            return finish("stale")
        rows = execute(language, path, selected, timeout)
        if fingerprint(root) != bundle:
            return finish("stale")
        if sorted(n for n, _ in rows) != sorted(selected):
            return finish("inconclusive")
        results = dict(rows)
        runs.append(results)
        if any(not passed for n, passed in rows if n != peer):
            return finish("existing-failure")
        if results[peer]:
            return finish("observed-pass" if len(runs) == 1 else "unstable")
    return finish("peer-test-failed-twice")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=["rust", "csharp"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--artifact", required=True)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--regular", action="append", required=True)
    parser.add_argument("--peer", required=True)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    try:
        report = assess(**vars(args))
    except (
        KeyError,
        ValueError,
        OSError,
        ET.ParseError,
        subprocess.SubprocessError,
    ) as e:
        report = dict(status="inconclusive", error=type(e).__name__)
    print(json.dumps(report))
    return {"observed-pass": 0, "existing-failure": 1, "peer-test-failed-twice": 1}.get(
        report["status"], 2
    )


if __name__ == "__main__":
    raise SystemExit(main())
