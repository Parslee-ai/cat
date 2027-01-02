import itertools
import os
import subprocess
import tempfile
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from exact import dotnet_rows  # noqa: E402
from scope import expression, parse, plan  # noqa: E402


class Scope(unittest.TestCase):
    def test_only_an_earlier_retained_term_can_cover_a_later_one(self):
        filters = [
            expression(["Read", "ReadAll"]),
            expression(["CanReadAll", "Save"]),
            expression(["Read", "SaveOne", "Can"]),
        ]
        result = plan(filters)
        self.assertEqual(
            result["proposed"], [filters[0], expression(["Save"]), expression(["Can"])]
        )
        self.assertEqual(
            result["covered"],
            [
                dict(chunk=1, term="CanReadAll", earlier=0, witness="Read"),
                dict(chunk=2, term="Read", earlier=0, witness="Read"),
                dict(chunk=2, term="SaveOne", earlier=1, witness="Save"),
            ],
        )

    def test_keep_whole_chunk_when_all_covered_and_preserve_case(self):
        filters = list(map(expression, [["A"], ["AB"], ["ab", "X"]]))
        self.assertEqual(plan(filters), dict(proposed=filters, covered=[]))

    def test_reject_entire_unsupported_plan(self):
        good = expression(["A"])
        for bad in [
            None,
            "",
            expression([]),
            expression(["X&Y"]),
            expression(["a.b"]),
            good.replace("~", "="),
            good.replace("Integration", "Slow"),
            good + " ",
            good + "|" + good,
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                plan([good, expression(["AB", "X"]), bad])

    def test_preserve_union_for_every_order(self):
        groups = list(map(expression, [["AA", "B"], ["A", "BA"], ["AB", "BBB"]]))
        names = ["".join(chars) for chars in itertools.product("ABC", repeat=5)]

        def selected(filters):
            return {
                name for f in filters for t in parse(f) for name in names if t in name
            }

        for order in itertools.permutations(groups):
            candidate = plan(list(order))["proposed"]
            self.assertEqual(selected(order), selected(candidate))
            self.assertEqual(plan(candidate)["proposed"], candidate)


def write_fixture(root):
    (root / "Fixture.csproj").write_text("""<Project Sdk="Microsoft.NET.Sdk">
<PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup>
<ItemGroup>
<PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.12.0" />
<PackageReference Include="xunit" Version="2.9.2" />
<PackageReference Include="xunit.runner.visualstudio" Version="2.8.2" />
</ItemGroup></Project>""")
    (root / "Tests.cs").write_text("""using Xunit;
namespace Fixture;
public class ReadTests {
    [Fact] public void Reads() { }
    [Fact, Trait("Category","Integration")] public void Excluded() => Assert.Fail();
}
public class BulkReadTests {
    [Fact] public void Broken() => Assert.Fail();
}
public class WriteTests {
    [Fact] public void Writes() { }
}""")


class VSTest(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("CAT_SCOPE_DOTNET"), "requires .NET 10 and NuGet"
    )
    def test_earlier_chunk_keeps_the_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            write_fixture(root)
            subprocess.run(
                ["dotnet", "build"],
                cwd=root,
                check=True,
                timeout=180,
            )
            dll = root / "bin/Debug/net10.0/Fixture.dll"

            def run(label, query):
                proc = subprocess.run(
                    [
                        "dotnet",
                        "vstest",
                        str(dll),
                        "--TestCaseFilter:" + query,
                        "--ResultsDirectory:" + str(root),
                        "--Logger:trx;LogFileName=" + label + ".trx",
                    ],
                    cwd=root,
                    timeout=90,
                    capture_output=True,
                    text=True,
                )
                return sorted(
                    dotnet_rows(root / (label + ".trx"), dll, proc.returncode)
                )

            original = [
                expression(["ReadTests"]),
                expression(["BulkReadTests", "WriteTests"]),
            ]
            first, last = plan(original)["proposed"]
            self.assertEqual(first, original[0])
            broken = ("Fixture.BulkReadTests.Broken", False)
            write = ("Fixture.WriteTests.Writes", True)
            self.assertEqual(
                run("first", first), [broken, ("Fixture.ReadTests.Reads", True)]
            )
            self.assertEqual(run("original", original[1]), [broken, write])
            self.assertEqual(run("trimmed", last), [write])

            import hashlib
            import json
            import exact

            integrated = root / "integrated.json"
            integrated.write_text(
                json.dumps(
                    dict(
                        language="csharp",
                        sha256=hashlib.sha256(dll.read_bytes()).hexdigest(),
                        tests=[write[0], broken[0]],
                    )
                )
            )
            callers = ["csharp", str(dll), "Fixture.ReadTests.Reads", write[0]]
            self.assertEqual(exact.main(callers), 0)
            self.assertEqual(exact.main(callers + ["--integrated", str(integrated)]), 1)

            # Same assembly and adapter. A shared observation must carry
            # the failed identity to both consumers, even alongside a pass.
            from types import SimpleNamespace
            from unittest.mock import patch
            import build_once

            args = SimpleNamespace(
                root=root / "copies",
                language="csharp",
                artifact=dll.name,
                timeout=90,
                jobs=2,
            )
            requests = build_once.requests(
                [
                    dict(id=name, tests=[broken[0], write[0]], share_group="review")
                    for name in ("one", "two")
                ]
            )
            with patch.object(
                build_once.exact, "execute", wraps=build_once.exact.execute
            ) as execute:
                results = list(
                    build_once.run(args, ["cp", "-R", dll.parent, args.root], requests)
                )
            self.assertEqual(execute.call_count, 1)
            self.assertEqual({r["id"] for r in results}, {"one", "two"})
            for row in results:
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["failed"], [broken[0]])

            # A fixed integrated check adds a failure absent from both
            # authors. Its overlapping name must execute only once.
            args.root = root / "joint"
            read = "Fixture.ReadTests.Reads"
            requests = build_once.requests(
                [
                    dict(id="a", tests=[read], joint_group="draft"),
                    dict(id="b", tests=[write[0]], joint_group="draft"),
                    dict(
                        id="combined", tests=[write[0], broken[0]], joint_group="draft"
                    ),
                ]
            )
            with patch.object(
                build_once.exact, "execute", wraps=build_once.exact.execute
            ) as execute:
                results = list(
                    build_once.run(args, ["cp", "-R", dll.parent, args.root], requests)
                )
            self.assertEqual(execute.call_count, 1)
            self.assertEqual(execute.call_args.args[2], [read, write[0], broken[0]])
            self.assertEqual({r["id"] for r in results}, {"a", "b", "combined"})
            for row in results:
                self.assertEqual(row["attempt"], "a")
                self.assertEqual(row["status"], "failed")
                self.assertEqual(row["failed"], [broken[0]])

            # Close the author's branch while the build is queued. The
            # independent reviewer still needs that exact failing assembly.
            self.check_queued_review(root, dll.name, broken[0])

    def check_queued_review(self, root, artifact, test):
        import json
        import build_once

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
                cwd=root,
                text=True,
            ).strip()

        git("init", "-q")
        git("commit", "--allow-empty", "-qm", "one")
        git("commit", "--allow-empty", "-qm", "two")
        pin = dict(
            id="preview",
            tests=[test],
            ref="refs/heads/author",
            head=git("rev-parse", "HEAD"),
        )
        queue = [
            sys.executable,
            "-c",
            """
import subprocess, sys
subprocess.run(["git", "branch", "-f", "author", "HEAD~1"], check=True)
subprocess.run(sys.argv[1:], check=True)
""",
        ]
        for fixed in [False, True]:
            git("branch", "-f", "author", "HEAD")
            items = [pin]
            if fixed:
                items.append(dict(id="review", tests=[test]))
            (root / "requests").write_text(json.dumps(items))
            proc = subprocess.run(
                [
                    sys.executable,
                    build_once.__file__,
                    "csharp",
                    "out",
                    artifact,
                    "requests",
                    "--follow",
                    ".",
                    "--queue",
                    json.dumps(queue),
                    "--",
                    "dotnet",
                    "build",
                    "--no-restore",
                    "-o",
                    "out",
                ],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=180,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            rows = list(map(json.loads, proc.stdout.splitlines()))
            self.assertEqual(rows[0]["status"], "stale")
            self.assertEqual(len(rows), 1 + fixed)
            if fixed:
                self.assertEqual(rows[1]["id"], "review")
                self.assertEqual(rows[1]["status"], "failed")
                self.assertEqual(rows[1]["failed"], [test])
            else:
                self.assertFalse((root / "out").exists())
