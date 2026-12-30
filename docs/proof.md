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
