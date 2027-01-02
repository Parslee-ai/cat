# What work can a swarm safely skip?

[Live queue observations and the cost of clean checks](swarm-live.md)

Three authors each reserve two units of a five-unit budget. Every change
passes in isolation. Every pair passes too. Only compiling all three together
exposes the failure. One author reduces their reservation to one unit.
The other two have changed nothing.

[CAT's replay runner](../bench/swarm/README.md) can reuse the unchanged
base and two individual passes within that session. It must still compile
the revised change alone and the exact tree containing all three changes.

| Compiler calls per collision and repair | Fresh checks | Reuse |
| --- | ---: | ---: |
| Base, three single changes, failing group twice, three pairs | 9 | 9 |
| After the repair | 5 | 2 |
| Total | 14 | 11 |

This removes 60% of the repair checks and 21% of all checks in this scenario.
If the base or other changes move, those savings may disappear.

## Reproduce the result

Use a Unix host with recent Git, Python 3, rustc and the .NET 10 SDK.
From the repository root run

```sh
cd bench/swarm
python3 repair.py --pairs 4 > /tmp/swarm-repair.jsonl
```

Each line contains both runs on the same commits, in alternating order.
Each entry in `compiler_calls` records the three reservations read from
the source and the oracle exit code. The benchmark checks this list against
the expected combinations, including the second failure. It separately
checks the scheduler's decisions, the original and repaired Git trees and
the expected diagnostics (Rust E0080 and C# CS0020).

[Linux and macOS CI](https://github.com/Parslee-ai/cat/actions/workflows/test.yml)
run one pair per language and publish the JSON lines as `swarm-repair-*`
artifacts for 30 days. Missing checks, duplicate compiles and incorrect
verdicts fail CI. Elapsed time varies with host load, so it has no pass threshold.

## Local measurements

Four matched pairs per language on one busy Apple Silicon Mac with Python
3.14.7, Git 2.54.0, rustc 1.97.0 and .NET SDK 10.0.302. Times are sums
across all four pairs. [Per-pair observations](swarm-repair.csv) include
both execution orders.

| Language | Elapsed fresh → reuse | Less elapsed | Child CPU fresh → reuse | Less child CPU |
| --- | ---: | ---: | ---: | ---: |
| Rust | 17.44 → 15.46 s | 11.4% | 15.11 → 12.65 s | 16.3% |
| C# | 36.59 → 29.43 s | 19.6% | 35.36 → 28.36 s | 19.8% |

Time covers both rounds, including Git worktrees and verification, excluding
fixture creation. The repair is scripted. These trials measure the cost of
checking the group's work. They exclude the time authors spend finding and
fixing the problem.

## Which savings transfer?

| Situation | Observed effect | Limit |
| --- | --- | --- |
| [Three pairwise comparisons](../bench/swarm/compare.py) repeat the same controls | Sharing reduced compiler calls from 13 to 8. Across six pairs per language elapsed time fell 40.5% in Rust and 32.1% in C#. | Run `python3 compare.py` in the same directory. An existing shared baseline may already capture this gain. |
| [Two checkouts](https://github.com/Parslee-ai/cat/pull/43) request the same test and one has independent work ready | With [named test validation](https://github.com/Parslee-ai/cat/pull/46) on both sides, starting independent work first cut elapsed time 33.7% in Rust and 35.5% in C# across six pairs each. | Both modes ran two tests once each. The gain came from less waiting. |
| [Two compatible requests](https://github.com/Parslee-ai/cat/pull/55) already ask for ABC and BCD | In both languages joining at dispatch reduced test processes from three to one and avoided four bundle scans. | Streaming CAT already ran just four test bodies. Never delay requests to form a group. |

The last two comparisons used private workloads. Only the public fixtures can be
reproduced from this repository. The rows have different denominators and
cannot be added together.

## When callers send separate lines

Two callers requested ABC and BCD on one prebuilt bundle. With two slots
and `--limit 4`, the [admission worker](../tools/README.md#join-test-requests-before-admission)
can now take lines already waiting together before launching a process.
It never sleeps to form a group. This helps hosts that send individual lines.
Hosts already sending one ready list could already achieve one launch.

[Six matched pairs](swarm-stream.csv) per language compared the worker at
`122fdfa` with the new worker on a single Mac. Each trial sent six lines
in one write after startup, alternating which worker ran first. Both workers
executed exactly four test bodies and returned all six named passes per
trial. Launches fell from 18 to 6 per language, avoiding 24 bundle scans.

| Language | Sum of caller waits | Full session elapsed | Full worker CPU |
| --- | ---: | ---: | ---: |
| Rust | 0.334 → 0.168 s | 0.827 → 0.764 s | 0.783 → 0.684 s |
| C# | 30.42 → 15.05 s | 16.11 → 8.44 s | 20.81 → 7.67 s |

Wait runs from the write through the last required reply for each caller.
Full session time includes launch and shutdown. CPU includes the worker
and its reaped children. No per-run metering was enabled in these trials.
These are scripted callers on private test artifacts. Independently arriving
lines may still split. Grouping can spread one failure to every caller.
Use this only for compatible tests. The default remains one name per process.

## When C# methods have data rows

Two callers each needed ten cases across three methods. Seven cases
overlapped. With a [reviewed case list](../tools/README.md#join-test-requests-before-admission)
the worker ran 13 cases in one VSTest process instead of 20 in two.
Every selected row had to match its method, ID, execution and display name.

[Four paired trials](swarm-cases.csv) used the same private assembly on
one busy Mac, reversing order twice. The baseline ran two standalone
`exact.py` commands concurrently with separate inventories. The worker had
two slots and a limit of four methods. It received both selections together
and checked the entire 1.3 GB bundle at startup and around execution.
The standalone commands checked the assembly digest and case identities.
Totals include launch and shutdown.

| Cost | Parallel | Shared | Change |
| --- | ---: | ---: | ---: |
| Elapsed | 125.11 s | 138.38 s | +10.6% |
| CPU | 222.47 s | 127.22 s | -42.8% |

The worker saved CPU. Parallel execution finished sooner overall.
Use the worker when its bundle checks are needed. Keep independent
checks separate and exclude tests with unverified external inputs.

### When both inventories are ready

For compatible callers on one fixed build, [the standalone checker](../README.md#reuse-completed-c-test-groups-on-a-retry)
accepts repeated `--cases` arguments. It requires both callers to agree
on each shared method and runs the union once. It checks the assembly
and exact case list. The host still needs to establish the runtime inputs.

A [separate four-pair comparison](swarm-direct.csv) used a precombined
list against two parallel standalone commands on the same workload.
Total elapsed fell from 136.83 to 117.01 seconds (14.5%, faster in
three pairs). CPU fell from 226.67 to 107.51 seconds (52.6%, lower in
all four). This comparison excludes constructing the combined list.
The [four-pair repeat](swarm-replicate.csv) reversed the order and passed
both original lists to the new command, including the cost of combining
them. Elapsed fell from 82.23 to 78.61 seconds (4.4%, faster in two pairs).
CPU fell from 182.25 to 89.27 seconds (51.0%, lower in all four). Each
combined run verified all 13 distinct cases. The dependable saving here
is seven fewer case executions. Elapsed gains varied with host load.
Compare within each series only.

## When a second request arrives after completion

Two participants need the same four tests from one immutable build. The
second asks after all four first replies. The ordinary worker already
groups each participant's tests. Enabling [session reuse](../tools/README.md)
eliminated the second launch and four test executions in every pair.
All eight requests received named results. The second group references the
first execution after a fresh digest of the entire bundle.

[Six alternating pairs per language](swarm-late.csv) used two available
slots on a busy Apple silicon host. Totals in seconds include every pair.
The first and late columns measure from writing each request group to
receiving its last reply. Elapsed includes worker launch and shutdown.
CPU includes the worker and its children, including revalidation.

| Workload | Late wait, fresh → reuse | Total CPU | Elapsed | Faster elapsed pairs |
| --- | ---: | ---: | ---: | ---: |
| Rust libtest | 0.118 → 0.010 | 0.759 → 0.695 | 1.134 → 0.868 | 3/6 |
| C# VSTest | 6.508 → 0.214 | 13.205 → 7.830 | 13.692 → 7.987 | 6/6 |

The late reply was faster in all twelve pairs. C# used 40.7% less CPU
and finished 41.7% sooner. Rust saved only 8.3% CPU. One slow baseline
drives the Rust elapsed difference. Excluding that last pair makes reuse
2.7% slower overall for Rust. Do not infer a reliable Rust elapsed gain.

To repeat on another build, substitute four distinct, independent exact
names and a self-contained libtest executable or VSTest assembly. The
original private workloads are excluded. Run from the repository root.

```sh
python3 bench/swarm/late.py rust /path/to/bundle suite a b c d
python3 bench/swarm/late.py csharp /path/to/release Tests.dll T.A.One T.A.Two T.B.One T.B.Two
```

The driver checks each ID, test, run number and reuse marker. These
deliberately repeated requests measure the benefit when demand overlaps.
They cannot estimate how often that happens. Keep a fresh independent gate.

## When the host already knows the requested build

An observed timeout and retry repeated a group of 55 C# cases across 54
methods. Both test reports agreed on the IDs, labels and outcomes. A replay
on a later fixed build checked that group against the source and a reviewed
inventory. An identical request followed completion. The test bundle was
about 1 GiB. All measurements start after the build and case review.

[Six rounds](swarm-pin.csv) used every order of the following three modes.
Each mode answered 660 case requests across the six rounds. Each direct
round used two sequential invocations of `tools/exact.py` with the same
reviewed inventory. Each shared round used a new worker, one slot, a
54-method limit and `--reuse-passes`. The pinned worker also received
`--expected-bundle` from an earlier verified run.

| Mode | Cases executed | Elapsed | Child CPU | Second request wait |
| --- | ---: | ---: | ---: | ---: |
| Direct | 660 | 73.04 s | 89.12 s | 36.44 s |
| Shared | 330 | 52.53 s | 60.04 s | 4.09 s |
| Shared with known digest | 330 | 48.39 s | 55.87 s | 4.15 s |

Sharing removed the repeat execution. Supplying the digest removed one
more full read per worker. Compared with ordinary sharing, elapsed fell
7.9% and CPU fell 6.9%, each lower in five rounds. The second request
still required validation. Its wait did not improve with pinning. On a
small Rust libtest bundle, six pairs took 0.562 versus 0.555 seconds in
total and CPU increased by 0.004 seconds. Keep the ordinary startup path
when the host would have to read the bundle just to compute the digest.

To isolate the startup difference on another reviewed build, supply
the previously verified worker digest and two exact method names.

```sh
python3 bench/swarm/late.py csharp /path/to/release Tests.dll T.A.One T.A.Two --cases cases.json --compare-pin "$BUNDLE_DIGEST"
```

Both arms verify inputs before and after execution and before returning a
late pass. When one case ID changed with file size and timestamp preserved,
all 54 methods returned stale under the old digest. The replay measured
only verification, excluding preparation, agent work and independent gates.
Historical agreement alone cannot authorize reuse.

## What would establish higher productivity?

Use the [pilot criteria](swarm.md#goal) separately for Rust and C#. Compare
against the best existing sharing at matched concurrency, machine and
inference budgets. Record waiting time and duplicate CPU, missed interactions,
incorrect reuse and total cost. Count independently accepted outcomes per
hour that survive seven days of follow-up. A faster benchmark alone cannot
establish that rate.

## One build for four callers

Four ready callers can need different test results from the same source.
[Build once and run each selection separately](../tools/README.md#share-compilation-when-the-tests-differ)
removed 12 of 16 builds per language while retaining all 16 test invocations.
No test verdict was shared.

Each pair used two slots on the same busy Mac. Direct callers built in
separate worktrees and ran their own selections as slots opened. The other
arm ran one build through CAT with a fresh store, then verified and tested
four private copies. Shared went first on the initial and restore runs.
Seconds below include command startup and output checks. Response sums
the four times from submission to result. It measures waiting if all
callers are blocked. Agents might do useful work while waiting.

| Input | Direct CPU | Once CPU | Direct elapsed | Once elapsed | Direct response | Once response |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Rust initial | 26.16 | 9.24 | 12.77 | 9.36 | 34.26 | 35.92 |
| Rust edit | 24.26 | 8.08 | 11.09 | 7.09 | 32.75 | 26.64 |
| Rust fault | 28.69 | 10.60 | 13.14 | 9.99 | 38.57 | 37.77 |
| Rust restore | 23.20 | 8.96 | 9.31 | 7.58 | 28.45 | 28.56 |
| C# initial | 25.02 | 9.53 | 7.00 | 4.87 | 20.54 | 17.49 |
| C# edit | 28.99 | 11.31 | 9.54 | 6.18 | 27.19 | 22.09 |
| C# fault | 30.04 | 11.31 | 9.98 | 5.83 | 29.72 | 20.93 |
| C# restore | 30.85 | 12.65 | 11.63 | 7.94 | 34.67 | 28.74 |

Across the four pairs, Rust used 64.0% less CPU and finished 26.5% sooner.
Summed response fell just 3.8% and rose in two pairs. C# used 61.0% less
CPU, finished 34.9% sooner and cut summed response by 20.4%. Neither
language reached a 30% reduction in summed response.

The Rust run compiled a standalone module against 418 prebuilt libraries
(1.93 GB) with line-table debug info. It ran 11 tests split 3/3/3/2.
The C# run used a restored, primed Release analyzer project with build
servers disabled, one MSBuild worker and one test per caller. Each pair
used matching source, dependencies and test names. Both arms found the
same nine Rust failures and one C# failure on the fault round. All other
rounds passed. The first C# attempt returned inconclusive due to a
temporary directory alias. After canonicalizing the path and re-priming,
we repeated that pair. CI covers the alias and rejects incomplete results.

CPU counts user and system time of reaped children. Direct C# also counts
its Python driver. The shared command includes its Python process. Source
staging, restore, preparing the dependency snapshot and deciding which
requests qualify are outside the timer. Private workloads, four pairs and
variable host load limit generalization. This measures advisory feedback
only. A module check cannot see errors elsewhere in the crate.

**When to skip it.** In a separate two-caller Rust prototype, scanning
3.87 GB independently per caller almost doubled elapsed time. Even with
one scan for four callers, that larger input raised summed response
by 25%. Measure the full cost of preparing and reading inputs. If the
host cannot establish an identical build cheaply, keep requests separate.
No evidence here establishes how often live agents have compatible
requests, how much productive time they regain or how many more correct
changes they land. Keep normal integration checks and seven-day review.

## Stop before checking an impossible merge

An advisory watcher can [stop on a Git conflict](../tools/README.md#check-a-proposed-landing-batch).
This helps when the immediate decision is whether an ordered group can land
and separate checks have no other consumer. It cannot detect a semantic
collision in code that merges cleanly.

On January 1, 2027 we screened local remote-tracking heads outside main,
newest first, within a 24-hour commit window. We took up to 32 distinct
tips changing the target language with a known merge base. Of 32 Rust
tips, nine conflicted with main and nine had no remaining tree change.
Of 18 C# tips, one conflicted with main. Among independent pairs of
nonempty changes that applied individually, Git rejected three of 91
Rust combinations and zero of 135 C# combinations in that order.

We replayed every such pair sharing a changed language path, plus each
individually conflicting tip paired with the first eligible partner.
Both arms used two slots, fresh processes, Git object mode and identical
syntax checks of up to four selected files with rustfmt or Roslyn.
We alternated order. Times in seconds sum complete command invocations.

| Selected groups | Pairs | Checks, default → early | Child CPU | Elapsed |
| --- | ---: | ---: | ---: | ---: |
| Rust, mergeable | 13 | 52 → 52 | 38.09 → 38.31 | 26.11 → 26.28 |
| Rust, group conflict | 3 | 9 → 0 | 9.38 → 2.18 | 7.49 → 2.38 |
| Rust, individual conflict | 9 | 18 → 0 | 18.39 → 6.40 | 13.78 → 7.16 |
| C#, mergeable | 3 | 12 → 12 | 4.13 → 4.11 | 3.33 → 3.28 |
| C#, individual conflict | 1 | 2 → 0 | 1.03 → 0.41 | 0.83 → 0.46 |

All 29 top-level decisions agreed. All mergeable groups retained the
same control and combined trees and results. An early stop gives **no
evidence** about the skipped checks. All available controls happened to
pass in the reference runs. If one fails, the default can instead report
inconclusive controls. Keep the default for independent checks and audits.

**Six Rust tips were explicitly marked as disposable test trees.** A
post-run review of commit subjects found that they accounted for all three
group conflicts. Removing every pair containing one leaves zero such
conflicts among 55 Rust pairs. In the remaining selected replay, the only
work saved came from individual conflicts with main. Rust dropped from
32 to 20 checks across 11 groups (20.61 to 15.37 seconds). C# dropped
from 14 to 12 across four groups (4.16 to 3.73 seconds). These are
tracking refs. We did not establish that they were open for landing.

This selected replay overrepresents conflicts. Branches may already be
abandoned. One comparison per pair on a busy host cannot establish live
frequency, compiler savings, blocked time or accepted throughput.
To reproduce the skip, stale, repair and audit checks with local fixtures
run `python3 -m unittest test_batch test_staged` in `bench/swarm`.

## Correct a selection before it runs

In seven days of local Rust verification receipts, three corrected
requests replaced a single unmatched name. Two had the same tree before
and after correction. They repeated four and seven named passes. The
third changed trees, so we counted no avoidable work on that retry.
These were self-reported requests. No historical C# typo rate is known.

[Screen names at admission](../tools/README.md#join-test-requests-before-admission)
when an entire selection must be corrected together. We replayed one
of the five-name Rust requests on a later libtest binary. C# used a
deliberately wrong name among 54 methods covering 55 reviewed cases.
The host submitted the intended selection after the first response in
both modes. It knew the correction and never inferred a replacement.
Both workers required a fresh complete result on the corrected selection.

| Four correction pairs | Default elapsed | Screened elapsed | Default CPU | Screened CPU | Faster pairs |
| --- | ---: | ---: | ---: | ---: | ---: |
| Rust | 23.50 s | 14.15 s | 16.25 s | 10.14 s | 4/4 |
| C# | 60.20 s | 54.00 s | 53.22 s | 46.83 s | 3/4 |

Rust ran 36 individual tests by default and 20 with screening. The
default worker rejected incomplete results even though libtest exited
successfully. C# already rejected an unknown method before starting
VSTest. Both modes ran 220 cases. Earlier rejection saved validation
work and bundle reads on four unusable requests.

Each arm started a fresh worker with one slot, a 64-name limit and full
startup hashing. We alternated which mode ran first in balanced order.
Elapsed includes worker startup, selection, correction, verification
and shutdown. CPU counts reaped children of the driver. Other trials
and builds ran concurrently on this Mac. Timing does not include
deciding how to repair the name or prove a gain in live throughput.

**Leave screening off for routine requests.** On a separate four-pair
comparison with correct names, Rust elapsed rose from 9.55 to 11.30
seconds and C# from 38.70 to 42.04. CPU rose from 9.05 to 9.50 and
44.06 to 46.36 seconds respectively. Screening was slower in four Rust
and three C# pairs. Under just these timings, the fraction of submissions
requiring correction would have to exceed about 16% in Rust or 35% in C#
to save elapsed time. Divide the clean penalty by that penalty plus the
correction saving. This is a sensitivity calculation on two bundles.
Use a local comparison before enabling the option. The sample does not
justify a general rollout.

To reproduce the safety check, run
`python3 -m unittest test_admit.AdmissionTests.test_screen_cli_executes_no_partial_selection`
in `bench/swarm`. It compiles a Rust harness, submits one missing name
alongside a valid test and corrects the selection to include a failing
test. Only the corrected group may run. Neither request may get a pass.

## Check the group before compilation

Three authors reserve two connections each. Every individual change
and every pair fits the five remaining slots. Only the full group breaks
the limit. When the host already knows the reservations, CAT can
[check the total at dispatch](../bench/swarm/README.md#check-a-shared-limit-before-any-build)
and prepare one notice per contributor. In this replay the third author
has an agreed alternative of one connection. Both arms must accept the
exact same tree with all three changes and an unchanged limit.

* **Diagnosis** uses the existing control reuse workflow above. It
  confirms the failure twice, checks each pair and retests the repair.
* **First failure** is a cheaper comparison. It assumes pinned, related
  commits and a known fix. It skips confirmation and attribution and
  uses the same two slots to check just the changed author and final
  combination after the first failure.
* **Compatible** starts with the approved smaller reservation. No warning
  is expected. Each arm must run all five checks.

Early checking always runs five compiler checks on the accepted plan,
covering the base, each individual change and the combined tree. The
compiler receipts record the actual reservations and result independently
of the assignment checker. Each row sums four pairs on one busy Mac,
twice in each order. CPU is reaped child time. Timings include Git and
preparing notices, exclude fixture generation and have no live recipients.

| Language | Comparison | Calls per outcome | Elapsed seconds | Child CPU seconds | Faster pairs |
| --- | --- | ---: | ---: | ---: | ---: |
| Rust | Diagnosis | 11 → 5 | 15.025 → 6.284 | 13.053 → 6.008 | 4/4 |
| Rust | First failure | 7 → 5 | 5.995 → 4.645 | 6.759 → 5.189 | 4/4 |
| Rust | Compatible | 5 → 5 | 5.943 → 6.429 | 5.889 → 6.008 | 1/4 |
| C# | Diagnosis | 11 → 5 | 23.291 → 10.264 | 28.062 → 13.977 | 4/4 |
| C# | First failure | 7 → 5 | 11.799 → 10.247 | 17.560 → 13.713 | 4/4 |
| C# | Compatible | 5 → 5 | 10.115 → 10.254 | 13.839 → 13.789 | 2/4 |

[Individual observations](group-budget.csv) cover the final runs.
Timing varied. An initial four-pair first-failure probe took 11.9% longer
in Rust with warnings. After batching Git object checks and removing
redundant ancestry queries, a second probe was still 4.4% slower despite
winning three pairs. C# was 8.7% and 14.1% faster respectively.
The reliable saving here is **two compiler invocations on a known
conflict** even against the cheaper comparator. Compatible assignments
saved none. Prefer this check when the shared limit is already explicit.
Do not extrapolate the elapsed percentages to live tasks.

Reproduce both comparisons from the repository root with the toolchain
above. The first command qualifies the collision. The second measures a
workflow that assumes the repair is known.

```sh
cd bench/swarm
python3 dispatch_budget.py --pairs 4 > /tmp/group-budget.jsonl
python3 dispatch_budget.py --first-failure --pairs 4 > /tmp/first-failure.jsonl
```

### Hold the repair policy fixed

Run `python3 bench/swarm/dispatch_budget.py --matched --pairs 4` from
the repository root. Both arms use two workers and repair immediately
after the first failed integration. Only one inspects the plan. In the
missed case the last author declares one unit and submits two. The real
compiler must catch the excess even though the plan fits.

| Scenario | Ordinary compiler calls | With plan check | Work eliminated |
| --- | ---: | ---: | --- |
| All changes fit | 5 | 5 | None |
| Plan reveals the excess | 7 | 5 | Original third control and failing integration |
| Plan understates the change | 7 | 7 | None |

The [four-pair pilot](matched-repair.csv) used a separate driver with
the same first-failure policy. On visible conflicts elapsed time fell
24.4% in Rust and 20.5% in C#. Compatible tasks took 14.6% longer in
Rust and 0.4% longer in C#. Never count the two avoided calls again
as reuse. The pilot's CPU includes the driver and children. The repo
command reports child CPU only.

Linux CI repeats one pair per row and language. It checks the exact
compiler receipts, expected failure diagnostic and independently built
final tree. The workflow archives `matched-repair.jsonl`. Timing varies
by host and is descriptive. The mix of cases is artificial.

This exercises one scripted failure pattern per language. It cannot show
how often reservations are known, whether an author acted on a notice,
how long a real repair takes or how many changes survive review.

### Reuse repository metadata even when all changes fit

Each private checkout in a batch uses the same Git object store. CAT now
asks for the storage format alongside the object path once. It still
creates a separate index, working tree and Git directory for every run.
It keeps the checks for moving branches and repeats a combined failure
in a fresh checkout.

On the three-author fixture, counting calls through the replay driver's
Git helper with pinned commits gave the following results in both Rust
and C#. These counts cover one batch before any repair.

| Batch | Git invocations before → after | Compiler invocations before → after |
| --- | ---: | ---: |
| Compatible | 34 → 28 | 5 → 5 |
| Conflict with diagnosis | 50 → 40 | 9 → 9 |

This removes one separate query during setup and one per checkout.
Object-only checks already avoid creating checkouts. The change applies
to both arms of the dispatch comparison and gives no additional credit
to early warnings. The [regression](../bench/swarm/test_batch.py) checks
one shared lookup and private Git metadata for both SHA-1 and SHA-256
repositories. Run it from the repository root with

```sh
cd bench/swarm
python3 -m unittest test_batch.LandingTest.test_format_is_read_once_for_private_checkouts
```

[Paired observations](batch-format.csv) compare the replay driver at
4712120 with this change on one busy Mac. Each pair uses the same pinned
commits, two slots and the compiler oracle from repair.py. Run order
alternates. All case trees, verdicts and compiler receipts matched.
Across four compatible pairs per language, elapsed totals fell 1.9% for
Rust and 9.5% for C#. Across two diagnosis pairs each, CPU time including
the driver and children fell 7.7% for Rust and **rose 5.9% for C#**.
Other tests ran concurrently. Use the invocation counts to assess
eliminated work. These samples cannot establish live throughput.

## Withdraw only the affected consumer

Two people need the same test. The author also needs two other checks and
the reviewer needs one more. When the author changes commits, the reviewer
still needs the shared check. [Following each checkout](../tools/README.md#drop-a-request-when-its-checkout-moves)
lets CAT remove just the author's requests before they take a slot.
In separate trials with a Rust harness and a .NET test assembly, a real
commit changed after four requests queued behind a running test.
The worker withheld the running result from its original caller, dropped
one queued test, kept the shared test and returned both reviewer passes.
The running test was allowed to finish.

### Cost of checking

In the timed comparison the commit either stayed put or changed before the
worker received the ready list. Each arm used one slot, the same prebuilt
bundle and a final host check of both working copies. The control already
joins identical requests. It discards obsolete replies at the host. The
treatment adds Git checks in the worker. Both arms produced identical
usable replies. Neither includes a replacement build. The control does
not receive proactive withdrawals. Use those if the host already observes
changes.

With a moved author, four distinct checks became two. With both heads
current, all four checks ran. A limit of one runs each distinct name in
its own process. A limit of four groups compatible tests in one process,
even after removing two names. Each row totals four alternating pairs
on a busy Mac, including startup, Git and driver plus child CPU.

| Workload | Limit | Author moved | Elapsed seconds before → after | CPU seconds before → after |
| --- | ---: | --- | ---: | ---: |
| Rust short | 1 | No | 0.663 → 1.474 | 0.625 → 1.266 |
| Rust short | 1 | Yes | 0.762 → 1.179 | 0.646 → 1.021 |
| Rust short | 4 | No | 0.571 → 0.858 | 0.527 → 0.787 |
| Rust short | 4 | Yes | 0.565 → 0.800 | 0.536 → 0.727 |
| C# | 1 | No | 19.788 → 19.459 | 18.501 → 18.835 |
| C# | 1 | Yes | 23.375 → 12.182 | 19.097 → 10.501 |
| C# | 4 | No | 6.380 → 6.088 | 5.769 → 5.789 |
| C# | 4 | Yes | 6.525 → 6.809 | 5.807 → 6.024 |
| Rust acceptance | 4 | No | 70.877 → 74.440 | 41.207 → 42.395 |
| Rust acceptance | 4 | Yes | 71.933 → 68.992 | 41.272 → 39.570 |

[All 40 pairs](consumer-head.csv) include the slower runs. The longer Rust
acceptance checks were added after seeing the cost on short tests. With
a moved checkout these longer checks finished faster in four of four
pairs, saving 4.1% overall. Stable checkouts took 5.0% longer overall.
Short Rust tests lost time in every pair. The C# saving with a moved
checkout and separate processes disappeared when tests already shared
a process. Prefer grouping compatible tests first. Consider following
HEAD only when obsolete work is expensive and the host does not already
withdraw it. These timings cannot establish how often that happens or
how long any participant actually waited.

The [worker tests](../bench/swarm/test_admit.py) cover movement before
admission, during execution and on late reuse. Run them with

```sh
cd bench/swarm
python3 -m unittest test_admit.CheckoutTests
```

## Keep shared outputs after an independent check

A checkout fills all five output slots. A second checkout compiles the
oldest input again to audit it. Before [#77](https://github.com/Parslee-ai/cat/pull/77),
the audit could evict the output it just verified. Restoring the five
variants then triggered two extra builds in a controlled macOS replay.

| Physical compiler calls for 11 requests | Before | After |
| --- | ---: | ---: |
| Rust metadata | 8 | 6 |
| C# library | 8 | 6 |

The replay used the first checkout for restoration. The
[CI test](../bench/swarm/test_outputs.py) restores in the second checkout
with its output deleted before every request. It counts compiler launches
outside CAT, compares all five hashes and requires the fresh audit to agree.
A separate invalid input must invoke the compiler and fail without an output.
Both commands map the checkout path explicitly. Results apply to these
deterministic outputs only. The 25% reduction measures compiler calls in
this sequence. Live savings depend on how often the sequence occurs.

Run with rustc and the .NET 10 SDK from the repository root.

```sh
cargo build --locked
CAT_TEST_BINARY="$PWD/target/debug/cat-tool" python3 -m unittest discover -s bench/swarm -p test_outputs.py
```

## When does one fewer compile shorten the whole job?

A handoff benefited more than simultaneous starts. The second checkout
in a handoff spent 45% less time in CAT for Rust (1.522 to 0.836 seconds)
and 47% less for C# (4.458 to 2.377). Including **both** participants and
the required failure and repair, the reductions were 17% and 16%.

These are totals in seconds across four matched pairs per row on one Mac
with rustc 1.97.0 and .NET SDK 10.0.302, using a local rustc build of CAT
1093169. Each cell goes from separate warm stores to one shared warm store.

| Arrival | Language | Sum of participant times | Child CPU through repair | Wall through repair |
| --- | --- | ---: | ---: | ---: |
| Concurrent | Rust | 3.315 → 3.331 | 2.893 → 2.509 | 2.152 → 2.149 |
| Concurrent | C# | 10.051 → 9.361 | 12.315 → 10.298 | 8.537 → 8.289 |
| Handoff | Rust | 3.013 → 2.391 | 2.835 → 2.290 | 3.476 → 2.882 |
| Handoff | C# | 8.913 → 6.932 | 12.121 → 10.026 | 12.323 → 10.354 |

Each participant runs one check at a time. Both see the same edited
library, a separate unchanged library and a different change to a third
library. Sharing eliminated four of sixteen individual compiler calls in
every row. Both arms also paid for eight direct compiler calls per row.
The new caller and signature passed separately, failed together with
E0061 or CS7036, then passed together with the argument supplied. The
fixture supplies the repair immediately. It measures neither author time
nor early detection. The common library is independent of the conflict.

Concurrent results were noisy. An exploratory run before clearing generated
outputs between arms took 2.327 → 2.655 seconds for Rust and 9.329 → 8.969
for C# through repair. Count the removed calls. There is no reliable
concurrent wall time gain here. A duplicate that runs in parallel may cost
CPU without delaying the last finisher. Keep simultaneous arrivals separate
from handoffs in live trials. Neither establishes accepted outcomes per hour.

### Reproduce the paired checks

On a POSIX machine with Python 3.11+, Git, Rust and the .NET 10 SDK, use
a fresh destination outside the repository.

```sh
cargo build --locked --release
results=$(mktemp -d)
python3 bench/swarm/paired_checks.py target/release/cat-tool "$results/reports" > "$results/rows.jsonl"
```

Trial zero keeps the common library warm and requires two distinct compiles
in both arms. Exclude it from the table. Sum trials 1–4 by mode, language
and arm. Arm order alternates. Divide `ms` by 1000 for participant seconds.
`wall` and `cpu` cover both check processes. `total` and `totalcpu` include
assembly, combined failure and repair. CPU counts child processes only.
Use the reports ending in `b.json` for second-checkout times. The Linux CI
smoke run checks identities, physical calls and diagnostics in one concurrent
pair per language. Timing is never a pass condition.

## Identical test requests after sharing the build

[Opt in per consumer](../tools/README.md#join-identical-advisory-tests-after-one-build)
only when one deterministic observation suffices. Four ready callers on
two workers requested two pairs of identical lists. One pair requested
tests A and B, the other C and D. The baseline already shared the build.
Both arms also ran A through D together in a separate process after the
batch. That audit checked every identity and verdict, irrespective of the
order in which VSTest wrote results.

| Four paired rounds, totals | Rust private → grouped | C# private → grouped |
| --- | ---: | ---: |
| Test process launches before audit | 16 → 8 | 16 → 8 |
| Sum of caller response seconds | 2.002 → 1.616 | 76.147 → 51.978 |
| Wall seconds through fresh audit | 0.678 → 0.439 | 36.445 → 22.954 |
| CPU seconds through fresh audit | 0.342 → 0.210 | 69.131 → 37.952 |

One extra control pair per language requested four distinct single tests.
Both arms launched four processes plus the audit. Wall time through audit
rose from 0.149 to 0.195 seconds in Rust and 8.697 to 9.736 in C#.
A single pair cannot distinguish overhead from machine load. Keep
independent callers separate. The Rust response reduction of 19% in
the duplicated workload also fell short of the 30% pilot target.

To repeat, freeze one self-contained bundle, choose four distinct,
non-parameterized tests and submit the above lists to `build_once.py`
with two jobs. Use a fresh copy of the same bundle as the build command
in both arms. Give all four requests the same group in one arm and omit
the field in the other. Alternate the starting arm. Record the time from
batch start to each response, count libtest or VSTest launches directly,
then run the four names against the original bundle using `exact.py`.
Compare input digests, requested names, verdicts and the full audit
before accepting a pair.

The January 1 trial used four CAT Rust unit tests in the C# parser module
and four analyzer allow-list tests from a private prebuilt .NET 10 bundle.
The in-process driver counted subprocess starts and measured parent and
child CPU. This includes copying and hashing bundles. Compilation, agent
work, integration review and landing are outside these timings. Requests
were constructed to overlap. No live duplication rate follows.

## Two C# slices that pass separately and fail together

One author adds a volume discount and checks the price for four units.
Another protects the price for three units. Both pass against the original
code in their own checkouts. When the discount starts at three, the combined
build breaks the second author's guarantee. Moving the threshold to four
keeps both promises.

Run the [regression](../tests/csharp.rs) with the .NET SDK and NuGet access.

```sh
cargo test --locked --test csharp two_green_slices -- --ignored
```

| Stage | Project source files supplied to the compiler | Required outcome |
| --- | ---: | --- |
| Concurrent individual checks | 2 + 2 | Each runs one passing test |
| Ordinary combined build | 12 | The four-unit test passes and the three-unit test fails |
| Ordinary build after repair | 12 | All ten tests pass |

The fixture records MSBuild's Compile items before CoreCompile and compares
the project's own files with the expected lists. It excludes the SDK entry
point and generated sources. The two authors omit 20 of 24 project file
inputs across the first two compilations. Both ordinary gates remain intact.
File counts do not measure compiler time.

### Cost through a combined result

In a separate historical replay, one two-file C# test repair was split into
two concurrent filtered test commands on warm copies of the same parent.
Each participant changed one file. A third ordinary project build always
tested both edits together. The parent already failed one case. The repair
removed that case from one theory and added checks to another test. This
workload measures verification cost only. It supplies no collision credit.

| First arm | Ordinary through combined result | Slices through combined result |
| --- | ---: | ---: |
| Ordinary | 301.91 s | 149.63 s |
| Slices | 217.72 s | 108.61 s |

On one shared Mac with .NET 10.0.302, the slices compiled one and two
of 1,621 test project files. Across the two pairs, time to both individual
results fell from 270.79 to 18.55 seconds. Including the combined build,
elapsed time fell from 519.63 to 258.24 seconds (50.3%). All four combined
test assemblies were byte-identical. The same seven and 24 cases passed
together. The associated portable PDBs matched the intended source edits.

The historical sources are private. The public regression above checks the
mechanism independently. Setup builds, authoring, review and release are
outside these timings. Child CPU accounting was inconsistent. Two repeats
on a busy host cannot establish live throughput or cost per accepted change.

## When the last caller leaves the queue

An author asks for the newest branch tip. A reviewer asks for a specific
revision. The branch moves while both wait. Dropping the entire batch
would suppress the review. Always building the old revision wastes a
build when the author was alone.

A controlled single-slot replay on a shared Mac tested two placements
of the existing worker at `9da43c3`. Each arm had eight requests for
builds per language. Two became obsolete in the queue, two were their
replacements, two stayed current, one retained a fixed reviewer and one
contained a known failure. A separate process held the slot until the
request had a waiting ticket and any intended ref movement was complete.

| Workload | Queue compiler only | Queue entire CAT worker | Test failures preserved |
| --- | ---: | ---: | ---: |
| Focused Rust module | 8 builds | 6 builds | 9 of 9 |
| C# analyzer project | 8 builds | 6 builds | 1 of 1 |

The second placement kept the build slot during testing. Across the two
current-only runs the compiler-only placement freed the slot a total of
3.27 seconds before final replies in Rust and 5.03 seconds in C#. The
whole-worker placement freed it less than one sampling interval before
exit in these runs. These are sampled availability windows. No second
build is assumed to have used them.

[Queued admission](../tools/README.md#release-the-build-slot-before-running-tests)
splits those phases. Repeat the regression checks from `bench/swarm` with
Rust, .NET 10 and NuGet available.

```sh
python3 -m unittest test_build_once -k queue
CAT_SCOPE_DOTNET=1 python3 -m unittest test_scope
```

The test launcher changes the branch before invoking the callback. Both
languages must skip an obsolete-only build, retain the fixed review and
surface a failing test. Rust also checks slot release before execution.
A launcher returning success without a completed build cannot earn a
pass. These checks run on Linux and macOS. The experiment deliberately
creates supersession. It cannot estimate its prevalence or predict live
throughput. Keep fixed gates and independent integration checks.

### A queued job outlives its submitter

A waiting launcher can survive the worker that needed the result. A
second worker then waits behind a build whose result nobody can receive.
The local queue callback now checks an owner lock at dispatch and again
after branch and PR checks. If the submitting worker has exited, the
callback stops before compilation. This leaves running builds alone.

A controlled replay used a real one-slot launcher in an isolated queue
on a shared Mac. A blocker held capacity until two tickets were waiting
and the first CAT worker had exited. Both tickets remained queued. The
surviving worker requested a passing selection in the first comparison
and a known failure in the second. Each comparison used fresh output
directories and warm dependencies. The original worker at `8637f29`
ran first for the pass, second for the failure.

| Two comparisons per language | Abandoned builds | Wait for surviving callback | Through surviving reply |
| --- | ---: | ---: | ---: |
| Focused Rust module | 2 → 0 | 21.61 → 1.00 s | 37.91 → 22.09 s |
| C# analyzer project | 2 → 0 | 13.41 → 0.82 s | 29.11 → 13.13 s |

Times sum the two intervals starting when the blocker released capacity.
The surviving builds all ran. The failing selections reported the same
nine Rust test names and one C# name before and after. The callback
supervisors recorded 48% less child CPU in Rust and 51% less in C#.
That excludes the launcher and subsequent tests. The stable result is
the compiler start count. These forced exits cannot estimate how often
workers disappear or how much time agents spend blocked in production.

The queue tests above simulate a surviving launcher at two points,
before dispatch and during a PR lookup. They also require an expired
preview's rejection to survive a failed build for a fixed reviewer.
Exit 2 still means incomplete evidence.

## When one branch remains

[Follow main after another change lands](../tools/README.md#when-another-change-lands-first).
Five historical interaction cases used targeted source checks developed
after the incidents. With only the last topic and its actual landing parent
as inputs, CAT reproduced all four Rust interactions and the C# interaction
twice each. A fresh check on each exact landing matched the prediction.
The two C# pull requests were never open together. These replays establish
neither general detection rates nor early delivery.

For a controlled compiler comparison, use the two independent source edits
`api` and `other` in [the fixture](../bench/swarm/fixture.py). Run a batch
with both edits, then fast-forward the base to the API edit. On that second
round the fork, new main and topic are the same three controls as before.
For both Rust and C#, fresh and audit policies each ran four compiler checks.
Opt-in reuse ran one, always the combination. Replacing the other edit with
the incompatible caller required all five checks under every policy. Each
combined error repeated and the controls passed. No elapsed speedup is
claimed. In a single trial the passing Rust case took 0.96 seconds fresh
and 1.00 with reuse. The corresponding C# case took 1.40 and 0.88 seconds.

The launch count regression runs in `test_history` with a cheap source
check. The compiler measurements above used the fixture's real compilers
in a separate run. Never reuse a control across different check inputs.

### Skip merge calculations for unchanged control trees

When the comparison base is an ancestor of an individual tip, its control
tree is that tip's tree. CAT resolves those tree IDs together and keeps the
synthetic commit with both parents. It still merges divergent controls and
the combination. Run `python3 -m unittest test_batch` in `bench/swarm` to
verify the two-tip case takes one merge calculation. Both controls and the
combination still run alongside the base check. Two diverging tips still
need all three merge calculations.

In a paired replay of 47 Rust revisions and 11 C# syntax observations,
Git merge calculations fell from 168 to 56. The 217 diagnostic executions
in each arm produced identical verdicts. The Rust sequence took 26.41
seconds before and 24.33 after. C# took 6.41 and 6.27 seconds respectively.
On 29 additional Rust and C# observations, all 101 diagnostic executions
in each arm matched again. Merge calculations fell from 87 to 29 but
elapsed time barely changed (28.79 to 28.62 seconds). These are one-host
source checks. No participant wait or live outcome rate was measured.

## Waiting for overlapping test selections

Four synchronous callers require AB, BC, CD and DA from a warm Rust
classifier or C# analyzer bundle. Both arms use CAT's existing in-flight
sharing and two worker slots. Sending one ready list per caller used three
processes per trial. Sending all eight requests together used one. Both
ran the same four tests once and delivered eight receipts. The work
eliminated was starting extra runners and checking the bundle again.

[Driver and reproduction](../bench/swarm/README.md#measure-synchronous-callers).
Four paired trials per language on one Mac, two in each order. Compare
sums. A fresh four-test audit outside the timed arms agreed in each language.

| Language | Summed caller wait, seconds | Elapsed seconds | Reaped CPU seconds |
| --- | ---: | ---: | ---: |
| Rust | 0.386 → 0.302 | 0.632 → 0.565 | 0.574 → 0.479 |
| C# | 43.127 → 28.769 | 14.972 → 8.175 | 20.411 → 7.623 |

Wait fell 21.7% for Rust and 33.3% for C#. An earlier four-pair pilot
with the same selections saw 45.8% and 38.9%. With only two callers
requiring ABC and BCD, wait fell 14.8% for Rust and rose 0.05% for C#.
Host load varied. Rust did not consistently reach 30%. One initial C#
setup failed because VSTest could not open its local socket. No failed
selection earned credit. These are controlled waits with no other work
available to the callers. No live agent idle time, duplicate test CPU
savings or increase in accepted outcomes per hour follows.

## Select on the integrated source

Six local change scopes on a single landed C# tree selected 4,027 distinct
filter terms between them. Selecting all changed paths together added 23
terms. The local selector defers a large set of indirect callers. Once
one change brought most of those tests into direct scope, the remaining
indirect checks fit the limit. Counting terms cannot establish test
execution. This observation is from a private repository.

For both languages the regression in [test_draft.py](../bench/swarm/test_draft.py)
or [test_scope.py](../bench/swarm/test_scope.py) starts with two passing
requests. A separate combined selection overlaps one request and adds
a failing test. The exact checker must report that failure. A host can
use this to share execution after choosing the integrated tests.

[Local measurements](swarm-integrated.csv) used four passing single-case
tests A through D on a fixed binary per language. The parallel arm ran
ABC and BCD concurrently on two slots. The manual arm ran ABCD. The
integrated arm supplied ABC plus a pinned BCD plan to one invocation
of exact.py. Each ran all four required names. Exclude warmup block zero,
then sum the six blocks covering all arm orders once.

| Language and total seconds | Parallel | Manual | Integrated |
| --- | ---: | ---: | ---: |
| Rust elapsed | 0.329 | 0.309 | 0.319 |
| Rust child CPU | 0.599 | 0.289 | 0.299 |
| C# elapsed | 3.997 | 3.762 | 3.690 |
| C# child CPU | 8.132 | 3.974 | 3.879 |

Eliminating the second command saved roughly half the child CPU in
this sample. Startup contributes to that figure. A host already issuing
one complete command has no additional execution to eliminate. These
short trials exclude selector and build time and independent review.
They do not establish an improvement in live throughput.
