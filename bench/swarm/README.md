# Replay interacting changes

This experimental runner asks whether independently passing commits fail
together. It shares checks of identical commits within one invocation before
they enter a bounded worker pool. No results persist between invocations.

Use only trusted local repositories, snapshots and deterministic commands.
A temporary worktree isolates files, **not** permissions, processes, secrets
or the network. The oracle runs with your permissions. Use a disposable
environment without credentials for unfamiliar code. Keep the source object
database available throughout. The scratch repository borrows its objects,
has no branch history beyond reachable objects and has no initialized
submodules. Tests depending on refs, checkout paths, external state or an
active daemon need separate controls. Reports are advisory.

From this directory on macOS or Linux with Python 3.10+ and Git 2.38+:

```sh
python3 -m unittest
python3 fixture.py rust shared
python3 fixture.py csharp shared
python3 compare.py > /tmp/paired.jsonl
```

The example requires rustc and a .NET 10 SDK with its reference pack.
Three independent branches change a signature, introduce a caller and make
an unrelated edit. Each compiler must reject exactly the first pair with
the expected diagnostic twice. The other pairs must compile. There are no
package downloads. The example checks signatures only.

To replay your own branches, supply an absolute path to a separate oracle:

```sh
python3 replay.py --repo /path/to/repo --base BASE \
  --head A --head B --head C --jobs 2 --timeout 120 -- /path/to/oracle
```

Supply two to eight distinct commits sharing that exact unique merge base
for every pair. Use immutable refs. The oracle must print exactly PASS and
exit zero, or print FAIL followed by a space and a stable diagnostic ID
and exit one. Send other logs to stderr. Keep output small. Other outcomes
are inconclusive. Use a self-contained command that terminates its children.
The timeout covers an oracle invocation, not checkout or merging.

JSON indices in each case point to the base, left, right and combined runs
in that order. A repeated matching failure with passing controls is labeled
interaction. Text conflicts, timeouts, unstable failures and missing proof
are separate. The CLI exit code means the report was produced, not that tests
passed. Do not use this as a merge gate.

## Comparison

With --independent each pair pays for all four checks. The default pays once
per shared control commit. Unrelated or merely similar inputs never share.
The three-branch fixture therefore has 13 independent runs or 8 shared runs,
including the repeated failed combination. Both arms use two workers.
compare.py runs six pairs per language in seeded, balanced order. Each JSON
line includes elapsed seconds and child CPU seconds for replay including Git,
excluding initial fixture generation. Run it in a dedicated process.

This baseline isolates the cost of redundant controls in an exhaustive pair
scan. A caller already caching controls may see no gain. It does not measure
whole tasks, real agent waiting, prediction accuracy, higher-order interactions,
or integration throughput. See the [pilot protocol](../../docs/swarm.md).

## Source checks without checkout

For a trusted oracle that explicitly reads committed Git blobs, pass
`--objects`. This starts each check in an **empty** temporary directory.
The oracle receives `CAT_REPLAY_GIT_DIR` (the scratch object database) and
`CAT_REPLAY_COMMIT` (full object ID, including synthetic merges). For example:

```sh
git --git-dir="$CAT_REPLAY_GIT_DIR" cat-file blob "$CAT_REPLAY_COMMIT:src/lib.rs"
```

Check the command status and treat unexpected missing objects as unknown.
Read only, and use the exact supplied ID. Never point a normal build or test
command at this empty directory. Filters, submodules, generated files and
working-tree transformations are absent. Compare the same oracle in full
checkouts before relying on this optimization for a specific source check.
The report records which mode ran.
