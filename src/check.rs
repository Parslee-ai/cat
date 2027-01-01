//! Every check a repository declares in `cat.toml`, side by side.

use crate::record::Event;
use crate::store::{Position, Store};
use crate::{
    answer, answered, asked, identify_in, open_store, parse, worktree, Asked, Identified, Memo,
};
use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet, HashSet, VecDeque};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;
use std::time::Instant;

pub const FILE: &str = "cat.toml";
/// Names the files through which `check` and each `run` it starts share what
/// they know: the batch shares its initial input lookup across checks.
pub const HANDOFF: &str = "CAT_TOOL_HANDOFF";
/// Other work shares the machine, so using every processor is not the default.
const JOBS: usize = 4;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config {
    check: BTreeMap<String, Check>,
}

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Check {
    /// Given to `sh -c`, in the folder that holds `cat.toml`.
    run: String,
    #[serde(rename = "in")]
    inputs: Vec<String>,
    /// Folders it lists: their file names count, not the contents.
    #[serde(default)]
    names: Vec<String>,
    #[serde(default)]
    skip: Vec<String>,
    #[serde(default)]
    out: Vec<String>,
    #[serde(default)]
    env: Vec<String>,
    #[serde(default)]
    tools: Vec<String>,
    /// Refuse the command every other file of the repository, where possible.
    #[serde(default)]
    enforce: bool,
}

impl Check {
    fn args(&self, name: &str, shadow: bool) -> Vec<String> {
        let mut args = vec!["run".to_string(), name.to_string()];
        for (option, values) in [
            ("--in", &self.inputs),
            ("--names", &self.names),
            ("--skip", &self.skip),
            ("--out", &self.out),
            ("--env", &self.env),
            ("--tool", &self.tools),
        ] {
            for value in values {
                args.extend([option.to_string(), value.clone()]);
            }
        }
        if self.enforce && crate::sandbox::AVAILABLE {
            args.push("--enforce".into());
        }
        if shadow {
            args.push("--shadow".into());
        }
        args.extend(["--", "sh", "-c"].map(String::from));
        args.push(self.run.clone());
        args
    }
}

pub fn command(args: &[String]) -> Result<ExitCode, String> {
    let started_ms = crate::now();
    let start = Instant::now();
    let mut report_path = None;
    let (mut shadow, mut list, mut jobs, mut names) = (false, false, JOBS, Vec::new());
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--shadow" => shadow = true,
            "--list" => list = true,
            "--report" => {
                let file = rest
                    .next()
                    .filter(|f| !f.is_empty() && !f.starts_with('-'))
                    .ok_or("--report needs a new file name")?;
                if report_path.is_some() {
                    return Err("give --report only once".into());
                }
                report_path = Some(
                    std::env::current_dir()
                        .map_err(|e| e.to_string())?
                        .join(file),
                );
            }
            "--jobs" => {
                jobs = rest
                    .next()
                    .and_then(|n| n.parse().ok())
                    .filter(|n| *n > 0)
                    .ok_or("--jobs needs a number above 0")?;
            }
            other if other.starts_with('-') => return Err(format!("unknown option {other}")),
            name => names.push(name.to_string()),
        }
    }
    if list && report_path.is_some() {
        return Err("--list runs no checks to report".into());
    }
    let root = worktree();
    let root = Path::new(&root);
    // Each check runs there, and so must everything worked out for it.
    std::env::set_current_dir(root).map_err(|e| format!("{}: {e}", root.display()))?;
    let text = std::fs::read_to_string(root.join(FILE)).map_err(|e| format!("{FILE}: {e}"))?;
    let mut checks = toml::from_str::<Config>(&text)
        .map_err(|e| format!("{FILE}: {e}"))?
        .check;
    let declared = checks.len();
    if let Some(name) = names.iter().find(|name| !checks.contains_key(*name)) {
        return Err(format!("{FILE} has no check named {name}"));
    }
    if !names.is_empty() {
        checks.retain(|name, _| names.contains(name));
    }
    if checks.is_empty() {
        return Err(format!("{FILE} declares no checks"));
    }
    if list {
        for (name, check) in &checks {
            out!("{name}\t{}", check.run);
        }
        return Ok(ExitCode::SUCCESS);
    }
    let done = run_all(root, &checks, shadow, jobs);
    let elapsed_ms = start.elapsed().as_millis() as u64;
    let status = summarize(&done, elapsed_ms);
    if let Some(file) = report_path {
        // Never reconstruct a batch from event timestamps. Other invocations
        // can overlap it, and a missing handoff must remain visible.
        let results: BTreeMap<_, _> = done
            .iter()
            .map(|result| {
                let evidence = result.event.as_ref().map(|e| {
                    serde_json::json!({
                        "key": e.key,
                        "decision": e.decision,
                        "status": e.status,
                        "unknown": e.unknown,
                        "ran_ms": e.ran_ms,
                        "waited_ms": e.waited_ms,
                        "agreed": e.agreed,
                    })
                });
                (
                    &result.name,
                    serde_json::json!({"passed": result.passed, "event": evidence}),
                )
            })
            .collect();
        let report = serde_json::json!({
            "schema": 1, "started_ms": started_ms, "elapsed_ms": elapsed_ms,
            "jobs": jobs, "shadow": shadow, "declared": declared, "checks": results,
        });
        std::fs::File::create_new(&file)
            .and_then(|mut f| writeln!(f, "{report}"))
            .map_err(|e| format!("cannot save report {}: {e}", file.display()))?;
    }
    Ok(status)
}

struct Done {
    name: String,
    passed: bool,
    event: Option<Event>,
}

fn run_all(root: &Path, checks: &BTreeMap<String, Check>, shadow: bool, jobs: usize) -> Vec<Done> {
    let mut queue: Vec<(&String, &Check)> = checks.iter().collect();
    // The slowest first, so a long one is not left to run alone at the end.
    let store = open_store().ok();
    let position = store.as_ref().and_then(|s| s.log_position().ok());
    let past = store.as_ref().map(Store::runs).unwrap_or_default();
    let failed: HashSet<&str> = past
        .iter()
        .filter(|event| event.status == "fail")
        .map(|event| event.key.as_str())
        .collect();
    let random = crate::record::fails_at_random(&past);
    let usual: BTreeMap<&str, u64> = past
        .iter()
        .filter(|event| event.decision == "ran")
        .map(|event| (event.check.as_str(), event.ran_ms))
        .collect();
    queue.sort_by_key(|(name, _)| {
        std::cmp::Reverse(usual.get(name.as_str()).copied().unwrap_or(u64::MAX))
    });
    let folder = std::env::temp_dir().join(format!("cat-check-{}", std::process::id()));
    let memo = if std::fs::create_dir_all(&folder).is_ok() {
        read_once(
            root,
            checks
                .iter()
                .filter_map(|(name, check)| parse(&check.args(name, false)[1..]).ok())
                .flat_map(|run| asked(&run)),
            jobs,
        )
    } else {
        Memo::new()
    };
    let hits = match (&store, position) {
        (Some(store), Some(position))
            if !shadow
                && jobs > 1
                && queue.len() > 1
                && checks.values().all(|c| c.out.is_empty()) =>
        {
            let candidates = queue.iter().filter_map(|(name, check)| {
                if random.contains(name.as_str()) {
                    return None;
                }
                let run = parse(&check.args(name, false)[1..]).ok()?;
                let key = identify_in(&run, root, &memo, "").ok()?.key;
                (!failed.contains(key.as_str()) && store.has_record(&key)).then_some((run, key))
            });
            let hits = reuse_together(root, store, position, candidates, jobs);
            queue.retain(|(name, _)| !hits.contains_key(name.as_str()));
            hits.into_values().collect()
        }
        _ => Vec::new(),
    };
    // Offer every check once before blocking on another worktree. A busy
    // key moves to the back exactly once, so there is no polling or starvation.
    let pending = Mutex::new(
        (0..queue.len())
            .map(|i| (i, false))
            .collect::<VecDeque<_>>(),
    );
    let done = Mutex::new(hits);
    std::thread::scope(|scope| {
        for _ in 0..jobs.min(queue.len()) {
            scope.spawn(|| loop {
                let Some((turn, retry)) = pending.lock().unwrap().pop_front() else {
                    break;
                };
                let (name, check) = queue[turn];
                let handoff = folder.join(turn.to_string());
                let args = check.args(name, shadow);
                // Only a help: without it, the run reads its inputs itself and
                // says why it could not.
                let known = parse(&args[1..])
                    .ok()
                    .and_then(|run| Some((identify_in(&run, root, &memo, "").ok()?, run)));
                let reused = match (known.as_ref(), store.as_ref(), position) {
                    (Some((found, run)), Some(store), Some(position))
                        if !failed.contains(found.key.as_str())
                            && !random.contains(name.as_str()) =>
                    {
                        match answered(run, store, root, &found.key, position, retry) {
                            Ok(event) => event,
                            Err(_) => {
                                pending.lock().unwrap().push_back((turn, true));
                                continue;
                            }
                        }
                    }
                    _ => None,
                };
                let result = match reused {
                    Some(event) => {
                        let _ = writeln!(io::stdout(), "pass  reused {name}");
                        Done {
                            name: name.to_string(),
                            passed: true,
                            event: Some(event),
                        }
                    }
                    None => {
                        let known = known.map(|(found, _)| found);
                        one(root, (name, check), &args, known, &handoff)
                    }
                };
                done.lock().unwrap().push(result);
            });
        }
    });
    let _ = std::fs::remove_dir_all(&folder);
    let done = done.into_inner().unwrap();
    let named: Vec<&str> = checks.keys().map(String::as_str).collect();
    let named: Vec<&str> = named
        .into_iter()
        .filter(|name| random.contains(name))
        .collect();
    if !named.is_empty() {
        let _ = writeln!(
            io::stdout(),
            "always run, because they have passed and failed on the same inputs: {}",
            named.join(", ")
        );
    }
    done
}

/// Validate parallel hits together before any command or output restore
/// can change the tree. Only try locks here. Drop them all before the
/// queue can wait for a busy key or start a child.
fn reuse_together(
    root: &Path,
    store: &Store,
    position: Position,
    candidates: impl Iterator<Item = (crate::Run, String)>,
    jobs: usize,
) -> BTreeMap<String, Done> {
    let locked: Vec<_> = candidates
        .filter_map(|(run, key)| {
            let guard = store.batch_lock(&key, false).ok()?;
            Some((run, key, guard))
        })
        .collect();
    let mut hits = BTreeMap::new();
    if locked.is_empty() {
        return hits;
    }

    // No answer from before lock acquisition can authorize reuse.
    let fresh = read_once(root, locked.iter().flat_map(|(run, _, _)| asked(run)), jobs);
    for (run, key, _guard) in locked {
        let mut event = crate::blank(&run, root.to_string_lossy().into_owned());
        event.key.clone_from(&key);
        if let Some(event) = crate::under_lock(&run, store, root, &key, position, event, &fresh) {
            let _ = writeln!(io::stdout(), "pass  reused {}", run.check);
            hits.insert(
                run.check.clone(),
                Done {
                    name: run.check,
                    passed: true,
                    event: Some(event),
                },
            );
        }
    }
    hits
}

fn read_once(root: &Path, requests: impl Iterator<Item = Asked>, jobs: usize) -> Memo {
    let all: BTreeSet<Asked> = requests.collect();
    let all: Vec<Asked> = all.into_iter().collect();
    let next = AtomicUsize::new(0);
    let memo = Mutex::new(Memo::new());
    std::thread::scope(|scope| {
        for _ in 0..jobs {
            scope.spawn(|| {
                while let Some(ask) = all.get(next.fetch_add(1, Ordering::SeqCst)) {
                    let found = answer(root, ask).map_err(|e| e.to_string());
                    memo.lock().unwrap().insert(ask.clone(), found);
                }
            });
        }
    });
    memo.into_inner().unwrap()
}

/// What `check` already worked out for this `run`, if it did.
pub fn identity(handoff: &Path) -> Option<Identified> {
    let text = std::fs::read(handoff.with_extension("identity")).ok()?;
    serde_json::from_slice(&text).ok()
}

/// Tells `check` what this `run` decided.
pub fn report(handoff: &Path, event: &Event) {
    if let Ok(text) = serde_json::to_vec(event) {
        let _ = std::fs::write(handoff.with_extension("event"), text);
    }
}

fn one(
    root: &Path,
    (name, check): (&str, &Check),
    args: &[String],
    known: Option<Identified>,
    handoff: &PathBuf,
) -> Done {
    if let Some(found) = known.and_then(|found| serde_json::to_vec(&found).ok()) {
        let _ = std::fs::write(handoff.with_extension("identity"), found);
    }
    let output = std::env::current_exe().and_then(|tool| {
        Command::new(tool)
            .args(args)
            .env(HANDOFF, handoff)
            .current_dir(root)
            .stdin(Stdio::null())
            .output()
    });
    let (mut passed, mut printed) = match output {
        Ok(output) => {
            let mut printed = output.stdout;
            printed.extend(&output.stderr);
            (output.status.success(), printed)
        }
        Err(e) => (false, format!("cannot start: {e}\n").into_bytes()),
    };
    let mut event: Option<Event> = std::fs::read(handoff.with_extension("event"))
        .ok()
        .and_then(|text| serde_json::from_slice(&text).ok());
    let enforced = args.iter().any(|arg| arg == "--enforce");
    let mut stale = false;
    let inconclusive = event
        .as_ref()
        .is_some_and(|e| e.unknown && e.status == "unknown");
    if !passed && !inconclusive && enforced && refused(&printed) {
        if let Some((again, text)) = undeclared(root, check, event.as_mut()) {
            (passed, printed, stale) = (again, text, true);
        }
    }
    let decision = event.as_ref().map_or("ran", |event| &event.decision);
    let mut out = io::stdout().lock();
    if passed {
        let took = event.as_ref().map_or(0, |event| event.ran_ms);
        let time = if decision == "reused" {
            String::new()
        } else {
            format!(" {:.1}s", took as f64 / 1000.0)
        };
        let _ = writeln!(out, "pass  {decision:<6} {name}{time}");
    } else {
        let _ = writeln!(out, "FAIL  {decision:<6} {name}");
        let _ = out.write_all(&printed);
    }
    if stale {
        let _ = writeln!(
            out,
            "      not saved: it was refused something cat.toml does not declare. \
             Renew its entry with: cat-tool inputs --toml {name} -- {}",
            check.run
        );
    }
    drop(out);
    Done {
        name: name.into(),
        passed,
        event,
    }
}

/// How common tools report that the system refused them a file.
fn refused(printed: &[u8]) -> bool {
    let printed = String::from_utf8_lossy(printed);
    ["Operation not permitted", "PermissionError", "EPERM"]
        .iter()
        .any(|sign| printed.contains(sign))
}

/// An entry goes stale when the repository changes, and that must not fail the
/// person who changed it. The check runs again and may read any file; what it
/// finds is the answer, and is never saved.
fn undeclared(root: &Path, check: &Check, event: Option<&mut Event>) -> Option<(bool, Vec<u8>)> {
    let start = Instant::now();
    let output = crate::sandbox::offline(&check.run)
        .current_dir(root)
        .stdin(Stdio::null())
        .output()
        .ok()?;
    let passed = output.status.success();
    if let Some(event) = event {
        event.key = String::new();
        event.at_ms = crate::now();
        event.ran_ms = start.elapsed().as_millis() as u64;
        event.status = if passed { "pass" } else { "fail" }.into();
        event.unknown = true;
        event.reason = "it was refused something it does not declare".into();
        if let Ok(store) = open_store() {
            let _ = store.log(event);
        }
    }
    let mut printed = output.stdout;
    printed.extend(output.stderr);
    Some((passed, printed))
}

fn summarize(done: &[Done], took_ms: u64) -> ExitCode {
    let reused = done
        .iter()
        .filter_map(|one| one.event.as_ref())
        .filter(|event| event.decision == "reused");
    let (count, avoided) = reused.fold((0, 0), |(count, ms), event| {
        (count + 1, ms + event.avoided_ms)
    });
    let failed: Vec<&str> = done
        .iter()
        .filter(|one| !one.passed)
        .map(|one| one.name.as_str())
        .collect();
    let mut out = io::stdout();
    let _ = writeln!(
        out,
        "{} checks in {:.1}s: ran {}, reused {count} that took {:.1}s when they ran",
        done.len(),
        took_ms as f64 / 1000.0,
        done.len() - count,
        avoided as f64 / 1000.0
    );
    if failed.is_empty() {
        return ExitCode::SUCCESS;
    }
    let _ = writeln!(out, "failed: {}", failed.join(", "));
    ExitCode::FAILURE
}
