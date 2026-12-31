import sys
import tempfile
import unittest
from pathlib import Path
from fixture import fixture, EDITS
from replay import git, replay


class ReplayTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        fixture(self.root, "rust")

    def run_checks(self, script, **kwargs):
        return replay(
            self.root,
            "base",
            list(EDITS["rust"]),
            [sys.executable, "-c", script],
            **kwargs,
        )

    def test_isolation_and_sharing(self):
        dirty = self.root / "caller.rs"
        dirty.write_text("uncommitted")
        for shared, count in [(False, 12), (True, 7)]:
            data = self.run_checks("print('PASS')", share=shared)
            self.assertEqual(len(data["runs"]), count)
            self.assertIs(data["objects"], False)
            self.assertEqual([x["result"] for x in data["cases"]], ["pass"] * 3)
            self.assertEqual(dirty.read_text(), "uncommitted")
            self.assertEqual(git(self.root, "worktree", "list").stdout.count("\n"), 1)

    def test_objects_checks_the_actual_merged_commit(self):
        data = self.run_checks(
            """import os,subprocess
from pathlib import Path
assert not list(Path.cwd().iterdir())
def read(name):
    return subprocess.check_output(['git','--git-dir',os.environ['CAT_REPLAY_GIT_DIR'],
        'cat-file','blob',os.environ['CAT_REPLAY_COMMIT']+':'+name])
if b'currency' in read('api.rs') and read('caller.rs'):
    print('FAIL incompatible')
    exit(1)
print('PASS')""",
            objects=True,
        )
        self.assertTrue(data["objects"])
        self.assertEqual(
            [x["result"] for x in data["cases"]], ["interaction", "pass", "pass"]
        )
        self.assertEqual(len(data["runs"]), 8)

    def test_full_pass_does_not_erase_failing_pair(self):
        script = """from pathlib import Path
if Path('caller.rs').read_text() and 'currency' in Path('api.rs').read_text() and not Path('other.rs').read_text():
    print('FAIL limit')
    exit(1)
print('PASS')"""
        for shared, count in [(True, 9), (False, 18)]:
            result = self.run_checks(script, all_subsets=True, share=shared)
            self.assertEqual(
                [c["result"] for c in result["cases"]],
                ["interaction", "pass", "pass", "pass"],
            )
            self.assertEqual(len(result["runs"]), count)

    def test_last_control_required_for_whole_group(self):
        result = self.run_checks(
            """from pathlib import Path
if Path('other.rs').read_text() and not Path('caller.rs').read_text() and 'currency' not in Path('api.rs').read_text():
    print('FAIL alone')
    exit(1)
print('PASS')""",
            all_subsets=True,
        )
        self.assertEqual(result["cases"][-1]["result"], "inconclusive-controls")
        self.assertEqual(result["cases"][0]["result"], "pass")

    def advance(self, parent, name, value):
        git(self.root, "checkout", "--detach", parent)
        (self.root / name).write_text(value)
        git(self.root, "add", name)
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
        return git(self.root, "rev-parse", "HEAD").stdout.strip()

    def test_diverged_controls_and_combinations_see_the_landing_base(self):
        base = self.advance("base", "marker", "latest")
        later = self.advance(base, "other.rs", "newer")
        cmd = [
            sys.executable,
            "-c",
            """from pathlib import Path
assert Path("marker").read_text()=="latest"
if Path("caller.rs").read_text() and "currency" in Path("api.rs").read_text():
    print("FAIL price")
    exit(1)
print("PASS")""",
        ]
        for share, count in [(True, 10), (False, 19)]:
            report = replay(
                self.root,
                base,
                ["api.rs", "caller.rs", later],
                cmd,
                onto=True,
                share=share,
                all_subsets=True,
            )
            self.assertEqual(
                [c["result"] for c in report["cases"]],
                ["interaction", "pass", "pass", "interaction"],
            )
            self.assertEqual(len(report["runs"]), count)
            self.assertEqual(len(report["control_trees"]), 3)
            self.assertTrue(all(report["control_trees"].values()))

    def test_stacked_and_base_conflict_do_not_hide_independent_pair(self):
        base = self.advance("base", "api.rs", "conflict")
        stacked = self.advance("caller.rs", "marker", "stacked")
        report = replay(
            self.root,
            base,
            ["api.rs", "caller.rs", stacked, "other.rs"],
            [sys.executable, "-c", "print('PASS')"],
            onto=True,
            all_subsets=True,
        )
        self.assertEqual(
            [c["result"] for c in report["cases"][:6]],
            ["base-conflict"] * 3 + ["stacked", "pass", "pass"],
        )
        self.assertEqual(len(report["cases"]), 11)
        self.assertEqual(len(report["runs"]), 6)
        self.assertEqual(list(report["control_trees"].values()).count(None), 1)
        with self.assertRaisesRegex(ValueError, "already included"):
            replay(self.root, base, ["base", "other.rs"], ["false"], onto=True)

    def test_tree_sharing_requires_explicit_scope(self):
        for settings in ({}, {"objects": True, "share": False}):
            with self.assertRaises(ValueError):
                self.run_checks("print('PASS')", share_trees=True, **settings)

    def test_identical_trees_share_but_each_failed_pair_repeats(self):
        alias = self.advance("base", "api.rs", EDITS["rust"]["api.rs"])
        script = """import os, subprocess
assert "CAT_REPLAY_COMMIT" not in os.environ
def read(name):
    return subprocess.check_output(["git", "--git-dir", os.environ["CAT_REPLAY_GIT_DIR"],
        "cat-file", "blob", os.environ["CAT_REPLAY_TREE"] + ":" + name])
if b"currency" in read("api.rs") and read("caller.rs"):
    print("FAIL incompatible")
    exit(1)
print("PASS")"""
        for onto in (False, True):
            data = replay(
                self.root,
                "base",
                ["api.rs", alias, "caller.rs"],
                [sys.executable, "-c", script],
                objects=True,
                share_trees=True,
                onto=onto,
            )
            self.assertEqual(len(data["runs"]), 6)
            same, left, right = data["cases"]
            self.assertEqual(same["result"], "pass")
            self.assertEqual(len(set(same["checks"])), 2)
            self.assertEqual(left["checks"], right["checks"])
            self.assertNotEqual(left["commits"][-1], right["commits"][-1])
            self.assertNotEqual(left["repeat"], right["repeat"])
            for case in (left, right):
                self.assertEqual(case["result"], "interaction")
                repeat = data["runs"][case["repeat"]]
                self.assertEqual(repeat["tree"], case["tree"])
                self.assertEqual(repeat["commit"], case["commits"][-1])

    def test_no_proof(self):
        for command in ["pass", "print('FAIL E'); exit(1)", "exit(2)"]:
            data = self.run_checks(command)
            self.assertTrue(
                all(x["result"] == "inconclusive-controls" for x in data["cases"])
            )

    def test_flaky_combination(self):
        marker = self.root.parent / (self.root.name + ".once")
        self.addCleanup(marker.unlink, missing_ok=True)
        data = self.run_checks(f"""from pathlib import Path
p=Path({str(marker)!r})
if not p.exists() and Path('caller.rs').read_text() and 'currency' in Path('api.rs').read_text():
    p.touch()
    print('FAIL E')
    exit(1)
print('PASS')""")
        self.assertEqual(data["cases"][0]["result"], "inconclusive-repeat")

    def test_same_file_conflict(self):
        git(self.root, "checkout", "--detach", "base")
        (self.root / "api.rs").write_text("pub fn other() {}")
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
            "clash",
        )
        report = replay(self.root, "base", ["HEAD", "api.rs"], ["false"])
        self.assertEqual(report["cases"][0]["result"], "merge-conflict")
        self.assertFalse(report["runs"])


if __name__ == "__main__":
    unittest.main()
