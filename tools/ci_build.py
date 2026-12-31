"""Collect an existing CAT build from a trusted Actions run. Never execute it."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import platform
import re
import subprocess
import zipfile

REPO = "Parslee-ai/cat"
WORKFLOW = ".github/workflows/test.yml"


def api(path):
    return subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", f"repos/{REPO}/actions/{path}"]
    )


def candidate(run, artifacts, run_id, name):
    if not (
        run["id"] == run_id
        and run["run_attempt"] == 1
        and run["path"] == WORKFLOW
        and run["event"] in ("pull_request", "push")
        and run["repository"]["full_name"] == REPO
        and run["head_repository"]["id"] == run["repository"]["id"]
        and run["status"] == "completed"
        and run["conclusion"] == "success"
    ):
        raise ValueError("need a successful first attempt from this repository")
    matches = [a for a in artifacts if a["name"] == name]
    if len(matches) != 1:
        raise ValueError("need one matching platform artifact")
    item = matches[0]
    origin = item["workflow_run"]
    if (
        item["expired"]
        or origin["id"] != run_id
        or origin["head_sha"] != run["head_sha"]
        or origin["repository_id"] != run["repository"]["id"]
        or origin["head_repository_id"] != run["repository"]["id"]
        or not 0 < item["size_in_bytes"] <= 32 * 1024**2
    ):
        raise ValueError("unavailable or inconsistent artifact")
    return item


def verified(data, item, commit, name):
    if (
        len(data) != item["size_in_bytes"]
        or item["digest"] != "sha256:" + hashlib.sha256(data).hexdigest()
    ):
        raise ValueError("archive mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sorted(archive.namelist()) != ["build.json", "cat-tool"]:
            raise ValueError("expected exactly build.json and cat-tool in the archive")
        if (
            archive.getinfo("build.json").file_size > 8192
            or archive.getinfo("cat-tool").file_size > 64 * 1024**2
        ):
            raise ValueError("oversized artifact")
        build = json.loads(archive.read("build.json"))
        binary = archive.read("cat-tool")
    if not (
        binary
        and build["schema"] == 1
        and build["commit"] == commit
        and build["platform"] == name
        and build["sha256"] == hashlib.sha256(binary).hexdigest()
    ):
        raise ValueError("wrong checkout, platform or binary")
    return build, binary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument(
        "--commit",
        required=True,
        help="full trusted checkout SHA, including the merge for a PR",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    os_name = {"Darwin": "macOS", "Linux": "Linux"}.get(platform.system())
    arch = {"arm64": "ARM64", "aarch64": "ARM64", "x86_64": "X64"}.get(
        platform.machine()
    )
    if (
        not os_name
        or not arch
        or args.run < 1
        or not re.fullmatch("[0-9a-f]{40}", args.commit)
    ):
        parser.error("unsupported platform or invalid run or commit")
    name = f"cat-tool-{os_name}-{arch}"
    path = f"runs/{args.run}"
    run = json.loads(api(path))
    listing = json.loads(api(path + "/artifacts"))
    if listing["total_count"] != len(listing["artifacts"]):
        raise ValueError("incomplete artifact list")
    item = candidate(run, listing["artifacts"], args.run, name)
    data = api(f"artifacts/{int(item['id'])}/zip")
    build, binary = verified(data, item, args.commit, name)
    receipt = dict(
        build=build,
        run=args.run,
        artifact=item["id"],
        archive=item["digest"],
        head=run["head_sha"],
    )
    args.out.mkdir(mode=0o700)
    with (args.out / "cat-tool").open("xb") as f:
        f.write(binary)
    (args.out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt))


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        subprocess.CalledProcessError,
        zipfile.BadZipFile,
    ) as error:
        raise SystemExit(
            f"CI build unavailable ({error}). Use the ordinary build."
        ) from None
