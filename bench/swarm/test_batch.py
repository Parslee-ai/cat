import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixture import fixture, EDITS
from replay import ControlHistory, batch, git, snapshot


class LandingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        fixture(self.root, "rust")
        self.heads = list(EDITS["rust"])

    def check(self, script, base="base"):
        return batch(self.root, base, self.heads, [sys.executable, "-c", script])

    def test_format_is_read_once_for_private_checkouts(self):
        for fmt in ("sha1", "sha256"):
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as temp:
                source = Path(temp) / "with spaces"
                source.mkdir()
                git(source, "init", "-q", "--object-format=" + fmt)
                fixture(source, "rust")
                with patch("replay.git", wraps=git) as calls:
                    result = batch(
                        source,
                        "base",
                        self.heads,
                        [
                            sys.executable,
                            "-c",
                            """
from pathlib import Path
import subprocess, sys
assert subprocess.check_output(["git", "rev-parse", "--show-object-format"],
                               text=True).strip() == sys.argv[1]
Path(".git/marker").touch(exist_ok=False)
print("PASS")
""",
                            fmt,
                        ],
                    )
                self.assertEqual(result["result"], "pass")
                self.assertEqual(len(result["cases"]), 5)
                probes = [
                    c for c in calls.call_args_list if "--show-object-format" in c.args
                ]
                self.assertEqual(len(probes), 1)
                self.assertIn("--git-path", probes[0].args)
                self.assertFalse((source / ".git/marker").exists())

    def test_isolates_matching_failure_without_dropping_different_diagnostic(self):
        result = self.check("""from pathlib import Path
if Path('caller.rs').read_text():
    if 'currency' in Path('api.rs').read_text():
        print('FAIL caller')
        exit(1)
    if Path('other.rs').read_text():
        print('FAIL different')
        exit(1)
print('PASS')""")
        self.assertEqual(result["result"], "interaction")
        self.assertEqual(result["diagnostic"], "caller")
        self.assertEqual(result["reproducing_heads"], result["heads"][:2])
        self.assertEqual(result["cases"][5]["result"], "fail:different")

    def test_pairwise_pass_is_insufficient(self):
        result = self.check("""from pathlib import Path
if Path('caller.rs').read_text() and Path('other.rs').read_text() and 'currency' in Path('api.rs').read_text():
    print('FAIL limit')
    exit(1)
print('PASS')""")
        self.assertEqual(result["result"], "interaction")
        self.assertEqual(result["reproducing_heads"], result["heads"])
        self.assertEqual([x["result"] for x in result["cases"][5:]], ["pass"] * 3)

    def test_only_combination_needs_a_merge_after_a_fast_forward(self):
        for base, heads, follow in [
            ("base", self.heads[:2], False),
            (self.heads[0], [self.heads[1]], True),
        ]:
            with self.subTest(base=base), patch("replay.git", wraps=git) as calls:
                report = batch(
                    self.root,
                    base,
                    heads,
                    [sys.executable, "-c", "print('PASS')"],
                    follow_base=follow,
                    objects=True,
                )
                self.assertEqual(report["result"], "pass")
                self.assertEqual(len(report["cases"]), 4)
                self.assertTrue(all(len(c["runs"]) == 1 for c in report["cases"]))
                for head, case in zip(report["heads"], report["cases"][1:3]):
                    expected = git(
                        self.root, "rev-parse", head + "^{tree}"
                    ).stdout.strip()
                    self.assertEqual(case["tree"], expected)
                merges = [c for c in calls.call_args_list if c.args[1] == "merge-tree"]
                self.assertEqual(len(merges), 1)

    def test_diverging_controls_still_merge_the_new_base(self):
        with patch("replay.git", wraps=git) as calls:
            report = batch(
                self.root,
                self.heads[2],
                self.heads[:2],
                [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; assert Path('other.rs').read_text(); print('PASS')",
                ],
            )
        self.assertEqual(report["result"], "pass")
        merges = [c for c in calls.call_args_list if c.args[1] == "merge-tree"]
        self.assertEqual(len(merges), 3)

    def test_controls_include_latest_base(self):
        git(self.root, "checkout", "--detach", "base")
        (self.root / "marker").write_text("new main")
        git(self.root, "add", "marker")
        git(
            self.root,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "advance",
        )
        result = self.check(
            "from pathlib import Path; assert Path('marker').read_text()=='new main'; print('PASS')",
            base="HEAD",
        )
        self.assertEqual(result["result"], "pass")
        self.assertEqual(len(result["cases"]), 5)

    def test_pinned_batch_verifies_all_ids_together_and_rejects_missing(self):
        import subprocess

        base, *heads = [snapshot(self.root, ref) for ref in ["base", *self.heads]]
        cmd = [sys.executable, "-c", "print('PASS')"]
        with patch("replay.git", wraps=git) as run:
            report = batch(self.root, base, heads, cmd, objects=True)
        self.assertEqual(report["result"], "pass")
        pins = [
            c.args
            for c in run.call_args_list
            if c.args[1:3] == ("rev-parse", "--revs-only")
        ]
        self.assertEqual(len(pins), 2)
        self.assertEqual(pins[0], pins[1])
        self.assertEqual(pins[0][4:], tuple(h + "^{commit}" for h in [base, *heads]))
        with self.assertRaises(subprocess.CalledProcessError):
            batch(self.root, base, [heads[0], "0" * len(base)], cmd)
        with self.assertRaisesRegex(ValueError, "already included"):
            batch(self.root, heads[0], [base, heads[1]], cmd)

    def test_moving_head_invalidates_report(self):
        with patch(
            "replay.snapshot",
            side_effect=[
                snapshot(self.root, r)
                for r in ["base", *self.heads, "base", *reversed(self.heads)]
            ],
        ):
            result = self.check("print('PASS')")
        self.assertFalse(result["current"])
        self.assertEqual(result["result"], "stale")
        self.assertEqual(result["previous_result"], "pass")

    def test_base_change_stops_queued_checks_and_clears_history(self):
        git(self.root, "branch", "landing", "base")
        log = self.root / "calls"
        script = f"""from pathlib import Path
import subprocess
with Path({str(log)!r}).open('a') as out:
    out.write('x')
subprocess.run(['git','-C',{str(self.root)!r},'branch','-f','landing','api.rs'], check=True)
print('PASS')"""
        history = ControlHistory("reuse")
        history.passes["old"] = 1
        result = batch(
            self.root,
            "landing",
            self.heads,
            [sys.executable, "-c", script],
            jobs=1,
            history=history,
        )
        self.assertEqual(result["result"], "stale")
        self.assertFalse(result["current"])
        self.assertFalse(history.passes)
        self.assertEqual(log.read_text(), "x")
        self.assertNotIn("reproducing_heads", result)

    def test_deleted_head_stops_repeat_of_failed_combination(self):
        git(self.root, "branch", "moving", "caller.rs")
        log = self.root / "calls"
        script = f"""from pathlib import Path
import subprocess
if Path('caller.rs').read_text() and 'currency' in Path('api.rs').read_text():
    with Path({str(log)!r}).open('a') as out:
        out.write('x')
    subprocess.run(['git','-C',{str(self.root)!r},'branch','-D','moving'], capture_output=True)
    print('FAIL caller')
    exit(1)
print('PASS')"""
        result = batch(
            self.root,
            "base",
            ["api.rs", "moving"],
            [sys.executable, "-c", script],
            jobs=1,
        )
        self.assertEqual(result["result"], "stale")
        self.assertEqual(log.read_text(), "x")
        self.assertNotIn("diagnostic", result)

    def conflict(self):
        git(self.root, "checkout", "--detach", "base")
        (self.root / "api.rs").write_text("pub fn price(_country: bool) {}")
        git(
            self.root,
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qam",
            "alternative",
        )
        return snapshot(self.root, "HEAD")

    def test_stop_on_conflict_skips_only_impossible_batches(self):
        other = self.conflict()
        log = self.root / "runs"
        cmd = [
            sys.executable,
            "-c",
            f"open({str(log)!r}, 'a').write('x');print('PASS')",
        ]
        history = ControlHistory("reuse")

        def run(base, heads):
            return batch(
                self.root, base, heads, cmd, history=history, stop_on_conflict=True
            )

        pair = ["api.rs", "caller.rs"]
        self.assertEqual(run("base", pair)["result"], "pass")
        self.assertTrue(history.passes)
        conflict = run("base", ["api.rs", other])
        self.assertEqual(conflict["result"], "merge-conflict")
        self.assertTrue(conflict["group_conflict"])
        self.assertEqual(conflict["conflicting_controls"], [])
        self.assertEqual(conflict["cases"], [])
        self.assertFalse(history.passes)
        blocked = run(other, pair)
        self.assertEqual(blocked["result"], "inconclusive-controls")
        self.assertEqual(
            blocked["conflicting_controls"], [snapshot(self.root, pair[0])]
        )
        self.assertEqual(log.read_text(), "xxxx")
        self.assertEqual(run("base", pair)["controls"]["eligible"], 0)
        self.assertEqual(log.read_text(), "xxxxxxxx")
        history = ControlHistory("audit")
        self.assertEqual(run("base", ["api.rs", other])["result"], "merge-conflict")
        self.assertEqual(log.read_text(), "x" * 11)

    def test_conflict_disappears_before_report(self):
        other = self.conflict()
        from replay import combine

        def move(repo, a, b):
            result = combine(repo, a, b)
            if result is None:
                git(self.root, "branch", "-f", "moving", "caller.rs")
            return result

        git(self.root, "branch", "moving", other)
        with patch("replay.combine", side_effect=move):
            r = batch(
                self.root,
                "base",
                ["api.rs", "moving"],
                ["unused"],
                stop_on_conflict=True,
            )
        self.assertEqual(r["result"], "stale")
        self.assertFalse(r["current"])

    def test_invalid_controls_never_prove_an_interaction(self):
        result = self.check("print('FAIL invalid'); exit(1)")
        self.assertEqual(result["result"], "inconclusive-controls")
        self.assertNotIn("reproducing_heads", result)

    def test_watch_retracts_and_replaces_after_a_new_commit(self):
        import json
        import selectors
        import subprocess

        cli = Path(__file__).resolve().parents[2] / "tools" / "integrate.py"
        git(self.root, "branch", "moving", "caller.rs")
        oracle = """from pathlib import Path
if Path('caller.rs').read_text() and 'currency' in Path('api.rs').read_text():
    print('FAIL caller')
    exit(1)
print('PASS')"""
        with subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(cli),
                "--repo",
                str(self.root),
                "--base",
                "base",
                "--head",
                "api.rs",
                "--head",
                "moving",
                "--watch",
                "1",
                "--",
                sys.executable,
                "-c",
                oracle,
            ],
            stdout=subprocess.PIPE,
            bufsize=0,
        ) as watcher:
            try:

                def read():
                    with selectors.DefaultSelector() as selector:
                        selector.register(watcher.stdout, selectors.EVENT_READ)
                        self.assertTrue(selector.select(timeout=30), "missing state")
                    return json.loads(watcher.stdout.readline())

                initial = read()
                self.assertEqual(initial["result"], "interaction")
                git(self.root, "branch", "-f", "moving", "other.rs")
                notice = read()
                self.assertEqual(notice["result"], "stale")
                self.assertEqual(
                    notice["superseded"], [initial["base"], *initial["heads"]]
                )
                self.assertEqual(read()["result"], "pass")
                git(self.root, "branch", "-d", "moving")
                self.assertEqual(read()["result"], "unavailable")
            finally:
                watcher.terminate()
