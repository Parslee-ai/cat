import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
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


MOVE = """
import subprocess
subprocess.run(["git", "branch", "-f", "author", "HEAD~1"], check=True)
# The original request file is no longer authoritative.
open("requests", "w").write("[]")
"""
LAUNCH = """
import pathlib, subprocess, sys
held = pathlib.Path("held")
held.touch()
try:
    subprocess.run(sys.argv[1:], check=True)
finally:
    held.unlink()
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

    def invoke(
        self, names, code, command=BUILD, pins=None, pr=None, queue=None, screen=False
    ):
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
                *(["--open-pr", pr] if pr else []),
                *(["--screen-pr"] if screen else []),
                *(
                    ["--queue", json.dumps([sys.executable, "-c", queue])]
                    if queue
                    else []
                ),
                "--",
                sys.executable,
                "-c",
                command,
            ],
            cwd=self.root,
            env=dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"]),
            text=True,
            capture_output=True,
            timeout=90,
        )
        self.assertEqual(p.returncode, code, p.stderr)
        return sorted(map(json.loads, p.stdout.splitlines()), key=lambda r: r["id"])

    def test_queue_stops_after_submitter_exit(self):
        for stage in ("queue", "lookup"):
            with self.subTest(stage=stage):
                self.orphan(stage)

    def orphan(self, stage):
        # The launcher survives the CAT parent, as a real queue can.
        wait = """
from pathlib import Path
import time
Path("waiting").touch()
for _ in range(1500):
    if Path("released").exists():
        break
    time.sleep(0.01)
else:
    raise TimeoutError
"""
        launcher = (
            (wait if stage == "queue" else "")
            + """
from pathlib import Path
import subprocess, sys
result = subprocess.run(sys.argv[1:])
Path("returned").write_text(str(result.returncode))
"""
        )
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            root = Path(tmp)
            item = dict(id="one", tests=["isolated"])
            pr = []
            if stage == "lookup":
                item["pr_head"] = "a" * 40
                pr = ["--open-pr", "org/app/12"]
                self.github()
                gh = self.root / "gh"
                gh.write_text(
                    gh.read_text().replace(
                        "echo read", f"{sys.executable} hold.py || exit 1\necho read"
                    )
                )
                (root / "hold.py").write_text(wait)
            (root / "requests").write_text(json.dumps([item]))
            queue = json.dumps([sys.executable, "-c", launcher])
            with subprocess.Popen(
                [
                    sys.executable,
                    TOOL,
                    "rust",
                    "out",
                    "suite",
                    "requests",
                    *pr,
                    "--queue",
                    queue,
                    "--",
                    sys.executable,
                    "-c",
                    "open('built','w').close()",
                ],
                cwd=root,
                env=dict(
                    os.environ,
                    TMPDIR=tmp,
                    PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            ) as parent:
                try:
                    for _ in range(500):
                        if (root / "waiting").exists():
                            break
                        self.assertIsNone(parent.poll())
                        time.sleep(0.01)
                    self.assertTrue((root / "waiting").exists())
                finally:
                    parent.terminate()
                    parent.wait(timeout=5)
                    (root / "released").touch()
                # The launcher inherits stderr. EOF confirms callback exit.
                _, err = parent.communicate(timeout=20)
            self.assertFalse((root / "built").exists())
            self.assertTrue((root / "returned").exists(), err)
            self.assertNotEqual((root / "returned").read_text(), "0")

    def test_queue_preserves_stale_row_when_fixed_build_fails(self):
        rows = self.invoke(
            ["isolated", "broken"],
            2,
            pins=[self.branch()],
            command="raise SystemExit(1)",
            queue=MOVE + LAUNCH,
        )
        self.assertEqual([(r["id"], r["status"]) for r in rows], [("0", "stale")])

    def test_queue_drops_last_preview_at_dispatch(self):
        pin = self.branch()
        rows = self.invoke(["isolated"], 2, pins=[pin], queue=MOVE + LAUNCH)
        self.assertEqual(rows[0]["status"], "stale")
        self.assertFalse((self.root / "count").exists())

    def test_queue_keeps_original_review_and_releases_before_test(self):
        pin = self.branch()
        marker = self.root / "held"
        with (self.root / "tests.rs").open("a") as f:
            f.write(
                f'#[test] fn released() {{ assert!(!std::path::Path::new(r"{marker}").exists()); }}'
            )
        rows = self.invoke(
            ["isolated", "released", "broken"], 2, pins=[pin], queue=MOVE + LAUNCH
        )
        self.assertEqual(
            [r["status"] for r in rows], ["stale", "observed-pass", "failed"]
        )
        self.assertEqual(rows[2]["failed"], ["broken"])
        self.assertEqual((self.root / "count").read_text(), "built")

    def test_queue_reads_pr_only_at_dispatch(self):
        self.github()
        close = """
from pathlib import Path
gh = Path("gh")
gh.write_text(gh.read_text().replace("open", "closed"))
"""
        rows = self.invoke(
            ["isolated"],
            2,
            pins=[dict(pr_head="a" * 40)],
            pr="org/app/12",
            queue=close + LAUNCH,
        )
        self.assertEqual(rows[0]["status"], "stale")
        self.assertEqual((self.root / "reads").read_text().splitlines(), ["read"])
        self.assertFalse((self.root / "count").exists())

    def test_screen_expired_batch_never_launches_queue(self):
        pin = dict(pr_head="a" * 40)
        for state, current in [("closed", "a"), ("open", "b")]:
            self.github(state, current * 40)
            rows = self.invoke(
                ["isolated"] * 2,
                2,
                pins=[pin, pin],
                pr="org/app/12",
                queue="open('queued','w').close()",
                screen=True,
            )
            self.assertEqual([r["status"] for r in rows], ["stale", "stale"])
            self.assertEqual([r["id"] for r in rows], ["0", "1"])
            self.assertFalse((self.root / "queued").exists())
        self.assertEqual((self.root / "reads").read_text().splitlines(), ["read"] * 2)

    def test_screen_never_grants_admission(self):
        self.github()
        close = """
from pathlib import Path
gh = Path("gh")
gh.write_text(gh.read_text().replace("open", "closed"))
"""
        rows = self.invoke(
            ["isolated"],
            2,
            pins=[dict(pr_head="a" * 40)],
            pr="org/app/12",
            queue=close + LAUNCH,
            screen=True,
        )
        self.assertEqual(rows[0]["status"], "stale")
        self.assertFalse((self.root / "count").exists())
        self.assertEqual((self.root / "reads").read_text().splitlines(), ["read"] * 2)

    def test_unavailable_screen_retries_at_dispatch(self):
        self.github()
        gh = self.root / "gh"
        gh.write_text(
            gh.read_text().replace("echo read", "test -e held || exit 1\necho read")
        )
        rows = self.invoke(
            ["isolated"],
            0,
            pins=[dict(pr_head="a" * 40)],
            pr="org/app/12",
            queue=LAUNCH,
            screen=True,
        )
        self.assertEqual(rows[0]["status"], "observed-pass")

    def test_fixed_request_skips_extra_network_read_and_keeps_failure(self):
        self.github("closed")
        rows = self.invoke(
            ["isolated", "broken"],
            2,
            pins=[dict(pr_head="a" * 40), {}],
            pr="org/app/12",
            queue=LAUNCH,
            screen=True,
        )
        self.assertEqual([r["status"] for r in rows], ["stale", "failed"])
        self.assertEqual((self.root / "reads").read_text().splitlines(), ["read"])

    def test_queue_cannot_mask_failed_compilation(self):
        ignore_failure = "import subprocess, sys; subprocess.run(sys.argv[1:])"
        self.assertEqual(
            self.invoke(
                ["isolated"],
                2,
                command=BUILD + "\nraise SystemExit(1)",
                queue=ignore_failure,
            ),
            [],
        )

    def test_queue_no_callback_cannot_pass(self):
        self.assertEqual(self.invoke(["isolated"], 2, queue="print('ok')"), [])

    def test_queue_rechecks_empty_output(self):
        rows = self.invoke(
            ["isolated"],
            2,
            queue="""
from pathlib import Path
Path("out").mkdir()
Path("out/old").touch()
"""
            + LAUNCH,
        )
        self.assertEqual(rows, [])
        self.assertFalse((self.root / "count").exists())

    def test_already_stale_skips_queue(self):
        pin = self.branch()
        pin["head"] = "0" * 40
        rows = self.invoke(
            ["isolated"], 2, pins=[pin], queue="open('queued','w').close()"
        )
        self.assertEqual(rows[0]["status"], "stale")
        self.assertFalse((self.root / "queued").exists())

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

    def integration(self):
        self.branch()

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

        git("branch", "target", "HEAD")
        git("branch", "same", "HEAD^")

        def commit(file, value, name):
            git("checkout", "--detach", "-q", "target")
            (self.root / file).write_text(value)
            git("add", file)
            git("commit", "-qm", name)
            git("branch", "-f", name, "HEAD")

        commit("api", "original", "author")
        commit("api", "conflict", "collision")
        commit("other", "new", "changed")
        git("checkout", "--detach", "-q", "author")
        return dict(
            ref="refs/heads/author",
            head=git("rev-parse", "author"),
            base_ref="refs/heads/target",
            tree=git("rev-parse", "author^{tree}"),
        )

    def github(self, state="open", sha="a" * 40, repo="org/app"):
        gh = self.root / "gh"
        response = dict(
            state=state,
            number=12,
            head=dict(sha=sha),
            base=dict(repo=dict(full_name=repo)),
        )
        gh.write_text(
            "#!/bin/sh\n"
            'test "$*" = "api --hostname github.com repos/org/app/pulls/12" || exit 1\n'
            "echo read >> reads\n"
            f"echo '{json.dumps(response)}'\n"
        )
        gh.chmod(0o700)

    def test_pr_dispatch_checks_once_and_skips_only_expired_demand(self):
        pin = dict(pr_head="a" * 40, share_group="same")
        for state, current in [("closed", "a"), ("open", "b")]:
            self.github(state, current * 40)
            rows = self.invoke(["isolated"] * 2, 2, pins=[pin, pin], pr="org/app/12")
            self.assertEqual([r["status"] for r in rows], ["stale", "stale"])
            self.assertEqual(rows[0]["state"], state)
            self.assertFalse((self.root / "count").exists())
        self.github()
        rows = self.invoke(["isolated"] * 2, 0, pins=[pin, pin], pr="org/app/12")
        self.assertEqual([r["status"] for r in rows], ["observed-pass"] * 2)
        self.assertEqual((self.root / "reads").read_text().splitlines(), ["read"] * 3)
        self.assertEqual((self.root / "count").read_text(), "built")

    def test_api_failure_never_grants_a_pass_or_runs_a_build(self):
        gh = self.root / "gh"
        for script in ["exit 1", "echo nonsense", "echo '{}'"]:
            gh.write_text("#!/bin/sh\n" + script + "\n")
            gh.chmod(0o700)
            rows = self.invoke(
                ["isolated"], 2, pins=[dict(pr_head="a" * 40)], pr="org/app/12"
            )
            self.assertEqual(rows[0]["status"], "inconclusive")
            self.assertFalse((self.root / "count").exists())

    def test_wrong_repository_cannot_suppress_reviewers_failure(self):
        self.github(repo="other/app")
        pins = [dict(pr_head="a" * 40, share_group="same"), dict(share_group="same")]
        rows = self.invoke(["broken"] * 2, 2, pins=pins, pr="org/app/12")
        self.assertEqual([r["status"] for r in rows], ["inconclusive", "failed"])
        self.assertEqual(rows[1]["attempt"], "1")

    def test_closed_pr_still_serves_fixed_snapshot(self):
        self.github("closed")
        rows = self.invoke(
            ["isolated"] * 2, 2, pins=[dict(pr_head="a" * 40)], pr="org/app/12"
        )
        self.assertEqual([r["status"] for r in rows], ["stale", "observed-pass"])
        self.assertEqual((self.root / "count").read_text(), "built")

    def test_pr_requires_opt_in_and_a_single_pinned_head(self):
        self.github()
        pin = dict(pr_head="a" * 40)
        for pr, pins in [
            (None, [pin]),
            ("org/app/12", []),
            ("org/app/12?x", [pin]),
            ("org/app/12", [pin, dict(pr_head="b" * 40)]),
        ]:
            self.assertEqual(self.invoke(["isolated"] * 2, 2, pins=pins, pr=pr), [])
        self.assertFalse((self.root / "reads").exists())
        self.assertFalse((self.root / "count").exists())

    def test_skip_changed_tree_and_conflict_before_compiling(self):
        pin = self.integration()
        pins = [
            dict(pin, base_ref="refs/heads/" + s)
            for s in ("changed", "collision", "missing")
        ]
        rows = self.invoke(["isolated"] * 3, 2, pins=pins)
        self.assertEqual(
            [r["status"] for r in rows], ["stale", "merge-conflict", "inconclusive"]
        )
        self.assertNotEqual(rows[0]["projected"], pin["tree"])
        self.assertNotIn("projected", rows[1])
        self.assertFalse((self.root / "count").exists())
        for field in ("tree", "base_ref"):
            bad = dict(pin)
            del bad[field]
            self.assertEqual(self.invoke(["isolated"], 2, pins=[bad]), [])
        self.assertFalse((self.root / "count").exists())

    def test_do_not_build_two_different_trees_as_one(self):
        pin = self.integration()
        rows = self.invoke(
            ["isolated", "isolated"],
            2,
            pins=[pin, dict(pin, tree="0" * len(pin["tree"]))],
        )
        self.assertEqual(rows, [])
        self.assertFalse((self.root / "count").exists())

    def test_base_moves_during_pr_lookup(self):
        pin = self.integration()
        self.github(sha=pin["head"])
        with (self.root / "gh").open("a") as gh:
            gh.write("git branch -f target changed\n")
        rows = self.invoke(
            ["isolated"],
            2,
            pins=[dict(pin, pr_head=pin["head"])],
            pr="org/app/12",
            queue=LAUNCH,
        )
        self.assertEqual(rows[0]["status"], "stale")
        self.assertNotIn("bundle", rows[0])
        self.assertFalse((self.root / "count").exists())

    def test_closed_pr_and_moving_peer_keep_fixed_failure(self):
        pin = self.integration()
        self.github("closed", sha=pin["head"])
        with (self.root / "gh").open("a") as gh:
            gh.write("git branch -f target changed\n")
        rows = self.invoke(
            ["broken"] * 3,
            2,
            pins=[dict(pin, pr_head=pin["head"]), pin, {}],
            pr="org/app/12",
        )
        self.assertEqual([r["status"] for r in rows], ["stale", "stale", "failed"])
        self.assertEqual(rows[0]["state"], "closed")
        self.assertIn("projected", rows[1])
        self.assertNotIn("bundle", rows[1])
        self.assertEqual(rows[2]["failed"], ["broken"])

    def test_one_ref_pair_per_pin_per_admission(self):
        from unittest.mock import patch
        from types import SimpleNamespace

        sys.path.insert(0, str(TOOL.parent))
        self.addCleanup(sys.path.pop, 0)
        import build_once

        pin = self.integration()
        args = SimpleNamespace(
            follow=self.root, projections=build_once.Projections(self.root)
        )
        items = [dict(pin, id=str(i), tests=["isolated"]) for i in range(8)]
        other = dict(items[0], id="other", base_ref="refs/heads/changed")
        with patch.object(build_once, "tips", wraps=build_once.tips) as reads:
            ready, rejected = build_once.partition(
                args, items + [other], check_pr=False
            )
            self.assertEqual(ready, items)
            self.assertEqual([r["id"] for r in rejected], ["other"])
            self.assertEqual(reads.call_count, 4)
            subprocess.run(
                ["git", "branch", "-f", "target", "changed"], cwd=self.root, check=True
            )
            ready, rejected = build_once.partition(args, items, check_pr=False)
            self.assertEqual(ready, [])
            self.assertEqual([r["id"] for r in rejected], [i["id"] for i in items])
            self.assertTrue(all(r["status"] == "stale" for r in rejected))
            self.assertEqual(reads.call_count, 6)

    def test_share_merge_calculation_but_recheck_refs(self):
        from unittest.mock import patch
        from types import SimpleNamespace

        sys.path.insert(0, str(TOOL.parent))
        self.addCleanup(sys.path.pop, 0)
        import build_once

        pin = self.integration()
        args = SimpleNamespace(
            follow=self.root, projections=build_once.Projections(self.root)
        )
        with patch.object(
            build_once, "borrow_objects", wraps=build_once.borrow_objects
        ) as scratch:
            for _ in range(3):
                self.assertIsNone(build_once.obsolete(args, pin))
            self.assertEqual(scratch.call_count, 1)
        ids = build_once.tips(self.root, pin)
        with patch.object(build_once, "tips", side_effect=[ids, ids[::-1]]):
            self.assertEqual(build_once.obsolete(args, pin)["status"], "inconclusive")

    def test_moving_base_with_same_tree_and_fixed_reviewer(self):
        pin = self.integration()
        cmd = BUILD + 'subprocess.run(["git","branch","-f","target","same"],check=True)'
        rows = self.invoke(
            ["isolated", "broken", "isolated"],
            2,
            cmd,
            [pin, dict(pin, base_ref="refs/heads/collision"), {}],
        )
        self.assertEqual(
            [r["status"] for r in rows],
            ["observed-pass", "merge-conflict", "observed-pass"],
        )
        self.assertEqual((self.root / "count").read_text(), "built")

    def test_changed_merge_after_build_does_not_consume_a_test_slot(self):
        pin = self.integration()
        cmd = (
            BUILD
            + 'subprocess.run(["git","branch","-f","target","changed"],check=True)'
        )
        rows = self.invoke(["broken", "isolated"], 2, cmd, [pin, {}])
        self.assertEqual([r["status"] for r in rows], ["stale", "observed-pass"])

    def test_merge_changes_during_execution(self):
        pin = self.integration()
        (self.root / "tests.rs").write_text(
            '#[test] fn move_base() { assert!(std::process::Command::new("git")'
            '.args(["-C", '
            + json.dumps(str(self.root))
            + ', "branch","-f","target","collision"])'
            ".status().unwrap().success()); }"
        )
        rows = self.invoke(["move_base"], 2, pins=[pin])
        self.assertEqual(rows[0]["status"], "merge-conflict")
        self.assertIn("bundle", rows[0])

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
        rows = self.invoke(
            ["move_ref", "move_ref"],
            2,
            pins=[dict(pin, share_group="one"), dict(share_group="one")],
        )
        self.assertEqual(rows[1]["status"], "observed-pass")
        self.assertEqual(rows[0]["attempt"], rows[1]["attempt"])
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

    def test_only_matching_opted_in_requests_share_execution(self):
        marker = json.dumps(str(self.root / "starts"))
        (self.root / "tests.rs").write_text(
            "fn record() { use std::io::Write; let mut f = std::fs::OpenOptions::new()"
            ".create(true).append(true).open(" + marker + ").unwrap();"
            ' f.write_all(b"x").unwrap(); }'
            "#[test] fn a() { record(); } #[test] fn b() { record(); }"
        )
        group = dict(share_group="one")
        rows = self.invoke(
            ["a", "a", "a", "a", "a", "b", "a", "a"],
            0,
            pins=[
                group,
                group,
                {},
                {},
                dict(share_group="two"),
                group,
                dict(group, tests=["a", "b"]),
                dict(group, tests=["b", "a"]),
            ],
        )
        self.assertEqual((self.root / "starts").read_text(), "x" * 9)
        self.assertEqual(
            [r.get("attempt") for r in rows], ["0", "0", None, None, "4", "5", "6", "7"]
        )

    def test_joint_failure_blocks_every_member_but_not_an_independent_check(self):
        joint = dict(joint_group="preview")
        rows = self.invoke(
            ["isolated", "broken", "isolated", "isolated", "isolated"],
            1,
            pins=[
                joint,
                joint,
                dict(joint, tests=["broken", "isolated"]),
                dict(share_group="preview"),
                {},
            ],
        )
        for row in rows[:3]:
            self.assertEqual(row["attempt"], "0")
            self.assertEqual(row["joint_tests"], ["isolated", "broken"])
            self.assertEqual(row["status"], "failed")
            self.assertEqual(row["failed"], ["broken"])
        for row in rows[3:]:
            self.assertEqual(row["status"], "observed-pass")
            self.assertNotIn("joint_tests", row)

    def test_expired_joint_caller_cannot_remove_fixed_obligation(self):
        group = dict(joint_group="preview")
        rows = self.invoke(
            ["broken", "isolated", "broken"],
            2,
            BUILD + MOVE,
            [dict(self.branch(), **group), group, group],
        )
        self.assertEqual([r["status"] for r in rows], ["stale", "failed", "failed"])
        self.assertEqual([r["attempt"] for r in rows[1:]], ["1", "1"])
        self.assertEqual(rows[1]["joint_tests"], ["isolated", "broken"])

    def test_joint_missing_and_mutation_withhold_every_pass(self):
        rows = self.invoke(
            ["isolated", "absent", "isolated", "changes"],
            2,
            pins=[dict(joint_group=g) for g in ("a", "a", "b", "b")],
        )
        self.assertEqual(
            [r["status"] for r in rows], ["inconclusive"] * 2 + ["stale"] * 2
        )

    def test_invalid_joint_requests_stop_before_build(self):
        for pin in [
            dict(joint_group=""),
            dict(joint_group=True),
            dict(joint_group="one", share_group="two"),
        ]:
            self.assertEqual(self.invoke(["isolated"], 2, pins=[pin]), [])
        self.assertFalse((self.root / "count").exists())

    def test_shared_failure_and_incomplete_evidence_remain_visible(self):
        rows = self.invoke(
            ["broken", "broken", "absent", "absent", "changes", "changes"],
            2,
            pins=[dict(share_group="one")] * 6,
        )
        self.assertEqual(
            [r["status"] for r in rows],
            ["failed"] * 2 + ["inconclusive"] * 2 + ["stale"] * 2,
        )
        self.assertEqual([r["failed"] for r in rows[:2]], [["broken"], ["broken"]])

    def test_invalid_sharing_group_rejected_before_build(self):
        for value in [True, "", None, ["x"]]:
            self.assertEqual(
                self.invoke(["isolated"], 2, pins=[dict(share_group=value)]), []
            )
        self.assertFalse((self.root / "count").exists())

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
            result = build_once.observe(
                args, build_once.fingerprint(out), ["Group.Member"]
            )
        self.assertEqual(result["status"], "observed-pass")
