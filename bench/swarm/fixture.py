"""Three independent branches. The new caller breaks only alongside the signature edit."""

from pathlib import Path
import subprocess
import sys
import tempfile
import json

from replay import batch, git, replay

FILES = {
    "rust": {
        "lib.rs": "mod api; mod caller; mod other;",
        "api.rs": "pub fn price() {}",
        "caller.rs": "",
        "other.rs": "",
    },
    "csharp": {
        "Api.cs": "public class Api { public static void Price() {} }",
        "Caller.cs": "",
        "Other.cs": "",
    },
}

EDITS = {
    "rust": {
        "api.rs": "pub fn price(_currency: i32) {}",
        "caller.rs": "pub fn total() { crate::api::price(); }",
        "other.rs": "pub fn unrelated() {}",
    },
    "csharp": {
        "Api.cs": "public class Api { public static void Price(int currency) {} }",
        "Caller.cs": "class Caller { void Total() { Api.Price(); } }",
        "Other.cs": "class Other {}",
    },
}


def capacity(language, masking=False):
    # Three independent reservations exceed a budget of two only together.
    if language == "rust":
        files = {
            name + ".rs": "pub const COST: usize = 0;"
            for name in ("api", "caller", "other")
        }
        files["lib.rs"] = (
            "mod api; mod caller; mod other; const _: () = assert!(api::COST+caller::COST+other::COST <= 2);"
        )
    else:
        files = {
            name + ".cs": "class " + name + " { public const int Cost = 0; }"
            for name in ("Api", "Caller", "Other")
        }
        files["Api.cs"] += (
            " class Budget { const int Check = 1 / (Api.Cost + Caller.Cost + Other.Cost <= 2 ? 1 : 0); }"
        )
    edits = {
        k: v.replace("Cost = 0", "Cost = 1").replace("usize = 0", "usize = 1")
        for k, v in files.items()
        if k != "lib.rs"
    }

    if masking:
        # Two reservations exceed one unit until a third change frees one.
        for name in files:
            files[name] = files[name].replace("<= 2", "<= 1").replace("usize", "i32")
        for name in edits:
            edits[name] = edits[name].replace("<= 2", "<= 1").replace("usize", "i32")
            if name.lower().startswith("other"):
                edits[name] = edits[name].replace("= 1;", "= -1;")
    return files, edits


def fixture(root, language, three=False, masking=False):
    files, edits = (
        capacity(language, masking)
        if three or masking
        else (FILES[language], EDITS[language])
    )
    branches(root, files, edits)


def branches(root, files, edits):
    git(root, "init", "-q")
    for name, value in files.items():
        (root / name).write_text(value)
    git(root, "add", ".")
    for name, value in [("base", None), *edits.items()]:
        if value is not None:
            git(root, "checkout", "--detach", "base")
            (root / name).write_text(value)
        git(
            root,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qam",
            name,
        )
        git(root, "tag", name)


def compiler(language):
    if language == "rust":
        return ["rustc", "--crate-type=lib", "--emit=metadata", "lib.rs"], "E0061"
    sdks = subprocess.check_output(["dotnet", "--list-sdks"], text=True).splitlines()
    version, path = next(x.split(" [") for x in reversed(sdks) if x.startswith("10."))
    sdk = Path(path.rstrip("]"))
    refs = sdk.parent / "packs/Microsoft.NETCore.App.Ref"
    runtime = sorted(refs.glob("10.*/ref/net10.0/System.Runtime.dll"))[-1]
    return [
        "dotnet",
        str(sdk / version / "Roslyn/bincore/csc.dll"),
        "-nologo",
        "-target:library",
        "-r:" + str(runtime),
        "Api.cs",
        "Caller.cs",
        "Other.cs",
    ], "CS7036"


def oracle(language, three=False):
    cmd, error = compiler(language)
    if three:
        error = "E0080" if language == "rust" else "CS0020"
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        print("PASS")
        return 0
    if error in proc.stdout + proc.stderr:
        print("FAIL", error)
        return 1
    print(proc.stdout, proc.stderr, file=sys.stderr)
    return 2


def trial(language, share):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        fixture(root, language)
        report = replay(
            root,
            "base",
            list(EDITS[language]),
            [sys.executable, str(Path(__file__).resolve()), language, "oracle"],
            share=share,
        )
        if [c["result"] for c in report["cases"]] != ["interaction", "pass", "pass"]:
            raise RuntimeError(report)
        return report


def three_way(language):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        fixture(root, language, three=True)
        args = (
            root,
            "base",
            list(EDITS[language]),
            [
                sys.executable,
                str(Path(__file__).resolve()),
                language,
                "capacity-oracle",
            ],
        )
        pairs = replay(*args)
        combined = batch(*args)
        if (
            any(c["result"] != "pass" for c in pairs["cases"])
            or combined["result"] != "interaction"
            or combined["reproducing_heads"] != combined["heads"]
        ):
            raise RuntimeError((pairs, combined))
        return dict(pairs=pairs, batch=combined)


if __name__ == "__main__":
    lang, mode = sys.argv[1:]
    if mode == "three":
        print(json.dumps(three_way(lang)))
        sys.exit(0)
    if mode in ("oracle", "capacity-oracle"):
        sys.exit(oracle(lang, mode == "capacity-oracle"))
    if mode not in ("shared", "independent"):
        sys.exit("choose shared, independent or three")
    print(json.dumps(trial(lang, mode == "shared")))
