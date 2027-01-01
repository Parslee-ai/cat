import sys
from pathlib import Path
import tempfile
import unittest

from fixture import fixture, EDITS
from replay import git

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from staged import inspect_group  # noqa: E402


class Staged(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.a = root / "first"
        self.b = root / "second"
        self.a.mkdir()
        fixture(self.a, "rust")
        git(self.a, "checkout", "--detach", "base")
        git(self.a, "worktree", "add", "--detach", str(self.b), "base")
        for path, name in [(self.a, "api.rs"), (self.b, "caller.rs")]:
            (path / name).write_text(EDITS["rust"][name])
            git(path, "add", name)

    def run_check(self, script):
        return inspect_group([self.a, self.b], "base", [sys.executable, "-c", script])

    def test_conflicting_indexes_need_no_oracle_until_repaired(self):
        (self.b / "api.rs").write_text("pub fn price(_unit: bool) {}")
        git(self.b, "add", "api.rs")
        log = self.a.parent / "calls"
        cmd = [
            sys.executable,
            "-c",
            f"open({str(log)!r}, 'a').write('x');print('PASS')",
        ]
        r = inspect_group([self.a, self.b], "base", cmd, stop_on_conflict=True)
        self.assertEqual(r["result"], "merge-conflict")
        self.assertTrue(r["current"])
        self.assertFalse(log.exists())
        git(self.b, "restore", "--staged", "api.rs")
        r = inspect_group([self.a, self.b], "base", cmd, stop_on_conflict=True)
        self.assertEqual(r["result"], "pass")
        self.assertEqual(log.read_text(), "xxxx")

    def test_detects_before_commit_and_leaves_index_alone(self):
        (self.a / "api.rs").write_text("unstaged bytes")

        def state():
            return [
                (
                    git(p, "rev-parse", "HEAD").stdout,
                    git(p, "diff", "--cached").stdout,
                    git(p, "diff").stdout,
                )
                for p in [self.a, self.b]
            ]

        before = state()
        r = self.run_check("""from pathlib import Path
if Path('caller.rs').read_text() and 'currency' in Path('api.rs').read_text():
    print('FAIL call');exit(1)
print('PASS')""")
        self.assertEqual(r["result"], "interaction")
        self.assertEqual(state(), before)
        for item, p in zip(r["sources"], [self.a, self.b]):
            self.assertEqual(item["tree"], git(p, "write-tree").stdout.strip())
            self.assertTrue(item["staged"])

    def test_index_movement_withdraws_pass(self):
        r = self.run_check(f"""import subprocess
subprocess.run(['git','-C',{str(self.b)!r},'restore','--staged','caller.rs'])
print('PASS')""")
        self.assertEqual(r["result"], "stale")
        self.assertNotIn("cases", r)

    def test_binary_rename_delete_and_committed_partner(self):
        (self.a / "new file").write_bytes(b"\0\xff\n")
        git(self.a, "add", "new file")
        git(self.a, "rm", "other.rs")
        git(self.a, "mv", "lib.rs", "new name")
        git(self.b, "restore", "--staged", "--worktree", "caller.rs")
        git(self.b, "checkout", "--detach", "caller.rs")
        r = self.run_check("print('PASS')")
        self.assertEqual(r["result"], "pass")
        self.assertFalse(r["sources"][1]["staged"])
        self.assertEqual(
            r["sources"][0]["tree"], git(self.a, "write-tree").stdout.strip()
        )

    def test_rejects_mixed_repositories(self):
        other = self.a.parent / "other"
        other.mkdir()
        fixture(other, "rust")
        with self.assertRaises(ValueError):
            inspect_group([self.a, other], "base", ["never-run"])

    def test_refuses_redirected_index_before_any_writes(self):
        from unittest.mock import patch

        with patch.dict("os.environ", GIT_INDEX_FILE=str(self.a / "index")):
            with self.assertRaises(ValueError):
                self.run_check("print('PASS')")
        self.assertFalse((self.a / "index").exists())
