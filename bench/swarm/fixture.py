"""Three independent branches. The new caller breaks only alongside the signature edit."""

from pathlib import Path
import subprocess
import sys
import tempfile
import json

from replay import git, replay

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


def fixture(root, language):
    git(root, "init", "-q")
    for name, value in FILES[language].items():
        (root / name).write_text(value)
    git(root, "add", ".")
    for name, value in [("base", None), *EDITS[language].items()]:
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


def oracle(language):
    cmd, error = compiler(language)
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


if __name__ == "__main__":
    lang, mode = sys.argv[1:]
    if mode == "oracle":
        sys.exit(oracle(lang))
    if mode not in ("shared", "independent"):
        sys.exit("choose shared or independent")
    print(json.dumps(trial(lang, mode == "shared")))
