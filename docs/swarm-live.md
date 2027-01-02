# Which work can the swarm actually remove?

As of January 2, 2027, neither language has a measured live throughput
gain. Keep [the controlled results](swarm-results.md) separate. This
field report records decisions from one shared host. A ticket represents
a request for a slot. Its wait can overlap other work and does not measure
how long an author was blocked.

## Preserving fixed Rust checks when a branch moves

During the week ending January 2 at 07:00 UTC, 163 local verification
records included 88 tied to a unique final merged head. Of those, 16
finished after merge and none of the 16 tested the exact landed tree.
There was no earlier final-head pass in this sample for those PRs. This
does not rule out other machines, external evidence or separate review
obligations. PR closure alone is unsafe as a cancellation signal.

Of 55 records without a unique final-head match, 48 referred to earlier
commits in the commit lists of 22 PRs. In 12 cases a later commit already
had a hosted PR check running or the PR had merged before the local
receipt. For six we also saw the original ticket still waiting after the
new check started. These six came from a narrower sample of traced
single-package library tests. They are not a random sample.

| Requested revision on those six tickets | Tickets | Decision |
| --- | ---: | --- |
| Explicit commit | 4 | Preserve all four, including two failures |
| Named branch, missing local history | 1 | Unknown |
| Named branch, confirmed local movement | 1 | Require the owner to opt into following the tip |

In replay, CAT's existing [branch check](../tools/build_once.py)
identified movement on all five reconstructable inputs when asked to
follow a branch. A fixed request survived every comparison. The four
commit requests illustrate why defaulting to branch tracking would be
wrong. Even a branch name can designate a one-time snapshot. **No
withdrawal was authorized by these observations.** Keep the existing
opt-in mechanism. Do not introduce automatic cancellation.

A separate live pilot waited 4,941 seconds for one target and 2,001
seconds for another in the same package. The first request preceded
hosted readiness by 825 seconds. Six other tickets were waiting at
handoff and two of them subsequently occupied the released slot.
The PR merged before the second request even entered the queue. Seven
tests passed on a different tree 3,874 seconds after merge. Holding
the slot across targets could displace other work. None of the 6,942
seconds can be credited as saved merge time.

### How to repeat the diagnosis

1. Keep every completed receipt in a fixed window, including failures.
   Match full commit IDs against the PR commit list. Separate direct
   runs, unknown associations and final heads. Compare tree IDs too.
2. Match a unique checkout interval containing the receipt using the
   integration commit and worktree reflog. Verify its tree and both
   parents. Check the next and final commit for a hosted PR workflow
   start. Count a queue observation only if the same ticket and tree
   remained queued after that start. Never infer a wait from PR age.
3. Recover the branch tip immediately before admission from the local
   remote-tracking reflog. Keep missing history unknown. In a disposable
   repository submit the test names twice, once fixed and once with a
   branch pin. Start at the original commit, then move the ref to the
   observed commit and repeat admission. Only the opt-in preview may
   become stale. Keep fixed failures visible.
4. Exercise the independent public controls from the repository root
   with `cd bench/swarm && python3 -m unittest test_build_once test_follow`.
   The private receipts and their identities are excluded from this repo.
   The controls test policy and cannot regenerate the field counts.

## Catching missing C# registrations before expensive checks

A new source-scanning test lacked a required registration. The existing
validator rejected it after 1,702 seconds. The author changed only the
registration and the retry passed in 98.9 minutes with the old validator.
Count these as two attempts on one change.

An updated project checkout invokes its authoritative registration check before
expensive work for plausible unregistered scanner edits. A text match
only schedules the probe. Only the specific failure from the validator
stops work early. A clean, unavailable or inconclusive probe leaves all
normal checks in place. The change passed 49 targeted tests and all 397
applicable checks. No new shared cache is needed.

To measure the cost, replay the changed test paths and pin files from
each historical gate, then run the real registration check on every
selected snapshot. Compare the full diagnostic on the failing input.
Time the probe separately from reconstructing the checkout. Require an
explicit clean result on controls, since a missing helper can also
return immediately.

| Input | Observed result |
| --- | --- |
| 59 earlier API gate snapshots | A broad filter scheduled 18 probes. The shipped filter scheduled four. |
| All four selected historical snapshots | Four clean results in 41.9 elapsed seconds total and 40.9 child CPU seconds |
| Separate failed input | Same diagnostic in 12.0 seconds in replay |
| Registration-only repair | No extra probe scheduled |

The four controls each ran once. Host load varies. The failure was
selected because it was expensive. Subtracting the controls from the
failure would mix two samples and give a misleading estimate. The retry
and independent review still cost time. Deployment proves availability.
Confirm actual use on subsequent work by checking the validator version
and early diagnostic, including attempts that end before any test runs.

## Decision and next measurement

[Delivery follow-up](swarm-delivery.md) traces test additions on main,
checks the published results and estimates how much of the observed
timeline two local optimizations could affect.

Keep the narrow C# check under observation. Review its first week for
early rejections, missed registrations, false blocks, probe cost and
repairs. If there is no use, revisit the candidate before expanding it.
Keep Rust branch following opt-in. Investigate whether an earlier
combined check could have prevented a later correction, especially on
tasks whose local results arrived too late to inform the author.

The target is at least 15% more independently accepted integrated tasks
per wall-clock hour **in each language**, without higher total cost per
correct task, weaker checks or more escaped defects. No treatment trial
has been scored. Before comparing, freeze task identities and matching,
assignment order, sample size, compute and inference budgets and stopping
rules. Retain unaffected tasks and failures. Track author and review
time, actual blocking, queueing, retries, CPU and inference separately.
Use the optimized existing workflow as control. Audit reuse independently
and stop on any unsafe result. Count an accepted task once after seven
days of follow-up for reverts, missed failures and repairs.
