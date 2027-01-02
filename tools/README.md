# Check a proposed landing batch

Run this from a trusted CAT checkout with Git 2.38+ and Python 3.10+ on
Linux or macOS. Supply an independent check and two to eight local refs in
landing order. For example, watch a team’s local branches every 15 seconds.

```sh
python3 tools/integrate.py --repo /path/to/project --base origin/main \
  --head topic-one --head topic-two --head topic-three --watch 15 \
  -- /absolute/path/to/trusted-check
```

**Only use trusted code and refs.** Checkouts isolate files, not user
permissions. A moving ref may introduce new executable code. Run checks in
a disposable environment without credentials. Stop the observer before
changing its configuration or the check itself.

The check runs in a fresh checkout for each snapshot. Print exactly `PASS`
and exit 0 only after verifying that the intended work ran. For a known
failure print `FAIL diagnostic-id` and exit 1. Use a stable, specific code
with ASCII letters, digits, dot, dash or underscore, up to 80 characters.
Other outcomes are inconclusive. Keep output small. The default is two
workers and a 120-second timeout per check. The timeout excludes Git and
does not manage grandchildren. For checks that read Git objects directly
see [object mode](../bench/swarm/README.md#source-checks-without-checkout).

With three heads the first five checks cover main, main with each change
alone and main with all three in order. Even if the branches started at
different revisions, all controls include the same proposed base. The
combined tree is built by successive Git merges in a temporary repository.
No active worktree is changed. Compare the returned tree with the actual
landing tree. Conflict resolutions, generators or rebasing may change it.

For an advisory watcher whose only question is whether the group can
land, add `--stop-on-conflict` before `--` in either `integrate.py` or
`staged.py`. Git first combines the heads in order and checks each against
the base. If a head cannot merge alone, the result is
`inconclusive-controls` (exit 2). If only the ordered combination conflicts,
it is `merge-conflict` (exit 1). Both early reports have empty `cases`,
a list of `conflicting_controls` and a boolean `group_conflict`.
A conflict in a prefix also blocks the order. No test ran and no behavioral
conclusion follows. Repair the conflict and check the revised group.

This option clears remembered passes on a conflict. Audit mode and the
default behavior still run every available check. Leave the option off
when individual results are independently needed or a failing control
should take precedence over a group conflict. Keep required gates separate.

A failed combination needs a second matching failure and passing controls
to count as an interaction. The observer then tries removing each member in
order. It retains a smaller reproducer only when the same diagnostic repeats.
This is one reproducer, not necessarily the smallest or only one. A passing
batch says nothing about whether an earlier subset could have shipped safely.
Run the normal gate on every actual landing.

Before each checkout or object check, the worker resolves the local branch
names again. If any tip moved or disappeared, CAT skips remaining launches
and retries on the next watch interval. This includes repeats and attempts
to narrow a failure. Already running checks can finish. A withdrawn batch
may have empty `cases`. The final ref check still applies. Changes between
samples can escape observation. Full commit IDs stay pinned. CAT does not
fetch remote updates or control queues inside your check command.

## When another change lands first

A branch that passed by itself can break against newer main even after
every other PR has closed. Start with one or more branches and opt in to
following the base.

```sh
python3 tools/integrate.py --repo /path/to/project --base origin/main \
  --head topic --follow-base --watch 15 -- /absolute/path/to/trusted-check
```

CAT keeps watching the supplied refs. It omits a tip only when the base
already contains that commit. A squash can leave the original tip outside
the history. If a branch was deleted or squashed, restart with the surviving
refs after verifying what landed. Missing refs still withdraw the report.

* With two or more pending tips the usual batch checks apply.
* With one diverging tip, CAT checks the common ancestor, main, the topic,
  and their proposed merge. A combined failure must repeat. Multiple best
  common ancestors give an inconclusive result.
* With no pending tip or a single tip already based on main, CAT issues
  `no-interaction-to-check` (exit 2), clears prior controls and starts zero
  checks. Withdraw any previous warning. This gives no evidence of a pass.

`tracked` gives the original pinned revisions in `refs` order. Use `heads`
for case positions. When checking a divergence, `base` is the common
ancestor, `heads` lists main then the topic, and `landing_base` is the
main commit required as first parent by the landing audit. A change to
any original ref invalidates the calculation.

The default is fresh controls. With explicitly enabled control reuse, a
fast-forward to one of two previously checked tips can leave all three
controls unchanged. The combination still runs. A failure forces fresh
controls before CAT attributes an interaction.

## Consuming the stream

Each line replaces the prior observation for this invocation. `refs` lists
the base followed by heads. `cases` lists the base, individual controls,
the whole group, then any attempts to shrink the failing group. The whole
group is at index `len(heads) + 1`. Every evaluated case includes its tree
and check observations. Synthetic commit IDs are temporary.

* For a current `interaction`, route `diagnostic`, the tree and
  `reproducing_heads` to those contributors. Never attribute sole fault.
* Withdraw the old finding on `stale`, `unavailable` or any inconclusive
  result. Discard `previous_result` for current decisions. A missing ref
  can recover when it reappears. If the observer dies, expire its findings.
* Stable refs do not trigger repeated checks. The observer rereads the
  latest local refs after each interval, including after a long check.
  It never fetches, reads dirty files or writes to a remote. Refresh refs
  through the normal workflow. Restart after an infrastructure failure.
* Without `--watch`, exits are 0 for pass, 1 for an interaction or merge
  conflict, 2 for missing or inconclusive evidence. Use only as advice.

To reproduce the higher-order compiler cases, run
`python3 bench/swarm/fixture.py rust three` and
`python3 bench/swarm/fixture.py csharp three`. Each change reserves one
of two available units. All pairs compile, but all three together exceed
the budget. See the [pilot](../docs/swarm.md) for the outcome criteria.

## Audit a landing

Save one current JSON observation from the observer. Supply the immutable
landing commit and the same trusted check, configuration and environment.

```sh
python3 tools/landing.py --repo /path/to/project --report observation.json \
  --landing "$LANDING_SHA" -- /absolute/path/to/trusted-check
```

Set `LANDING_SHA` to the commit that actually landed. The audit compares
its first parent and full Git tree against the proposed base and entire batch.
It excludes a changed base or tree even if a smaller reproducer still fails.
On an exact match it runs the check again on the landed commit, using the
original checkout or object mode.

| Status | Meaning | Exit |
| --- | --- | --- |
| consistent | Fresh pass matches a predicted pass | 0 |
| consistent | Fresh failure matches a predicted failure | 1 |
| disagreement | Different definite result, investigate before trusting predictions | 1 |
| changed | Different base or tree, run the ordinary checks on the new candidate | 2 |
| inconclusive | Missing, stale or unusable evidence | 2 |

This is a retrospective comparison. It cannot authenticate reports, verify
oracle identity, reconstruct toolchain state, prove that a notice arrived on
time or detect defects outside the check. Record changed and inconclusive
counts alongside agreement rates. Keep independent required gates in place.

## Join test requests before admission

A trusted host can launch one advisory worker per immutable bundle, runtime,
working directory, configuration and trust scope. Supply a dedicated folder
with the executable and its dependencies. Use Rust libtest or a VSTest
assembly. The artifact path is relative to that folder.

For C#, use a flat TRX report with a single summary and one execution ID
per test definition. Each result must match its definition, execution ID
and display name. CAT resolves each distinct assembly path once per report.
A second summary, a missing result, an unsupported aggregate or a nonzero
abort count makes the observation inconclusive for everyone sharing it.
Warnings alone are allowed. A passing result with error details or an
all-pass report with a run error cannot supply a shared pass. Named failures
still count as failures when VSTest also reports a run error.
Use a separate reviewed inventory for parameterized tests as described below.

```sh
python3 tools/admit.py rust /tmp/my-bundle test-binary --jobs 2
python3 tools/admit.py csharp /tmp/my-release Tests.dll --jobs 2 --limit 4
```

Keep stdin open and continuously read stdout. Both carry one JSON object per
line. The host must verify that the bundle corresponds to each caller's
requested build. Use the digest from the initial `ready` message only after
that verification. By default submit one exact non-parameterized test name
per unique request ID. For example, replace BUNDLE with the digest.

```json
{"id":"one","bundle":"BUNDLE","test":"tests::price"}
{"id":"two","bundle":"BUNDLE","test":"tests::price"}
{"id":"one","withdraw":true}
```

If a trusted host already has the digest for this build from a previous
worker, it can supply `--expected-bundle HEX` to avoid a full read at startup.
The initial `ready` message then has `"expected_only": true`. It echoes the
requested identity for routing. It says nothing about the files on disk.
The worker hashes the full bundle before running a test and at completion.
A mismatch returns `stale`. Reuse still requires its own fresh check.
This option never transfers a test result between workers.

Keep the same language, artifact path, runtime and configuration. Without
`--cases` the digest identifies the directory contents and modes only.
Never use a digest alone to choose an executable or to grant trust. If the
host needs to compute the digest just to use this option, omit it.

For C# methods with stable data rows, put a [reviewed case
inventory](../README.md#reuse-completed-c-test-groups-on-a-retry) inside
the immutable bundle and start the worker with

```sh
python3 tools/admit.py csharp /tmp/my-release Tests.dll --cases cases.json --limit 4
```

Request each fully qualified method once per consumer. The limit counts
methods. Every selected method must have all its reviewed rows in the
fresh TRX. A missing case, changed ID or mismatched label prevents every
caller in that run from receiving a pass. A worker can select a subset
of methods from the inventory. The standalone checker still requires
exactly the methods listed. The worker binds both relative paths and the
bundle contents to the advertised key.

CAT checks the TRX against the inventory. Verify input coverage separately.
A test can read the original build checkout via a compiled source path
such as C# `CallerFilePath`, even when its DLL runs in a private copy.
Keep tests with external reads out of sharing unless the host can establish
identical, immutable inputs for every consumer. Verify the full gate
independently.

If multiple selections are **already ready**, the host can send one line
before any of those requests takes a free slot. For example, two callers
both require price and the second also needs tax.

```json
{"ready":[{"id":"a1","bundle":"BUNDLE","test":"tests::price"},{"id":"b1","bundle":"BUNDLE","test":"tests::price"},{"id":"b2","bundle":"BUNDLE","test":"tests::tax"}]}
```

With a free worker and `--limit 2` these use one process. The default
limit keeps the two names in separate processes. A ready list accepts
1 to 1024 ordinary requests. An invalid list shape rejects the entire line.
IDs, filters and bundle versions are still checked per request. Track every
ID required by each caller and require all its observed passes. Send
withdrawals separately. Never combine tests that require separate processes
or independent observations. Do not hold requests to fill a list.

When a wrong test name would force everyone to repeat an expensive
selection, add `--screen-names`. The Rust worker lists the trusted libtest
binary once at startup. C# uses the reviewed `--cases` inventory and
checks the assembly digest. Both require startup hashing. Omit
`--expected-bundle`. Discovery can cost more than running small tests.
See the [correction replay](../docs/swarm-results.md#correct-a-selection-before-it-runs).

For example, if the host sends the ready list above and only
`tests::price` is listed, b2 receives `unlisted` and a1 and b1 receive
`not-admitted`. No member of that submission takes a slot. Have the
owner verify the intended name, then resubmit the full corrected list
with new IDs. Never drop the missing test, guess a replacement or use
these messages as passing evidence. Independent callers who need their
own results regardless of a peer's name should send separate lines.
This check only screens membership. The usual validation of ID, syntax
and bundle still applies per request. A listed test can be ignored,
fail, or yield an unexpected result. Require actual execution evidence.

With the default limit, the first request starts immediately if capacity is free.
Another request for a running test joins without taking a slot. Withdrawing releases only that
consumer. Pending work starts in arrival order as slots free up. By default
each process runs one distinct test. For compatible, order-independent tests
only, set `--limit` to combine up to 64 distinct waiting tests in one process.
With a higher limit the worker also takes up to 64 lines already in its
event queue before dispatch. It stops on a completion, a ready list, end
of input or an empty queue. There is no timer to gather a larger group.
A burst of individual lines can still split across processes. Use a ready
list when the host already knows the whole selection.
By default a completed result never serves a future request. Closing input
drains the queue and discards all results.

For deterministic tests with fixed tools, environment and immutable inputs,
`--reuse-passes` lets a late caller observe a previous pass in the same worker.
The ordered distinct pending names must match one complete passing run. The
worker hashes the whole bundle again before answering. Each reused ID carries
`reused: true` and the original run number. Count that physical execution once.
A changed or unreadable bundle disables admission. A failed or inconclusive
run ends completed-pass reuse for this worker. Already running tests still
accept followers. Each ID describes one test, never a combined-change gate.
Use a separate fresh worker without reuse for independent verification.
Never use this option to repeat a flaky test, check an external service or
verify an edit outside the bundle. The digest cannot cover those changes.

Use `queued`, `joined`, `admitted` and `finished` to trace the physical work.
Only per-ID `observed-pass` means the exact names and counts were observed.
A nonzero process gives every attached request `nonzero`. Missing or ambiguous
evidence gives `inconclusive`. A changed bundle gives `stale` and disables
further admissions. A mismatched request digest rejects just that request.
Treat lost output, unknown IDs, duplicate IDs, protocol errors, withdrawal
and any missing verdict as no evidence. The worker's exit code describes
the transport only. Recheck consumer inputs before using any observation.

Use bounded sessions and cap outstanding demand at the host. IDs are retained
for the session. Timeout defaults to 120 seconds per test process and does
not manage grandchildren. Hashing before and after each run covers file
contents, names and modes in the bundle. Symlinks are unsupported. It cannot
detect transient changes, external files, runtime or environment changes.
Run trusted code only in an isolated environment. Keep all normal checks and
compare them independently. A larger batch can mask order-dependent faults.

### Drop a request when its checkout moves

Use `--follow` for expensive advisory checks requested **only while a
checkout stays on the submitted commit**. For example, let two callers
follow separate trusted working copies while checking the same immutable
Rust test binary.

```sh
python3 tools/admit.py rust /tmp/my-bundle test-binary --jobs 1 \
  --follow author /path/to/author --follow reviewer /path/to/reviewer
```

With this option every request, including each member of a ready list,
needs a registered label and the full lowercase commit ID captured by
the host with the request. Replace HEAD_A, HEAD_B and BUNDLE below.
The same fields work for C#.

```json
{"id":"a","checkout":"author","head":"HEAD_A","test":"tests::price","bundle":"BUNDLE"}
{"id":"b","checkout":"reviewer","head":"HEAD_B","test":"tests::price","bundle":"BUNDLE"}
```

Before taking a slot CAT reads HEAD once per selected checkout. A moved
request gets `stale`. An unreadable checkout gets `inconclusive`. CAT
drops names nobody still needs. A running test can finish and serve
the remaining subscribers. CAT checks each checkout again before
returning individual results, including late reuse. A per-run `finished`
event alone never authorizes a consumer to use the result. Submit
a new ID with a newly verified bundle for the replacement revision.

Keep this option off for pinned historical checks or cheap requests.
If the host already observes superseded work, send `withdraw` promptly.
These extra Git calls can cost more than the saved work. See the
[measured tradeoffs](../docs/swarm-results.md#withdraw-only-the-affected-consumer).

Use stable checkout roots and run the host outside any Git environment
overrides. This checks committed HEAD at two boundaries. It cannot detect
uncommitted edits, transient moves, changes after the read or prove that
the build corresponds to a checkout. Keep host-side validation before
submission and use. Keep all required landing checks.

### Account for concurrent verification

For a controlled comparison run the same input and worker count twice.
Use `--independent` for one execution per request, including repeats.
Omit it for normal exact sharing. Keep `--limit 1` on both sides. Use
only interchangeable, independently repeatable requests for this test.
A required independent audit must always have its own execution.

Add `--meter` to both arms to report costs once per physical run. Match
`finished` to `admitted` by run number within one worker session. Include
later `joined` requests when accounting for consumers. Never sum a run's CPU
once per consumer. The additional fields are in seconds.

| Field | Meaning |
| --- | --- |
| `started`, `ended` | Monotonic offsets from session startup around verification, including both bundle checks |
| `child_cpu` | User and system CPU of children reaped by the worker during verification |
| `worker_cpu` | Worker process CPU over that interval, including validation |

Metering uses a separate process for each worker so concurrent child CPU
does not leak into another run's measurements. A missing measurement is
unknown. A stale input can prevent the test process from starting. Only
classify a repeated run as duplicate work when the host establishes input
and execution equivalence and verifies the results. Record submissions
and actual blocked intervals at the caller.

Measure total cost separately around the full command, including pool
startup, coordination and shutdown. Existing build servers and remote
work need their own accounting. Repeat without metering to measure
ordinary latency. Process startup can dominate a short test.

For an opted-in synchronous host, use one `Waits` instance from
[waits.py](waits.py) per trial. Use the same opaque label across all
requests from a participant. For example, with tools on the import path,

```python
from waits import Waits

meter = Waits(["author", "reviewer"])
with meter.working("reviewer"):
    inspect_patch()
with meter.waiting("author"):
    pending.result()
print(meter.report())
```

Wrap only the time the participant cannot proceed. Mark concurrent useful
work with `working` under that participant's label. On one host clock
the report sums the union of waits per person minus that person's working
intervals. It includes timeouts. Finish all callers before reporting.
An unseen participant or unfinished interval prevents a report. The host
must ensure every relevant interval was recorded. A blocked thread by
itself cannot tell whether an agent is progressing elsewhere.
[Compare two admission patterns](../bench/swarm/README.md#measure-synchronous-callers).

## Choose which pairs to check first

When there is no proposed landing group yet, use a small speculative budget
on changes that share files or refer to the same names. Pass trusted, current
heads that actually target the base. Exclude drafts and experimental controls.

```sh
python3 tools/rank.py rust --repo /path/to/project --base origin/main \
  --head topic-one --head topic-two --head topic-three --top 2
```

Use `csharp` for C#. Each pair contains zero-based indices into the returned
`heads`. Feed the corresponding commits and base to the observer, rechecking
ref freshness before acting. Stop speculative work when required checks wait.
Sample outside the top group to estimate missed interactions.

The score adds one per shared changed source path and (2 / frequency) squared
per shared identifier-like word from added or removed lines. Frequency counts
changes containing that word. Ignore words shared by all changes when there
are three or more changes. Ties follow input order. Diff each head against
its fork point with the base. Only .rs or .cs files count. The ranking reads
comments and strings too. It can favor large diffs, overlook short names and
miss indirect dependencies. A score gives no correctness evidence. Always
check a proposed landing group in full, including zero-overlap changes.

Ranking automatically indexes committed Rust and C# changes across linked
worktrees. Each call resolves refs together and walks the history outside
the base once. CAT uses pairwise Git checks when the walk exceeds 4,096
commits or cannot establish a single fork point for a head. A landed head
or ambiguous merge base still stops ranking. See the [full CLI benchmark](../bench/swarm/README.md#end-to-end-ranking-cli).

For an empty index, CAT collects the requested changes in one
`git diff-tree --stdin` call. It checks the head order, file records, patches
and diff attributes before writing the batch in one transaction. The batch
holds the combined diff in memory. Use `--no-index` for unusually large
inputs if memory is limited.

The index remembers changed paths for each language and commit pair, then reuses identifiers
for identical before/after file modes and blob IDs, even on a revised branch.
Scores and screening decisions are always computed for the current group.

Use `--no-index` to read all diffs directly without touching the index. CAT
also falls back to direct diffs if the store is unavailable, a diff driver or
custom diff configuration is present, the requested directory is below the
repository root, or a file change cannot be indexed.
The SQLite files contain paths and identifiers. Keep the store private.
They live under `$CAT_STORE/rank-v1` (default `~/.cache/cat-tool/rank-v1`),
partitioned by the resolved common Git directory. Use an absolute store path
across worktrees. The index grows with observed changes. To reclaim space or
recover a damaged database, discard the rank-v1 directory between runs.
See the [history benchmark](../bench/swarm/README.md#ranking-index).

Screening checks ancestry in its isolated Git repository. It walks up to
4,096 commits outside the base together for all heads. A longer or failed
walk falls back to checking ancestry as each head is needed.

Screening keeps a `git merge-tree --stdin` process in the scratch
repository. It sends only the next required control and waits for its result.
If Git does not support the stream, stops replying for five seconds, emits
an invalid record or exits unsuccessfully, CAT discards the batch and reruns
screening with individual Git commands.

Add `--distinct-trees` to `--screen` when comparing source trees. If one
head merged into the base leaves the base tree unchanged, CAT checks
whether the pair reproduces the other control tree in both merge orders.
Only then does it record the pair in `repeated_controls` and continue to the
next candidate. A conflict or different tree in either order retains the
pair. Even a tree-preserving merge changes ancestry, so CAT creates a
two-parent commit in scratch the first time a control needs a follow-up
merge. It reuses that commit only within this screen. Avoid this option
for checks sensitive to history or commit metadata.

When `--top` covers every possible pair, distinct-tree screening can overlap
the two-order comparisons for different pairs. Up to four workers each own
a Git stream in the same scratch repository. At most eight comparisons can
be outstanding. Results are consumed in rank order and a failed stream
invalidates the whole batch. Smaller budgets stay sequential so screening
can stop without starting work beyond the requested candidates.

Use `--screen` to spend the top K slots on independent pairs whose individual
heads merge cleanly with the base. The scan stops as soon as it fills the
budget or runs out of pairs. It lists encountered ancestor pairs in `stacked`
and individual results by head index in `controls`. A `base-conflict` belongs
to the individual branch and needs separate attention. A `clean` control
only describes Git's merge result. Untested controls are absent. Recheck
the selected pairs using the ordinary observer and an independent oracle.

### Check both merge orders before scheduling a build

```sh
python3 tools/rank.py rust --repo /path/to/project --base origin/main \
  --head topic-one --head topic-two --head topic-three --screen --joint --top 2
```

Use `csharp` for C#. With `--joint`, CAT takes the same ranked shortlist
and merges each pair in both orders onto the pinned base in scratch.
Only pairs producing the same clean tree in both orders stay in
`candidates`. Their `joint_tree` identifies the tree to check. The
`joint_issues` array carries the original ranking fields and both orders,
each with a tree or null and any paths reported by Git. A `conflict`
means at least one order failed to merge. An `order-sensitive` pair
produces two different clean trees. Show those issues to the owners
before requesting speculative builds. Each issue consumes one of the
`--top` slots. CAT does not refill the budget.

Read both arrays. A collision can require reconciling two changes in
one function, even when both branches merge cleanly into main alone.
Recheck live refs and the intended landing order before acting. Keep
independent branch checks and required integration gates. Equal trees
give no assurance that the combination compiles or behaves correctly.

## Check staged work before submission

A host can check two to eight participating worktrees from one trusted local
repository. Each author stages the changes they intend to include. Run the
observer in a separate process outside Git hooks, in proposed landing order.

```sh
python3 tools/staged.py --base origin/main \
  --worktree /path/to/one --worktree /path/to/two \
  -- /absolute/path/to/trusted-check
```

The host needs permission to read and execute all participating changes.
Use only isolated environments and trusted code. The check sees the entire
combined source tree and inherits the host environment. Never mix trust
scopes. A checkout is file isolation only.

Each input is the branch tip plus its staged changes. A participant with
nothing staged contributes its committed tip. Unstaged edits and untracked
files are excluded. Conflicted indexes, redirected Git directories or indexes,
duplicate participant trees and unavailable inputs are inconclusive. Avoid
submodules and custom checkout filters that require external inputs.

The observer applies binary patches to a temporary repository. It changes
neither the participants' indexes nor their refs. The result follows the
batch protocol above. The `sources` array records each parent, whether the
index supplied a patch, and the exact source tree in argument order.
Temporary commit IDs identify cases within one invocation. Match participants
by position and compare trees across runs. A change to the base, any tip or
staged patch during observation withdraws the result on the final read.
This cannot detect a transient change that reverted between reads. Check
freshness again before acting, and run all ordinary gates on what lands.
Exit codes are 0 for a current pass, 1 for interaction or merge conflict and
2 for stale or inconclusive evidence. This tool never commits to the source
repository, submits changes or sends notifications.

## Recheck a moving group

By default the observer runs every check on each changed set of refs. For
an advisory check that depends only on the contents of a Git tree and fixed
external inputs, measure the opportunity for sharing first.

```sh
python3 tools/integrate.py --repo /path/to/project --base origin/main \
  --head first --head second --watch 15 --control-policy audit \
  --control-input /absolute/path/to/check -- /absolute/path/to/check
```

Repeat `--control-input` for every external file that determines the answer,
including the check itself. The observer hashes those files before and after
each round. Keep the runtime, environment, tool versions, permissions and
trust scope fixed. Do not use this for checks that observe history, commit
metadata, mutable services, temporary paths, time or undeclared inputs.
Restart on any change outside the declared files.

* `audit` runs everything and compares eligible controls with their previous
  passes. A changed verdict, timeout or missing evidence disables sharing for
  this invocation. Look for `controls.disagreements` and `controls.disabled`.
* After a clean audit of a deterministic check, `reuse` can carry forward
  passing base and individual checks from the immediately preceding round
  when the base, participant commit, tree, command, mode and timeout match.
  This never persists beyond the process. Reused cases have an empty `runs`
  list and a `reused_round` pointing to the original observation.
* The combination always runs. If it fails, conflicts or gives an uncertain
  answer, all remembered controls run again before any interaction finding.
  These cases record `audited_round`. A changed or unavailable external
  input or stale snapshot clears prior passes. The observer rechecks changed
  input files even if no refs move.

The policies apply only to the committed-ref watcher. They never supply a
required gate receipt. Compare later independent results and revert to
`fresh` if the assumptions do not hold.

## Use an existing CAT build before requesting a local slot

When you already trust a successful CAT CI run and its exact source,
retrieve its binary for a local experiment. This is optional. It needs
the GitHub CLI with read access. Choose the full commit ID independently.
For a main commit, check for its existing build before requesting a slot.

```sh
python3 tools/ci_build.py --commit "$TESTED_COMMIT" --out ./candidate
```

This looks up the single push to main for that exact commit. If it is
still running, the command exits nonzero with a link. Retry after success.
No local build is queued and nothing is downloaded from a pending run.

For a pull request specify the run and use the tested merge commit from the checkout step.
The PR tip alone cannot identify it.

```sh
python3 tools/ci_build.py --run "$RUN_ID" --commit "$TESTED_COMMIT" --out ./candidate
```

The destination must be new. The tool checks the repository, workflow,
run attempt, result, OS, architecture, archive digest, recorded checkout
and binary digest. It writes a non-executable file and a receipt. It never
starts a run, executes the result or cancels another job. Review the receipt
and compiler version, and confirm runtime compatibility before using the
binary. If anything is missing or inconsistent, use the ordinary build.
Older archives without build.json require a fresh build for this workflow.

The receipt records what this workflow reports. Anyone controlling that
workflow or its inputs may affect both files. Only use trusted revisions
and infrastructure. The receipt grants no release approval or test credit.
A local change, another target or a different build configuration requires
its own verification.

## Try a reviewed regression during a draft check

Suppose one contributor edits a price calculation while another adds a
regression for an existing discount. Both have passing tests. When the
second contribution adds just one reviewed test, build it alongside the
first draft's normal tests in an isolated scratch copy. The two authors can
then see the result before the integration queue. The original project and
the gate stay unchanged.

Use `draft.py` for a trusted, immutable libtest executable or VSTest bundle.
The caller prepares the combined build with the ordinary compiler. Check
that the only added input is the reviewed test and that the project uses
the same fixtures, settings and dependencies. Do not use this shortcut for
changes to test setup, module initialization, test discovery or production
logic on the test branch. Use the [batch observer](#check-a-proposed-landing-batch)
for independent attribution. Never run an untrusted contributor's code.

Record the bundle digest at build time. The directory must be self-contained
with regular files and directories. Keep the digest and source identities
together in the calling host. In a trusted CAT checkout run, for example,

```sh
bundle=$(PYTHONPATH=tools python3 -c 'from pathlib import Path; from admit import fingerprint; print(fingerprint(Path("bundle")))')
python3 tools/draft.py rust --root bundle --artifact price_tests \
  --bundle "$bundle" --regular tests::fee --regular tests::refund \
  --peer tests::discount
```

For C# use `csharp`, a test DLL and fully qualified names. Supply every
originally requested test with a separate `--regular`. Use plain, unique
test names. Parameterized tests and adapters with different display names
are outside this pilot. The runner uses a fresh working directory and checks
the entire bundle before and after each execution.

* `observed-pass` means the requested names passed on this augmented build.
* `existing-failure` means an original test failed. Inspect all the results.
* `peer-test-failed-twice` means only the new test failed, including on a
  second invocation by itself. This records a repeated test identity. The
  failure reasons can differ. Check diagnostics before reporting a collision.
* Changed inputs, a missing or duplicate result, an unstable test or an
  unsupported report cannot establish a pass.

The first status exits 0, the two failure statuses exit 1 and uncertain
results exit 2. No result approves either original branch or a landing.
Keep all required individual and combined checks. Count build, fingerprint,
execution and repeat costs when comparing with a normal draft.

## Check a shared assignment before sending it

If the task already has [a versioned example table and assigned cases](../bench/swarm/README.md#compare-assignments-before-work-starts),
run this from the checkout you are assigning. List the participants in
the same order as their assignments. Use a new task ID for each release.

```sh
python3 /path/to/cat/tools/delivery.py --task catalog-42 \
  --participant feature --participant tests plan.json
```

Exit 1 gives one JSON line per recipient and affected partner. Send each
line only to its `to` participant with their brief. The zero-based
`selections` point into that person's own list. Agree on the expected
behavior and keep the assigned inputs. Use the returned token for
[receipt timing](../bench/swarm/README.md#measure-receipt-before-submission).
The command does not send messages. Keep the roster, plan and checkout
fixed through delivery. Rerun on a change. Exit 2 means the input could
not be verified. Exit 0 emits nothing and means no declared disagreement
was found. Continue all ordinary checks in every case.

## Share compilation when the tests differ

Use [build_once.py](build_once.py) when several callers are ready **now**
and need different tests from the same build. The host must establish one
trusted, frozen input snapshot, dependency set, build configuration,
toolchain, environment and platform for all callers. Partition incompatible
requests first. Different source edits, tests tied to an original checkout,
or callers that need their own build side effects require separate builds.
Never hold a ready request just to fill a group.

From a trusted project, use a new private output directory for every batch.
For example, with a standalone Rust test crate and two named tests, set
CAT_TOOLS to this checkout's tools directory and run

```sh
printf '%s\n' '[{"id":"a","tests":["parsing"]},{"id":"b","tests":["sorting"]}]' > ready.json
mkdir build-out
python3 "$CAT_TOOLS/build_once.py" rust build-out suite ready.json --jobs 2 -- \
  rustc --test lib.rs -o build-out/suite
```

For a restored C# test project with ordinary non-parameterized methods,
use the fully qualified method names in the JSON file and run

```sh
python3 "$CAT_TOOLS/build_once.py" csharp fresh-out Example.Tests.dll ready.json --jobs 2 -- \
  dotnet build Example.Tests.csproj --no-restore -o fresh-out
```

The command after `--` runs once. The host controls it and must ensure
it produces current, self-contained outputs. An empty directory alone
cannot establish input compatibility. By default each request gets a verified
private copy and working directory, even for identical selections. Shared external
services and user state remain shared. Use trusted, independent tests only.
No symlinks, special files or writes into the bundle are supported.

Read JSON lines by unique request ID in completion order. Check that every
expected ID arrived. The bundle digest identifies bytes, paths and modes,
not build inputs. Exit 0 requires all selections to return `observed-pass`.
Exit 1 indicates named failures with complete results. Exit 2 means
incomplete evidence, including stale copies, timeouts, unexpected test
identities or build errors. A failed build can produce no rows. Rerun
uncertain requests independently. The default timeout is 120 seconds per
test invocation. Bound the build via the host. Keep independent integration
and release checks. See [measurements and limits](../docs/swarm-results.md#one-build-for-four-callers).

### Join identical advisory tests after one build

When two ready callers explicitly accept one test observation, set the same
`share_group` on their requests. Leave it out for independent checks, flaky
tests, retries, side effects and release gates. The host chooses the group
within one trusted batch. It must establish that these tests are deterministic
and that neither caller needs an independent execution.

```json
[
  {"id":"author","tests":["parsing"],"share_group":"preview"},
  {"id":"helper","tests":["parsing"],"share_group":"preview"},
  {"id":"audit","tests":["parsing"]}
]
```

This runs two tests in separate copies. The first two requests share one
attempt and the audit runs independently. A group name uses 1–96 ASCII
letters, digits, dots, underscores or hyphens. Only identical **ordered**
test lists in the same group join. Overlap, a superset or matching names
in a different batch never qualify. No waiting to fill a group.

The `attempt` field on grouped observations is the first participating
request ID at execution time. It identifies one attempt within this batch,
including inconclusive attempts. It cannot prove that a test started.
Failures go to all participating callers. CAT checks each caller's branch
pins separately before running and again before returning a pass. A stale
caller can drop out while a fixed caller still gets the observation. Count
one observation per attempt, even when several callers receive it.

### Give overlapping requests one joint verdict

Use `joint_group` only when everyone wants the **same verdict on the whole
selection**. The tests must be deterministic, independent of order and safe
in one process. Each caller accepts the same timeout and may have to wait
for a slower peer. Ordinary requests and `share_group` keep their existing
semantics. A request cannot use both fields.

```json
[
  {"id":"author","tests":["parse","format"],"joint_group":"preview"},
  {"id":"peer","tests":["format","render"],"joint_group":"preview"},
  {"id":"combined","tests":["render","roundtrip"],"joint_group":"preview"}
]
```

After admission CAT requests each distinct name once in one private copy.
All three responses retain the requested `tests`, the full `joint_tests`
selection and one `attempt` ID. A failing `roundtrip` blocks all three
callers, including the two that never requested it. Missing or ambiguous
results withhold every pass. The attempt ID alone cannot prove execution.
Count a shared failure or pass once.

Supply the combined-tree checks separately as a fixed request like
`combined` above. CAT cannot infer those checks from the authors' lists.
An expired author can leave before execution, taking any names requested
only by that author. A fixed obligation stays. Each branch pin is checked
again before delivering a pass. Keep release checks independent.

Use a single frozen, self-contained build. A copied binary can read the
wrong checkout through an embedded path such as C# `CallerFilePath` or
Rust `env!("CARGO_MANIFEST_DIR")`. Before admitting a suite, change a
required runtime input in a disposable recipient and compare with a fresh
build. Reject sharing if the transferred run misses a failure or depends on
the producer's tree. Matching digests and passing clean tests alone cannot
establish that the same inputs were read.

### Drop obsolete requests before compilation

A detached merge checkout can stay unchanged long after its author has
pushed a replacement. For a caller interested only in the latest revision,
pass `--follow /path/to/trusted/checkout` before `--` and include the
full branch ref and originally requested branch commit on that request.
For example, replace the sample hash with the author commit used to
prepare this build.

```json
[
  {"id":"author","tests":["parsing"],"ref":"refs/remotes/origin/topic","head":"0123456789abcdef0123456789abcdef01234567"},
  {"id":"reviewer","tests":["sorting"]}
]
```

The host must refresh the local ref from its trusted source before calling
CAT. Use the author commit, not the detached merge commit. CAT does no
network lookups. Invoke at dispatch when a slot is available. If the
command waits in a local build queue, use the dispatch option below.
Recheck the authoritative revision before accepting any result.

A different tip returns `stale`. An unavailable ref returns `inconclusive`.
Neither supplies a pass. If every request drops out, CAT exits 2 without
starting the build. Otherwise the reviewer still gets the snapshot.
CAT checks pinned requests again before their test work and before
reporting a pass. A test failure remains visible. CAT never cancels a
running process or submits a replacement. The host must submit new
inputs separately. Leave historical checks, fixed revisions and
independent gates unpinned. A branch check cannot detect an unrefreshed
ref, a move away and back, edits in place or changes to the merge base.

### Release the build slot before running tests

When a local queue controls compilation, submitting the compiler alone
leaves a gap. A preview can expire after CAT checks the branch and before
the compiler starts. Submitting the entire worker closes that gap but
keeps other builds waiting through the tests.

Pass the host's trusted local queue prefix as a JSON array before the
build delimiter. For example, if your queue runs a command as
`local-slot -- COMMAND ARG...`, use

```sh
python3 "$CAT_TOOLS/build_once.py" rust build-out suite ready.json \
  --follow "$CHECKOUT" --queue '["local-slot","--"]' -- \
  rustc --test lib.rs -o build-out/suite
```

The same option works with the C# build above. The launcher must run
the supplied argument vector once, synchronously, in the same directory
with the same private filesystem and trusted environment. It must return
the command's exit status and release the slot on exit. No shell expansion.
Do not nest another queue or use this for remote execution. For example,
a governed Cargo command can wait indefinitely for a slot its own
launcher already holds. Use this option only where the host permits
tests outside the build slot. Keep the host's
usual resource limits, compiler policy and separate test budget.

CAT snapshots the requests and removes locally obsolete callers before
queueing. The callback checks the output directory and remaining branch
and merge pins again, makes the optional PR lookup there, and builds only
if someone still needs the snapshot. A fixed reviewer keeps the build
alive. The submitting worker holds a private file lock. If it exits while
waiting, the callback refuses to build at dispatch. It checks again after
branch and PR lookups. This requires working local file locks. It does
not remove waiting tickets, interrupt a compiler, or catch an exit after
the final check. The host still owns queue cleanup and timeouts.

A missing completion record or a failed launcher gives no build
evidence. Admission rejections can still be returned when compilation
fails. Read every row and the exit code. Missing rows prove nothing.
Testing starts after the queue returns. Keep source and output
private and stable throughout. The host must keep followed refs fresh
during the wait. Use the direct command when no queue is involved.
See the [queue experiment](../docs/swarm-results.md#when-the-last-caller-leaves-the-queue).

### Skip a build when the PR closes in the queue

A branch can stay at the same commit after its PR merges. For advisory
work needed only while that PR is open, invoke the worker **when a slot
opens**. Supply the GitHub repository and PR number on the command line.
Add the original author commit as `pr_head` only to requests that expire
on closure or a new head. A fixed reviewer can still request the snapshot.

```json
[
  {"id":"preview","tests":["parsing"],"pr_head":"0123456789abcdef0123456789abcdef01234567"},
  {"id":"review","tests":["sorting"]}
]
```

```sh
python3 "$CAT_TOOLS/build_once.py" rust build-out suite ready.json --open-pr owner/repo/42 -- \
  rustc --test lib.rs -o build-out/suite
```

By default one GitHub CLI read serves the entire batch. Use one PR and one author
commit per batch. A closed PR or changed head returns `stale`. An unavailable
or inconsistent response returns `inconclusive`. Both exit 2 even if a
fixed reviewer passes. Read every row for failures. If no caller remains,
the compiler never starts. Without this option CAT makes no GitHub request.

The dispatch check adds a network round trip, including
for mixed batches, with a ten-second timeout. Use it for expensive builds.
It cannot detect later movement in a nested queue or while tests run.
Keep the frozen source, independent gates and final PR and merge-tree
checks. With `--follow`, CAT rechecks the remaining callers' local
branch and merge pins after the network read, even when the PR closed. Never
infer permission to drop a historical check from its association with a PR.

### Avoid queuing an expired preview

For a long queue, add `--screen-pr` alongside `--queue` and `--open-pr`
when callers want the preview to expire as soon as CAT observes closure
or a different head. A reopened PR then needs a new request. The default
remains one read at dispatch.

After local checks, if every remaining request has a `pr_head`, CAT makes
one extra GitHub read before asking for a slot. A confirmed mismatch or
closure returns `stale` for each remaining caller and exits 2 without
invoking the queue. Otherwise CAT submits normally, even if GitHub could
not answer. Dispatch always checks again before building. A fixed request
that still needs the slot avoids the extra read for the entire batch.

Use this only when avoiding a queue entry is worth a second network
request for current work. It cannot remove an existing ticket. A preview
that expires during the wait still needs the dispatch check. The dispatch
check alone already avoids compilation in that case.

### Recheck the merge when a build slot opens

An unchanged author branch can have a different integrated result after
other changes land. If the caller needs only the current merge, add
`base_ref` and `tree` to its branch pin. Use the full Git **tree** ID of
the frozen merge supplied to the build. For example, substitute the
author commit and expected tree in this request.

```json
[
  {
    "id": "integration",
    "tests": ["parsing"],
    "ref": "refs/remotes/origin/topic",
    "head": "0123456789abcdef0123456789abcdef01234567",
    "base_ref": "refs/remotes/origin/main",
    "tree": "abcdef0123456789abcdef0123456789abcdef01"
  }
]
```

Use the same `--follow` checkout and refresh both refs. CAT runs Git's
default two-head merge in a temporary repository borrowing local objects.
It shares each immutable base and author calculation within the batch.
Callers with identical author ref, commit, base ref and expected tree
share one pair of ref reads around that calculation at each admission.
The worker reads again at queue dispatch, before each test group and
separately for each pass it delivers. Different pins never share a ref
decision. These reads cannot prevent movement after the last check.
A base advance that leaves the tree identical keeps the request eligible.
A different tree returns `stale` with the projected ID. A conflict returns
`merge-conflict`. An unavailable calculation or movement during the
calculation returns `inconclusive`. All three require exit 2. The temporary
tree is discarded. The host prepares any replacement batch separately.

Use this only for advisory work defined by tree contents with the same
Git merge semantics. Keep checks tied to a specific commit or merge
history separate. Run outside Git environment overrides. The host must
verify the actual build inputs and refresh both refs again at acceptance.
This check cannot observe changes outside Git, prove the working directory
matches the tree, or replace any independent gate. A caller without pins
still requests the original build even when a peer has moved.

To check the work saved, run the following from the repository root.

```sh
python3 -m unittest discover -s bench/swarm -p test_build_once.py
```

The admission test uses eight requests for one merge and one for a
different base. It allows four Git ref reads in total, then moves the
first base and requires all eight callers to see the change on the next
admission. The queue test changes the base inside a simulated GitHub
lookup and requires zero compiler launches. A separate mixed batch
keeps a fixed reviewer's failing test visible.

## Find repeated C# work before a scoped sweep

Use `scope.py` on one ordered list of VSTest filters against the same
immutable assembly, adapter, environment and exclusions. The whole sweep
must have a single coverage obligation. Keep mandatory passes, independent
observations, retries and different consumers' gates separate.

```sh
python3 tools/scope.py <<'JSON'
[
  "(FullyQualifiedName~ReadTests)&Category!=Integration",
  "(FullyQualifiedName~BulkReadTests|FullyQualifiedName~WriteTests)&Category!=Integration"
]
JSON
```

The first filter already selects every name containing `BulkReadTests`.
The proposed second filter keeps `WriteTests`. Each entry in `covered`
names a removed term, its zero-based chunk and the earlier retained term
that covers it. `proposed` preserves invocation order and never empties a
filter. Only the literal grammar above with ASCII identifiers up to 256
characters is supported. On a nonzero exit keep the entire original plan.

This is an advisory comparison. It cannot prove that a particular test ran.
Before adopting any proposal, run both sweeps in isolation and compare
test IDs, methods, data rows, outcomes and complete run summaries for
every project. Retain the original obligations for each selected class.
A no-match response contributes zero observations. Reject an incomplete
sweep, a hidden failure, a changed bundle or an order-dependent result.
Keep the ordinary gate authoritative.

Run `CAT_SCOPE_DOTNET=1 python3 -m unittest discover -s bench/swarm -p test_scope.py`
with the .NET 10 SDK and NuGet access. Linux CI verifies that a broken
test selected twice remains a failure in the first chunk, a distinct
test runs in the second and the integration exclusion holds.

## Share source analysis across different revisions

Use [source_batch.py](source_batch.py) inside a trusted Python host that
already has several immutable snapshots ready. Separate the work that
depends only on file contents from decisions that need the whole checkout.
For example, the Rust lexer can read the same file once, while each
caller still resolves module paths, reads its own manifest and decides
whether to retain a target.

```python
from source_batch import source_batch

def declarations(path, source, context):
    # An example navigation hint only. Comments and strings can match too.
    return b"\n".join(line for line in source.splitlines() if b"class " in line)

with source_batch(declarations, jobs=2) as submit:
    first = submit("Test.cs", b"partial class Cases {}", b"")
    peer = submit("Test.cs", b"partial class Cases {}", b"")
    changed = submit("Test.cs", b"partial class Other {}", b"")
    assert first() == peer() != changed()
```

Submit all ready inputs before waiting on replies. The host must read
each input from the intended revision. The batch compares the logical
path, exact source bytes and explicit context bytes before submitting
work. A reply waits for the original result, including any exception.
Use a new batch for retries. A parser error or incomplete response must
retain the ordinary check. Never use a source hint as a test verdict.

Keep the analyzer, toolchain and environment fixed for one batch.
The callback must return bytes, read only the supplied inputs and
never wait on the same pool. Keep path resolution and file discovery
outside it. In C#, a partial class can inherit an integration attribute
from another file. Collect declarations separately for each project
and revision, then supply the relevant qualified names in a canonical,
unambiguous encoding as context for any dependent pass. Sharing by
the test file alone would give the wrong answer.

Use small, finite batches. All distinct inputs and results stay in
memory until the batch ends. Bound the total input and output size at
the host. Keep the direct path for a lone request. Measure the cost of
copying results and resolving dependencies along with the saved calls.

Run `python3 -m unittest discover -s bench/swarm -p test_source_batch.py`
with rustc on PATH. CI checks that duplicates leave a worker available
and a same-length Rust edit still fails under the affected edition.
