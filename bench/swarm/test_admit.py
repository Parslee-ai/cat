import queue
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from admit import (
    Admission,
    available,
    bundle_key,
    fingerprint,
    listed_names,
    serve,
    verify,
)  # noqa: E402


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.host = Admission("same", 2, lambda **e: self.events.append(e))

    def ask(self, key, name="a", bundle="same"):
        self.host.request(dict(id=key, test=name, bundle=bundle))

    def test_screen_cli_executes_no_partial_selection(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "src.rs"
            marker = root / "calls"
            source.write_text(f'''#[test] fn available() {{
                use std::io::Write;
                let mut f=std::fs::OpenOptions::new().create(true).append(true).open(r"{marker}").unwrap();
                f.write_all(b"x").unwrap();
            }}
            #[test] fn moved() {{panic!()}}''')
            bundle = root / "bundle"
            bundle.mkdir()
            subprocess.run(
                ["rustc", "--test", source, "-o", bundle / "suite"], check=True
            )
            key = fingerprint(bundle)

            def group(prefix, second):
                return json.dumps(
                    {
                        "ready": [
                            dict(id=prefix + str(i), test=n, bundle=key)
                            for i, n in enumerate(["available", second])
                        ]
                    }
                )

            run = subprocess.run(
                [
                    sys.executable,
                    Path(__file__).resolve().parents[2] / "tools/admit.py",
                    "rust",
                    bundle,
                    "suite",
                    "--screen-names",
                    "--limit",
                    "2",
                ],
                input=group("old", "missing") + "\n" + group("new", "moved") + "\n",
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            replies = [json.loads(line) for line in run.stdout.splitlines()]
            self.assertEqual(marker.read_bytes(), b"x")
            self.assertEqual(
                [r["tests"] for r in replies if r["status"] == "admitted"],
                [["available", "moved"]],
            )
            self.assertEqual(
                {r["id"]: r["status"] for r in replies if "id" in r},
                dict(
                    old0="not-admitted", old1="unlisted", new0="nonzero", new1="nonzero"
                ),
            )

    def test_screen_preserves_the_corrected_group(self):
        host = Admission(
            "same", 4, lambda **e: self.events.append(e), listed={"a", "b"}
        )

        def item(key, name):
            return dict(id=key, test=name, bundle="same")

        host.request(dict(ready=[item("first", "a"), item("other", "moved")]))
        self.assertEqual(
            [(e["id"], e["status"]) for e in self.events],
            [("first", "not-admitted"), ("other", "unlisted")],
        )
        self.assertFalse(host.pending)
        self.assertFalse(host.running)
        host.request(item("other", "b"))
        self.assertEqual(self.events[-1]["status"], "duplicate-id")
        host.request(dict(ready=[item("new", "a"), item("corrected", "b")]))
        self.assertEqual(host.start(), (1, ["a", "b"]))
        host.finish(1, "nonzero")
        self.assertEqual([e["status"] for e in self.events[-2:]], ["nonzero"] * 2)

    def test_screen_keeps_unrelated_requests_and_stale_priority(self):
        host = Admission("same", 4, lambda **e: self.events.append(e), listed={"a"})
        host.request(dict(id="running", test="a", bundle="same"))
        run, _ = host.start()
        host.request(dict(id="unknown", test="b", bundle="same"))
        self.assertEqual(self.events[-1]["status"], "unlisted")
        host.request(dict(id="wrong", test="b", bundle="changed"))
        self.assertEqual(self.events[-1]["status"], "stale")
        host.finish(run, "observed-pass")
        self.assertEqual(self.events[-1]["id"], "running")
        self.assertEqual(self.events[-1]["status"], "observed-pass")

    def test_libtest_listing_rejects_partial_or_duplicate_output(self):
        args = SimpleNamespace(
            language="rust", root=Path("/unused"), artifact="tests", timeout=2
        )
        with patch("admit.subprocess.run") as command:
            command.return_value.stdout = (
                "a: test\nb: benchmark\n\n1 test, 1 benchmark\n"
            )
            self.assertEqual(listed_names(args), {"a"})
            for bad in (
                "a: test\n",
                "a: test\n\n2 tests, 0 benchmarks\n",
                "a: test\na: test\n\n2 tests, 0 benchmarks\n",
            ):
                command.return_value.stdout = bad
                with self.assertRaises(ValueError):
                    listed_names(args)

    def test_screen_requires_matching_reviewed_csharp_assembly(self):
        import json

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = SimpleNamespace(
                language="csharp", root=root, artifact="tests.dll", cases="cases.json"
            )
            dll = root / args.artifact
            dll.write_bytes(b"v1")
            from hashlib import sha256

            data = dict(
                sha256=sha256(dll.read_bytes()).hexdigest(),
                cases=[["S.M", "1", "S.M(1)"], ["S.M", "2", "S.M(2)"]],
            )
            (root / args.cases).write_text(json.dumps(data))
            self.assertEqual(listed_names(args), {"S.M"})
            dll.write_bytes(b"v2")
            with self.assertRaises(ValueError):
                listed_names(args)

    def test_worker_dispatches_existing_lines_before_taking_slots(self):
        import io
        import json

        # Finish reading before the scheduler runs. No sleep or race with stdin.
        events = [
            dict(id=str(i), test=name, bundle="same")
            for i, name in enumerate(["a", "b", "c", "b", "c", "d"])
        ]
        events.append(dict(id="3", withdraw=True))
        lines = io.StringIO("".join(json.dumps(e) + "\n" for e in events))
        output = io.StringIO()
        args = SimpleNamespace(
            reuse_passes=False,
            expected_bundle=None,
            cases=None,
            root=None,
            limit=4,
            independent=False,
            meter=False,
            jobs=2,
        )
        with (
            patch("admit.threading") as reader,
            patch("admit.fingerprint", return_value="same"),
            patch("admit.verify", return_value="observed-pass") as verify_run,
            patch("sys.stdin", lines),
            patch("sys.stdout", output),
        ):
            reader.Thread.side_effect = lambda target, daemon: SimpleNamespace(
                start=target
            )
            serve(args)
        verify_run.assert_called_once_with(args, "same", ["a", "b", "c", "d"])
        replies = list(map(json.loads, output.getvalue().splitlines()))
        self.assertEqual(
            [
                (e["id"], e["status"])
                for e in replies
                if e["status"] in ("observed-pass", "withdrawn")
            ],
            [("3", "withdrawn")] + [(i, "observed-pass") for i in "01245"],
        )

    def test_pinned_build_skips_only_the_startup_scan(self):
        import io
        import json

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            dependency = root / "dep"
            dependency.write_text("one")
            bundle = fingerprint(root)
            args = SimpleNamespace(
                expected_bundle=bundle,
                root=root,
                independent=False,
                meter=False,
                jobs=1,
                cases=None,
                artifact=Path("suite"),
                language="rust",
                timeout=10,
                limit=1,
                reuse_passes=True,
            )
            request = json.dumps(dict(id="id", test="a", bundle=bundle))
            for contents, at_end, scans, executions, status in (
                ("one", "one", 2, 1, "observed-pass"),
                ("one", "two", 2, 1, "stale"),
                ("two", "two", 1, 0, "stale"),
            ):
                dependency.write_text(contents)
                with (
                    patch("sys.stdin", io.StringIO(request + "\n")),
                    patch("sys.stdout", io.StringIO()) as output,
                    patch("admit.fingerprint", wraps=fingerprint) as scan,
                    patch(
                        "admit.execute",
                        side_effect=lambda *_: dependency.write_text(at_end),
                    ) as run,
                ):
                    serve(args)
                events = list(map(json.loads, output.getvalue().splitlines()))
                self.assertTrue(events[0]["expected_only"])
                self.assertEqual(events[-1]["status"], status)
                self.assertEqual(scan.call_count, scans)
                self.assertEqual(run.call_count, executions)

    def test_waiting_lines_share_one_run_without_waiting_for_more(self):
        events = queue.Queue()
        names = ["a", "b", "c", "b", "c", "d"]
        self.host.limit = 4
        for i, name in enumerate(names):
            events.put(("request", dict(id=str(i), test=name, bundle="same")))
        for kind, request in available(events, self.host.limit):
            self.assertEqual(kind, "request")
            self.host.request(request)
        run, selected = self.host.start()
        self.assertEqual(selected, ["a", "b", "c", "d"])
        self.assertFalse(self.host.pending)
        self.host.finish(run, "nonzero")
        self.assertEqual(
            [(e["id"], e["test"]) for e in self.events if e["status"] == "nonzero"],
            [(str(i), name) for i, name in enumerate(names)],
        )

    def test_stream_stops_at_completions_and_preserves_default_dispatch(self):
        events = queue.Queue()
        first = ("request", {"id": "a"})
        second = ("request", {"id": "b"})
        done = ("done", 1)
        for event in [first, second, done, first]:
            events.put(event)
        self.assertEqual(list(available(events, 1)), [first])
        self.assertEqual(list(available(events, 4)), [second, done])
        self.assertEqual(list(available(events, 4)), [first])

    def test_busy_stream_yields_and_ready_lists_dispatch_immediately(self):
        events = queue.Queue()
        events.put(("request", {"ready": []}))
        for i in range(65):
            events.put(("request", {"id": str(i)}))
        self.assertEqual(len(list(available(events, 2))), 1)
        self.assertEqual(len(list(available(events, 2))), 64)
        self.assertEqual(len(list(available(events, 2))), 1)

    def test_ready_overlapping_selections_keep_per_request_evidence(self):
        self.host.request(
            {
                "ready": [
                    dict(id=str(i), test=name, bundle="same")
                    for i, name in enumerate(["a", "b", "b", "c"])
                ]
            }
        )
        first, names = self.host.start()
        self.assertEqual(names, ["a", "b"])
        self.assertEqual(self.host.pending, {"3": "c"})
        self.host.finish(first, "inconclusive")
        self.assertEqual(
            [e["id"] for e in self.events if e["status"] == "inconclusive"],
            ["0", "1", "2"],
        )
        self.assertEqual(self.host.start()[1], ["c"])

    def test_ready_rejects_malformed_envelope_before_admission(self):
        item = dict(id="a", test="a", bundle="same")
        for bad in [
            None,
            [],
            [item, {"ready": [item]}],
            [item, {"id": "a", "withdraw": True}],
            [item] * 1025,
        ]:
            self.host.request({"ready": bad})
            self.assertEqual(self.events.pop(), dict(status="invalid"))
            self.assertFalse(self.host.pending)
            self.assertFalse(self.host.seen)

    def test_ready_checks_each_bundle_and_id_even_when_joining(self):
        self.ask("leader")
        run, _ = self.host.start()
        item = dict(id="b", test="a", bundle="same")
        self.host.request(
            {
                "ready": [
                    item,
                    item,
                    dict(item, id="bad", bundle="different"),
                    dict(item, id="filter", test="a|b"),
                ]
            }
        )
        self.assertEqual(
            [e["status"] for e in self.events[-4:]],
            ["joined", "duplicate-id", "stale", "invalid"],
        )
        self.host.finish(run, "observed-pass")
        self.assertEqual(
            [e["id"] for e in self.events if e["status"] == "observed-pass"],
            ["leader", "b"],
        )

    def test_follower_uses_no_slot_and_departure_keeps_run(self):
        self.ask("leader")
        run, _ = self.host.start()
        self.ask("follower")
        self.host.request(dict(id="leader", withdraw=True))
        self.assertEqual(self.host.pending, {})
        self.assertEqual(len(self.host.running), 1)
        self.host.finish(run, "observed-pass")
        self.assertEqual(
            [e["id"] for e in self.events if e["status"] == "observed-pass"],
            ["follower"],
        )
        self.ask("later")
        self.assertEqual(self.host.pending, {"later": "a"})

    def test_late_cli_saves_one_run_with_all_replies(self):
        import json

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "suite.rs"
            source.write_text("#[test] fn first() {}\n#[test] fn second() {}\n")
            subprocess.run(
                ["rustc", "--test", source, "-o", root / "suite"], check=True
            )
            cmd = [
                sys.executable,
                str(Path(__file__).with_name("late.py")),
                "rust",
                folder,
                "suite",
                "first",
                "second",
                "--pairs",
                "1",
            ]
            rows = subprocess.check_output(cmd, timeout=60, text=True)
            self.assertEqual(
                [json.loads(line)["runs"] for line in rows.splitlines()], [2, 1]
            )

            rows = subprocess.check_output(
                [*cmd, "--compare-pin", fingerprint(root)], timeout=60, text=True
            )
            self.assertEqual(
                [(r["runs"], r["pinned"]) for r in map(json.loads, rows.splitlines())],
                [(1, False), (1, True)],
            )

    def test_only_a_complete_repeat_can_reuse_one_run(self):
        from unittest.mock import Mock

        check = Mock(return_value="same")
        self.host.recheck = check
        for i, names in enumerate(("a", "b", "ab", "ba")):
            for name in names:
                self.ask(str(i) + name, name)
            self.assertFalse(self.host.reuse_pending())
            run, _ = self.host.start()
            self.host.finish(run, "observed-pass")
        for i, name in enumerate("abb"):
            self.ask("late" + str(i), name)
        self.assertTrue(self.host.reuse_pending())
        check.assert_called_once_with()
        self.assertFalse(self.host.pending)
        self.assertEqual(
            self.events[-3:],
            [
                dict(
                    id="late" + str(i),
                    test=name,
                    run=3,
                    status="observed-pass",
                    reused=True,
                )
                for i, name in enumerate("abb")
            ],
        )

    def test_failed_or_incomplete_evidence_ends_session_reuse(self):
        for outcome in ("nonzero", "inconclusive"):
            host = Admission("same", 1, lambda **e: None, recheck=lambda: "same")
            for i, status in enumerate(("observed-pass", outcome, "observed-pass")):
                host.request(dict(id=str(i), test="abc"[i], bundle="same"))
                run, _ = host.start()
                host.finish(run, status)
            self.assertFalse(host.passes)
            self.assertIsNone(host.recheck)

    def test_late_recheck_catches_equal_size_edit_even_with_same_mtime(self):
        import os

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            dep = root / "input"
            dep.write_text("one")
            original = dep.stat()
            bundle = fingerprint(root)
            self.host.bundle = bundle
            self.host.recheck = lambda: fingerprint(root)
            self.ask("first", bundle=bundle)
            run, _ = self.host.start()
            self.host.finish(run, "observed-pass")
            self.ask("busy", "b", bundle)
            busy, _ = self.host.start()
            dep.write_text("bad")
            os.utime(dep, ns=(original.st_atime_ns, original.st_mtime_ns))
            self.assertEqual(dep.stat().st_mtime_ns, original.st_mtime_ns)
            self.ask("late", bundle=bundle)
            self.assertTrue(self.host.reuse_pending())
            self.host.finish(busy, "observed-pass")
            self.ask("later", bundle=bundle)
            self.assertEqual(
                [e["id"] for e in self.events if e["status"] == "stale"],
                ["late", "busy", "later"],
            )

    def test_fifo_coalesces_only_pending_demand(self):
        for k in "abcd":
            self.ask(k, k)
        self.ask("again", "a")
        self.host.request(dict(id="b", withdraw=True))
        run, names = self.host.start()
        self.assertEqual(names, ["a", "c"])
        self.assertEqual(list(self.host.pending), ["d"])
        self.host.finish(run, "nonzero")
        self.assertEqual(
            [e["id"] for e in self.events if e["status"] == "nonzero"],
            ["a", "c", "again"],
        )

    def test_invalid_key_version_and_filter(self):
        self.ask("1", bundle="other")
        self.ask("2", "A|B")
        self.ask("2")
        self.assertEqual(
            [e["status"] for e in self.events], ["stale", "invalid", "duplicate-id"]
        )
        self.assertFalse(self.host.pending)

    def test_change_disables_all_consumers_and_later_pass(self):
        self.ask("x")
        first, _ = self.host.start()
        self.ask("y", "b")
        second, _ = self.host.start()
        self.ask("z", "c")
        self.host.finish(first, "stale")
        self.host.finish(second, "observed-pass")
        self.ask("after")
        self.assertCountEqual(
            [e["id"] for e in self.events if e["status"] == "stale"],
            ["x", "y", "z", "after"],
        )
        self.assertFalse(self.host.pending)

    def test_runtime_dependency_mutation_and_links(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            args = SimpleNamespace(
                cases=None, root=root, artifact="app", language="rust", timeout=10
            )
            file = root / "dependency"
            file.write_text("before")
            key = fingerprint(root)
            with patch(
                "admit.execute", side_effect=lambda *args: file.write_text("after")
            ) as runner:
                self.assertEqual(verify(args, key, ["a"]), "stale")
                self.assertEqual(verify(args, key, ["a"]), "stale")
                runner.assert_called_once()
            (root / "link").symlink_to(file)
            with self.assertRaises(ValueError):
                fingerprint(root)

    def test_reviewed_methods_share_all_rows_or_none(self):
        import json
        import hashlib

        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            artifact = root / "suite.dll"
            artifact.write_bytes(b"fixture")
            args = SimpleNamespace(
                cases=Path("cases.json"),
                root=root,
                artifact=Path("suite.dll"),
                language="csharp",
                timeout=10,
            )
            data = dict(
                sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
                cases=[
                    ["S.M", "a", "S.M(1)"],
                    ["S.M", "b", "S.M(2)"],
                    ["S.N", "c", "S.N"],
                ],
            )
            path = root / args.cases
            path.write_text(json.dumps(data))
            other = root / "other.json"
            other.write_bytes(path.read_bytes())
            key = bundle_key(args)
            self.assertNotEqual(key, fingerprint(root))
            args.cases = Path("other.json")
            self.assertNotEqual(key, bundle_key(args))
            args.cases = Path("cases.json")
            with patch("admit.exact.execute") as run:
                self.assertEqual(verify(args, key, ["S.Unknown"]), "inconclusive")
                run.assert_not_called()
                for answers, verdict in [
                    ([("S.M", True)] * 2, "observed-pass"),
                    ([("S.M", True), ("S.M", False)], "nonzero"),
                    ([("S.M", True)], "inconclusive"),
                    ([("S.M", True), ("S.N", True)], "inconclusive"),
                    ([], "inconclusive"),
                ]:
                    run.return_value = answers
                    self.assertEqual(verify(args, key, ["S.M"]), verdict)
                    self.assertEqual(
                        run.call_args.args[-1],
                        {"a": ("S.M", "S.M(1)"), "b": ("S.M", "S.M(2)")},
                    )

                def change(*_):
                    data["cases"][-1][1] = "a"
                    path.write_text(json.dumps(data))
                    return [("S.M", True)] * 2

                run.side_effect = change
                self.assertEqual(verify(args, key, ["S.M"]), "stale")
                run.reset_mock()
                self.assertEqual(
                    verify(args, bundle_key(args), ["S.M"]), "inconclusive"
                )
                run.assert_not_called()

    def test_conflicting_test_identity_cannot_pass_for_either_consumer(self):
        self.check_shared_report("Suite.B", "")

    def test_conflicting_summary_cannot_pass_for_either_consumer(self):
        self.check_shared_report("Suite.A", '<ResultSummary outcome="Failed"/>')

    def check_shared_report(self, name, extra):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            artifact = root / "suite.dll"
            artifact.write_bytes(b"suite")
            args = SimpleNamespace(
                cases=None,
                root=root,
                artifact=artifact.name,
                language="csharp",
                timeout=10,
            )

            def runner(cmd, **kwargs):
                folder = next(
                    arg.split(":", 1)[1]
                    for arg in cmd
                    if arg.startswith("--ResultsDirectory:")
                )
                (Path(folder) / "run.trx").write_text(f"""<TestRun>
<TestDefinitions><UnitTest id="one" name="Suite.A"><Execution id="x"/><TestMethod className="Suite" name="A" codeBase="{artifact}"/></UnitTest></TestDefinitions>
<Results><UnitTestResult executionId="x" testId="one" testName="{name}" outcome="Passed"/></Results>
<ResultSummary outcome="Completed"><Counters total="1" executed="1" passed="1" failed="0"/></ResultSummary>
{extra}
</TestRun>""")
                return subprocess.CompletedProcess(cmd, 0)

            self.ask("first", "Suite.A")
            run, names = self.host.start()
            self.ask("second", "Suite.A")
            with patch("cohort.subprocess.run", side_effect=runner):
                self.host.finish(run, verify(args, fingerprint(root), names))
            self.assertEqual(
                [e["id"] for e in self.events if e["status"] == "inconclusive"],
                ["first", "second"],
            )

    def test_bad_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            args = SimpleNamespace(
                cases=None, root=root, artifact="app", language="rust", timeout=10
            )
            for error, expected in [
                (ValueError(), "inconclusive"),
                (subprocess.CalledProcessError(1, "app"), "nonzero"),
                (subprocess.TimeoutExpired("app", 1), "inconclusive"),
            ]:
                with patch("admit.execute", side_effect=error):
                    self.assertEqual(verify(args, fingerprint(root), ["a"]), expected)

    def test_independent_requests_never_share_pending_or_running_work(self):
        self.host = Admission(
            "same", 1, lambda **e: self.events.append(e), independent=True
        )
        self.ask("first")
        self.ask("second")
        run, _ = self.host.start()
        self.ask("third")
        self.host.finish(run, "nonzero")
        self.assertEqual(list(self.host.pending), ["second", "third"])
        for _ in range(2):
            run, _ = self.host.start()
            self.host.finish(run, "observed-pass")
        self.assertEqual(
            [
                (e["id"], e["run"])
                for e in self.events
                if e["status"] in ("nonzero", "observed-pass")
            ],
            [("first", 1), ("second", 2), ("third", 3)],
        )

    def test_meter_reports_cpu_once_per_run_even_with_followers(self):
        self.ask("1")
        run, _ = self.host.start()
        self.ask("2")
        self.host.finish(run, "observed-pass", child_cpu=0.25, worker_cpu=0.02)
        self.assertEqual(
            [e["status"] for e in self.events if "child_cpu" in e], ["finished"]
        )
        self.assertEqual(sum(e.get("child_cpu", 0) for e in self.events), 0.25)

    def test_meter_reports_children_of_each_worker(self):
        import json

        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            suite = root / "suite"
            suite.write_text("""#!/usr/bin/env python3
import sys
name = sys.argv[-1]
if name == 'bad':
    sys.exit(1)
sum(x*x for x in range(100000))
print(f'test {name} ... ok')
print('test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured;')
""")
            suite.chmod(0o700)
            key = fingerprint(root)
            names = ["a", "b", "a", "bad"]
            lines = "".join(
                json.dumps(dict(id=str(i), test=n, bundle=key)) + "\n"
                for i, n in enumerate(names)
            )
            program = Path(__file__).resolve().parents[2] / "tools/admit.py"
            output = subprocess.run(
                [
                    sys.executable,
                    program,
                    "rust",
                    root,
                    "suite",
                    "--meter",
                    "--independent",
                    "--jobs",
                    "2",
                ],
                capture_output=True,
                text=True,
                input=lines,
                timeout=30,
            )
            self.assertEqual(output.returncode, 0, output.stderr)
            events = list(map(json.loads, output.stdout.splitlines()))
            finished = [e for e in events if e["status"] == "finished"]
            self.assertEqual(len(finished), 4)
            admitted = {
                e["run"]: e["seconds"] for e in events if e["status"] == "admitted"
            }
            self.assertEqual(set(admitted), {1, 2, 3, 4})
            for event in finished:
                self.assertGreater(event["child_cpu"], 0)
                self.assertGreaterEqual(event["worker_cpu"], 0)
                self.assertLessEqual(admitted[event["run"]], event["started"])
                self.assertLessEqual(event["started"], event["ended"])
                self.assertLessEqual(event["ended"], event["seconds"])
            self.assertCountEqual(
                [
                    (e["id"], e["status"])
                    for e in events
                    if e["status"] in ("observed-pass", "nonzero")
                ],
                [
                    (str(i), "nonzero" if n == "bad" else "observed-pass")
                    for i, n in enumerate(names)
                ],
            )


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.head = "1" * 40
        self.other = "2" * 40
        self.host = Admission(
            "bundle",
            4,
            lambda **event: self.events.append(event),
            recheck=lambda: "bundle",
            checkouts={"a": Path("a"), "b": Path("b")},
        )

    def item(self, key, name):
        return dict(id=key, checkout=key[0], head=self.head, bundle="bundle", test=name)

    def replies(self):
        return {r["id"]: r["status"] for r in self.events if "id" in r}

    def test_move_while_queued_keeps_other_subscribers(self):
        with patch("admit.checkout_head", return_value=self.head) as read:
            self.host.request(self.item("b0", "busy"))
            busy, _ = self.host.start()
            self.host.request(
                dict(
                    ready=[
                        self.item("a1", "only_old"),
                        self.item("a2", "shared"),
                        self.item("b1", "shared"),
                        self.item("b2", "needed"),
                    ]
                )
            )
            read.side_effect = lambda root: (
                self.other if root == Path("a") else self.head
            )
            self.host.finish(busy, "observed-pass")
            read.reset_mock()
            run, names = self.host.start()
            self.assertEqual(read.call_count, 2)
            self.assertEqual(names, ["shared", "needed"])
            self.assertEqual(self.events[-1]["requests"], ["b1", "b2"])
            self.host.finish(run, "observed-pass")
        self.assertEqual(
            self.replies(),
            dict(
                a1="stale",
                a2="stale",
                b0="observed-pass",
                b1="observed-pass",
                b2="observed-pass",
            ),
        )
        self.assertFalse(self.host.pins)

    def test_move_during_run_and_during_reuse(self):
        with patch("admit.checkout_head", return_value=self.head) as read:
            self.host.request(self.item("a1", "one"))
            run, _ = self.host.start()
            self.host.request(self.item("b1", "one"))
            read.side_effect = lambda root: (
                self.other if root == Path("a") else self.head
            )
            self.host.finish(run, "observed-pass")
            self.host.request(self.item("a2", "one"))
            self.host.request(self.item("b2", "one"))
            self.assertTrue(self.host.reuse_pending())
        self.assertEqual(
            self.replies(),
            dict(
                a1="stale",
                b1="observed-pass",
                a2="stale",
                b2="observed-pass",
            ),
        )
        self.assertTrue(self.events[-1]["reused"])
        self.assertFalse(self.host.pins)

    def test_missing_checkout_and_invalid_pins_take_no_slot(self):
        self.host.request(self.item("x0", "one"))
        self.host.request(dict(self.item("a1", "one"), head="123"))
        self.host.request(dict(id="a2", test="one", bundle="bundle"))
        self.host.request(self.item("a3", "one"))
        self.host.request(self.item("a4", "one"))
        self.host.request(dict(id="a4", withdraw=True))
        with patch("admit.checkout_head", return_value=None):
            self.assertIsNone(self.host.start())
        self.assertFalse(self.host.running)
        self.assertFalse(self.host.pending)
        self.assertFalse(self.host.pins)
        self.assertEqual(
            self.replies(),
            dict(
                x0="invalid",
                a1="invalid",
                a2="invalid",
                a3="inconclusive",
                a4="withdrawn",
            ),
        )

    def test_worker_skips_obsolete_name_and_drains_next_request(self):
        import json
        from fixture import fixture
        from admit import checkout_head
        from replay import snapshot

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture(root, "rust")
            bundle = root / "bundle"
            bundle.mkdir()
            self.assertIsNone(checkout_head(bundle))
            source = root / "check.rs"
            source.write_text("#[test] fn obsolete(){panic!()} #[test] fn needed(){}")
            subprocess.run(
                ["rustc", "--test", source, "-o", bundle / "suite"], check=True
            )
            key = fingerprint(bundle)
            work = [
                dict(
                    id="old",
                    test="obsolete",
                    bundle=key,
                    checkout="a",
                    head=snapshot(root, "base"),
                ),
                dict(
                    id="current",
                    test="needed",
                    bundle=key,
                    checkout="a",
                    head=snapshot(root, "HEAD"),
                ),
            ]
            result = subprocess.run(
                [
                    sys.executable,
                    Path(__file__).resolve().parents[2] / "tools/admit.py",
                    "rust",
                    bundle,
                    "suite",
                    "--jobs",
                    "1",
                    "--follow",
                    "a",
                    root,
                ],
                input=json.dumps(dict(ready=work)) + "\n",
                text=True,
                capture_output=True,
                timeout=30,
                check=True,
            )
            rows = list(map(json.loads, result.stdout.splitlines()))
            self.assertEqual(
                [r["tests"] for r in rows if r["status"] == "admitted"], [["needed"]]
            )
            self.assertEqual(
                [
                    (r["id"], r["status"])
                    for r in rows
                    if "id" in r and r["status"] != "queued"
                ],
                [("old", "stale"), ("current", "observed-pass")],
            )
