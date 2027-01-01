import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOL = Path(__file__).resolve().parents[2] / "tools/build_once.py"
BUILD = """
from pathlib import Path
import subprocess
with open("count","a") as log:
    log.write("built")
print("compiler output")
Path("out").mkdir(exist_ok=True)
subprocess.run(["rustc","--test","tests.rs","-o","out/suite"],check=True)
"""


class BuildOnce(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "tests.rs").write_text("""
#[test] fn isolated() {
    std::fs::File::create_new("marker").unwrap();
}
#[test] fn broken() { panic!() }
#[test] fn changes() {
    std::fs::write(std::env::current_exe().unwrap().with_file_name("extra"), "x").unwrap();
}
""")

    def invoke(self, names, code, command=BUILD, pins=None):
        requests = [dict(id=str(i), tests=[n]) for i, n in enumerate(names)]
        for item, pin in zip(requests, pins or []):
            item.update(pin)
        (self.root / "requests").write_text(json.dumps(requests))
        p = subprocess.run(
            [
                sys.executable,
                TOOL,
                "rust",
                "out",
                "suite",
                "requests",
                *(["--follow", "."] if pins else []),
                "--",
                sys.executable,
                "-c",
                command,
            ],
            cwd=self.root,
            text=True,
            capture_output=True,
            timeout=90,
        )
        self.assertEqual(p.returncode, code, p.stderr)
        return sorted(map(json.loads, p.stdout.splitlines()), key=lambda r: r["id"])

    def branch(self):
        def git(*args):
            return subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=T",
                    "-c",
                    "user.email=t@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    *args,
                ],
                cwd=self.root,
                text=True,
            ).strip()

        git("init", "-q")
        git("commit", "--allow-empty", "-qm", "one")
        git("commit", "--allow-empty", "-qm", "two")
        git("branch", "author", "HEAD")
        git("checkout", "--detach", "-q")
        return dict(ref="refs/heads/author", head=git("rev-parse", "HEAD"))

    def test_detached_producer_skips_obsolete_build(self):
        pin = self.branch()
        subprocess.run(
            ["git", "branch", "-f", "author", "HEAD^"], cwd=self.root, check=True
        )
        rows = self.invoke(
            ["isolated", "isolated"], 2, pins=[pin, dict(pin, ref="refs/heads/gone")]
        )
        self.assertEqual([r["status"] for r in rows], ["stale", "inconclusive"])
        self.assertFalse((self.root / "count").exists())
        self.assertEqual(self.invoke(["isolated"], 2, pins=[dict(pin, ref="HEAD")]), [])
        self.assertFalse((self.root / "count").exists())

    def test_current_request_survives_an_outdated_peer(self):
        pin = self.branch()
        old = dict(pin, head="0" * 40)
        rows = self.invoke(["broken", "isolated"], 2, pins=[old, pin])
        self.assertEqual([r["status"] for r in rows], ["stale", "observed-pass"])
        self.assertEqual(rows[0]["current"], pin["head"])
        self.assertNotIn("bundle", rows[0])
        self.assertEqual((self.root / "count").read_text(), "built")

    def test_branch_moves_during_build_reviewer_still_needs_snapshot(self):
        pin = self.branch()
        cmd = (
            BUILD + 'subprocess.run(["git","branch","-f","author","HEAD^"],check=True)'
        )
        rows = self.invoke(["broken", "isolated", "broken"], 2, cmd, [pin, {}, {}])
        self.assertEqual(
            [r["status"] for r in rows], ["stale", "observed-pass", "failed"]
        )
        self.assertEqual((self.root / "count").read_text(), "built")

    def test_branch_moves_during_test(self):
        pin = self.branch()
        (self.root / "tests.rs").write_text(
            '#[test] fn move_ref() { assert!(std::process::Command::new("git")'
            '.args(["-C", '
            + json.dumps(str(self.root))
            + ', "branch","-f","author","HEAD^"])'
            ".status().unwrap().success()); }"
        )
        rows = self.invoke(["move_ref"], 2, pins=[pin])
        self.assertEqual(rows[0]["status"], "stale")
        self.assertIn("bundle", rows[0])

    def test_one_build_separate_verdicts(self):
        rows = self.invoke(["isolated", "broken", "isolated"], 1)
        self.assertEqual((self.root / "count").read_text(), "built")
        self.assertEqual(len({r["bundle"] for r in rows}), 1)
        self.assertEqual(
            [r["status"] for r in rows], ["observed-pass", "failed", "observed-pass"]
        )
        self.assertEqual(rows[1]["failed"], ["broken"])

    def test_missing_and_modified(self):
        rows = self.invoke(["absent", "changes", "isolated"], 2)
        self.assertEqual(
            [r["status"] for r in rows], ["inconclusive", "stale", "observed-pass"]
        )
        self.assertFalse((self.root / "out/extra").exists())

    def test_reject_before_build(self):
        self.assertEqual(self.invoke(["--ignored"], 2), [])
        (self.root / "out").mkdir()
        (self.root / "out/suite").touch()
        self.assertEqual(self.invoke(["isolated"], 2), [])
        self.assertFalse((self.root / "count").exists())

    def test_failed_or_missing_build(self):
        for command in [
            "raise SystemExit(3)",
            "pass",
            "import os; os.mkdir('out'); os.symlink('../tests.rs','out/suite')",
        ]:
            self.assertEqual(self.invoke(["isolated"], 2, command), [])

    def test_csharp_report_paths_use_canonical_temp_directory(self):
        from unittest.mock import patch
        from types import SimpleNamespace

        sys.path.insert(0, str(TOOL.parent))
        self.addCleanup(sys.path.pop, 0)
        import build_once

        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        out = self.root / "out"
        out.mkdir()
        (out / "tests.dll").touch()
        args = SimpleNamespace(
            language="csharp", root=out, artifact="tests.dll", timeout=10
        )

        def execute(language, artifact, names, timeout):
            self.assertEqual(artifact, artifact.resolve(strict=True))
            self.assertNotEqual(artifact.parent, out)
            return [(names[0], True)]

        with (
            patch.object(tempfile, "tempdir", str(alias)),
            patch.object(build_once.exact, "execute", execute),
        ):
            result = build_once.check(
                args, build_once.fingerprint(out), dict(id="a", tests=["Group.Member"])
            )
        self.assertEqual(result["status"], "observed-pass")
