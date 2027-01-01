/// Reports to stderr. `eprintln!` panics when nobody is reading, and a lost
/// message must never fail the command being wrapped.
macro_rules! say {
    ($($part:tt)*) => {
        let _ = writeln!(io::stderr(), $($part)*);
    };
}

/// Prints to stdout. `println!` panics when the reader has left, as `head` does.
macro_rules! out {
    ($($part:tt)*) => {{
        use std::io::Write as _;
        let _ = writeln!(std::io::stdout(), $($part)*);
    }};
}

mod blame;
mod check;
mod csharp;
mod fingerprint;
mod hook;
mod load;
mod record;
mod sandbox;
mod script;
mod slice;
mod store;

use fingerprint::Parts;
use record::{Event, Evidence, Identity, Provenance, Record, Validity, SCHEMA};
use script::PROGRAM;
use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, Write};
use std::path::{Component, Path, PathBuf};
use std::process::{Command, ExitCode};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use store::{Position, Store};

/// Names kept in the log for each run. A branch can change thousands.
const CHANGED_KEPT: usize = 20;

const USAGE: &str = "\
Remembers what a command established, for every checkout with the same inputs.

cat-tool run <check> --in <path>... [options] -- <command>...
    Reuses an earlier pass with the same inputs, or runs the command.
    --in <path>      file or folder the command reads
                     or a quoted pattern: '*' in one name, '**' for folders
    --names <folder> a folder it lists or searches: files added, removed or
                     renamed there count, their contents do not. End it with
                     /** to include the folders below
    --skip <name>    generated files to leave out of --in folders, e.g. __pycache__
    --out <path>     file or folder it writes, put back on reuse
    --env <name>     variable it reads (don't name secrets)
    --tool <command> prints the version of a tool it uses, e.g. \"rustc -vV\"
    --enforce        refuse it any other file of this repository, and the
                     network, so a missing --in fails instead of hiding (macOS)
    --shadow         always run, and compare with what would have been reused
cat-tool check [name]...  Runs the checks declared in cat.toml, side by side,
                       reusing each pass whose inputs are unchanged
    --jobs <n>       how many at once (4 by default)
    --shadow         run them all, and compare with what would have been reused
    --report <file>  write batch timing and final results to a new JSON file
    --list           print them and run nothing
cat-tool inputs [--toml <name>] -- <command>...  Runs it and lists the files it
                       read and the folders it listed, or prints them as an
                       entry for cat.toml (macOS)
cat-tool slice -- dotnet test <project> --filter <tests>  Compiles only the files
                       those tests need, or runs the command as it is
cat-tool hook          Claude Code's PreToolUse hook: puts `cat-tool slice --` in
                       front of a filtered `dotnet test` that lands nothing
cat-tool why <check>   Explains the last decision, as text or with --json
cat-tool stats         What was reused in this repository, and the time avoided
cat-tool stats --changed  Which inputs made checks run again, the most frequent
                       first, and how often each was the only one
cat-tool load [seconds]  Processor use by repository, across the whole machine
                       (5 seconds by default), as text or with --json

Failures are never reused. Any doubt means the command runs.";

#[derive(Default)]
struct Run {
    check: String,
    inputs: Vec<String>,
    names: Vec<String>,
    skip: Vec<String>,
    outputs: Vec<String>,
    env: Vec<String>,
    tools: Vec<String>,
    shadow: bool,
    enforce: bool,
    command: Vec<String>,
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let result = match args.first().map(String::as_str) {
        Some("run") => parse(&args[1..]).map(|run| execute(&run)),
        Some("check") => check::command(&args[1..]),
        Some("inputs") => sandbox::observe(&args[1..]),
        Some("why") => why(&args[1..]),
        Some("stats") => stats(&args[1..]),
        Some("load") => load(&args[1..]),
        Some("slice") => slice::command(&args[1..]),
        Some("hook") => hook::command(),
        _ => Err(USAGE.to_string()),
    };
    result.unwrap_or_else(|message| {
        eprintln!("{message}");
        ExitCode::from(2)
    })
}

fn parse(args: &[String]) -> Result<Run, String> {
    let mut run = Run {
        check: args.first().ok_or(USAGE)?.clone(),
        ..Run::default()
    };
    let mut rest = args[1..].iter();
    while let Some(arg) = rest.next() {
        let list = match arg.as_str() {
            "--in" => &mut run.inputs,
            "--names" => &mut run.names,
            "--skip" => &mut run.skip,
            "--out" => &mut run.outputs,
            "--env" => &mut run.env,
            "--tool" => &mut run.tools,
            "--shadow" => {
                run.shadow = true;
                continue;
            }
            "--enforce" => {
                run.enforce = true;
                continue;
            }
            "--" => {
                run.command = rest.cloned().collect();
                break;
            }
            other => return Err(format!("unknown option {other}\n\n{USAGE}")),
        };
        list.push(rest.next().ok_or(format!("{arg} needs a value"))?.clone());
    }
    if run.check.starts_with('-') || run.command.is_empty() || run.inputs.is_empty() {
        return Err(format!(
            "run needs a check name, at least one --in, and a command after --\n\n{USAGE}"
        ));
    }
    for path in run.inputs.iter().chain(&run.outputs).chain(&run.names) {
        let inside = Path::new(path)
            .components()
            .all(|part| matches!(part, Component::Normal(_)));
        if !inside || path.is_empty() {
            return Err(format!("{path}: give a path inside this folder"));
        }
    }
    Ok(run)
}

fn git(args: &[&str]) -> Option<String> {
    let output = Command::new("git").args(args).output().ok()?;
    let text = String::from_utf8(output.stdout).ok()?.trim().to_string();
    (output.status.success() && !text.is_empty()).then_some(text)
}

fn open_store() -> io::Result<Store> {
    let scope = git(&["rev-parse", "--path-format=absolute", "--git-common-dir"])
        .ok_or_else(|| io::Error::other("not in a Git repository"))?;
    Store::open(&scope)
}

fn worktree() -> String {
    git(&["rev-parse", "--show-toplevel"]).unwrap_or_default()
}

/// Milliseconds, so results saved in the same second keep their order.
fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |time| time.as_millis() as u64)
}

#[derive(serde::Serialize, serde::Deserialize)]
struct Identified {
    program: Parts,
    inputs: Parts,
    toolchain: String,
    /// Over the check, the program and the inputs.
    key: String,
}

/// What a declaration stood for, by its kind, its words and the names skipped.
type Asked = (&'static str, String, Vec<String>);
type Memo = std::collections::HashMap<Asked, Result<Parts, String>>;

fn asked(run: &Run) -> Vec<Asked> {
    let skip = &run.skip;
    let of = |kind, words: &[String], skip: &[String]| -> Vec<Asked> {
        let ask = |word: &String| (kind, word.clone(), skip.to_vec());
        words.iter().map(ask).collect()
    };
    let mut asked = of("tool", &run.tools, &[]);
    // A tool's version can stay the same when its program is replaced.
    let tools = run.tools.iter().filter_map(|t| t.split_whitespace().next());
    let programs: BTreeSet<&str> = tools.chain([run.command[0].as_str()]).collect();
    asked.extend(
        programs
            .iter()
            .map(|name| ("program", name.to_string(), Vec::new())),
    );
    // And so can one that a script starts.
    let shell = Path::new(&run.command[0]).file_name().unwrap_or_default();
    let command = match &run.command[1..] {
        [flag, script, ..] if (shell == "sh" || shell == "bash") && flag == "-c" => script.clone(),
        _ => run.command.join(" "),
    };
    asked.extend(of("script", &[command], &[]));
    asked.extend(of("script", &run.tools, &[]));
    asked.extend(of("in", &run.inputs, skip));
    asked.extend(of("names", &run.names, skip));
    asked
}

fn answer(root: &Path, (kind, word, skip): &Asked) -> io::Result<Parts> {
    let mut parts = Parts::new();
    match *kind {
        "tool" => {
            let (digest, version) = fingerprint::probe(root, word)?;
            parts.insert(format!("tool `{word}`"), digest);
            parts.insert("version".into(), version);
        }
        "script" => script::add_programs(root, word, &mut parts)?,
        "program" => {
            if let Some(digest) = fingerprint::program(root, word)? {
                parts.insert(format!("{PROGRAM}{word}`"), digest);
            }
        }
        "names" => fingerprint::add_names(root, word, skip, &mut parts)?,
        _ => {
            let path = word.trim_end_matches('/');
            if path.contains('*') {
                fingerprint::add_pattern(root, path, skip, &mut parts)?;
            } else {
                fingerprint::add_path(root, path, skip, &mut parts)?;
            }
        }
    }
    Ok(parts)
}

fn identify(run: &Run, root: &Path) -> io::Result<Identified> {
    let folder = git(&["rev-parse", "--show-prefix"]).unwrap_or_default();
    identify_in(run, root, &Memo::new(), &folder)
}

/// `memo` holds answers already found for other checks. Without it, everything
/// is read from the disk.
fn identify_in(run: &Run, root: &Path, memo: &Memo, folder: &str) -> io::Result<Identified> {
    let mut program = Parts::new();
    let words: Vec<&[u8]> = run.command.iter().map(|word| word.as_bytes()).collect();
    program.insert("command".into(), fingerprint::digest(&words));
    program.insert("folder".into(), fingerprint::digest(&[folder.as_bytes()]));
    program.insert(
        "platform".into(),
        format!("{}-{}", std::env::consts::OS, std::env::consts::ARCH),
    );
    let outputs: Vec<&[u8]> = run.outputs.iter().map(|path| path.as_bytes()).collect();
    program.insert("outputs".into(), fingerprint::digest(&outputs));
    if run.enforce {
        program.insert("enforced".into(), "inputs and network".into());
    }
    if !run.skip.is_empty() {
        let skip: Vec<&[u8]> = run.skip.iter().map(|name| name.as_bytes()).collect();
        program.insert("skipped names".into(), fingerprint::digest(&skip));
    }
    let mut toolchain = Vec::new();
    let mut inputs = Parts::new();
    for name in &run.env {
        let value = match std::env::var_os(name) {
            Some(value) => fingerprint::digest(&[value.as_encoded_bytes()]),
            None => "unset".into(),
        };
        inputs.insert(format!("${name}"), value);
    }
    for ask in asked(run) {
        let mut parts = match memo.get(&ask) {
            Some(Ok(parts)) => parts.clone(),
            Some(Err(e)) => return Err(io::Error::other(e.clone())),
            None => answer(root, &ask)?,
        };
        if ["tool", "program", "script"].contains(&ask.0) {
            toolchain.extend(parts.remove("version"));
            program.append(&mut parts);
        } else {
            inputs.append(&mut parts);
        }
    }
    let key = fingerprint::digest(&[
        run.check.as_bytes(),
        fingerprint::combine(&program).as_bytes(),
        fingerprint::combine(&inputs).as_bytes(),
    ]);
    Ok(Identified {
        program,
        inputs,
        toolchain: toolchain.join("; "),
        key,
    })
}

struct Ran {
    code: i32,
    /// `pass`, `fail`, or `unknown` when it never started or was killed: that
    /// says nothing about the inputs.
    status: &'static str,
    ms: u64,
}

fn spawn(run: &Run) -> Ran {
    let start = Instant::now();
    let mut command = if run.enforce {
        match sandbox::enforced(run) {
            Ok(command) => command,
            Err(e) => {
                say!("cat-tool: {} cannot be enforced: {e}", run.check);
                return Ran {
                    code: 2,
                    status: "unknown",
                    ms: 0,
                };
            }
        }
    } else {
        let mut command = Command::new(&run.command[0]);
        command.args(&run.command[1..]);
        command
    };
    let result = command.status();
    let (code, status) = match result.map(|status| status.code()) {
        Ok(Some(0)) => (0, "pass"),
        Ok(Some(code)) => (code, "fail"),
        Ok(None) => (128, "unknown"),
        Err(e) => {
            say!("cat-tool: cannot start {}: {e}", run.command[0]);
            (127, "unknown")
        }
    };
    let ms = start.elapsed().as_millis() as u64;
    Ran { code, status, ms }
}

fn exit(code: i32) -> ExitCode {
    ExitCode::from(u8::try_from(code).unwrap_or(1))
}

/// Two reads can succeed together even when no real version passed.
/// Decide before comparing a shadow, assigning blame or recording a pass.
fn observe(run: &Run, root: &Path, before: &Identified, event: &mut Event) -> Ran {
    let mut ran = spawn(run);
    event.ran_ms = ran.ms;
    event.status = ran.status.into();
    if ran.status == "unknown" {
        return ran;
    }
    event.reason = match identify(run, root) {
        Ok(current) if current.key == before.key => return ran,
        Ok(current) if only_programs_differ(before, &current) => {
            // Such as one that installs its tools first. The answer stands for
            // whoever asked, but which program gave it is not known.
            event.reason = "a program it uses was installed or replaced while it ran".into();
            event.key.clear();
            event.unknown = true;
            say!("cat-tool: {} not saved: {}", run.check, event.reason);
            return ran;
        }
        Ok(_) => "an input changed while it ran".into(),
        Err(e) => format!("inputs could not be checked again: {e}"),
    };
    event.key.clear();
    event.unknown = true;
    event.status = "unknown".into();
    say!(
        "cat-tool: {} inconclusive, not saved: {}",
        run.check,
        event.reason
    );
    if ran.code == 0 {
        ran.code = 2;
    }
    ran
}

fn only_programs_differ(before: &Identified, after: &Identified) -> bool {
    let rest = |found: &Identified| -> Parts {
        let parts = found.program.iter();
        parts
            .filter(|(name, _)| !name.starts_with(PROGRAM))
            .map(|(name, value)| (name.clone(), value.clone()))
            .collect()
    };
    before.inputs == after.inputs && rest(before) == rest(after)
}

/// A run whose result could not be identified or stored still runs.
fn run_unsaved(run: &Run, why: &io::Error) -> ExitCode {
    say!(
        "cat-tool: {} unknown: {why}; running without saving",
        run.check
    );
    exit(spawn(run).code)
}

fn execute(run: &Run) -> ExitCode {
    // Taken out of the environment, so a cat-tool that the command itself runs
    // cannot mistake it for its own.
    let handoff = std::env::var_os(check::HANDOFF).map(PathBuf::from);
    std::env::remove_var(check::HANDOFF);
    let log = |store: &Store, event: &Event| log(store, event, handoff.as_deref());
    let root = match std::env::current_dir() {
        Ok(root) => root,
        Err(e) => return run_unsaved(run, &e),
    };
    let store = match open_store() {
        Ok(store) => store,
        Err(e) => return run_unsaved(run, &e),
    };
    let mut event = blank(run, worktree());
    let known = handoff.as_deref().and_then(check::identity);
    let mut found = match known.map_or_else(|| identify(run, &root), Ok) {
        Ok(identity) => identity,
        Err(e) => {
            say!(
                "cat-tool: {} unknown: {e}; running without saving",
                run.check
            );
            let ran = spawn(run);
            event.unknown = true;
            event.reason = format!("its inputs could not be read: {e}");
            event.ran_ms = ran.ms;
            event.status = ran.status.into();
            log(&store, &event);
            return exit(ran.code);
        }
    };
    // A batch can be working from a snapshot taken several checks ago.
    // Follow one edit, releasing the old lock before joining the new key.
    // A second edit gets a fresh unsaved run instead of chasing a moving tree.
    let mut moved = false;
    let (_lock, stored) = loop {
        let asked = Instant::now();
        let lock = match store.lock(&found.key) {
            Ok(lock) => lock,
            Err(e) => return run_unsaved(run, &e),
        };
        event.waited_ms += asked.elapsed().as_millis() as u64;
        let stored = store.get(&found.key);
        if handoff.is_none() && stored.is_none() && !moved {
            break (lock, stored);
        }
        let current = match identify(run, &root) {
            Ok(current) => current,
            Err(e) => return run_unsaved(run, &e),
        };
        if current.key == found.key {
            break (lock, stored);
        }
        drop(lock);
        if moved {
            event.reason = "inputs changed twice before execution, running without saving".into();
            say!("cat-tool: {} {}", run.check, event.reason);
            let ran = observe(run, &root, &current, &mut event);
            log(&store, &event);
            return exit(ran.code);
        }
        found = current;
        moved = true;
    };
    let key = found.key.clone();
    event.key.clone_from(&key);
    let events = store.runs();
    let failed_before = events
        .iter()
        .any(|event| event.key == key && event.status == "fail");
    let random = record::fails_at_random(&events).contains(run.check.as_str());
    let contradicted = stored
        .as_ref()
        .is_some_and(|record| is_mixed(record, failed_before));
    let mixed = contradicted || (random && stored.is_some());
    event.reason = match &stored {
        Some(_) if contradicted => {
            "these inputs have both passed and failed, so they are never reused".into()
        }
        Some(_) if mixed => "it has failed at random, so it runs until it has passed more".into(),
        Some(record) if run.shadow => format!("shadow: {} would be reused", describe(record)),
        Some(record) => match reuse(&store, &root, record, &mut event) {
            Ok(()) => {
                say!("cat-tool: {} reused: {}", run.check, event.reason);
                log(&store, &event);
                return ExitCode::SUCCESS;
            }
            Err(e) => format!("the stored result cannot be used: {e}"),
        },
        None if failed_before => "these inputs failed before".into(),
        None => match store.closest(&run.check, &found.program, &found.inputs) {
            None => "no earlier pass is on record".into(),
            Some((closest, names)) => {
                let reason = changed(&closest, &names);
                event.changed_count = names.len();
                event.changed = names;
                event.changed.truncate(CHANGED_KEPT);
                reason
            }
        },
    };
    say!("cat-tool: {} running: {}", run.check, event.reason);
    let ran = observe(run, &root, &found, &mut event);
    if event.unknown {
        log(&store, &event);
        return exit(ran.code);
    }
    // Only direct runs need this hint. The batch parent looks for denial
    // messages in this output and would mistake our hint for a real one.
    if ran.status == "fail" && run.enforce && handoff.is_none() {
        say!(
            "cat-tool: {} may read only what it declares; \"Operation not permitted\" above \
             means a file is missing from its inputs",
            run.check
        );
    }
    if ran.status == "fail" {
        for fact in blame::explain(&found.inputs, run, &key, &events) {
            say!("cat-tool: {} failed: {fact}", run.check);
        }
    }
    if let Some(mut record) = stored.filter(|_| !mixed) {
        if ran.status != "unknown" {
            event.agreed = run.shadow.then_some(ran.status == "pass");
        }
        if ran.status == "fail" {
            say!(
                "cat-tool: {} failed on inputs that passed before",
                run.check
            );
            record.validity = Validity::Invalid;
            if let Err(e) = store.write_record(&key, &record) {
                say!("cat-tool: cannot mark the old result invalid: {e}");
            }
        }
    }
    if ran.status == "pass" && failed_before {
        say!(
            "cat-tool: {} passed on inputs that failed before, so it is not saved",
            run.check
        );
    } else if ran.status == "pass" && !mixed {
        if let Err(e) = save(run, &store, &root, found, ran.ms) {
            say!("cat-tool: {} passed, not saved: {e}", run.check);
        }
    }
    log(&store, &event);
    exit(ran.code)
}

fn blank(run: &Run, worktree: String) -> Event {
    Event {
        schema: SCHEMA,
        at_ms: now(),
        check: run.check.clone(),
        key: String::new(),
        worktree,
        decision: "ran".into(),
        status: "pass".into(),
        reason: String::new(),
        waited_ms: 0,
        ran_ms: 0,
        avoided_ms: 0,
        shadow: run.shadow,
        agreed: None,
        unknown: false,
        changed: Vec::new(),
        changed_count: 0,
        times: 1,
    }
}

fn is_mixed(record: &Record, failed_before: bool) -> bool {
    failed_before || record.validity == Validity::Invalid
}

fn reuse(store: &Store, root: &Path, record: &Record, event: &mut Event) -> io::Result<()> {
    store.restore(&event.key, root, record)?;
    event.decision = "reused".into();
    event.avoided_ms = record.provenance.duration_ms;
    event.reason = format!("same command, tools and inputs as {}", describe(record));
    Ok(())
}

/// A busy check can be deferred once. All other misses go to execute,
/// which decides again with the current inputs and history.
struct Busy;

fn answered(
    run: &Run,
    store: &Store,
    root: &Path,
    key: &str,
    position: Position,
    retry: bool,
) -> Result<Option<Event>, Busy> {
    if run.shadow {
        return Ok(None);
    }
    let mut event = blank(run, root.to_string_lossy().into_owned());
    event.key = key.into();
    let start = Instant::now();
    let _guard = match store.batch_lock(key, retry) {
        Ok(lock) => lock,
        Err(std::fs::TryLockError::WouldBlock) => return Err(Busy),
        Err(std::fs::TryLockError::Error(_)) => return Ok(None),
    };
    event.waited_ms = start.elapsed().as_millis() as u64;
    Ok(under_lock(
        run,
        store,
        root,
        key,
        position,
        event,
        &Memo::new(),
    ))
}

/// The batch has moved to the worktree root, so its Git prefix is empty.
fn under_lock(
    run: &Run,
    store: &Store,
    root: &Path,
    key: &str,
    position: Position,
    mut event: Event,
    fresh: &Memo,
) -> Option<Event> {
    let record = store.get(key)?;
    if record.validity == Validity::Invalid
        || (run.outputs.is_empty() && !record.outputs.is_empty())
        || identify_in(run, root, fresh, "").ok()?.key != key
        || store.ran_since(&run.check, position).ok()?
    {
        return None;
    }
    reuse(store, root, &record, &mut event).ok()?;
    store.log(&event).ok()?;
    Some(event)
}

fn log(store: &Store, event: &Event, handoff: Option<&Path>) {
    if let Some(handoff) = handoff {
        check::report(handoff, event);
    }
    if let Err(e) = store.log(event) {
        say!("cat-tool: cannot write the log: {e}");
    }
}

fn save(
    run: &Run,
    store: &Store,
    root: &Path,
    found: Identified,
    duration_ms: u64,
) -> io::Result<()> {
    let undetected = if run.enforce {
        "files outside the repository, folders it lists, files it only looks for, the clock \
         and randomness are not detected"
    } else {
        "undeclared files and folders, network, clock and randomness are not detected"
    };
    let mut limits = vec![undetected.to_string()];
    if !run.skip.is_empty() {
        limits.push(format!("changes in {} are ignored", run.skip.join(", ")));
    }
    let record = Record {
        schema: SCHEMA,
        check: run.check.clone(),
        status: "pass".into(),
        evidence: Evidence {
            class: "supported".into(),
            basis: if run.enforce {
                "inputs declared by the caller; other repository files and the network refused"
            } else {
                "inputs declared by the caller, not observed or enforced"
            }
            .into(),
        },
        validity: Validity::Valid,
        authority: "informational".into(),
        identity: Identity {
            program: fingerprint::combine(&found.program),
            inputs: fingerprint::combine(&found.inputs),
        },
        toolchain: found.toolchain,
        provenance: Provenance {
            revision: git(&["rev-parse", "HEAD"]).unwrap_or_default(),
            worktree: worktree(),
            recorded_at_ms: now(),
            duration_ms,
            command: run.command.clone(),
        },
        limits,
        parts: found.program.into_iter().chain(found.inputs).collect(),
        outputs: store::outputs(root, &run.outputs)?,
    };
    store.put(&found.key, root, &record)
}

/// Names what differs from the closest earlier pass of this check.
fn changed(closest: &Record, names: &[String]) -> String {
    if names.is_empty() {
        return "the earlier pass is no longer stored".into();
    }
    let more = match names.len().saturating_sub(3) {
        0 => String::new(),
        more => format!(" and {more} more"),
    };
    format!(
        "{}{more} changed since {}",
        names[..names.len().min(3)].join(", "),
        describe(closest)
    )
}

fn describe(record: &Record) -> String {
    let place = PathBuf::from(&record.provenance.worktree);
    let place = place
        .file_name()
        .map_or("?".into(), |name| name.to_string_lossy());
    let minutes = now().saturating_sub(record.provenance.recorded_at_ms) / 60_000;
    format!("the pass in {place} {minutes} min ago")
}

fn why(args: &[String]) -> Result<ExitCode, String> {
    let json = args.iter().any(|arg| arg == "--json");
    let check = args
        .iter()
        .find(|arg| !arg.starts_with("--"))
        .ok_or(USAGE)?;
    let store = open_store().map_err(|e| e.to_string())?;
    let here = worktree();
    let events = store.events();
    let mut own = events.iter().rev().filter(|event| event.check == *check);
    let last = own
        .clone()
        .find(|event| event.worktree == here)
        .or_else(|| own.next())
        .ok_or(format!("{check}: nothing is on record"))?;
    let record = store.get(&last.key);
    if json {
        out!("{:#}", result(last, record.as_ref()));
        return Ok(ExitCode::SUCCESS);
    }
    out!("{check} {}: {}", last.decision, last.status);
    out!("  because   {}", last.reason);
    if let Some(record) = record {
        out!(
            "  evidence  {}: {}",
            record.evidence.class,
            record.evidence.basis
        );
        for limit in &record.limits {
            out!("  limit     {limit}");
        }
    }
    Ok(ExitCode::SUCCESS)
}

/// One result in the published format: the decision, and the record it rests on.
/// Without a saved record CAT cannot say what the run established.
fn result(last: &Event, record: Option<&Record>) -> serde_json::Value {
    let mut value = record.map_or_else(
        || serde_json::json!({ "schema": SCHEMA, "check": last.check, "validity": "unknown" }),
        |record| serde_json::json!(record),
    );
    value["status"] = last.status.as_str().into();
    value["decision"] = last.decision.as_str().into();
    value["reason"] = last.reason.as_str().into();
    value
}

fn stats(args: &[String]) -> Result<ExitCode, String> {
    let by_input = match args {
        [] => false,
        [only] if only == "--changed" => true,
        _ => return Err(format!("stats takes only --changed\n\n{USAGE}")),
    };
    let store = open_store().map_err(|e| e.to_string())?;
    let events = store.events();
    if by_input {
        changed_inputs(&events);
        return Ok(ExitCode::SUCCESS);
    }
    let mut checks: Vec<&str> = events.iter().map(|event| event.check.as_str()).collect();
    checks.sort_unstable();
    checks.dedup();
    out!("check\tran\treused\tunknown\tmixed\tshadow agreed\tshadow disagreed\tminutes run\tminutes avoided");
    for check in checks {
        let own: Vec<&Event> = events.iter().filter(|event| event.check == check).collect();
        let count = |test: &dyn Fn(&Event) -> bool| own.iter().filter(|event| test(event)).count();
        let minutes = |get: &dyn Fn(&Event) -> u64| {
            own.iter().map(|event| get(event)).sum::<u64>() as f64 / 60_000.0
        };
        // Inputs that both passed and failed: a flaky check or an undeclared input.
        let keys = |status: &str| -> BTreeSet<&str> {
            own.iter()
                .filter(|event| event.status == status && !event.key.is_empty())
                .map(|event| event.key.as_str())
                .collect()
        };
        let mixed: Vec<&str> = keys("pass").intersection(&keys("fail")).copied().collect();
        out!(
            "{check}\t{}\t{}\t{}\t{}\t{}\t{}\t{:.1}\t{:.1}",
            count(&|event| event.decision == "ran"),
            own.iter()
                .filter(|event| event.decision == "reused")
                .map(|event| event.times)
                .sum::<u64>(),
            count(&|event| event.unknown),
            mixed.len(),
            count(&|event| event.agreed == Some(true)),
            count(&|event| event.agreed == Some(false)),
            minutes(&|event| event.ran_ms),
            minutes(&|event| event.avoided_ms),
        );
    }
    Ok(ExitCode::SUCCESS)
}

/// An input that often changes alone is the one to narrow or split.
fn changed_inputs(events: &[Event]) {
    let mut counts: BTreeMap<(&str, &str), (usize, usize)> = BTreeMap::new();
    for event in events {
        for name in &event.changed {
            let (runs, alone) = counts.entry((&event.check, name)).or_default();
            *runs += 1;
            *alone += usize::from(event.changed_count == 1);
        }
    }
    let mut counts: Vec<_> = counts.into_iter().collect();
    counts.sort_by_key(|(_, count)| std::cmp::Reverse(*count));
    out!("check\tchanged\truns\tonly change");
    for ((check, name), (runs, alone)) in counts {
        out!("{check}\t{name}\t{runs}\t{alone}");
    }
}

fn load(args: &[String]) -> Result<ExitCode, String> {
    let mut seconds = 5;
    let mut json = false;
    for arg in args {
        match arg.parse() {
            Ok(value @ 1..=600) => seconds = value,
            _ if arg == "--json" => json = true,
            _ => return Err(format!("load takes 1 to 600 seconds, or --json\n\n{USAGE}")),
        }
    }
    let load = load::measure(Duration::from_secs(seconds)).map_err(|e| e.to_string())?;
    if json {
        out!("{:#}", serde_json::json!(load));
        return Ok(ExitCode::SUCCESS);
    }
    let mut rows: Vec<(&str, &load::Use)> = load
        .repositories
        .iter()
        .map(|(name, used)| (name.as_str(), used))
        .collect();
    rows.sort_by(|a, b| b.1.cores.total_cmp(&a.1.cores));
    rows.push(("not in a repository", &load.elsewhere));
    let seen: f64 = rows.iter().map(|(_, used)| used.cores).sum();
    out!(
        "{:.1} of {} cores in use, over {seconds} s",
        load.in_use.unwrap_or(seen),
        load.cores
    );
    out!("cores\tworktrees\trepository\tmostly");
    for (name, used) in rows {
        let mut programs: Vec<(&String, &f64)> = used.programs.iter().collect();
        programs.sort_by(|a, b| b.1.total_cmp(a.1));
        let programs: Vec<&str> = programs
            .iter()
            .take(3)
            .map(|(name, _)| name.as_str())
            .collect();
        out!(
            "{:.1}\t{}\t{name}\t{}",
            used.cores,
            used.worktrees.len(),
            programs.join(", ")
        );
    }
    match load.in_use {
        Some(in_use) => out!(
            "{:.1}\t-\tunknown\tnot matched to a process",
            (in_use - seen).max(0.0)
        ),
        None => {
            out!("The system's own count could not be read, so short processes are missing.")
        }
    }
    Ok(ExitCode::SUCCESS)
}
