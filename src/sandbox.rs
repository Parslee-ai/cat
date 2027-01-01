//! What a command reads, from the operating system instead of from a list
//! somebody wrote. macOS only: its sandbox needs no administrator rights.

use crate::{worktree, Run};
use std::collections::{BTreeMap, BTreeSet};
use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::time::{Duration, Instant};

pub const AVAILABLE: bool = cfg!(target_os = "macos");
const TOOL: &str = "/usr/bin/sandbox-exec";
/// Together these settle what every file Git tracks holds.
const COMMIT: &str = "git rev-parse HEAD";
const EDITS: &str = "git diff HEAD";
/// Nothing beyond this computer.
const NETWORK: &str = "(deny network*)\
    (allow network* (local unix-socket))(allow network-outbound (remote unix-socket))\
    (allow network-bind network-inbound (local ip \"localhost:*\"))\
    (allow network-outbound (remote ip \"localhost:*\"))";
/// Python writes these beside what it imports.
const SKIP: &str = "__pycache__";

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

/// A shell command free to read any file, still without the network.
pub fn offline(script: &str) -> Command {
    let mut command = Command::new(TOOL);
    command.args(["-p", &format!("(version 1)(allow default){NETWORK}")]);
    command.args(["sh", "-c", script]);
    command
}

/// Whether Git tracks a file in any folder of this name. Such a folder is not
/// only what a build left behind.
fn holds_tracked(top: &Path, name: &str) -> io::Result<bool> {
    let output = Command::new("git")
        .args(["ls-files", "-z", "--"])
        .arg(format!(":(top,glob)**/{name}/**"))
        .current_dir(top)
        .output()?;
    if !output.status.success() {
        return Err(io::Error::other("Git cannot say which files it tracks"));
    }
    Ok(!output.stdout.is_empty())
}

/// Folders Git ignores that exist now, each ending with a slash.
fn ignored(top: &Path) -> io::Result<BTreeSet<String>> {
    let output = Command::new("git")
        .args(["ls-files", "-z", "--others", "--ignored"])
        .args(["--exclude-standard", "--directory"])
        .current_dir(top)
        .output()?;
    if !output.status.success() {
        return Err(io::Error::other("Git cannot say which files it ignores"));
    }
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    let folders = text
        .split_terminator('\0')
        .filter(|path| path.ends_with('/'));
    Ok(folders.map(String::from).collect())
}

/// What no answer about commits and edits covers: files Git does not track,
/// ignored ones too, and the contents of submodules.
fn unsettled(top: &Path) -> io::Result<Vec<String>> {
    let list = |options: &[&str]| -> io::Result<String> {
        let output = Command::new("git")
            .args(["ls-files", "-z"])
            .args(options)
            .current_dir(top)
            .output()?;
        if !output.status.success() {
            return Err(io::Error::other("Git cannot say which files it tracks"));
        }
        String::from_utf8(output.stdout).map_err(|_| io::Error::other("a path is not UTF-8"))
    };
    let untracked = list(&["--others", "--directory"])?;
    let mut found: Vec<String> = untracked
        .split_terminator('\0')
        .map(|path| path.trim_end_matches('/').to_string())
        .collect();
    let tracked = list(&["--stage"])?;
    let submodules = tracked
        .split_terminator('\0')
        .filter(|line| line.starts_with("160000 "))
        .filter_map(|line| Some(line.split_once('\t')?.1.to_string()));
    found.extend(submodules);
    Ok(found)
}

/// The command, allowed to read only its declared files of this repository.
/// This computer's own network stays allowed, and so do folder listings:
/// refusing those breaks programs that only ask where they are.
pub fn enforced(run: &Run) -> io::Result<Command> {
    if !AVAILABLE {
        return Err(io::Error::other("only macOS is supported"));
    }
    let top = top()?;
    let here = std::env::current_dir()?.canonicalize()?;
    let mut rules = format!("(version 1)(allow default){NETWORK}");
    rules += &format!(
        "(deny file-read-data (require-all (subpath {}) (vnode-type REGULAR-FILE)))",
        quoted(&top)?
    );
    // A command that looks at what a branch changed reads other files each time.
    let settled = |line: &str| run.tools.iter().any(|tool| tool == line);
    if settled(COMMIT) && settled(EDITS) {
        rules += &format!("(allow file-read-data (subpath {}))", quoted(&top)?);
        for path in unsettled(&top)? {
            rules += &format!(
                "(deny file-read-data (require-all (subpath {}) (vnode-type REGULAR-FILE)))",
                quoted(&top.join(path))?
            );
        }
    }
    for path in run.inputs.iter().chain(&run.outputs) {
        let path = path.trim_end_matches('/');
        let rule = match path.split_once('*') {
            None => format!("(subpath {})", quoted(&here.join(path))?),
            Some(_) => format!("(regex #\"{}\")", pattern(&here, path)?),
        };
        rules += &format!("(allow file-read-data {rule})");
    }
    // What builds leave behind is read by the next step of the same command.
    let top_text = top.to_string_lossy();
    for name in run.skip.iter().filter(|name| *name != SKIP) {
        if !holds_tracked(&top, name)? {
            rules += &format!(
                "(allow file-read-data (regex #\"^{}/(.*/)?{}/\"))",
                literal(&top_text),
                literal(name)
            );
        }
    }
    // Git's own files hold more than a list can name, so each kind stays
    // refused until the caller names an answer from Git that it can give.
    let asks = |words: &[&str]| {
        run.tools
            .iter()
            .filter(|tool| tool.starts_with("git "))
            .any(|tool| words.iter().any(|word| tool.contains(word)))
    };
    if asks(&[""]) {
        let git = top.join(".git");
        rules += &format!("(allow file-read-data (subpath {}))", quoted(&git)?);
        if !asks(&["ls-files", "status", "diff"]) {
            rules += &format!(
                "(deny file-read-data (literal {}))",
                quoted(&git.join("index"))?
            );
        }
        if !asks(&["rev-parse", "merge-base", "log", "rev-list"]) {
            rules += &format!(
                "(deny file-read-data (subpath {}))",
                quoted(&git.join("objects"))?
            );
        }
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

/// Prints what the command read, or the entry for `cat.toml` that says so.
pub fn observe(args: &[String]) -> Result<ExitCode, String> {
    let (name, command) = match args {
        [option, name, dashes, command @ ..] if option == "--toml" && dashes == "--" => {
            (Some(name), command)
        }
        [dashes, command @ ..] if dashes == "--" => (None, command),
        _ => return Err("use: cat-tool inputs [--toml <name>] -- <command>...".into()),
    };
    if command.is_empty() {
        return Err("inputs needs a command after --".into());
    }
    if !AVAILABLE {
        return Err("inputs works only on macOS".into());
    }
    watch(name, command).map_err(|e| format!("cat-tool: {e}"))
}

fn watch(name: Option<&String>, command: &[String]) -> io::Result<ExitCode> {
    let top = top()?;
    // Otherwise Git reads every file of a fresh copy to see that none changed.
    let _ = Command::new("git")
        .args(["update-index", "-q", "--refresh"])
        .stdout(Stdio::null())
        .status();
    let folder = std::env::temp_dir().join(format!("cat-inputs-{}", std::process::id()));
    std::fs::create_dir_all(&folder)?;
    let result = watch_in(&top, &folder.canonicalize()?, name.is_some(), command);
    std::fs::remove_dir_all(&folder)?;
    let (code, seen) = result?;
    match name {
        Some(name) => out!("{}", seen.entry(&top, name, command)?.trim_end()),
        None => {
            for path in &seen.files {
                out!("{path}");
            }
            for path in &seen.folders {
                out!("{path}/");
            }
            if !seen.git.is_empty() {
                eprintln!(
                    "cat-tool: it also read Git's own files, so commits or the index are inputs"
                );
            }
        }
    }
    Ok(code)
}

struct Seen {
    files: BTreeSet<String>,
    folders: BTreeSet<String>,
    /// Git's own files, from `.git`.
    git: BTreeSet<String>,
    /// Names of the folders the command made for itself, `bin` for example.
    skip: Vec<String>,
}

impl Seen {
    /// How many folders are below this one, and how many of them it listed.
    fn below(&self, top: &Path, folder: &str) -> io::Result<(usize, usize)> {
        let (mut all, mut listed) = (0, 0);
        for entry in std::fs::read_dir(top.join(folder))? {
            let entry = entry?;
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if !entry.file_type()?.is_dir()
                || self.skip.iter().any(|skip| *skip == name)
                || name == ".git"
            {
                continue;
            }
            let path = format!("{folder}/{name}");
            let (deeper, seen) = self.below(top, &path)?;
            all += 1 + deeper;
            listed += usize::from(self.folders.contains(&path)) + seen;
        }
        Ok((all, listed))
    }

    /// The answers from Git that the files it read can give: the index holds
    /// which files exist, and objects and references hold commits. `git diff`
    /// also compares every file with the index and reads none that is
    /// unchanged, so the edits not yet committed are always part of the answer.
    fn asked(&self) -> Vec<String> {
        let read = |part: &str| self.git.iter().any(|path| path.starts_with(part));
        // In a linked worktree `.git` is a file, and what Git read is unseen.
        let unseen = !self.git.is_empty() && !read(".git/");
        let index = unseen || read(".git/index") || read(".git/info");
        let commits = [".git/objects", ".git/refs", ".git/packed-refs", ".git/logs"];
        let commits = unseen || commits.into_iter().any(read);
        let mut asked = Vec::new();
        if index {
            asked.push("git ls-files".to_string());
        }
        if index || commits {
            asked.push(EDITS.into());
        }
        if commits {
            asked.push(COMMIT.into());
            if crate::git(&["rev-parse", "--verify", "origin/main"]).is_some() {
                asked.push("git merge-base HEAD origin/main".into());
            }
        }
        if asked.is_empty() && !self.git.is_empty() {
            asked.push("git config --local --get core.repositoryformatversion".into());
        }
        asked
    }

    /// A pattern replaces a list of files only where the command read most of
    /// what the pattern names. Any other new file changes the folder's names.
    fn entry(&self, top: &Path, name: &str, command: &[String]) -> io::Result<String> {
        let mut names: Vec<String> = Vec::new();
        let mut inputs = BTreeSet::new();
        let mut left = self.files.clone();
        for folder in &self.folders {
            let covered = names.iter().any(|name| {
                let above = name.strip_suffix("/**");
                above.is_some_and(|above| {
                    folder
                        .strip_prefix(above)
                        .is_some_and(|rest| rest.starts_with('/'))
                })
            });
            if covered {
                continue;
            }
            // Naming more than it listed is safe, and shorter to read.
            let (all, listed) = self.below(top, folder)?;
            let place = if listed * 2 > all {
                format!("{folder}/**")
            } else {
                folder.clone()
            };
            shorten(top, &place, &self.skip, &mut left, &mut inputs)?;
            names.push(place);
        }
        // Git or a search can choose files without listing a folder here.
        for depth in [1, 2] {
            let folders: BTreeSet<String> = left
                .iter()
                .filter(|file| file.matches('/').count() >= depth)
                .map(|file| file.split('/').take(depth).collect::<Vec<_>>().join("/"))
                .collect();
            for folder in folders {
                let place = format!("{folder}/**");
                shorten(top, &place, &self.skip, &mut left, &mut inputs)?;
            }
        }
        inputs.extend(left);
        if inputs.is_empty() {
            return Err(io::Error::other("it read no file of this repository"));
        }
        let run = match command {
            [shell, option, script] if shell.ends_with("sh") && option == "-c" => script.clone(),
            _ => command.join(" "),
        };
        let list = |items: Vec<String>| toml::Value::from(items).to_string();
        let mut out = format!("[check.{name}]\nrun = {}\n", toml::Value::from(run));
        out += &format!("in = {}\n", list(inputs.into_iter().collect()));
        if !names.is_empty() {
            out += &format!("names = {}\n", list(names));
        }
        out += &format!("skip = {}\n", list(self.skip.clone()));
        let tools = self.asked();
        if !tools.is_empty() {
            out += &format!("tools = {}\n", list(tools));
        }
        Ok(out + "enforce = true\n")
    }
}

/// Replaces files by `<place>/*.<kind>` where it read most of what that names.
fn shorten(
    top: &Path,
    place: &str,
    skip: &[String],
    left: &mut BTreeSet<String>,
    inputs: &mut BTreeSet<String>,
) -> io::Result<()> {
    let folder = place.trim_end_matches("/**");
    let mut kinds: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for file in left.iter() {
        let Some(rest) = file
            .strip_prefix(folder)
            .and_then(|rest| rest.strip_prefix('/'))
        else {
            continue;
        };
        let name = rest.rsplit('/').next().unwrap_or_default();
        if let Some((_, kind)) = name.rsplit_once('.') {
            if place != folder || rest == name {
                kinds.entry(kind.into()).or_default().push(file.clone());
            }
        }
    }
    for (kind, files) in kinds.into_iter().filter(|(_, files)| files.len() > 4) {
        let pattern = format!("{place}/*.{kind}");
        let mut all = BTreeMap::new();
        crate::fingerprint::add_pattern(top, &pattern, skip, &mut all)?;
        if files.len() * 2 > all.len() {
            for file in &files {
                left.remove(file);
            }
            inputs.insert(pattern);
        }
    }
    Ok(())
}

fn watch_in(
    top: &Path,
    folder: &Path,
    enforce: bool,
    command: &[String],
) -> io::Result<(ExitCode, Seen)> {
    let seen = folder.join("seen");
    let before = ignored(top)?;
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
            "(version 1)(allow default){}(allow file-read-data (subpath {}) (with report))",
            // The entry says the network is refused, so it is refused here too.
            if enforce { NETWORK } else { "" },
            quoted(top)?
        );
        // The log can lose a line, so one run is not enough to go by.
        let mut status = None;
        for _ in 0..2 {
            let ran = Command::new(TOOL)
                .args(["-p", &rules])
                .args(command)
                // Standard output is for the answer.
                .stdout(io::stderr())
                .status()?;
            status = Some(ran);
            if !ran.success() {
                break;
            }
        }
        mark(folder, &seen, "after")?;
        status.ok_or_else(|| io::Error::other("it did not run"))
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
            files.insert(source(top, path).unwrap_or_else(|| path.to_string()));
        }
    }
    let mut skip = vec![SKIP.to_string()];
    for made in ignored(top)?.difference(&before) {
        let made = made.trim_end_matches('/');
        let name = made.rsplit('/').next().unwrap_or(made).to_string();
        if !skip.contains(&name) && !holds_tracked(top, &name)? {
            skip.push(name);
        }
    }
    let own = |path: &String| path.starts_with(".git/") || path.trim_matches('"') == ".git";
    let git = files.iter().filter(|path| own(path)).cloned().collect();
    let (folders, files) = files
        .into_iter()
        .filter(|path| !own(path))
        .filter(|path| {
            let mut above = path.split('/');
            !above.any(|name| skip.iter().any(|skip| skip == name))
        })
        .partition(|path| top.join(path).is_dir());
    let code = ExitCode::from(u8::try_from(status.code().unwrap_or(1)).unwrap_or(1));
    Ok((
        code,
        Seen {
            files,
            folders,
            git,
            skip,
        },
    ))
}

/// Python reads its saved copy instead of the source, but only while the source
/// is unchanged, so the source is what the command depends on.
fn source(top: &Path, path: &str) -> Option<String> {
    let (folder, saved) = path.split_once(&format!("{SKIP}/"))?;
    let source = format!("{folder}{}.py", saved.split('.').next()?);
    top.join(&source).is_file().then_some(source)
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
