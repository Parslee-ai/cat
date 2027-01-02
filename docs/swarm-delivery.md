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
