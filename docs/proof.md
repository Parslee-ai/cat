# How `cat-tool check` is judged

Written before the first measurement, on 30 December 2026. The threshold is
provisional: the project's owners have not set one.

**Claim.** A repository's checks answer sooner, and use less processor time,
without a wrong answer, when each result is reused until one of its inputs
changes.

## What it must beat

1. Running every check, one after another, as the repository does now.
2. The best simple alternative: running them all, side by side, without reuse.
3. Path rules people maintain by hand, where the repository has them.

## Success

All of these, on real changes taken from the repository's history in order,
not chosen for their result:

- **Time:** the median change is answered at least 20% sooner than by the best
  alternative. The slowest 5% are reported too.
- **Work:** at least 20% less processor time.
- **No wrong reuse:** every check is also run for real, and no reused pass is
  one that would have failed.
- **Seeded faults:** a planted fault in a check's input is never hidden.
- **Noise:** identical runs are repeated first. A check that gives different
  answers for the same inputs is reported, not reused.

It fails if any of these is missed. A failure is published here as well.

## What this cannot show

It measures checks, not whether people and agents finish more work that stays
correct. That needs use over weeks.

# Results, 30 December 2026

The first of three runs on A. The last, on 31 December, met the three
criteria it measured, and is below with what to hold against it.

Two private repositories on one Mac that other agents were using at the time
(load 11 to 51), so times vary; processor time varies less. Real merges, in
order. "Rules" means the repository's own hand-written list of paths for each
test. All arms ran at most four checks at once. Running them one after another,
the first baseline above, was not timed here: the fastest run seen of each check
adds up to 353 s in A and 148 s in B.

- **A:** 105 checks, shell and Python, of a large Rust and Swift repository.
  They have no hand-written rules.
- **B:** 305 Node tests of database scripts, with hand-written rules.

| Merges after the first | Everything | Rules | CAT |
| --- | --- | --- | --- |
| A: median time, 11 merges | 152 s | none | **43 s** |
| A: slowest | 392 s | | 140 s |
| A: processor time, all | 4,490 s | | 976 s |
| B: median time, 14 merges | 47 s | **6.5 s** | 12.5 s |
| B: slowest | 84 s | 73 s | 44 s |
| B: processor time, all | 2,330 s | 621 s | 450 s |

The first run, with nothing to reuse, costs more: 11% more processor time in A
and 37% in B. With so few merges, "slowest" is the single worst one, not the
slowest 5%. Merge by merge, the median saving in A is 68% of the time. The rules
were always timed last, and choosing by them was counted as free.

## Against the criteria

| Criterion | A | B |
| --- | --- | --- |
| Time, against the best alternative | met: 72% less (medians) | **missed**: about twice as long as the rules |
| Processor time | met: 78% less | met: 28% less than the rules |
| No wrong reuse | **missed**: 1 in 982 reuses, see below | met: none in 4,181 |
| Seeded faults | met: 8 real failures, none hidden | met: 2 real failures, none hidden |

**As written beforehand, neither passes.** A misses "no wrong reuse" by one check
that appears to be random; whether to accept that is for the project's owners. B
misses the time criterion: where
people already keep correct path rules, CAT is not faster on a typical change.
It saves writing and maintaining them, and does better when
a rule is so broad that it runs everything.

**The wrong reuse.** One reused pass in A failed when run for real. The same check
on the same commit then passed 75 times out of 75, so it answers differently for
identical inputs. That commit's version of the check had a known race, since
fixed, but the failing run's output was not kept, so the race is the likely
cause and not a proven one. Two rounds of noise runs beforehand had missed it. This is a property to know:
CAT keeps the first pass of a check that fails at random, until it is seen to
fail on the same inputs. `--shadow` runs are what find those.

**Real failures.** For 30 commits of A on which hosted CI failed, CAT decided
what it would reuse after a pass at the commit they branched from. CI had
recorded 17 failures of these checks. CAT would have run all 17 again, and
reused none. For 14 it saw the change; for 3 it ran because a file named in the
declaration did not exist at that commit, which says nothing about its judgement.
CI's other failures on those commits, about as many again, were of checks not
measured here.

**Planted faults.** The first set was planted only in declared inputs, which
cannot show a missing one, so it is not counted. A second set edited, added,
deleted or broke files chosen without looking at the declarations, and ran every
check for real. In 24 cases CAT would have reused 5,574 passes. Ten checks
really failed; it would have run all ten. Most random edits break nothing, so
this is weaker evidence than CI's failures.

## Again, on changes nobody had seen

The next 15 merges of A had landed after the declarations were written, and were
replayed the same night under the same criteria, at load 11 to 63. An attempt
before it was stopped after three merges to fix stale entries, described below.
It had one more wrong reuse, of the merge-driver check named here, and those
three merges are among the 15.

| A, 15 later merges | Everything | CAT |
| --- | --- | --- |
| Median time | 210 s | **39 s** |
| Slowest | 469 s | 202 s |
| Processor time, all | 5,995 s | 1,780 s |

CAT was faster on all 15. **Time and work are met; "no wrong reuse" is missed
again**, 3 times in 1,256. Each of the three checks passed 5 repeats out of 5 on
the same commit, and this time the output was kept:

- Two were one check that demanded a cache hit within 3 seconds by the clock. On
  the busy Mac it took 8 and 4. That limit has since been removed: other lines
  already prove the hit.
- One was a test of merge drivers that deletes the details of its own failure.
  Git reported that it could not run the driver at all. The test then passed 24
  of 24 more runs. Its cause is not known.

So every wrong reuse seen is of a check that also passes on the same inputs. In
those cases the real run stopped a change that had broken nothing. That is an
argument for accepting them, not a pass.

## The last run of this trial, stated before it starts

Written on 31 December 2026, before any of these merges was replayed.

- **Changes:** the 22 merges of A since its 3-second limit was removed, in order,
  the first with nothing to reuse. None has been replayed before.
- **What is different:** CAT now names a check that has passed and failed on the
  same inputs and always runs it until it has passed 20 more times. It is told
  what the runs above found: that the merge-driver check is one. Four of the 105
  entries were renewed because they were stale.
- **Criteria:** those at the top of this page, unchanged. Any reused pass that
  fails when run for real misses "no wrong reuse", random or not.
- **It is the last:** whatever it shows is the result. A later version of CAT
  needs a new trial.

### Its result

| A, 21 merges after the first | Everything | CAT |
| --- | --- | --- |
| Median time | 91 s | **37 s** |
| Slowest | 227 s | 64 s |
| Processor time, all | 6,609 s | 2,619 s |

| Criterion | Result |
| --- | --- |
| Time | met: 59% less (medians), and faster on all 21 |
| Processor time | met: 60% less |
| No wrong reuse | met: none in 1,641 |
| Seeded faults | met when repeated afterwards, but with one wrong reuse: see below |
| Noise | not met as written: no repeat runs came first, and the one check known to be random was named and run 20 times, then reused on the last two merges |

**On these merges A meets the three criteria this run measured.** Load was 8 to
24. What to hold against that:

- **The two runs before it missed.** Two of their four wrong reuses, five with the
  attempt that was stopped, came from a
  time limit that was then removed from the check, not from a change to CAT.
- **CAT was told about the random check.** It cannot know one until it has seen
  it both pass and fail. Trusting it again after 20 passes is a guess the owners
  should settle: a check that fails 1 run in 20 passes 20 in a row a third of the
  time.
- **Nothing really failed.** All 105 checks passed on all 22 merges, so this run
  shows that reuse agrees with real runs, not that CAT catches a broken change.
  The evidence for that is the 17 CI failures and the planted faults.
- **None in 1,641 is not never.** Were reuses independent, it would fit a true
  rate of up to about 1 in 550.
- **It was started four times.** Three starts were stopped for mistakes in the
  setup, two of them over the wrong list of merges. One had finished the first of
  these 22, so that merge had been replayed before after all. No start showed a
  wrong reuse.

**Planted faults, on this version.** After the run, 24 files of A chosen at
random were edited, added, deleted or broken, and every check was run for real.
CAT would have reused 2,196 passes. Eight of the 24 broke something, 17 checks in
all, and CAT would have run all 17 again.

**One of those 2,196 was wrong.** It was the merge-driver check again: it failed on
inputs it had passed on seven times before, and the planted file was not among
them. The failing run took 114 s instead of about 40. A further 27 runs, some at
load 26, all passed, so the cause is still not known. CAT had to learn afresh
here that this check is random. It did so from this failure, and ran it for real
in every later case.

**Upkeep.** Entries go stale as a repository changes. Four of 105 had to be
renewed for this run, which took 73 seconds, and one of the four was stale again
three hours later. CAT then runs the check instead of trusting it, so the cost is
time, not a wrong answer.

## C#, 31 December 2026: a first look

This is not scored against the criteria: it is one test project of B, and there
is no fair race with B's own rules. The project has 631 tests that run and takes
about two minutes with `dotnet test`, even when nothing needs compiling. The last
15 merges that changed any C# were replayed in order, at load 9 to 51.
"Everything" kept its build output from one merge to the next, as a developer's
checkout does.

| 14 merges after the first | Everything | CAT, entry shortened by hand |
| --- | --- | --- |
| Median time | 144 s | 1 s |
| Slowest | 246 s | 167 s |
| Total time | 2,176 s | 721 s |

- **The entry matters more than the tool.** This one began as what CAT saw, but a
  person then left out folder listings made by a build guard, and the sandbox did
  not enforce it. CAT's own entry runs unedited and enforced, but any file added
  or removed under three large folders makes it run. By their changed files, CAT's
  own entry would have been reused on 49 of B's last 173 C# merges and the
  shortened one on 130. With CAT's own, the median merge still runs everything.
- **B's own rules.** B picks tests by matching names, which also skips this
  project on the merges where CAT reused it and that tool answered in time (4 of
  9). It promises less: it says what it could not cover.
- **Safety is barely tested.** CAT reused 9 passes and none was wrong, but every
  real run passed, so there was nothing to hide. One planted fault was caught.
  Noise was not measured, and 3 tests that need live services were skipped.

**A gap people had missed.** Watching the suite showed it reads two documents and
a deployment file outside every project it refers to. B's CI skips its API tests
when a list of paths kept by hand is unchanged, and that list had two of the
three. Breaking the third fails a test, yet leaves B's key unchanged, so B would
have reused an old pass. B's own check of the list misses it, since the file's
name is put together while the test runs. CAT runs the suite again.

## `cat-tool slice`, 31 December 2026

One large C# test project of a private repository: 6,674 files, 68,000 distinct
test names. Every run waited its turn in that repository's own queue, on a Mac
other agents were using (load 38 to 143 on 18 cores), without a network.

**Time after a one-line edit**, for one class of 5 tests that needs 7 of the
files. The same edit went to two copies, and the two commands took turns going
first.

| Edited | `dotnet test --filter` | with `cat-tool slice` |
| --- | --- | --- |
| The test file | 126, 101, 121 s | 21, 21, 22 s |
| The application | 98, 133, 149 s | 78, 106, 94 s |

With the shared compiler server off, so that compiling is counted, one more edit
of the test file took 671 s of processor time without CAT and 37 s with it.

An edit to the application gains less because the application itself is still
compiled whole.

**Three at once.** Three copies, each with a different edit and its own class of
tests, started together. This is the time until the last of the three finished,
in rounds that took turns going first, with the compiler server on:

| Edited in each copy | `dotnet test --filter` | with `cat-tool slice` |
| --- | --- | --- |
| A test file | 289, 203, 174, 185 s | 29, 28, 24, 26 s |
| The application, adding a class | 261, 184, 210 s | 94, 99, 107 s |
| The application, adding only a comment | 249, 161, 156 s | 224, 178, 223 s |

So three agents editing tests got their answers 7 to 10 times sooner, and three
adding something to the application about twice as soon. A comment there gained
nothing, most likely because `dotnet` already skips compiling the tests when
nothing they can see has changed. Every run passed, and both commands ran the same
number of tests each time. A first round of each kind, with full builds, is left
out. The load was 27 to 155. The edits to tests were added comments, and scripts
stood in for the agents.

What remains is compiling the application itself: about 60 to 95 s and 270 to
510 s of processor time, alone on the same Mac. Turning its analyzers off saved a third of the
processor time, but only 14 s of 77. CAT does not do that, since those are checks
the project relies on.

**The same answer.** 24 test files picked at random gave the same test names and
outcomes as the whole project, 1,142 tests in all. One of them matched no tests.
In 2 of the 24 CAT ended up running the ordinary command.

**No test lost.** Of 240 filters picked from the 1,277 different ones agents had
typed, 190 were narrowed, to a median of 10 files and at most 232. Between them they
select 10,594 tests, and none lost the file declaring it. This compares names
with a listing; it does not run them. The other 50 ran as typed.

**Broken helpers.** A random method was changed to throw in a file that a random
test file relies on, 20 times. In 6 of them the planted line did not compile, which
tests nothing here. Of the other 14, the slice's tests failed 8 times, and 5 times
they passed, as they did in the whole project. Once CAT ran the ordinary command.
None passed wrongly.

### What a reviewer broke

Another agent was asked to make a slice pass wrongly, and did, ten ways. Four were
files that act without being named: a module initializer spelled in full, one
behind an alias, a query expression that used the project's own `Select`, and a
search through the assembly's types. Six were edits made while a slice waited or
built, among them one that kept the file's old date and one that added a file.
All ten now fail as they should, which that agent confirmed on the final build.
Tests that run real `dotnet` on Linux and macOS cover each kind. That reviewer also found no gain on a project of 17
files, so a small project is compiled whole.

### What went wrong on the way

- The first timings were wrong and are not used. The shell had lowered the
  priority of background jobs, so an unchanged run took 536 s instead of 44 to 70 s.
- The first build for the large project was slower than no CAT at all. It listed
  each file left out separately, which MSBuild took over five minutes to read.
  The next one recompiled every referenced project each time.
- One check of the filters read the new file list wrongly and reported no lost
  tests while checking nothing. It now fails when files are removed on purpose.

### What this does not show

One project, one Mac, and three or four rounds of each edit. The three at once were
timed on the merged build. The one-at-a-time timings, the 24 files and the filters come from builds made before the last fixes for the reviewer's
findings, and the broken helpers from the build before the final one. An edit to
a referenced project while it is being built can be missed, as it can with
ordinary `dotnet test`. No agent has used it for
its own work yet, and more than three at once has not been measured.

## What went wrong on the way

- An early version missed files *added* to a folder that a check lists. Its
  figures were too good and were thrown away.
- A check that asks Git what is edited was first reused after an edit to a file
  it had never read. Found by reasoning, not by the replay; now counted, and
  tested.
- Reading each input once for all checks, and answering reuse without starting a
  process, were added after an earlier replay showed the overhead. The table and
  the planted faults are from the version after both. The comparison with CI's
  failures is from one before the last two changes, which reused no less often
  than now. Five of A's eleven merges and five of B's fourteen had not been
  replayed before.

- An enforced check that asks Git for edits and commits could, for some hours, read
  files Git does not track, and an edit to one was missed. A reviewer found it. In
  the replays the only such files were the planted ones. Those files are now refused, and all 105 checks of
  A still pass.

- Declarations go stale. Within a day two of A's 105 checks read a file that had
  not existed, and being refused it failed them. `check` now runs such a check
  again without that limit and saves nothing. This happened 8 times in the 15
  later merges.

## In use

The same reuse has wrapped one 12-minute Swift build of repository A since that
morning. In 15 hours it ran once and was reused 27 times, on 21 branches of other
agents, none of which asked for it. One of them waited 11 minutes for the first
to finish. That is at most 5.6 hours of building avoided: some of those checkouts
might have rebuilt less. These reuses were not checked against a real build.

### Agents at work, 31 December 2026 to 1 January 2027

Repository A's local gate has used `cat-tool check` on the Mac that its agents
share. This is their own work, from CAT's log, and not a replay. Checks logged together in
one checkout were taken as one run: 46 runs of at least 90 of the 103 checks, in 16
checkouts, from 13:24 UTC on 31 December to 15:21 UTC on 1 January. Runs near a
command of the two agents that build CAT naming that checkout were left out.

| | With CAT, from its log | Estimated without |
| --- | --- | --- |
| 31 runs in which all 103 checks passed: median | **53 s** | 155 s |
| their 90th percentile | 106 s | 181 s |
| their slowest | 137 s | 236 s |
| All 46 runs: median | 59 s | 153 s |
| added up | 53 min | 119 min |

- **With CAT** is from the first logged check to the end of the last. CAT's start,
  and its work before the first check and after the last, are not in it.
- **Estimated** takes what each reused check took when it last ran, longest
  first, four at once.
- **Reused:** 64% of the checks. 2,534 of these 3,016 reuses were of a pass that only other
  checkouts had run. Two of the 46 runs gained nothing. One was the first
  after an update of CAT, which reuses nothing older.
- **Wrong reuse: none found.** On two nights every check also ran for real. In 77
  cases there was a pass to compare with, and all agreed. No logged
  inputs both passed and failed. But one fault could hide this: until 1 January, a check that
  failed once and passed when CAT ran it again was reported as a pass (#78).
- **What a reviewer corrected:** the first version of this table read the log's times as
  ends and not starts, and was 2 s too kind to CAT at the median.
- **A setback:** on 1 January a build that reads what scripts start made a run that
  reuses everything take 15 s instead of 2. It was in use for about 45 minutes. It now
  takes about 3.5 s (#83).
- **What this is not:** the checks are only a part of that gate, one repository
  and one day. It does not show that agents finish more work.

### The hook for C#: on, off for a fault, on again

`cat-tool hook` was turned on for the Claude sessions of this Mac at 13:45 UTC on
1 January and off again about three hours later. **We found a fault in it ourselves.** After
a slice, the ordinary test assembly is still the old one, so a later `dotnet test --no-build`
could pass on old code. No other session's command had been rewritten by then, so it misled
nobody.

Since #91 a slice makes such a run fail, and says why, until an ordinary build has run. That
held on private copies of two C# repositories with a planted fault, a compile error and a
Release build that was not remade. Running a test DLL directly is not covered. The fixed hook
has been on since 22:47 UTC on 1 January. It has no saving to report until other sessions meet
tests it can narrow.

It has a cost: in Claude Code's auto mode, calls sent in the same turn as a rewritten command
were refused once and had to be sent again. Of 290 earlier commands that it would rewrite, 27
shared their turn.

### The hook on current code, 2 January 2027

**Its first real use saved nothing.** At 07:14 UTC on 2 January the hook rewrote another
session's command, and the slice ran it as it was, in 404 s. That project had gained a file that
loads assemblies, and `cat-tool` took it for a test that looks through them all. We had tried the
hook on an older copy of the same repository, where the file did not exist. #110 fixed it, and the
fixed version has been installed on this Mac since 11:11 UTC on 2 January.

That agent's command was then replayed on a private copy of the code it had run on. It names 61
tests, and the slice compiled 24 of 6,730 test files:

| Before the run | `dotnet test --filter` | with `cat-tool slice` |
|---|---|---|
| A test edited | 585 s | 319 s |
| A test edited again | 180 s | 77 s |
| A fault planted in the application, caught both ways | 287 s | 189 s |
| The fault taken out | 115 s | 94 s |

The installed version was then tried on that day's code, with the command exactly as the hook
writes it. It names 21 tests in one class, and the slice compiled 10 of 6,732 files. Each run
followed a small edit to that class:

| Pair | Order | `dotnet test --filter` | with `cat-tool slice` |
|---|---|---|---|
| 1 | slice first | 349 s | 64 s |
| 2 | plain first | 437 s | 42 s |
| 3 | plain first | 241 s | 26 s |

- All 21 tests passed in every run.
- The Mac was busy with other work, and its load ranged from 34 to 99. Read the direction, not
  the exact ratio.
- The edits were added comments. This table says nothing about catching faults. The one above does,
  for one fault.
- The first slice after moving to new code took 348 s, because the application had to be built too.
- **In a second, smaller C# repository it made no real difference.** After application edits, six
  runs each way had medians of about 52 s with a slice and 55 s without. Both ways caught the
  planted fault, three times out of three.
- **What is missing is use.** These are our own runs. No other session's command has been narrowed
  yet, so this does not show that agents wait less.

### Choosing C# tests, 1 January 2027

This one is not `cat-tool`. Looking for lost time in a private C# repository, this work found
that the script choosing which tests a change needs searched a whole project again for each
partial test class. The names it was choosing did not depend on that search. Leaving it out is a
small change, and it went live there on 1 January.

Its first use on C# source changes was a production build of other people's work, six pull requests
together. The same change was then replayed on a private copy, old and new script in turn, on one
Mac shared with other work:

| Choosing 4,050 test classes | Runs | Median |
|---|---|---|
| Before | 500, 527, 552 s | **527 s** |
| After | 98, 104, 117 s | **104 s** |

- All six runs printed the same output, every test name and filter included.
- **It did not make that build finish sooner.** The tests were still compiling for more than
  three minutes after the list was ready. An earlier build, before the change, had almost three
  minutes to spare too. There it frees a build machine for a few minutes, no more.
- **In the real build** that step took 88 s. The nearest earlier build took 257 s, but
  chose 5,278 classes for a different change. The Mac's times are not the build machine's,
  so neither pair gives the exact saving there.
- **Where it should save waiting** is a run that chooses tests and then runs them itself, as
  agents do on this Mac. That has not been timed in real use yet.
- **Large changes gain most.** Of the 26 earlier builds that we could time, 23 chose fewer
  than 600 classes, in 15 to 61 s. They have less to gain.
- **What this is not:** one change and one real build. It makes choosing the tests faster, not
  running them.

## Left out

Seven checks of A and one of B: they failed in a scratch copy, ran past the time
limit, or could not be declared exactly. The checks chosen are therefore the
easier ones. A's 105 take about a quarter of that repository's whole gate, so
the gate as a whole gains less than the table shows.

Only one compiled test project was measured. Nor does this show that people or
agents finish more correct work: that needs weeks of use.
