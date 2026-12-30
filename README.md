<img src="assets/cat-logo.png" alt="CAT logo: a four-sided glass ribbon loop" width="128">

# CAT: Common Agent Toolchain

When many people and agents change one codebase, they keep paying to establish
the same facts. CAT gives a repository a memory of what has been established, so
the next checkout, person or agent can start from it.

This is the first piece: run a command once for each set of inputs, and let every
worktree of the repository use the result. The command is `cat-tool`, because
`cat` already means something in every shell.

```sh
cargo install --locked --git https://github.com/Parslee-ai/cat
```

```sh
cat-tool run lint --in src --in lint.toml --tool "lint --version" -- lint src
cat-tool why lint
cat-tool stats
```

It works with any command, language or agent, needs no server, and changes
nothing in the project it runs in.

## What it does

- **Reuses a pass** when the command, declared files, variables and tool versions
  are identical, and puts declared outputs back.
- **Does work once** when several worktrees ask at the same moment: the others
  wait, then reuse.
- **Explains itself.** A run names the input that changed. A reuse names the pass
  it relies on.
- **Measures itself.** `stats` reports what was run, reused and avoided.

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

Start with `--shadow`: the command always runs, and CAT compares the outcome with
what it would have reused. If the same inputs both pass and fail, in either
order, CAT never reuses that result, and `stats` counts it as mixed.

Any doubt means the command runs: a missing input, a failed version check, a
damaged output, or an input edited during the run. Failures are never reused.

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
- CAT keeps the five newest passes of each check. Removing the folder is always
  safe.
- Inputs and outputs must be inside the folder the command runs in.

## License

[Apache-2.0](LICENSE)
