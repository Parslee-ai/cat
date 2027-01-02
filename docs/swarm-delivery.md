# What faster checks can change for a swarm

January 2, 2027. Keep the independent integration gates. Two local
optimizations remove work in controlled conditions. Neither has a live
throughput result. The most useful finding for the swarm is that other
authors can add relevant tests **while a gate is running**.

## What the author could have tested

For 28 C# landings, replay the same selector twice. Compare the submitted
head against its fork point and the landing against its first parent.
Expand selected files into all the class names the runner uses. In three
cases the second list grew. Each additional class had a new source file
on main, absent from the author's head. Verify that the file's blob is
unchanged from the first parent to the landing and the deployed revision.

| When the file reached main | Additional classes |
| --- | ---: |
| Before the last local gate began | 9 |
| During that gate | 3 |
| After that gate, before landing | 1 |

Compare first-parent introduction times with the last local gate's
start and end, retaining earlier failed attempts. Timing on main does
not establish when an author fetched it. A refresh at admission alone
would still miss four files. Recompute the affected scope on the actual
combination. Do not restart an entire queued gate just because main moved.

The three successful containing builds had 12 published test runs.
Join each run back to its build and match TRX definitions to results.
All 13 classes appeared among 103 passing rows. One build used the exact
landing and two used descendants. That difference matters even with
identical test files. The evidence supports keeping integrated coverage.
It does not establish that the head would have passed those tests or
that all required cases ran.

One definition had nine passing rows with different execution IDs and
display names. Only one execution ID matched the definition. A class
count or a dictionary keyed by test ID would hide the ambiguity. Keep
the [exact result check](../tools/exact.py) and refuse reuse without
an independently verified, complete case inventory. Count no extra
accepted tasks for parameter rows.

## How much elapsed time was exposed?

These are deliberately optimistic **direct effects** at fixed other
costs. The denominators sum overlapping lifetimes. They cannot measure
swarm throughput or bound effects on other jobs in the queue.

| Sample | Interval removed for the calculation | Seconds removed / summed seconds | Rate change at fixed volume |
| --- | --- | ---: | ---: |
| 86 Rust PRs, open to merge | Entire observed overlap for 3 qualifying PRs | 21,784 / 1,414,078 | 1.56% |
| 28 C# changes, first local gate to successful containing build | All measured time beyond the compiler build in the affected Release step | 9,554 / 229,466 | 4.34% |

Use elapsed divided by elapsed minus removed time, then subtract one.
Include zeroes for unaffected changes. Missing evidence receives zero
credit. The [original observation](swarm-live.md) explains the selection
limits. These samples omit earlier author time and independent acceptance.
Do not add their percentages or apply them to a different workload.

### Rust

A test helper depended on the library being tested. The library-only
command compiled the ordinary library before the unit test harness.
Of 163 local receipts, 51 selected that target and 14 selected only that
target. Three of the 14 matched a final PR head before merge. For the
table, intersect the matching checkout-to-receipt interval with time
after the first successful hosted check set, ending at the receipt.
This even removes queueing and necessary test work, more than a dependency
change could save directly.

In a separate diagnostic, join the harness fingerprint to the helper and
then to the ordinary library in the same target directory. Match the build
interval to a unique checkout, both parents, tree and focused receipt.
Two unit-only cases spent 1,181 and 1,029 seconds building the ordinary
library. Within four seconds of each receipt a checkout changed recorded
library source inputs. The only retained direct consumer was the helper.
Overwritten records can hide other consumers.

A private prototype moved server constructors into integration targets
while keeping the shared isolation lock. Compare Cargo unit graphs on
the same sources and toolchain. The library-only command went from 915
to 914 units. Across all affected packages the same 40 roots and 1,102
units remained. A later CLI build can still require that library. Track
it through the next input change and charge any deferred compilation.
Graph checks and partial type checks do not qualify this for rollout.

### C#

Match Release arms by head, tree and log, including uniquely linked
earlier failures. Require the same build script, search script and search
patterns. Subtract the single successful MSBuild elapsed record from the
matching arm duration. Of 33 attempts, 29 had matching evidence across
27 changes. Three were incomplete and one lacked the arm. The residual
includes overhead unrelated to searching.

In a separate single ordered replay on a real source snapshot with a
fixture build log, filtering impossible files before applying the same
regular expressions took 54 seconds versus 191 seconds. Child CPU fell
from 185 to 51 seconds. Compare actual paths, line numbers and contents,
not just totals. All 108 C# candidate lines and 148 candidate script files
matched. The instrumented baseline had one extra excluded file. Cache
warmth and load were uncontrolled. Preserve the full rebuild, untracked
file coverage, analyzer checks and original search on policy drift or
tool failure. A fixture log supplies no production validation.

## Decision

Keep both changes experimental. Prioritize work that changes the service
available to other waiting tasks. Record actual admissions, subsequent
consumers, failed attempts and waiting intervals. A pass on a joint tree
cannot replace an independently required branch check. Use the
[seven-day outcome rule](swarm-live.md#decision-and-next-measurement)
before claiming any gain. All source and execution identifiers stay private.

## What reached main on January 2

The dependency and search changes above both landed. These observations
describe delivery. No live throughput comparison has been scored.

| Workflow | What ran | What to check on later tasks |
| --- | --- | --- |
| Rust core unit tests | The ordinary library disappeared from the unit-only build graph. The integration target still built it. | Follow the entire task through the next checkout. Another command may need the same library. |
| C# Release build | Both file filters and both original expression checks ran. All 374 checker assertions passed. | Look for a fallback to the full search. Check the reported locations, including untracked files. |
| Rust documentation checks | Seven checks ran against a fresh store and then reused their passes on the actual landing. | Invalidate on a new, changed or removed nested HTML example. Audit a clean rerun before counting reuse. |

### Check the dependency change

Compare the landing to its first parent in separate clean directories.
Use the same Cargo version, target, features and locked dependencies.
For each revision, get Cargo unit graphs for the core library tests, a
server integration test and all targets of the five affected packages.
Normalize only the two checkout paths. Replace dependency indexes with
the full unit identities they name. Compare multisets of roots, units
and edges, including target, profile, mode and feature selections.

| Cargo selection | Parent units | Landed units | Roots in each |
| --- | ---: | ---: | ---: |
| Library tests | 915 | 914 | 1 |
| Integration test target | 915 | 915 | 1 |
| All affected targets | 1,102 | 1,102 | 40 |

The only lost incoming edges from surviving units were from test helpers
to the ordinary server library. On the proposed merge, six named tests
executed on a paired Mac. Two covered dependency rules, two covered
isolation, one exercised core and one exercised an integration target.
The final base moved. The graph comparison above used the actual landing.

One remote pair finished in 65 seconds. A background cleanup in the same
process group reported completion about 716 seconds after the remote
result. It had started 1.3 seconds after the previous cleanup report.
The verifier waited for the process group. Separate this delay from
compilation and retain disk safeguards. No time saving is assigned to it.

### Check the search change

Use one Release arm per row. Match the arm log to its gate, require the
final check verdict, and subtract the compiler's elapsed time from the
arm's duration. The remainder includes work outside the search.

| Local gate | Release seconds | MSBuild seconds | Remaining seconds |
| --- | ---: | ---: | ---: |
| Earlier task | 408.20 | 153.66 | 254.54 |
| Delivery branch | 160.30 | 110.05 | 50.25 |

The API C# sources and search pattern file were unchanged. Both reported
81 C# lines and 505 script lines across 102 files. The script search
covered 15,189 files and then 15,201. Counts alone cannot establish
equivalence. These runs had different loads and different work. Neither
the difference nor its ratio estimates a causal effect.

### Decide whether to run a comparison

For each optimization inspect the first 12 completed local workflow
attempts after landing or stop at seven days, whichever comes first.
Exclude the delivery work. Keep failed attempts, retries, unaffected
tasks and stale checkouts. Count repeated receipts only once. In Rust
inspect focused verification requests. In C# include API gates that stop
early. Resolve missing scope before interpreting the sample. Check
documentation reuse separately over the first 12 invocations of the
affected checks. If there is no qualifying use, retire the adoption
hypothesis or repair missing observation before expanding.

Do not assign neighboring jobs independently on a shared queue. Six to
nine Rust tickets spanned each of four sampled hour boundaries. In a
separate week, 33 of 59 gates with observed API work overlapped another
such gate on a different tree. For that count, intersect gate intervals
from log start to completion and count each gate with a peer once.
Overlapping gates need not run their API checks simultaneously.

Match independent pools or schedule whole batches in a preassigned order.
Charge each batch for work left in the queue at the end. Keep the existing
[authoring optimization](proof.md#the-hook-on-current-code-2-january-2027)
in both arms. Follow the [delivery outcome rule](swarm-live.md#decision-and-next-measurement).
