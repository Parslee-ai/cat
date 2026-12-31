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

    def test_screen_refills_budget_after_stack_and_bad_control(self):
        from replay import git, snapshot
        from rank import screen

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fixture(root, "rust")

            def advance(ref, name, content):
                git(root, "checkout", "--detach", ref)
                (root / name).write_text(content)
                git(
                    root,
                    "-c",
                    "user.name=test",
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "-qam",
                    "advance",
                )
                return snapshot(root, "HEAD")

            base = advance("base", "other.rs", "pub fn main_only(){}")
            child = advance("api.rs", "api.rs", "pub fn price(x: u32){}")
            heads = [
                snapshot(root, ref) for ref in ("api.rs", "caller.rs", "other.rs")
            ] + [child]
            rows = [dict(pair=x) for x in [[0, 3], [2, 0], [1, 2], [0, 1], [1, 3]]]
            result = screen(root, base, heads, rows, 1)
            self.assertEqual(result["stacked"], [[0, 3]])
            self.assertEqual(
                result["controls"], {2: "base-conflict", 0: "clean", 1: "clean"}
            )
            self.assertEqual(result["candidates"], [rows[3]])
