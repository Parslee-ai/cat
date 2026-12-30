//! What a command reads, from the operating system instead of from a list
//! somebody wrote. macOS only: its sandbox needs no administrator rights.

use crate::{worktree, Run};
use std::collections::BTreeSet;
use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::time::{Duration, Instant};

pub const AVAILABLE: bool = cfg!(target_os = "macos");
const TOOL: &str = "/usr/bin/sandbox-exec";

fn quoted(path: &Path) -> io::Result<String> {
    let path = path
        .to_str()
        .ok_or_else(|| io::Error::other("a path is not UTF-8"))?;
    Ok(format!(
        "\"{}\"",
        path.replace('\\', "\\\\").replace('"', "\\\"")
    ))
}

fn top() -> io::Result<PathBuf> {
    let top = worktree();
    if top.is_empty() {
        return Err(io::Error::other("not in a Git repository"));
    }
    Path::new(&top).canonicalize()
}

/// The command, allowed to read only its declared files of this repository.
/// Folder listings and this computer's own network stay allowed.
pub fn enforced(run: &Run) -> io::Result<Command> {
    if !AVAILABLE {
        return Err(io::Error::other("only macOS is supported"));
    }
    let top = top()?;
    let here = std::env::current_dir()?.canonicalize()?;
    let mut rules = String::from(
        "(version 1)(allow default)(deny network*)\
         (allow network* (local unix-socket))(allow network-outbound (remote unix-socket))\
         (allow network-bind network-inbound (local ip \"localhost:*\"))\
         (allow network-outbound (remote ip \"localhost:*\"))",
    );
    rules += &format!(
        "(deny file-read-data (require-all (subpath {}) (vnode-type REGULAR-FILE)))",
        quoted(&top)?
    );
    for path in run.inputs.iter().chain(&run.outputs) {
        let path = path.trim_end_matches('/');
        let rule = match path.split_once('*') {
            None => format!("(subpath {})", quoted(&here.join(path))?),
            Some(_) => format!("(regex #\"{}\")", pattern(&here, path)?),
        };
        rules += &format!("(allow file-read-data {rule})");
    }
    // Git's own files hold more than a list can name, so they stay refused
    // until the caller names the answer from Git that the command depends on.
    if run.tools.iter().any(|tool| tool.starts_with("git ")) {
        rules += &format!(
            "(allow file-read-data (subpath {}))",
            quoted(&top.join(".git"))?
        );
    }
    let mut command = Command::new(TOOL);
    command.args(["-p", &rules]).args(&run.command);
    Ok(command)
}

/// `*` within one name, `**` any number of folders, as in `--in`. What a
/// matching folder holds is part of the input too.
fn pattern(here: &Path, path: &str) -> io::Result<String> {
    let here = here
        .to_str()
        .ok_or_else(|| io::Error::other("a path is not UTF-8"))?;
    if here.contains('"') || path.contains('"') {
        return Err(io::Error::other("a path holds a quote"));
    }
    let mut out = String::from("^");
    for name in here.split('/').filter(|name| !name.is_empty()) {
        out += "/";
        out += &literal(name);
    }
    for name in path.split('/') {
        if name == "**" {
            out += "(/[^/]+)*";
        } else {
            let parts: Vec<String> = name.split('*').map(literal).collect();
            out += "/";
            out += &parts.join("[^/]*");
        }
    }
    Ok(out + "(/.*)?$")
}

fn literal(text: &str) -> String {
    let mut out = String::new();
    for c in text.chars() {
        if !c.is_alphanumeric() && !matches!(c, '_' | '-' | ' ') && c.is_ascii() {
            out.push('\\');
        }
        out.push(c);
    }
    out
}

/// Prints every file of this repository the command read, one a line.
pub fn observe(args: &[String]) -> Result<ExitCode, String> {
    let Some(("--", command)) = args.split_first().map(|(a, b)| (a.as_str(), b)) else {
        return Err("inputs needs a command after --".into());
    };
    if command.is_empty() {
        return Err("inputs needs a command after --".into());
    }
    if !AVAILABLE {
        return Err("inputs works only on macOS".into());
    }
    watch(command).map_err(|e| format!("cat-tool: {e}"))
}

fn watch(command: &[String]) -> io::Result<ExitCode> {
    let top = top()?;
    let folder = std::env::temp_dir().join(format!("cat-inputs-{}", std::process::id()));
    std::fs::create_dir_all(&folder)?;
    let result = watch_in(&top, &folder.canonicalize()?, command);
    std::fs::remove_dir_all(&folder)?;
    result
}

fn watch_in(top: &Path, folder: &Path, command: &[String]) -> io::Result<ExitCode> {
    let seen = folder.join("seen");
    let filter = |path: &Path| {
        let path = path.to_string_lossy().replace('\\', "\\\\");
        format!("eventMessage CONTAINS \"{}\"", path.replace('"', "\\\""))
    };
    let mut log = Command::new("/usr/bin/log")
        .args(["stream", "--style", "compact", "--predicate"])
        .arg(format!(
            "sender == \"Sandbox\" AND ({} OR {})",
            filter(top),
            filter(folder)
        ))
        .stdout(std::fs::File::create(&seen)?)
        .stderr(Stdio::null())
        .spawn()?;
    let result = (|| {
        // A read of a marker, seen in the log, shows it was listening before
        // the command began and had caught up after it ended.
        mark(folder, &seen, "before")?;
        let rules = format!(
            "(version 1)(allow default)(allow file-read-data (subpath {}) (with report))",
            quoted(top)?
        );
        let status = Command::new(TOOL)
            .args(["-p", &rules])
            .args(command)
            .status()?;
        mark(folder, &seen, "after")?;
        Ok::<_, io::Error>(status)
    })();
    let _ = log.kill();
    let _ = log.wait();
    let status = result?;
    let text = String::from_utf8_lossy(&std::fs::read(&seen)?).into_owned();
    let start = format!("{}/", top.display());
    let mut files = BTreeSet::new();
    for line in text.lines() {
        let read = line
            .split_once(" allow file-read-data ")
            .and_then(|(_, path)| path.strip_prefix(&start));
        if let Some(path) = read {
            if !top.join(path).is_dir() {
                files.insert(path.to_string());
            }
        }
    }
    let git = files.iter().any(|path| path.starts_with(".git/"));
    for path in files.iter().filter(|path| !path.starts_with(".git/")) {
        println!("{path}");
    }
    if git {
        eprintln!("cat-tool: it also read Git's own files, so commits and the index are inputs");
    }
    Ok(ExitCode::from(
        u8::try_from(status.code().unwrap_or(1)).unwrap_or(1),
    ))
}

fn mark(folder: &Path, seen: &Path, name: &str) -> io::Result<()> {
    let file = folder.join(name);
    std::fs::write(&file, "")?;
    let rules = format!(
        "(version 1)(allow default)(allow file-read-data (literal {}) (with report))",
        quoted(&file)?
    );
    let end = Instant::now() + Duration::from_secs(20);
    while Instant::now() < end {
        Command::new(TOOL)
            .args(["-p", &rules, "/bin/cat"])
            .arg(&file)
            .stdout(Stdio::null())
            .status()?;
        std::thread::sleep(Duration::from_millis(300));
        let text = std::fs::read(seen)?;
        if String::from_utf8_lossy(&text).contains(&*file.to_string_lossy()) {
            return Ok(());
        }
    }
    Err(io::Error::other("the system log did not report in time"))
}
