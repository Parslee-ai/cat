import hashlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import ci_build as ci


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.name = "cat-tool-macOS-ARM64"
        self.commit = "a" * 40
        self.run = dict(
            id=5,
            run_attempt=1,
            path=ci.WORKFLOW,
            event="pull_request",
            repository=dict(id=7, full_name=ci.REPO),
            head_repository=dict(id=7),
            status="completed",
            conclusion="success",
            head_sha="b" * 40,
        )
        self.item = dict(
            workflow_run=dict(
                id=5,
                head_sha=self.run["head_sha"],
                repository_id=7,
                head_repository_id=7,
            ),
            name=self.name,
            expired=False,
        )
        self.binary = b"fixture"
        self.build = dict(
            schema=1,
            commit=self.commit,
            platform=self.name,
            sha256=hashlib.sha256(self.binary).hexdigest(),
        )
        self.data = self.archive()

    def archive(self, extra=False):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as z:
            z.writestr("build.json", json.dumps(self.build))
            z.writestr("cat-tool", self.binary)
            if extra:
                z.writestr("../other", "bad")
        data = stream.getvalue()
        self.item.update(
            size_in_bytes=len(data), digest="sha256:" + hashlib.sha256(data).hexdigest()
        )
        return data

    def test_find_exact_main_build(self):
        run = dict(self.run, event="push", head_branch="main", head_sha=self.commit)
        def lookup(*runs):
            data = dict(total_count=len(runs), workflow_runs=runs)
            with patch.object(ci, "api", return_value=json.dumps(data)) as api:
                result = ci.main_run(self.commit)
                api.assert_called_once_with(
                    f"workflows/test.yml/runs?event=push&branch=main&head_sha={self.commit}"
                )
                return result

        self.assertEqual(lookup(run), run)
        for runs in [(), (run, run), (self.run,)]:
            with self.assertRaises(ValueError):
                lookup(*runs)
        for change in [
            dict(event="pull_request"), dict(head_sha="c" * 40),
            dict(head_branch="topic"), dict(head_repository=dict(id=8)),
            dict(path="other"), dict(run_attempt=2),
        ]:
            with self.assertRaises(ValueError):
                lookup(dict(run, **change))
        with self.assertRaisesRegex(SystemExit, "pending.*runs/5"):
            lookup(dict(run, status="in_progress", conclusion=None))
        with self.assertRaises(ValueError):
            ci.candidate(lookup(dict(run, conclusion="failure")), [], 5, self.name)

    def test_checkout_is_distinct_from_pr_tip(self):
        item = ci.candidate(self.run, [self.item], 5, self.name)
        self.assertEqual(
            ci.verified(self.data, item, self.commit, self.name),
            (self.build, self.binary),
        )
        with self.assertRaises(ValueError):
            ci.verified(self.data, item, self.run["head_sha"], self.name)

    def test_reject_other_runs_and_ambiguous_results(self):
        for overrides in [
            dict(run_attempt=2),
            dict(head_repository=dict(id=8)),
            dict(path="other"),
            dict(conclusion="failure"),
            dict(id=6),
        ]:
            with self.assertRaises(ValueError):
                ci.candidate({**self.run, **overrides}, [self.item], 5, self.name)
        for items in [
            [],
            [self.item, self.item],
            [dict(self.item, expired=True)],
            [dict(self.item, name="other")],
        ]:
            with self.assertRaises(ValueError):
                ci.candidate(self.run, items, 5, self.name)
        self.item["workflow_run"]["head_sha"] = "c" * 40
        with self.assertRaises(ValueError):
            ci.candidate(self.run, [self.item], 5, self.name)

    def test_changed_bytes_platform_and_extra_member(self):
        for data, name in [(self.data[:-1] + b"!", self.name), (self.data, "other")]:
            with self.assertRaises(ValueError):
                ci.verified(data, self.item, self.commit, name)
        with self.assertRaises(ValueError):
            ci.verified(self.archive(extra=True), self.item, self.commit, self.name)
        self.binary = b"changed"
        with self.assertRaises(ValueError):
            ci.verified(self.archive(), self.item, self.commit, self.name)
