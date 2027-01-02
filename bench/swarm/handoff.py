"""Shadow transfer between two trusted jobs of one CAT main run."""

import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

from cohort import cpu
from test_scope import write_fixture
from admit import fingerprint
import exact

ROOT = Path(__file__).resolve().parents[2]
# The second caller asks a different question, including a known failure.
SUITES = {
    "rust": (
        "lexer",
        "tests::only_types_other_files_can_name_are_types",
        "tests::what_is_found_without_being_named_is_noticed",
        "combined",
    ),
    "csharp": (
        "Fixture.dll",
        "Fixture.ReadTests.Reads",
        "Fixture.WriteTests.Writes",
        "Fixture.BulkReadTests.Broken",
    ),
}


def output(*cmd):
    return subprocess.check_output(cmd, text=True, cwd=ROOT).strip()


def context():
    return dict(
        commit=output("git", "rev-parse", "HEAD"),
        system=platform.system(),
        image_os=os.getenv("ImageOS"),
        image_version=os.getenv("ImageVersion"),
        arch=platform.machine(),
        rust=output("rustc", "-Vv"),
        sdk=output("dotnet", "--version"),
        runtimes=sorted(
            " ".join(x.split()[:2])
            for x in output("dotnet", "--list-runtimes").splitlines()
        ),
    )


def build(language, dest, phase):
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp)

        def run(command):
            subprocess.run(
                command, cwd=source, timeout=180, check=True, stdout=sys.stderr
            )

        if language == "rust":
            dest.mkdir()
            original = (ROOT / "src/csharp.rs").read_text()
            # A test using a renamed type has an obsolete expectation.
            (source / "lexer.rs").write_text(original + """
#[test]
fn combined() {
    assert!(read("class Renamed {}").types.contains("Original"));
}
""")
            cmd = [
                "rustc",
                "--edition=2021",
                "--test",
                "lexer.rs",
                "-o",
                dest / "lexer",
            ]
        else:
            write_fixture(source)
            measure(language, phase + "-restore", lambda: run(["dotnet", "restore"]))
            cmd = [
                "dotnet",
                "build",
                "--no-restore",
                "--disable-build-servers",
                "-o",
                dest,
            ]
        measure(language, phase + "-build", lambda: run(cmd))
    # Actions artifacts restore ordinary files as 0644 and directories as 0755.
    for path in dest.rglob("*"):
        if path.is_symlink():
            raise ValueError("unexpected link")
        path.chmod(0o755 if path.is_dir() else 0o644)


def measure(language, operation, fn):
    start = time.monotonic()
    children = cpu()
    process = time.process_time()
    value = fn()
    print(
        json.dumps(
            dict(
                language=language,
                operation=operation,
                elapsed=time.monotonic() - start,
                child_cpu=cpu() - children,
                driver_cpu=time.process_time() - process,
                result=value,
            )
        ),
        flush=True,
    )
    return value


def check(language, src, expected, *, producer=False):
    binary, first, second, broken = SUITES[language]
    if fingerprint(src) != expected:
        raise ValueError("bundle mismatch")
    with tempfile.TemporaryDirectory() as tmp:
        private = Path(tmp).resolve() / "copy"
        shutil.copytree(src, private, symlinks=True)
        if fingerprint(private) != expected:
            raise ValueError("copy mismatch")
        executable = private / binary
        if language == "rust":
            executable.chmod(0o755)
        wanted = {first: True} if producer else {second: True, broken: False}
        rows = exact.execute(language, executable, list(wanted), 90)
        if sorted(rows) != sorted(wanted.items()):
            raise ValueError("unexpected named results")
        if language == "rust":
            executable.chmod(0o644)
        if fingerprint(private) != expected or fingerprint(src) != expected:
            raise ValueError("bundle changed")
        return sorted(rows)


def produce(folder, machine, lang):
    manifest = dict(context=context(), machine=machine, language=lang)
    dst = folder / lang
    build(lang, dst, "producer")
    key = measure(lang, "fingerprint", lambda: fingerprint(dst))
    measure(lang, "producer", lambda: check(lang, dst, key, producer=True))
    manifest["bundle"] = key
    path = folder / "manifest.json"
    path.write_text(json.dumps(manifest, sort_keys=True))
    return exact.artifact_digest(path)


def receive(folder, expected, machine, lang):
    path = folder / "manifest.json"
    if path.is_symlink() or exact.artifact_digest(path) != expected:
        raise ValueError("unexpected manifest")
    data = json.loads(path.read_bytes())
    if (
        data["context"] != context()
        or data["machine"] == machine
        or data["language"] != lang
    ):
        raise ValueError("need matching tools, checkout and distinct workers")
    src = folder / lang
    key = data["bundle"]
    got = measure(lang, "transferred", lambda: check(lang, src, key))
    # Withhold part of the bundle. No answer is safe until a fresh run.
    with tempfile.TemporaryDirectory() as tmp:
        private = Path(tmp).resolve()
        damaged = private / "damaged"
        shutil.copytree(src, damaged)
        (damaged / SUITES[lang][0]).unlink()
        try:
            check(lang, damaged, key)
        except ValueError as error:
            if str(error) != "bundle mismatch":
                raise
        else:
            raise ValueError("incomplete transfer accepted")
        fresh = private / "fresh"
        build(lang, fresh, "fresh")
        new_key = measure(lang, "fresh-fingerprint", lambda: fingerprint(fresh))
        actual = measure(lang, "fresh-test", lambda: check(lang, fresh, new_key))
        if got != actual:
            raise ValueError("transfer disagrees with independent run")


if __name__ == "__main__":
    # Linux boot identities distinguish hosted VMs, not physical hardware.
    machine = hashlib.sha256(
        Path("/proc/sys/kernel/random/boot_id").read_bytes()
    ).hexdigest()
    target = Path(os.environ["RUNNER_TEMP"]).resolve() / "handoff"
    if not os.getenv("ImageOS") or not os.getenv("ImageVersion"):
        raise ValueError("missing hosted runner image identity")
    lang = os.environ["LANGUAGE_UNDER_TEST"]
    if lang not in SUITES:
        raise ValueError("unsupported test suite")
    print(
        json.dumps(dict(worker=machine, language=lang, context=context())), flush=True
    )
    if sys.argv[1:] == ["produce"]:
        target.mkdir()
        digest = produce(target, machine, lang)
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            print("manifest=" + digest, file=f)
    elif sys.argv[1:] == ["receive"]:
        receive(target, os.environ["EXPECTED_MANIFEST"], machine, lang)
    else:
        raise SystemExit("expected produce or receive")
