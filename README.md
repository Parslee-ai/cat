<img src="assets/cat-logo.png" alt="CAT logo: a four-sided glass ribbon loop" width="128">

# CAT: Common Agent Toolchain

When many people and agents change one codebase, they keep paying to establish
the same facts. CAT gives a repository a memory of what has been established, so
the next checkout, person or agent can start from it.

[Measured Rust and C# swarm savings and how to reproduce them](docs/swarm-results.md)

This is the first piece: run a command once for each set of inputs, and let every
worktree of the repository use the result. The command is `cat-tool`, because
`cat` already means something in every shell.

For a local trial of a trusted main commit, [check for a matching CI
build](tools/README.md#use-an-existing-cat-build-before-requesting-a-local-slot)
before queuing a local compile. To install from source, run

```sh
cargo install --locked --git https://github.com/Parslee-ai/cat
```

```sh
cat-tool run lint --in src --in lint.toml --tool "lint --version" -- lint src
cat-tool why lint
cat-tool stats
```

## A few C# tests from a large project

`dotnet test --filter` compiles the whole test project to run the few tests you
asked for. Put `cat-tool slice --` in front of the same command:

```sh
cat-tool slice -- dotnet test tests/Api.Tests --filter "FullyQualifiedName~InvoiceTests"
```

CAT reads the project's source, finds the files those tests need, and compiles
only those. Referenced projects are built as usual. It changes nothing in the
repository: the build goes to `obj/cat` beside the ordinary one.

It runs your command unchanged, and says why, when it can't be sure: a filter it
can't read, tests that look through their own assembly, a small project, or a
build error that a missing file could explain.

**After a slice, run ordinary `dotnet test` or `dotnet build` before using
`--no-build`.** Even a failed slice leaves the ordinary assembly untouched.
CAT writes a project-specific MSBuild guard under `obj` before compiling.
It blocks subsequent VSTest `dotnet test --no-build` calls until an ordinary
build records the current generation for that configuration and output.
Tests already running can finish. Direct DLL runners and builds that bypass
or remove the generated import are outside this protection. A later source
edit still requires a rebuild.

It answers "did my edit work?", not "can this land?". A mistake in a test file it
left out goes unseen, so keep the full run in your gate. One wrong pass is known
to be possible: application code that searches every loaded assembly won't find
the types that were left out. If a file changes during the run, the slice is
tried again.

### Without asking agents to remember

`cat-tool hook` adds `cat-tool slice --` for them. Add it to Claude Code's
settings, for one repository or for every session on a machine:

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "Bash", "hooks": [{ "type": "command", "command": "cat-tool hook" }] }
    ]
  }
}
```

It changes a shell command only when it can read all of it and finds one
`dotnet test` with a named project and a `--filter`. It leaves alone a command
that commits, pushes or runs something named for landing, releasing or
deploying, one that tests an existing build with `--no-build`, and shell it
can't read, such as loops and substitutions. It can't see inside a script.

The agent is told what was added, and that a narrowed pass covers only those
tests. The hook makes no permission decision. Permission rules see the new command, so a
rule allowing `dotnet test` needs one for `cat-tool slice -- dotnet test` too. In
auto mode, other calls sent in the same turn as a changed command can be refused
once, and must be sent again. To run a command as written, put
`CAT_TOOL_HOOK=off` in front of it.

## A repository's checks

List a repository's checks and what each one reads in `cat.toml`, at its top:

```toml
[check.changelog]
run = "bash scripts/check-changelog.sh"
in = ["changelog.d", "scripts/check-changelog.sh"]

[check.schema]
run = "python3 scripts/check-schema.py"
in = ["schema/**/*.json", "scripts/check-schema.py"]
tools = ["python3 --version"]
enforce = true
```

```sh
cat-tool check             # what this checkout needs, four at a time
cat-tool check changelog   # one of them
cat-tool check --shadow    # run them all, and compare with what would be reused
```

A check runs when one of its inputs differs from every pass on record, in any
worktree. Otherwise its pass is reused, and the output says so.

To measure a participant's whole batch, give each invocation a fresh path
outside the checkout, for example `cat-tool check --report ../trial-1.json`.
The parent directory must exist. CAT writes the report after checks finish,
even on a failed check. A write error fails the invocation and existing files
are never overwritten. Discard missing or incomplete reports.

Schema 1 records the Unix start time in milliseconds and monotonic
`elapsed_ms` from argument handling through check completion, including
input discovery and queueing. It excludes process startup and report writing.
`jobs` is the concurrency limit and `declared` counts all configured checks.
Only selected checks appear in `checks`, keyed by name, with their final
`passed` verdict and event details. A null event means evidence is missing.
Keep names and input keys private. Separate shadow runs from normal runs.
Overlapping checks share time, so adding their durations cannot tell you
how soon the combined change passed. Measure that gate separately.

### Require the selected tests to pass

A runner can exit successfully when it finds zero tests. A generic command
check trusts that exit code. For named tests on trusted prebuilt bundles,
copy [tools/exact.py](tools/exact.py) into your repository and run it
**inside** the check so an empty result never becomes a shared pass.

```toml
[check.price_rust]
run = "python3 tools/exact.py rust bundle/price_tests tests::price tests::discount"
in = ["tools/exact.py", "bundle"]
tools = ["python3 --version"]

[check.price_csharp]
run = "python3 tools/exact.py csharp bundle/Price.Tests.dll Price.Tests.Price Price.Tests.Discount"
in = ["tools/exact.py", "bundle"]
tools = ["python3 --version", "dotnet --info"]
```

Use Python 3.10+ and a self-contained bundle with all runtime dependencies.
Tests run in a fresh temporary directory. Each distinct, non-parameterized
name must pass exactly once. The helper checks the libtest summary or fresh
VSTest TRX identities, assembly and counters. Missing reports, extra names,
skips and partial selections fail the check. Changing the command separates
it from earlier passes recorded using raw exit codes. Declare any additional
inputs and environment settings. Keep independent verification separate
when each participant needs a fresh execution.

### Reuse completed C# test groups on a retry

Give each independently repeatable group its own check. If the overall job
times out, CAT can reuse completed checks on identical inputs and run the
unfinished ones. Keep an independent gate when policy requires another run.

For parameterized tests with **stable, unique VSTest case IDs**, supply a
reviewed list of every expected case for the exact test assembly. For example,

```toml
[check.price_cases]
run = "python3 tools/exact.py csharp bundle/Price.Tests.dll Price.Tests.Discount --cases price.json"
in = ["tools/exact.py", "bundle", "price.json"]
tools = ["python3 --version", "dotnet --info"]
```

In `price.json`, set `sha256` to the lowercase SHA-256 of the DLL. Each row
contains the fully qualified method, TRX test ID and exact display name.

```json
{
  "sha256": "<assembly digest>",
  "cases": [
    ["Price.Tests.Discount", "<first testId>", "Price.Tests.Discount(quantity: 1)"],
    ["Price.Tests.Discount", "<second testId>", "Price.Tests.Discount(quantity: 5)"]
  ]
}
```

Verify completeness independently before using the list. Generating it from
the run being checked can hide missing cases. Keep it private if labels
contain sensitive arguments. Declare any other inputs such as fixtures,
source files, adapters and environment. Use ordinary execution for dynamic
data, repeated IDs, changing labels, skips or incompatible test isolation.
The check rejects mismatches. It never authorizes a partial group or
a whole gate based on matching totals.

If two compatible requests are ready on the same fixed build, give the
standalone checker both reviewed inventories and list each method once.
For example, the first caller needs Price and Tax and the second needs
Tax and Total.

```sh
python3 tools/exact.py csharp bundle/Price.Tests.dll Price.Tests.Price Price.Tests.Tax Price.Tests.Total --cases first.json --cases second.json
```

Both lists must pin the same assembly and agree on every case of Tax.
The checker rejects disagreements over IDs, labels or row membership
before launching VSTest. When caching the command, declare both files
as inputs. Use a pass only if the whole command succeeds. Preserve independent gates.

For requests arriving while a check is underway, the
[shared worker](tools/README.md#join-test-requests-before-admission)
accepts one complete inventory inside its bundle. Each selected method
requires every listed case. Tests reading a build checkout through
`CallerFilePath` can still depend on files outside the copied bundle.

**Include tests required by the combined change.** Run the repository's
selector on the integrated source first. It may require a test neither
author requested. For compatible checks on one immutable build, save the
result as exact names with the language and SHA-256 of the test executable
or DLL. Replace the placeholder with its 64 lowercase hex digits.

```json
{"language":"rust","sha256":"<artifact digest>","tests":["tests::discount","tests::total"]}
```

```sh
python3 tools/exact.py rust bundle/price_tests tests::price tests::discount --integrated combined.json
```

This runs price, discount and total once each. For C# use `csharp` in both
places and fully qualified methods. Reviewed `--cases` inventories must
cover the entire combined request. An omitted result, mismatched binary or
invalid selection exits 2. A verified test failure exits 1. Require exit 0
for the entire request. Only use this when the tests can share one process.

The host must verify the source, build and selection belong together.
Keep the plan and bundle immutable. The executable digest alone cannot
cover fixtures, adapters or source. Include the plan and every other
input in the cache declaration. Keep independent gates separate.
[Comparison and limits](docs/swarm-results.md#select-on-the-integrated-source).

**Finding the inputs.** On macOS, let CAT write the entry:

```sh
cat-tool inputs --toml schema -- python3 scripts/check-schema.py >> cat.toml
```

It runs the command twice and notes each file read, each folder listed
(`names`), and what was asked of Git (`tools`). Treat it as a draft and read it:
the system's log can lose a line. It cannot see variables the command reads.

Run it in a clean checkout: folders that Git ignores and the command makes, such
as `bin`, are then left out as its own work and listed under `skip`. A check may
read those folders and nothing in them counts, so an edit made there by hand goes
unnoticed.

**Edits while waiting.** When a queued check finds different inputs, CAT
releases the original lock, joins work for the new inputs and checks them
again under their own lock. A second change before execution makes CAT run
without saving. A change to source during execution still makes the answer
inconclusive. Shadow checks still run.

**Checks that fail at random.** A check that passed and failed on the same inputs
is named and always runs, whatever its inputs, until it has passed 20 more times.
CAT can only know this after seeing both; `--shadow` runs are how it finds out.

**Holding a check to them.** With `enforce = true`, macOS refuses the command
every other file of the repository, Git's index and history unless `tools` names
them, and the network beyond this computer. A forgotten input is then refused
instead of hiding a change. `cat-tool check` runs such a check again, allowed to
read any file but still without the network, gives that result, saves nothing
and says how to renew the entry. Other systems run it without that protection.

A check that asks Git about edits or commits needs `git diff HEAD` in `tools`:
Git compares every file but reads only the changed ones. With
`git rev-parse HEAD` as well, the two settle every tracked file, so the check
may read them all. Untracked and ignored files stay refused until declared.

Not caught: a folder listed but not in `names`, a file it looks for but does not
find, files outside the repository, and the clock.

**Whose failure is it?** When a check fails and the checkout changed none of its
inputs, CAT says so: the cause is on the main branch or this machine, not in
your change. It also says when other checkouts failed with the same inputs.

It works with any command, language or agent, needs no server, and changes
nothing in the project it runs in.

## What it does

- **Reuses a pass** when the command, declared files, variables and tool versions
  are identical, and puts declared outputs back. The program it starts, and that
  of each tool, count by content: one rebuilt under the same version runs again.
- **Does work once** when several worktrees ask at the same moment: the others
  wait, then reuse.
- **Explains itself.** A run names what changed since the closest earlier pass. A
  reuse names the pass it relies on.
- **Measures itself.** `stats` reports what was run, reused and avoided.
  `stats --changed` ranks the inputs that made checks run again, and says how
  often each was the only one: that is where narrowing an entry pays.

## What the whole machine is doing

Each project can limit its own work, but no project sees the others. When many
agents each do something reasonable, the machine can still be asked for too much.
`cat-tool load` shows processor use by repository, adding up all its worktrees:

```sh
cat-tool load
cat-tool load 30 --json
```

It only reads, and needs no setup. A process belongs to the repository its folder
is in, or the folder of whatever started it. Compiler servers and apps started
elsewhere are shown together, because nothing says which project they work for. Use
that CAT can't match to a process is shown as `unknown`, taken from the system's
own total. Commands too short to be listed are the likeliest cause.

## What a result means

Results are `supported`, not `verified`. CAT knows only the inputs it was told
about. It doesn't detect an undeclared file, network call, clock or random value.
Of a tool, it reads the program's own file. A library beside it, or what a wrapper
script starts through a variable, counts only if the version or a declared input
shows it. In a command, a `run` line and the shell scripts they start, the first
word of each command counts if it is a program outside the repository. One inside
belongs in `in`. Programs started from another language, such as by a Python
script, count only when `tools` names them.

If a command installs or replaces a program it uses, its result stands but is not
saved. The next run with that program in place is.

Start with `--shadow`: the command always runs, and CAT compares the outcome with
what it would have reused. If the same inputs both pass and fail, in either
order, CAT never reuses that result, and `stats` counts it as mixed.

A missing input, failed version check or damaged output makes CAT run
the command. Failures are never reused.

If CAT identifies the inputs before a command but they change or become
unreadable during execution, the command may have seen pieces of different
versions. CAT records that observation as unknown and skips shadow comparison.
A successful child then gives `cat-tool run` exit 2 and fails the batch.
A failing child keeps its exit code. Retry on stable inputs. Keep generated
files outside declared inputs or use `--skip` for them. This checks the two
endpoints and cannot detect a change that was undone between them.

A reuse doesn't replay the command's printed output, because output can hold
credentials.

Files that a command generates inside its own inputs, such as `__pycache__`,
differ in every checkout and prevent reuse. Leave them out with `--skip <name>`.
CAT then lists that name as a limit of the result. It doesn't skip Git-ignored
files by itself, because an ignored file can still be a real input.

Some checks search a whole tree for certain files. Name those with a quoted
pattern, such as `--in 'api/**/*.props'`, so that a file added later counts too.

## Limits today

- Results stay on one machine, in `~/.cache/cat-tool` (or `CAT_STORE`).
  New ones are closed to other accounts.
- Every real run stays in the log, since later decisions rest on it. Past 4 MB,
  old reuses are added up, one line for each check, so `stats` still counts them.
- CAT keeps the 50 newest passes of each check, or five when it has outputs.
  A successful shadow run refreshes an existing pass in its slot. At capacity,
  another checkout can still reuse all five sets of outputs. Removing the cache
  folder is always safe.
- Inputs and outputs must be inside the folder the command runs in.

## Does it work?

For a few C# tests of one large project, yes: after an edit to a test, 21 s instead
of about two minutes, and 37 s of processor time instead of 671. After an edit to
the application itself the gain is small.

For reusing a repository's checks, it depends on the repository.

It saves time on one repository. In the last of three runs, over 22 merges in a row, the
median wait for 105 checks fell from 91 s to 37 s, with 60% less processor time
and no wrong answer in 1,641 reuses. The two runs before it had 4 wrong in 2,238,
each of a check that fails at random. The last was clean partly because one of
those checks was repaired and CAT was told about another. That other one was wrongly
reused once more in a later test.

On a second it does not. CAT was slower there than path rules people keep by
hand for its Node tests, though it found a file that another hand-kept list had
missed.

[Everything measured, including what failed](docs/proof.md).

## License

[Apache-2.0](LICENSE)
