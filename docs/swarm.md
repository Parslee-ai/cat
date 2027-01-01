# When every change passes and the combination fails

[Measured Rust and C# swarm savings and how to reproduce them](swarm-results.md)

**90-day pilot for Rust and C#.** The [pilot tools](../bench/swarm/README.md)
now include shared admission, combined checks and seven-day follow-up.
The [individual measurements](proof.md) cannot establish a swarm speedup.
Keep these experiments opt-in until the group passes the criteria below.

The first two live Rust exercises exposed a timing limit. Both authors
passed alone and failed together. In both runs the second author joined
after the first submitted. Even an instantaneous check of both drafts
would have missed the deadline. When assignments already identify expected
behavior, [compare those examples at dispatch](../bench/swarm/README.md#compare-assignments-before-work-starts).
Keep measuring actual delivery and the cost to prepare the examples.

Imagine one contributor adding a notification and another adding a test that
every notification has a destination. Each change passes on its own. The files
do not overlap. Together they fail. Meanwhile both contributors wait for
separate builds of the same dependencies.

Both did the right thing. The group paid twice to answer the wrong question.

## Goal

Increase the number of independently accepted changes that stay correct per
wall-clock hour as more participants work together, within the same machine
and inference budgets. Keep ordinary Cargo and .NET workflows usable without
a particular agent or service.

Run two experiments separately, then together. The targets below are choices
for the pilot. Record them and the comparison workloads before seeing results.

| Question | Pilot target, separately in each language |
| --- | --- |
| Can equivalent requests share work before they compete for capacity? | Cut both blocked participant-minutes and duplicate verification CPU by at least 30% at matched work volume. |
| Can the group find interactions while the authors can still act? | Detect at least half the reproducible integration failures before the first submission of the affected change, using only information then available. |
| Is the result trustworthy? | Zero wrong audited reuses or hidden seeded failures. Keep all required checks, independent verification and release policy. |
| Does the group finish more useful work? | Improve correct outcomes per hour at higher concurrency without higher total cost per correct outcome or more escaped regressions. |

An earlier warning and a faster command are intermediate results. Claim greater
scale only if adding participants continues to help beyond the baseline's
saturation point. Report improvements at fixed concurrency separately.

## What to build first

### 1. Join equivalent requests before admission

Today CAT fingerprints declared inputs, locks by key and can restore declared
outputs across local worktrees. If the caller already holds a scarce build
slot, waiting for another caller still uses capacity. Measure that boundary.

Start by recording what would join, with ordinary execution unchanged.
Distinguish a participant's request, an attempt to place it, a physical run
and the evidence returned. Ten placement attempts can describe one request.
Two requests for the same command can require different runs.

| Record | Minimum fields |
| --- | --- |
| Demand | Stable request ID, consumer, snapshot, requested operation and exact test selection, creation and withdrawal times |
| Computation | Input digest, toolchain, platform, configuration, working directory semantics, declared outputs, isolation limits and trust scope |
| Attempt | Request ID, run ID, worker, placement outcome, queue/start/end times, CPU and peak memory |
| Evidence | Run ID, actual inputs, executed tests and counts, status, evidence class, limitations and decision for each consumer |

Keep identifiers local to the authorized scope. Do not collect raw environment
values, command output or private paths in exported summaries.

For eligible work, the first requester obtains the claim and asks for capacity.
Followers subscribe without holding a slot. A departing consumer withdraws only
its interest. If a worker disappears, reconcile its execution before retrying.
Recheck inputs at completion and before delivery. A changed input detaches that
consumer. An unknown input requires a real run. Bound waits and preserve an
ordinary uncached path.

Share compilation independently of execution. Two filters may use the same
executable while requiring distinct tests. Never infer that a broader run
satisfied a narrower request without evidence that the required tests actually
ran under compatible conditions. Preserve failures and incomplete runs as
observations. Never replay them as passes.

* **Rust.** Measure duplicate test-harness builds where existing compiler caches
  stop helping. Observe Cargo test builds with `--no-run` and JSON artifact
  messages. Compare features, target, profile, compiler, build script outputs,
  native libraries and runtime fixtures. First try two filters on an identical
  harness in isolated worktrees. Keep normal Cargo execution as the reference.
* **C#.** Separate MSBuild from test execution. Compare the normal command
  against one compatible build followed by isolated `dotnet test --no-build`
  runs. Include target framework, SDK, generated files, project references,
  runtime configuration, adapters and files read outside the project. Verify
  each requested shard and its test counts. A successful process can run zero
  tests.

Stop if equivalent work is rare after accounting for existing caches, or the
cost of proving equivalence exceeds its value. Do not solve this by sharing a
mutable build directory.

### 2. Check interactions while work is active

Use a frozen base M, two changes A and B, and one independent check. Record
M, M+A, M+B and M+A+B with their exact trees, configuration and observed
outcomes. Attribute a pair interaction only when the base and both individual
changes pass and the combination reproducibly fails. Report textual conflicts,
broken bases, missing tests, flaky checks and inconclusive runs separately.

Start with historical branches and queued changes. Next take read-only
snapshots of opted-in active work, including uncommitted inputs where permitted.
Build combinations in isolated scratch space. Never move a participant's
branch, edit their checkout or run untrusted code with the verifier's authority.

1. Rank candidates using changed paths, exported symbols, references,
   historical test dependencies and observed outside inputs. Compare against
   a path-only baseline. Include changes with no common file.
2. For Rust, try a changed trait and a new implementation in separate crates.
   For C#, try a changed constructor and a new caller, then the notification
   example above. Use compiler or Roslyn facts to choose a cheap check.
3. Run focused checks on the combination. For a real landing batch, retain
   the complete required gate. Include a three-change fixture where every pair
   passes and only the complete batch fails.
4. Send affected participants one finding with the snapshots, failing check,
   individual results and reproduction. Withdraw it when superseded. If
   independent checks are missing, report uncertainty instead of blame.
5. On each new snapshot, invalidate only dependent results where evidence
   permits. Collapse pending work onto the latest relevant snapshot. Retain
   old results as history. Reconfirm the exact landing candidate at the gate.

Bound speculative CPU and queue time. At 100 participants there are 4,950
pairs before considering larger subsets. Test likely interactions and actual
batches, sample low-ranked pairs to measure misses, and defer speculation
when required work waits. A ranking can prioritize work. It cannot waive it.

## Division of responsibility

CAT identifies equivalent computations, describes dependencies and evidence,
and evaluates supplied snapshots. A host such as CAR knows which consumers
are waiting, admits and places work, delivers findings and records integration
outcomes. Repository owners establish the release rules. A standalone caller
can supply snapshots and use local execution without a host.

Keep evidence strength, current applicability and permission separate. A
supported result with observed inputs stays supported after repeated agreement.
A compiler claim about a function cannot establish every runtime file a test
reads. A change to policy can require rerunning an otherwise valid result.

## Delivery sequence

Day 1 starts when the pilot has an owner for each row and approved local data
collection. Dates are checkpoints. A failed experiment can change the order.

| Days | Accountable role | Deliverable and decision |
| --- | --- | --- |
| 1–14 | Evaluation lead | Freeze matched workloads and held-out incidents. Publish baseline counts, gaps, spend and avoidable cost by language. Advance only losses worth addressing. |
| 15–30 | CAT maintainer and Rust adapter owner | Measure joins before admission, replay Rust harness builds and combined branches. Demonstrate that changed inputs never join. |
| 31–45 | C# adapter owner | Repeat with compatible builds and shard evidence. Replay cross-file and cross-project failures. Compare with existing selection rules. |
| 46–60 | Host integration owner | Connect invalidation and targeted notices. Compare existing placement with scheduling by blocked participants, warm state, cost and age. Bound starvation. |
| 61–75 | Fleet and repository owners | On two authorized machines, verify actual execution, transfer, isolation, cancellation and recovery. Test proposed batches including higher-order failures. |
| 76–90 | Independent evaluator | Run matched live trials, follow outcomes for seven days, and publish keep, revise or retire decisions per capability and language. Wait for the outcome window before claiming success. |

## Evaluation protocol

* Compare the current optimized workflow, sharing alone, interaction checks
  alone and both. Preserve existing caches, admission and merge checks in the
  control. Compare simpler changed-package or project selection too.
* Use the same task families, models, budgets and machines. Randomize paired
  run order. Separate cold and warm starts. Start at 1, 2, 4 and 8 participants.
  Add 16 and 32 where capacity allows. Measure noise before choosing repeat
  counts, freeze those counts, and report paired differences and uncertainty.
* Count one accepted task once, however many PRs it takes. Use protected
  checks and follow reverts, repairs and escaped defects for seven days.
  Report human intervention, inference, CPU, queue time and p95 latency.
* Sum the union of genuinely blocked intervals **per participant**. Exclude
  time spent advancing other work. Count duplicate CPU only for redundant
  physical work with demonstrated equivalence. Include hashing, transfer,
  speculative checks and retries in overall cost. Report zero denominators
  as unavailable.
* Freeze the incident set before ranking. Keep a chronological holdout.
  Report all exclusions, cases with missing timestamps, late detections,
  false alerts per task and time to awareness. Where a partner appears only
  after submission, measure pre-merge detection separately. Historical replay
  without an observable active snapshot cannot prove early live delivery.
* In shadow mode, run every check. Compare actual outcomes and restored
  artifacts. Plant missing inputs, clock dependence, changed toolchains,
  concurrent edits, worker loss, empty shards and wrong configurations.
  A contradiction disables reuse for the affected class and triggers review
  of prior evidence. Resume only after correction and a fresh shadow trial.
* Turn confirmed recurring failures into proposed regression tests with an
  owner, counterexample and review date. Measure false alarms, upkeep and
  recurrence on new tasks. Retire rules that cost more than they prevent.

The motivating comparison is Blood's [incremental tooling](https://github.com/anomalyco/blood)
and the separate proposals for [sharing concurrent builds](https://github.com/anomalyco/blood/issues/6514)
and [portable results](https://github.com/anomalyco/blood/issues/6522).
Its [benchmarks](https://github.com/anomalyco/blood-benchmarks) measure specific
operations. This pilot asks whether a group benefits on existing code.

## Independent review of shared results

A second agent evaluated the macOS ARM64 artifact from
[main at aaa0a46](https://github.com/Parslee-ai/cat/actions/runs/53119189167)
for possible use in place of an older CAT build. The reviewer chose ten
Rust checks and three C# slice checks. The producer submitted both sets
of requests to the worker in a replay. Five Rust checks and all three
slice checks matched earlier complete groups. Five additional Rust checks
ran fresh. That required 13 physical test executions for 21 requests,
excluding the unchanged independent gate.

The reviewer verified the binary hash, matched each result to its
original run and checked the separate clean Cargo and .NET gates on
macOS and Linux. Both selections were accepted for that artifact.
The slice checks use a Rust harness to drive real .NET builds and tests.
One Rust check was added to the review bundle after that build. It edits
a passing input to fail without changing its length or modification time.
It now runs as `equal_size_preserved_mtime_cannot_hide_a_failure` in
`tests/run.rs`.

This was a prepared review. The producer knew the requested groups before
submitting them. It demonstrates that another participant can audit and
accept the evidence. It does not measure natural overlap, agent wait,
installation or throughput. Count the artifact decision once, even when
several selection receipts support it.
