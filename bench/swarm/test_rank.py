import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from fixture import fixture, EDITS

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from rank import rank, features  # noqa: E402


class RankTests(unittest.TestCase):
    def test_selectivity_and_stable_ties(self):
        rows = rank(
            [
                (set(), {"common", "rare"}),
                (set(), {"common"}),
                (set(), {"common", "rare"}),
            ]
        )
        self.assertEqual([r["pair"] for r in rows], [[0, 2], [0, 1], [1, 2]])
        self.assertEqual([r["score"] for r in rows], [1, 0, 0])

    def test_deletions_count_and_other_languages_do_not(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fixture(root, "rust")
            files, tokens = features(root, "api.rs", "base", "rust")
            self.assertEqual(files, {"api.rs"})
            self.assertIn("_currency", tokens)
            self.assertEqual(features(root, "api.rs", "base", "csharp"), (set(), set()))

    def test_prioritizes_unrelated_paths_with_matching_calls(self):
        for language in ("rust", "csharp"):
            with self.subTest(language=language), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                fixture(root, language)
                cmd = [
                    sys.executable,
                    str(Path(__file__).resolve().parents[2] / "tools/rank.py"),
                    language,
                    "--repo",
                    root,
                    "--base",
                    "base",
                    "--top",
                    "1",
                ]
                for name in reversed(EDITS[language]):
                    cmd += ["--head", name]
                result = json.loads(subprocess.check_output(cmd))
                self.assertEqual(result["pairs"], 3)
                self.assertEqual(len(result["candidates"]), 1)
                candidate = result["candidates"][0]
                self.assertEqual(candidate["paths"], 0)
                self.assertEqual(candidate["pair"], [1, 2])
