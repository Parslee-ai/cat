"""Disposable repository-local index of changed paths and changed-line identifiers."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

from replay import git


def direct(repo, base, head, lang):
    paths = "*.rs" if lang == "rust" else "*.cs"
    names = git(
        repo, "diff", "--name-only", "--no-renames", "-z", base, head, "--", paths
    )
    files = set(names.stdout.split("\0")) - {""}
    patch = git(
        repo,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--unified=0",
        base,
        head,
        "--",
        paths,
    )
    return files, identifiers(patch.stdout)


def identifiers(patch):
    tokens = set()
    hunk = False
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            hunk = False
        elif line.startswith("@@ "):
            hunk = True
        elif hunk and line.startswith(("+", "-")):
            tokens.update(re.findall(r"\b[A-Za-z_][a-zA-Z0-9_]{3,}\b", line[1:]))
    return tokens


def location(repo):
    common, prefix = git(
        repo, "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-prefix"
    ).stdout.splitlines()
    if prefix:
        # A subdirectory pathspec must not populate a repository-wide key.
        raise ValueError("repository subdirectory")
    scope = hashlib.sha256(os.fsencode(Path(common).resolve())).hexdigest()
    root = (
        Path(os.environ["CAT_STORE"])
        if "CAT_STORE" in os.environ
        else Path.home() / ".cache/cat-tool"
    )
    return root / "rank-v1" / scope / "features.sqlite"


def checksum(key, data):
    return hashlib.sha256(key.encode() + b"\0" + data).digest()


def read(db, key):
    row = db.execute("SELECT data, digest FROM entries WHERE key=?", (key,)).fetchone()
    if row and isinstance(row[0], bytes) and checksum(key, row[0]) == row[1]:
        return json.loads(row[0])
    return None


def save(db, key, value):
    data = json.dumps(value).encode()
    db.execute(
        "INSERT OR REPLACE INTO entries VALUES(?,?,?)",
        (key, data, checksum(key, data)),
    )


def raw_entries(raw):
    if not raw:
        return []
    fields = raw.removesuffix("\0").split("\0")
    entries = list(zip(fields[::2], fields[1::2], strict=True))
    if any(
        not re.fullmatch(
            r":(?:100[0-7]{3}|000000) (?:100[0-7]{3}|000000) [a-f0-9]+ [a-f0-9]+ [AMD]",
            meta,
        )
        or "\n" in path
        for meta, path in entries
    ):
        raise ValueError("unsupported change")
    return entries


def manifest(db, repo, base, head, lang):
    key = f"change {lang} {base} {head}"
    raw = read(db, key)
    if raw is None:
        raw = git(
            repo,
            "diff",
            "--raw",
            "--no-abbrev",
            "-z",
            "--no-renames",
            base,
            head,
            "--",
            "*.rs" if lang == "rust" else "*.cs",
        ).stdout
        entries = raw_entries(raw)
        with db:
            save(db, key, raw)
        return entries
    return raw_entries(raw)


def missing_tokens(repo, base, head, paths):
    # Git emits raw records and patches in the same order. Only request the
    # paths whose before/after blobs have not already been indexed.
    result = git(
        repo,
        "--literal-pathspecs",
        "diff",
        "--raw",
        "--no-abbrev",
        "-z",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--unified=0",
        base,
        head,
        "--",
        *paths,
    )
    raw, patch = result.stdout.split("\0\0", 1)
    entries = raw_entries(raw)
    if {path for _, path in entries} != set(paths):
        raise ValueError("unexpected paths")
    yield from patch_tokens(entries, patch)


def patch_tokens(entries, patch):
    parts = re.split(r"(?m)^diff --git ", patch)
    if parts[0]:
        raise ValueError("unexpected patch")
    for entry, part in zip(entries, parts[1:], strict=True):
        yield entry, identifiers("diff --git " + part)


def cold_changes(repo, pairs, lang):
    # Supply the fork as the sole parent, including for merge commits. Force
    # a header even for empty diffs and validate every ID before publication.
    result = subprocess.run(
        [
            "git",
            "-C",
            repo,
            "diff-tree",
            "--stdin",
            "-r",
            "--always",
            "--format=%x00%x00CAT:%H",
            "--raw",
            "--no-abbrev",
            "-z",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--unified=0",
            "--",
            "*.rs" if lang == "rust" else "*.cs",
        ],
        input="".join(f"{head} {base}\n" for base, head in pairs),
        text=True,
        capture_output=True,
        check=True,
    )
    # Double NUL cannot occur in a raw path. Git separates raw data
    # from each patch with double NUL followed by "diff --git ".
    prefix, *records = result.stdout.split("\0\0CAT:")
    if prefix:
        raise ValueError("unexpected batch prefix")
    for (base, head), record in zip(pairs, records, strict=True):
        oid, sep, body = record.partition("\0")
        if not sep or oid != head:
            raise ValueError("unexpected batch head")
        if body:
            raw, patch = body.removeprefix("\n").split("\0\0", 1)
            entries = raw_entries(raw)
            updates = list(patch_tokens(entries, patch))
        else:
            raw, entries, updates = "", [], []
        yield f"change {lang} {base} {head}", raw, entries, updates


def indexed(db, repo, pairs, lang):
    # Non-default diff drivers, replaced objects and custom diff settings can
    # change a patch without changing its blob IDs. Use ordinary Git there.
    if any(
        name in os.environ
        for name in (
            "GIT_LITERAL_PATHSPECS",
            "GIT_GLOB_PATHSPECS",
            "GIT_NOGLOB_PATHSPECS",
            "GIT_ICASE_PATHSPECS",
            "GIT_DIFF_OPTS",
            "GIT_REPLACE_REF_BASE",
        )
    ):
        raise ValueError("custom Git environment")
    settings = git(
        repo,
        "config",
        "--get-regexp",
        r"^(diff\.|color\.|core\.bigfilethreshold$)",
        check=False,
    )
    if settings.returncode != 1 or git(repo, "replace", "-l").stdout:
        raise ValueError("custom diff settings")
    db.execute(
        "CREATE TABLE IF NOT EXISTS entries(key TEXT PRIMARY KEY, data BLOB, digest BLOB)"
    )
    cold = len(pairs) > 1 and not db.execute("SELECT 1 FROM entries LIMIT 1").fetchone()
    if cold:
        records = list(cold_changes(repo, pairs, lang))
        manifests = [entries for _, _, entries, _ in records]
    else:
        manifests = [manifest(db, repo, b, h, lang) for b, h in pairs]
    paths = sorted({p for entries in manifests for _, p in entries})
    if paths:
        attrs = subprocess.run(
            ["git", "-C", repo, "check-attr", "-z", "--stdin", "diff"],
            input="".join(p + "\0" for p in paths),
            text=True,
            capture_output=True,
            check=True,
        )
        if attrs.stdout != "".join(p + "\0diff\0unspecified\0" for p in paths):
            raise ValueError("custom attributes")
    if cold:
        # Keep Git work outside the write lock. Publish only after checking
        # the complete batch and every path's active diff attributes.
        with db:
            for key, raw, _, updates in records:
                save(db, key, raw)
                for (meta, _), words in updates:
                    save(db, meta, sorted(words))
    changes = []
    for (base, head), entries in zip(pairs, manifests):
        tokens = set()
        missing = {}
        for meta, path in entries:
            found = read(db, meta)
            if found is None:
                missing[path] = meta
            else:
                tokens.update(found)
        if missing:
            updates = list(missing_tokens(repo, base, head, missing))
            with db:
                for (meta, path), words in updates:
                    if missing[path] != meta:
                        raise ValueError("changed raw record")
                    save(db, meta, sorted(words))
                    tokens.update(words)
        changes.append(({p for _, p in entries}, tokens))
    return changes


def collect(repo, pairs, lang, use_index=True):
    """Pairs are resolved fork and head commit IDs, never moving ref names."""
    pairs = list(pairs)
    if use_index and all(
        re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", x) for pair in pairs for x in pair
    ):
        try:
            path = location(repo)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with closing(sqlite3.connect(path, timeout=1)) as db:
                return indexed(db, repo, pairs, lang)
        except (
            OSError,
            RuntimeError,
            ValueError,
            sqlite3.Error,
            subprocess.CalledProcessError,
        ) as exc:
            print(f"rank: using direct diffs ({exc})", file=sys.stderr)
    return [direct(repo, b, h, lang) for b, h in pairs]
