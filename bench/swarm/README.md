# Replay interacting changes

[Measured Rust and C# swarm savings and how to reproduce them](../../docs/swarm-results.md)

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

By default supply two to eight distinct commits sharing that exact unique merge base
for every pair. Use immutable refs. The oracle must print exactly PASS and
exit zero, or print FAIL followed by a space and a stable diagnostic ID
and exit one. Send other logs to stderr. Keep output small. Other outcomes
are inconclusive. Use a self-contained command that terminates its children.
The timeout covers an oracle invocation, not checkout or merging.

When contributors started from different versions of main, add `--onto`
and supply the proposed landing commit as `--base`. Use two to sixteen
unlanded tips. CAT merges each tip into that base separately, then checks
each eligible pair by adding the second tip to the first merged result.
The report maps original heads to individual merged tree IDs in
`control_trees`. Only eligible combinations with clean merges request
oracle runs. Distinguish three exclusions.

* `stacked` means one selected tip contains another.
* `base-conflict` means at least one tip conflicted with main on its own.
* `merge-conflict` means the contributions conflicted in the given order.

Branches may still share unlanded history. Verify intent before attributing
a failure. The report covers pinned snapshots in input order. Rerun after
any update or order change. Use `--independent` to repeat the controls for
each combination on the same trees. Add `--all-subsets` for up to four tips.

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

## Do different requests benefit from one test process?

Before building a scheduler, compare simultaneous exact test requests on
one immutable test executable. Run from a trusted checkout on Linux or macOS.
Use an already-built libtest binary or a VSTest assembly with its dependencies.

```sh
python3 cohort.py rust /path/to/test-binary tests::one tests::two
python3 cohort.py csharp /path/to/Tests.dll Suite.First Suite.Second
```

The independent arm runs one process per request with at most two workers
(`--jobs`). The joined arm runs one process for the union. Both use the same
test runner and filters. Each Rust process uses one test thread. The .NET
adapter retains its own internal concurrency. Six paired trials by default
(`--pairs`) use seeded order. Do not mix working directories, environment,
test settings, artifact versions or trust scopes. Choose tests safe to run
together and repeatedly. Stateful and parameterized cases are outside scope.

Each JSON line records a matched pair. Each request maps to one physical run
by index. The runner requires an exact match of names and counts, a successful
exit and no skips. It checks the artifact digest between arms. It cannot
establish that runtime dependencies stayed unchanged. Discard incomplete
experiments. An exception stops the comparison and never supplies a gate pass.

Compare sums by arm for elapsed seconds, CPU seconds of children and
`request_seconds` (sum of completion latencies from a common ready time).
Timing excludes builds, artifact digest checks and collection delay. A
consumer could do other work during this interval. Measure actual blocking
and request overlap before estimating savings. A fast batch has little value
if the same executable rarely has multiple consumers at once.

## Ranking index

Run from CAT's root with a trusted local CAR checkout and at least 91
first-parent commits ending at the requested tip.

```sh
python3 bench/swarm/benchmark_rank.py /path/to/car TIP
```

The benchmark pins the tip and measures Rust feature extraction plus complete
pair ranking in seconds, including database open and close. It compares the
original two Git diffs per change with the persistent index in a temporary
store. Any fallback or difference in changed paths, identifier sets, scores
or ordering fails the run. It requires exactly 90 adjacent changes, including
changes with no Rust edits.

The first pass fills an empty index. The second repeats all 90 changes. A new
store then starts with the oldest 34 changes and advances by eight seven times.
Each rolling window retains 26 changes and introduces eight. The timed order
alternates. Compare medians excluding the seed. The target is at least 2×
faster rolling batches with zero mismatches.

These are historical diffs, not independent live branches. Timing begins
after resolving commits and excludes CLI startup, merge-base discovery,
screening, builds and tests. The ranker is advisory.

## End-to-end ranking CLI

From the candidate CAT root, supply a repository with at least 65 first-parent
commits, a tip and a trusted baseline CAT checkout (945a0f9 for this trial).

```sh
python3 bench/swarm/benchmark_rank_cli.py /path/to/repo TIP /path/to/baseline-cat
```

Each arm starts a new Python process per request with its own persistent
index directory. Wall time includes startup, resolving revisions, finding
forks, collecting changes, ranking, writing JSON and exit. The runner rejects
stderr, a changed base or head list, missing pairs and any byte difference.
It requests all 496 pairs. Optional screening and subsequent builds are
outside this measurement.

Use the 32 newest commits as heads against their preceding base, then repeat
seven times, alternating order. For rolling requests, use the oldest commit
as a fixed base and the next 32 as heads. After that seed, advance by eight
four times, keeping 24 heads per window. These are stacked historical
commits. The target is a 2× improvement in median warm time with identical
output.

On a shared M5 Max with private Rust history, seconds per CLI call were

| Workload | Baseline | Batched |
| --- | ---: | ---: |
| Cold index, one pair of runs | 3.420 | 1.746 |
| Warm median | 2.175 | 0.424 |
| Rolling median excluding seed | 2.303 | 1.006 |

A separate check took the 128 most recently committed local branch tips,
kept independent tips using `git merge-base --independent` with the base,
and took the first 32 with a single merge base. All 22 distinct fork points
agreed with pairwise Git. Passing branch names, seven warm runs per arm
gave medians of 1.646 and 0.313 seconds. All CLI comparisons matched.
Load and history shape affect timings. No verification throughput was measured.

### Screening stacked heads

Add `--screen` to the CLI benchmark above and use a baseline with screening
support (1d4c1a9 for this trial). Every head in this first-parent sample
descends from the preceding head. Both commands must therefore classify
all 496 pairs as stacked and produce byte-identical reports. This exercises
ancestry filtering without executing merge controls.

On a shared M5 Max with 32 historical heads, cold time went from 1.988 to
1.265 seconds. Median warm time went from 0.908 to 0.442 seconds and median
rolling time from 1.710 to 1.201 seconds. Independent branches still require
merge controls, and small budgets may only visit a few heads.

### Screening independent branches

From the candidate CAT checkout, use a trusted baseline checkout and a JSON
file with a `heads` array of 32 branch names or commit IDs. Choose one base.
Keep the same pinned heads and order across comparisons.

```sh
python3 bench/swarm/benchmark_rank_cli.py /path/to/repo BASE /path/to/baseline-cat --independent heads.json
```

Before timing, the runner resolves the inputs, checks that no head contains
another and verifies a single merge base for each unlanded head. It prints
the pinned IDs for local replay. Keep them private for private projects.

Measure the first five candidates and a full scan of 496 pairs. Each arm
keeps a separate index across both budgets. Each budget starts with one
seed excluded from the median, followed by seven alternating paired runs. Each
measurement includes the entire ranking CLI with screening and fresh merge
controls. The runner rejects unequal stdout, stderr (including fallback)
and unexpected stacked pairs. Only the first seed starts with empty indexes.
The target is at least 1.5× faster median full scans without slowing down
the default five-result request.

### Cold collection on independent branches

Add `--cold` to the independent-branch command above. With this flag the
default is to rank all 496 pairs. Add `--screen` for the first five results
or `--distinct-trees` to include screening with tree comparisons. Use a
baseline checkout of 5e825f9 to reproduce the cold collection comparison.

For each of eight trials, each arm starts a fresh CLI with an empty CAT
store, then calls the CLI again with the same store. The order alternates
between arms. Git objects and filesystem caches may already be warm.
Report cold and warm medians separately. The target is at least 1.5×
faster cold ranking with identical output and no material warm regression.

On a shared M5 Max, the 32-head Rust CLI comparison gave these median
elapsed times in seconds. All 32 paired requests returned identical bytes
without fallback. The initial collection used one Git diff-tree process
instead of 53 individual diffs. The batch holds the combined diff in memory.

| CLI request | Previous cold | Batched cold | Previous warm | Batched warm |
| --- | ---: | ---: | ---: | ---: |
| Rank all 496 pairs | 1.950 | 0.546 | 0.538 | 0.451 |
| First five with distinct-tree screening | 3.309 | 1.238 | 0.993 | 0.997 |

Warm runs use the same incremental algorithm in both versions. Treat
small differences as timing variation on the shared host.

### Screening distinct trees

Add `--distinct-trees` to the independent-branch benchmark above to compare
the complete CLI against a baseline that supports the flag (c228b6d for this
trial). Both arms must report identical candidate order, conflicts, stacked
pairs and repeated controls, including the matching tree IDs. The runner
rejects stderr, including a retry with individual Git processes. The target
is at least 1.5× faster median full scans without a material slowdown at five
results. Report the repeated pair count because their frequency determines
how many additional merge orders Git has to check.

### Profiling a full scan

For the parallel comparison trial use cb4c52a as the baseline for the
distinct-tree benchmark above. Run the same CLI once to populate the
index and again with `python3 -m cProfile -s cumulative tools/rank.py`
followed by the same ranking arguments. Compare rank-only, ordinary
screening and distinct-tree screening at five and 496 results. Profile
times are inclusive. In particular, merge calls inside repeated-control
checks also contribute to their caller. Do not add them together.

On a shared Mac with 32 independent Rust branches, a warm full scan took
3.71 seconds in the baseline profile. Checking for repeated controls took
2.31 seconds, including both merge orders for 129 repeated pairs. Ranking
itself took 0.007 seconds. For comparison, a cold rank-only run spent
2.35 of 2.74 seconds collecting changes. These are single profiles, not
speedup estimates. Use paired wall times for speedups because the main
thread profiler does not see all worker activity.

Seven warm pairs with the repository benchmark gave full-scan medians
of 3.981 and 2.168 seconds. Five-result times were 0.938 and 1.033 seconds
while other tests ran. A follow-up without concurrent local tests balanced
which version ran first, excluded one seed per budget and measured child
CPU with `getrusage(RUSAGE_CHILDREN)` around each CLI process.

| Warm median in seconds | Previous wall | Parallel wall | Previous CPU | Parallel CPU |
| --- | ---: | ---: | ---: | ---: |
| Five results, 14 pairs | 0.903 | 0.906 | 0.785 | 0.802 |
| Full scan, 8 pairs | 3.949 | 2.200 | 3.296 | 3.642 |

All reports were byte-identical. Full scans used about 10% more CPU to
reduce latency. A saturated machine or fewer repeated pairs may yield
smaller gains. This trial did not measure multi-agent throughput.

## Audit whether a group hides a smaller failure

Run `python3 subsets.py` here with Rust and .NET 10 installed. It checks two
budgets in each language. With two units available, three reservations fail
only together. With one unit available, the first two fail together, but a
third contribution frees one unit and the full group passes. Both outcomes
matter if the first two can land before the third.

For two to four trusted sibling heads, add `--all-subsets` to pairwise
`replay.py`. Review each case separately. Every group of at least two heads
runs in input order with the same base and individual controls. A failed
combination requires a matching repeat. A larger failing group may contain a
smaller failing group. Count unique defects separately. A merge conflict
prevents checking that combination. Other orders, moving refs and runtime
behavior outside the supplied check remain untested.

By default the same base and individual checks share a run within this
invocation. Use only with deterministic checks and fixed inputs. Compare
with `--independent` to repeat controls per combination. Four heads require
11 combinations plus controls and any repeats. Keep this exhaustive audit
bounded and retain ordinary landing checks.

## Compare expectations before compiling

A Rust change adds case-insensitive shipping aliases. Another author is
adding boundary tests in C#. One table expects 750 cents for RUSH, the
other expects zero. If both drafts already carry test examples as JSON,
compare them when each author stages their work.

```sh
python3 tools/examples.py --draft ../aliases data/aliases.json \
  --draft ../boundaries data/unknown.json
```

Each fixture is a nonempty array of triples. For example, compare
`[["shipping.cents.v2","RUSH",750]]` with
`[["shipping.cents.v2","RUSH",0]]`. Include configuration and units in
the contract name. Inputs and outputs must be exact strings, integers,
booleans or null. Each contract and input appears once per draft.
Comparisons preserve case and type. The example reports
`"conflicts": [[[0,0],[1,0]]]`. Each location gives the zero-based draft
and row. The report omits the actual values.

Use 2 to 32 distinct staged trees at the same parent in trusted worktrees
of one repository. Paths are relative to the repository root. Git writes
tree objects from the index. Unstaged changes are invisible. Recheck
the recorded parent and trees at delivery. A change reversed between
reads can go unseen.

Exit 1 flags a disagreement for the authors to resolve. Exit 0 means
overlap without a disagreement or no shared examples. Exit 2 means
stale or inconclusive. This advisory checks declared expectations only.
It cannot detect missing examples, validate implementations or determine
which expectation is right. Keep the combined run and all ordinary gates.
If creating these tables adds work, charge that time to the experiment.

## Save speculative slots after a squash merge

For checks determined entirely by source tree contents, add
`--screen --distinct-trees` to `tools/rank.py`. An unlanded branch can
have the same effect as a change already applied to main under another
commit ID. If either individual merge reproduces the base tree, CAT tries
both orders of the pair. Only if both reproduce the other individual tree
does the pair move to `repeated_controls`. Each row records the pair,
the matching control index and the exact tree. The search continues until
the candidate budget is filled or the list ends.

The individual control still needs to run. A branch with no visible edits
on this base can change merge ancestry and introduce a conflict. Such
pairs remain candidates. Unrelated pairs that happen to produce identical
trees are outside this filter. Extra merges cost time, so measure before
using it with cheap checks. Leave the option off for checks that depend
on history, revision IDs, runtime state or the environment. Refresh on a
new base and keep every required integration and release check.

## Share an identical tree after merging

For a deterministic check that reads only the supplied Git tree, use
`replay.py --objects --share-trees`. This applies even if different
commits or merge orders produce the same tree. The command receives
`CAT_REPLAY_GIT_DIR` and `CAT_REPLAY_TREE`. Read blobs with
`git --git-dir "$CAT_REPLAY_GIT_DIR" cat-file blob "$CAT_REPLAY_TREE:path"`.
There is no `CAT_REPLAY_COMMIT` in this mode.

All combinations still merge. A physical run records its tree and first
requesting commit. Each case's `commits` array records the original
requested commits in the same order as its `checks` indices. Two indices
can point to the same observation. A combined failure with passing
controls still needs a fresh repeat for that specific combination.
Identical inputs do not supply independent corroboration.

Use only when one observation is sufficient. The caller must ensure
that other objects, refs, history, the environment, time and outside
services cannot affect the answer. The interface does not enforce purity.
Sharing ends with this invocation. Keep separate audits, acceptance and
release checks. The option cannot be used with batch or independent mode.

## Follow the integrated outcome

A rollback can undo two related submissions together. Looking for an exact
reversal of the second submission alone misses the incident. Start with
the first landing of the task and the **tree recorded at acceptance**.

```sh
python3 tools/follow.py --repo /path/to/repo --landing "$FIRST_COMMIT" \
  --expected-tree "$ACCEPTED_TREE" --tip origin/main
```

Use a trusted local repository with continuous first-parent history from
the landing's parent through a recent tip. The command pins both commits.
It follows all changed paths including additions, deletions and modes
for 168 hours after the landing, using committer times in seconds.
`restoration` records the first simultaneous return to all pre-change
entries and any earlier commits touching those paths. `max_restored`
counts the largest simultaneous partial or complete return. The report
also lists subsequent touches and explicit full-ID Git revert footers
on first-parent commits. It omits file names, content and messages.

Exit 2 means the window is still pending or the observation is
inconclusive, including missing history, a mismatched tree or a backwards
clock. An elapsed window returns 1 for a complete restoration or explicit
revert, otherwise 0. Both require review. A tip timestamp is evidence
about the supplied history only. Verify freshness separately. Examine
second-parent messages, partial reversals, fixes made in place, related
tasks, CI and user impact before attributing a failure. An intervening
change may be unrelated. Count the integrated task once and charge repairs
to it. The report cannot establish correctness or authorize release.

## Compare assignments before work starts

Use this when the dispatcher already has a versioned example table and
knows which cases each participant will touch. Example plan for a feature
author making Rush free and a test author preserving both old prices, with
a placeholder for the common Git base

```json
[
  "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  [["fee", "Rush", 750], ["fee", "Normal", 0]],
  [[0, 0]],
  [[1], [0]]
]
```

Supply the full commit ID independently from the checkout. The dispatcher
must verify the table belongs to that base. CAT checks the supplied IDs
for equality and does not derive behavior from source or prose.

```sh
base=$(git rev-parse HEAD)
python3 tools/assign.py --base "$base" plan.json
python3 tools/assign.py --base "$base" --original plan.json revised.json
```

After the base and table, give one list per participant in dispatch order.
Each selection is a zero-based table index in brackets. Add a second
element for an explicit proposed answer, including null. Each contract and
typed input must identify a single baseline row. Include affected cases
beyond the new boundary if their price also changes.

Exit 1 identifies disagreements. Here `[[0,0],[1,1]]` connects the feature
author's first selection to the test author's second selection. Route each
side its own selection index and the other participant's number through
the existing task channel. Drop stale notices if the base, roster or plan
digest changes. Keep the plan and digest local. Exit 2 means inconclusive.
Exit 0 distinguishes agreeing overlap from disjoint selections. Neither
proves compatibility outside the selected cases.

Resolve intent with the task owner. For example, if Rush should be free,
the test author can propose `[[1],[0,0]]` for the integrated contract.
Use the pinned original to reject lost coverage or a changed baseline.
Check the returned previous digest against the original receipt. Review
every changed answer. Preserve old behavior checks on the base and run
the agreed expectations on the candidate. Never silently rewrite tests,
hold a submission to improve lead time or waive an integration gate.

### Check a shared limit before any build

If the assignments already reserve quantities from a common pool, supply
the **remaining** capacity at the pinned base and the additional units
each change will consume. For example, three components each request two
connections from five remaining slots.

```json
[
  "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  {"limits": [["connections", 5]]},
  [[0, 2]],
  [[0, 2]],
  [[0, 2]]
]
```

Use the same `assign.py` and `delivery.py` commands as for examples.
Here every pair fits. The whole plan exceeds resource 0 by one unit.
`assign.py` returns `over-budget` (exit 1), the amount over and the
contributing [participant, selection] positions. After agreeing to
reduce the third reservation to one, run with `--original` to detect
a changed limit or lost selection. `within-budget` (exit 0) means only
that the supplied quantities fit. Invalid inputs are inconclusive (exit 2).

Use a distinct resource name per pool and one [resource index, units]
entry per affected pool in each assignment. Amounts are nonnegative
integers in the same units. Keep zero rows when revising a reservation
down to zero. Do not assume a future release of capacity or count
mutually exclusive alternatives as simultaneous claims. Verify the
amounts and ownership separately. CAT cannot infer them from code,
allocate resources, enforce a limit or replace the combined gate.

Each contributor receives one notice per exceeded resource. Its
`members` lists all contributing participant indices, including the
recipient. Its `selections` identifies that recipient's row. Acknowledge
before the **first submission by any contributor**. An unrelated
participant's submission has no effect. All contributors must submit
for a complete audit. A single contributor can also exceed a limit.
Only count an interaction after independent controls and reproduction.
See the [three-author trial](../../docs/swarm-results.md#check-the-group-before-compilation).

### Measure receipt before submission

A successful send does not establish that an author saw the warning.
A Python host with `tools` on its import path can use the following
functions. Keep a separate log for each dispatch.

```python
from delivery import notices, audit

binding = ("run-42", ["feature", "tests"], plan, base)
messages = notices(*binding)
# After recording actual host events for this dispatch
outcomes = audit(*binding, records)
```

Give each dispatch a fresh task ID, even on retry. Supply distinct
opaque participant IDs in assignment order. For each token in
`messages`, send only that token and its associated message to the
participant at `recipient`. For example plans the peer number and selection positions
are zero-based. Each message covers one affected partner and gives
only the recipient's own positions. Keep tokens private. They identify
the dispatch and plan but confer no authority.

Use one trusted host monotonic clock and append records in observation
order. Each row is `[host_ns, event, actor_index, token]`. Record
`send` on dispatch and `ack` only when the authenticated recipient
explicitly returns the token after reading the notice. Record
`submit` with null token for every submission. Retain the earliest
receipt and submission. Log submissions at their source on the same
clock. Late discovery of an earlier submission can invalidate a result.
Do not compare clocks across machines or infer reading from transport
success. An incomplete event stream cannot support a timing claim.

Recheck the current dispatch binding on receipt and at review. A changed
assignment, roster or base invalidates old notices. Keep the original
record for analysis. Start a fresh dispatch when work changes. Missing
submissions yield `incomplete`, missing acknowledgments `unconfirmed`.
A tie is late. For a two-sided warning, both directed results must be
`early` to credit both participants. Count the interaction once. Validate
the underlying failure separately. This helper does no messaging and
cannot authenticate an author or approve a change.

### Measure the check path used by local CI

Use a disposable, trusted checkout with output-free checks. Both binaries can
execute its commands. Build both with the same release settings. With Python
3.11 or newer, run this on each pinned tip:

```sh
python3 bench/swarm/benchmark_check_cli.py /path/to/checkout /path/to/baseline /path/to/candidate --pairs 4
```

The baseline primes a private store. Each timed CLI process gets a separate
copy, with launch and reporting included in the clock. Order alternates.
The comparison stops on different pass decisions, keys, statuses or unknown
observations. Pass check names after the candidate to isolate a reusable
subset. Report that separately from the whole command, including how many
checks had to run. Use `git merge-base --independent` on the recorded tips
and verify distinct trees before combining results across branches.

## Measure synchronous callers

Use four trusted, compatible, order-independent tests in an immutable
bundle. In a JSON file map local caller labels to the exact test names
each requires. Replace these examples with the actual names.

```json
{"one":["a","b"],"two":["b","c"],"three":["c","d"],"four":["d","a"]}
```

From the repository root, run both commands on the same inputs. For C#
substitute `csharp`, the bundle directory and its relative test DLL name.
Use only single-case methods in this driver.

```sh
python3 bench/swarm/callers.py rust /path/to/bundle suite selections.json
python3 bench/swarm/callers.py rust /path/to/bundle suite selections.json --together
```

All requests are ready before dispatch. Both arms have two slots, a limit
of four tests per process and normal in-flight sharing. The first sends a
ready list per caller. The second submits one list immediately. Never delay
a ready request to gather more work. Combining requires permission to share
one observation and one process across the entire selection. Keep independent
checks separate. The worker verifies exact test execution. A missing or
unsuccessful receipt aborts the comparison. Record that failure and investigate
it before comparing times.

Each caller thread waits for its own results. Follow `requests` to `receipts`
to find each physical run. Check the bundle and full inventory across arms
and run an independent audit. Compare `blocked_ns` across callers separately
from `elapsed` and `child_cpu` in seconds. The latter include worker startup
and shutdown. Child CPU excludes the host driver and external services.
Preserve the selection file with the report. It contains local names.
Randomize paired order and disclose skipped or failed trials. See the
[observed variation](../../docs/swarm-results.md#waiting-for-overlapping-test-selections).

## Can another worker use this build?

[The manual workflow](../../.github/workflows/handoff.yml) runs one
language at a time on two GitHub-hosted Ubuntu jobs. Use a fresh dispatch
on reviewed main for each language. A rerun is ineligible. Check both job
conclusions and the two worker labels, since a skipped job proves nothing.

```sh
gh workflow run handoff.yml --ref main -f language=rust
gh workflow run handoff.yml --ref main -f language=csharp
```

A producer compiles a small test bundle and runs one passing test. The
Rust harness uses CAT's source scanner with an intentionally obsolete
expectation. C# uses the same xUnit project as the overlapping filter test.
The second worker must run a different passing test **and** identify the
planted failure. It then removes the executable from a private copy, checks
that the incomplete bundle is rejected and compares the original results
with a fresh local build. The experiment always pays for both builds.

Only the same workflow run can supply the expected manifest digest through
the producer job output. The receiver checks the checkout commit, runtime
versions, runner image, architecture, distinct Linux boot identities and all
bundle paths, modes and bytes. A boot identity distinguishes VMs, not
physical hosts. The two jobs trust the same reviewed source, dependencies
and runner service. This is a controlled transfer test, not permission to
execute third-party artifacts or replace an independent gate. A missing job
output or failed transfer must leave the comparison incomplete.

Compare upload and download steps with the fresh build time. Both C#
builds use `--no-restore` and record NuGet restore separately. Also count
job admission, setup, checking the manifest and executing the selection.
The fresh run follows the transfer, so test hosts and filesystem caches
may already be warm. Report the two languages separately. The JSON lines
measure child and Python process CPU, excluding external services and
artifact transport. For a single-host rehearsal run
`CAT_HANDOFF_LOCAL=1 python3 -m unittest test_handoff` here. Ordinary CI
only checks the rejection cases and does no extra builds for this trial.
