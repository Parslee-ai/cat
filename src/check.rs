//! Every check a repository declares in `cat.toml`, side by side.

use crate::record::Event;
use crate::{open_store, worktree};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::io::{self, Write};
use std::path::Path;
use std::process::{Command, ExitCode, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;
use std::time::Instant;

pub const FILE: &str = "cat.toml";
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
    let (mut shadow, mut list, mut jobs, mut names) = (false, false, JOBS, Vec::new());
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "--shadow" => shadow = true,
            "--list" => list = true,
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
    let root = worktree();
    let root = Path::new(&root);
    let text = std::fs::read_to_string(root.join(FILE)).map_err(|e| format!("{FILE}: {e}"))?;
    let mut checks = toml::from_str::<Config>(&text)
        .map_err(|e| format!("{FILE}: {e}"))?
        .check;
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
            println!("{name}\t{}", check.run);
        }
        return Ok(ExitCode::SUCCESS);
    }
    Ok(run_all(root, &checks, shadow, jobs))
}

struct Done {
    name: String,
    passed: bool,
    event: Option<Event>,
}

fn run_all(root: &Path, checks: &BTreeMap<String, Check>, shadow: bool, jobs: usize) -> ExitCode {
    let start = Instant::now();
    let mut queue: Vec<(&String, &Check)> = checks.iter().collect();
    // The slowest first, so a long one is not left to run alone at the end.
    let past = open_store().map(|store| store.events()).unwrap_or_default();
    let usual: BTreeMap<&str, u64> = past
        .iter()
        .filter(|event| event.decision == "ran")
        .map(|event| (event.check.as_str(), event.ran_ms))
        .collect();
    queue.sort_by_key(|(name, _)| {
        std::cmp::Reverse(usual.get(name.as_str()).copied().unwrap_or(u64::MAX))
    });
    let next = AtomicUsize::new(0);
    let done = Mutex::new(Vec::new());
    std::thread::scope(|scope| {
        for _ in 0..jobs.min(queue.len()) {
            scope.spawn(|| {
                while let Some((name, check)) = queue.get(next.fetch_add(1, Ordering::SeqCst)) {
                    let result = one(root, name, check, shadow);
                    done.lock().unwrap().push(result);
                }
            });
        }
    });
    let done = done.into_inner().unwrap();
    summarize(&done, start.elapsed().as_millis() as u64)
}

fn one(root: &Path, name: &str, check: &Check, shadow: bool) -> Done {
    let output = std::env::current_exe().and_then(|tool| {
        Command::new(tool)
            .args(check.args(name, shadow))
            .current_dir(root)
            .stdin(Stdio::null())
            .output()
    });
    let (passed, printed) = match output {
        Ok(output) => {
            let mut printed = output.stdout;
            printed.extend(&output.stderr);
            (output.status.success(), printed)
        }
        Err(e) => (false, format!("cannot start: {e}\n").into_bytes()),
    };
    // Ours is the newest event of this check in this checkout.
    let here = root.to_string_lossy();
    let event = open_store().ok().and_then(|store| {
        let mut events = store.events();
        events.retain(|event| event.check == name && event.worktree == here);
        events.pop()
    });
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
    drop(out);
    Done {
        name: name.into(),
        passed,
        event,
    }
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
    println!(
        "{} checks in {:.1}s: ran {}, reused {count} that took {:.1}s when they ran",
        done.len(),
        took_ms as f64 / 1000.0,
        done.len() - count,
        avoided as f64 / 1000.0
    );
    if failed.is_empty() {
        return ExitCode::SUCCESS;
    }
    println!("failed: {}", failed.join(", "));
    ExitCode::FAILURE
}
