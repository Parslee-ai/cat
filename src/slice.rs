//! Runs the tests someone asked for, compiling only the files they need.
//!
//! The rest of the test project is left out of one build, kept apart from the
//! ordinary one. A file left out by mistake stops the build or the ordinary
//! command runs instead; it must not turn into a pass.

use crate::csharp::{self, File};
use sha2::{Digest as _, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{self, BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, SystemTime};

/// Methods the compiler calls for syntax that doesn't name them.
const UNNAMED: [&str; 17] = [
    "Add",
    "Cast",
    "Deconstruct",
    "GetAsyncEnumerator",
    "GetAwaiter",
    "GetEnumerator",
    "GetPinnableReference",
    "GroupBy",
    "GroupJoin",
    "Join",
    "OrderBy",
    "OrderByDescending",
    "Select",
    "SelectMany",
    "ThenBy",
    "ThenByDescending",
    "Where",
];

/// Less source than this left out saves less than arranging it costs.
const WORTHWHILE: u64 = 1_000_000;

/// How often a slice is tried while its files keep changing.
const ATTEMPTS: usize = 3;

type Files = BTreeMap<PathBuf, File>;

/// Which tests a `--filter` can select. `Any` is every test, for the parts
/// that a file's text can't settle.
#[derive(Debug, PartialEq)]
enum Filter {
    Any,
    Name(Vec<String>),
    And(Box<Filter>, Box<Filter>),
    Or(Box<Filter>, Box<Filter>),
}

impl Filter {
    fn parse(text: &str) -> Option<Filter> {
        let mut tokens = vec![String::new()];
        let mut chars = text.chars();
        while let Some(next) = chars.next() {
            if matches!(next, '(' | ')' | '&' | '|') {
                tokens.extend([next.to_string(), String::new()]);
            } else if let Some(last) = tokens.last_mut() {
                last.push(if next == '\\' { chars.next()? } else { next });
            }
        }
        tokens.retain(|token| !token.trim().is_empty());
        let mut rest = tokens.as_slice();
        let filter = Self::any_of(&mut rest)?;
        rest.is_empty().then_some(filter)
    }

    fn any_of(rest: &mut &[String]) -> Option<Filter> {
        let mut left = Self::all_of(rest)?;
        while rest.first().is_some_and(|token| token == "|") {
            *rest = &rest[1..];
            left = Filter::Or(Box::new(left), Box::new(Self::all_of(rest)?));
        }
        Some(left)
    }

    fn all_of(rest: &mut &[String]) -> Option<Filter> {
        let mut left = Self::one(rest)?;
        while rest.first().is_some_and(|token| token == "&") {
            *rest = &rest[1..];
            left = Filter::And(Box::new(left), Box::new(Self::one(rest)?));
        }
        Some(left)
    }

    fn one(rest: &mut &[String]) -> Option<Filter> {
        let (token, after) = rest.split_first()?;
        *rest = after;
        if token == "(" {
            let inner = Self::any_of(rest)?;
            let (close, after) = rest.split_first()?;
            *rest = after;
            return (close == ")").then_some(inner);
        }
        if matches!(token.as_str(), ")" | "&" | "|") {
            return None;
        }
        let name = match token.find(['=', '~', '!']) {
            None => token.as_str(),
            Some(at) if token[..at].trim() == "FullyQualifiedName" => {
                match token[at..].strip_prefix(['=', '~']) {
                    Some(name) => name,
                    None => return Some(Filter::Any),
                }
            }
            Some(_) => return Some(Filter::Any),
        };
        // Arguments are no part of a name in the source.
        let name = name.split('(').next()?.to_lowercase();
        let parts = name
            .split(|c: char| !(c.is_alphanumeric() || c == '_'))
            .filter(|part| !part.is_empty());
        Some(Filter::Name(parts.map(String::from).collect()))
    }

    fn may_select(&self, labels: &[&BTreeSet<String>]) -> bool {
        match self {
            Filter::Any => true,
            Filter::Name(parts) => parts.iter().all(|part| {
                labels
                    .iter()
                    .any(|labels| labels.iter().any(|label| label.contains(part.as_str())))
            }),
            Filter::And(left, right) => left.may_select(labels) && right.may_select(labels),
            Filter::Or(left, right) => left.may_select(labels) || right.may_select(labels),
        }
    }
}

/// The files that declare each name.
fn owners(files: &Files, names: fn(&File) -> &BTreeSet<String>) -> BTreeMap<&str, Vec<&PathBuf>> {
    let mut owners: BTreeMap<&str, Vec<&PathBuf>> = BTreeMap::new();
    for (path, file) in files {
        for name in names(file) {
            owners.entry(name).or_default().push(path);
        }
    }
    owners
}

/// Everything reachable from `start` by the names `next` gives for a file.
fn reach<'a>(
    files: &'a Files,
    start: Vec<&'a PathBuf>,
    next: impl Fn(&'a File) -> Vec<&'a PathBuf>,
) -> BTreeSet<&'a PathBuf> {
    let mut seen: BTreeSet<&PathBuf> = start.iter().copied().collect();
    let mut todo = start;
    while let Some(path) = todo.pop() {
        for found in next(&files[path]) {
            if seen.insert(found) {
                todo.push(found);
            }
        }
    }
    seen
}

/// Whether two arguments spell one name, qualified to a different depth.
fn same_name(one: &str, other: &str) -> bool {
    let ends = |long: &str, short: &str| {
        long.strip_suffix(short)
            .is_some_and(|rest| rest.is_empty() || rest.ends_with('.') && short.contains('.'))
    };
    ends(one, other) || ends(other, one)
}

/// The files to compile for these tests, or why it can't be told.
fn needed<'a>(files: &'a Files, filter: &Filter) -> Result<BTreeSet<&'a PathBuf>, String> {
    let types = owners(files, |file| &file.types);
    let extensions = owners(files, |file| &file.extensions);
    let defines = owners(files, |file| &file.defines);
    let named = |names: &'a BTreeSet<String>| {
        names
            .iter()
            .filter_map(|name| types.get(name.as_str()))
            .flatten()
            .copied()
    };
    // A test's name can come from a class here and a method it inherits.
    let selected: Vec<&PathBuf> = files
        .keys()
        .filter(|path| {
            let family = reach(files, vec![path], |file| named(&file.bases).collect());
            let labels: Vec<_> = family.iter().map(|path| &files[*path].labels).collect();
            filter.may_select(&labels)
        })
        .collect();
    if selected.is_empty() {
        return Err("no file here seems to hold those tests".into());
    }
    let always = files
        .iter()
        .filter(|(_, file)| {
            file.global || UNNAMED.iter().any(|name| file.extensions.contains(*name))
        })
        .map(|(path, _)| path);
    let start = selected.into_iter().chain(always).collect();
    let needed = reach(files, start, |file| {
        let mut found: Vec<&PathBuf> = named(&file.mentions).collect();
        for name in &file.mentions {
            found.extend(extensions.get(name.as_str()).into_iter().flatten());
        }
        for join in &file.joins {
            let matches = defines.iter().filter(|(text, _)| same_name(text, join));
            let before = found.len();
            found.extend(matches.flat_map(|(_, paths)| paths));
            // `Shared.Name` leads to the class `Shared`, which defines it.
            let named = csharp::words(join)
                .filter_map(|word| types.get(word))
                .flatten()
                .any(|path| !files[*path].defines.is_empty());
            if found.len() == before && !named {
                // One text can only equal another through a constant.
                let literal = join.starts_with('"');
                let others = defines
                    .iter()
                    .filter(|(text, _)| !(literal && text.starts_with('"')));
                found.extend(others.flat_map(|(_, paths)| paths));
            }
        }
        found
    });
    for path in &needed {
        let file = &files[*path];
        if file.reflects || named(&file.inspects).next().is_some() {
            return Err(format!(
                "{} looks through the compiled tests themselves",
                path.display()
            ));
        }
    }
    Ok(needed)
}

fn sources(folder: &Path, found: &mut Vec<PathBuf>) -> io::Result<()> {
    for entry in fs::read_dir(folder)? {
        let entry = entry?;
        let path = entry.path();
        if fs::metadata(&path)?.is_dir() {
            let name = entry.file_name();
            if name != "bin" && name != "obj" {
                sources(&path, found)?;
            }
        } else if path.extension().is_some_and(|kind| kind == "cs") {
            found.push(path);
        }
    }
    Ok(())
}

type Digest = [u8; 32];

fn digest(text: &[u8]) -> Digest {
    Sha256::digest(text).into()
}

fn read_all<T: Send>(
    folder: &Path,
    take: impl Fn(&[u8]) -> T + Sync,
) -> io::Result<BTreeMap<PathBuf, T>> {
    let mut paths = Vec::new();
    sources(folder, &mut paths)?;
    let next = AtomicUsize::new(0);
    let read = || -> io::Result<Vec<(PathBuf, T)>> {
        let mut files = Vec::new();
        while let Some(path) = paths.get(next.fetch_add(1, Ordering::Relaxed)) {
            files.push((path.clone(), take(&fs::read(path)?)));
        }
        Ok(files)
    };
    let workers = std::thread::available_parallelism().map_or(1, |n| n.get().min(8));
    std::thread::scope(|scope| {
        let workers: Vec<_> = (0..workers).map(|_| scope.spawn(read)).collect();
        let mut files = BTreeMap::new();
        for worker in workers {
            files.extend(
                worker
                    .join()
                    .map_err(|_| io::Error::other("a reader stopped"))??,
            );
        }
        Ok(files)
    })
}

impl Plan {
    /// The files to compile, and what they held.
    fn compiled(&self) -> impl Iterator<Item = (&PathBuf, &Digest)> {
        self.digests
            .iter()
            .filter(|(path, _)| !self.left_out.contains_key(*path))
    }
}

struct Plan {
    /// What every file held when the choice was made.
    digests: BTreeMap<PathBuf, Digest>,
    project: PathBuf,
    folder: PathBuf,
    left_out: BTreeMap<PathBuf, File>,
}

fn request(command: &[String]) -> Result<(String, PathBuf), String> {
    let words: Vec<&str> = command.iter().map(String::as_str).collect();
    let ["dotnet", "test", rest @ ..] = words.as_slice() else {
        return Err("only `dotnet test` can be narrowed so far".into());
    };
    let mut filter = None;
    let mut target = None;
    let mut at = 0;
    while let Some(word) = rest.get(at) {
        at += 1;
        let lower = word.to_lowercase();
        if *word == "--" {
            break;
        }
        if let Some(text) = word.strip_prefix("--filter=") {
            filter = Some(text);
        } else if *word == "--filter" {
            filter = rest.get(at).copied();
            at += 1;
        } else if ["--no-build", "-o", "--output", "--artifacts-path"]
            .iter()
            .any(|option| word.split('=').next() == Some(*option))
            || [
                "outdir",
                "outputpath",
                "intermediateoutputpath",
                "custombefore",
            ]
            .iter()
            .any(|name| lower.contains(name))
        {
            return Err(format!("{word} chooses which build to use"));
        } else if !word.starts_with('-') && target.is_none() {
            let path = Path::new(word);
            if path.is_dir() || path.extension().is_some_and(|kind| kind == "csproj") {
                target = Some(path);
            } else if path.is_file() {
                return Err(format!("{word} is not one C# project"));
            }
        }
    }
    let filter = filter.ok_or("no --filter says which tests are wanted")?;
    Ok((filter.into(), project(target.unwrap_or(Path::new(".")))?))
}

fn plan(filter: &str, project: PathBuf) -> Result<Plan, String> {
    let filter = Filter::parse(filter).ok_or("the --filter could not be read")?;
    let folder = project
        .parent()
        .ok_or("the project has no folder")?
        .to_path_buf();
    let text = fs::read_to_string(&project).map_err(|e| format!("{}: {e}", project.display()))?;
    if text.contains("<TargetFrameworks>") {
        return Err("the project is built for several frameworks".into());
    }
    let read = read_all(&folder, |text| {
        (digest(text), csharp::read(&String::from_utf8_lossy(text)))
    });
    let mut digests = BTreeMap::new();
    let mut files = Files::new();
    for (path, (digest, file)) in read.map_err(|e| format!("{}: {e}", folder.display()))? {
        digests.insert(path.clone(), digest);
        files.insert(path, file);
    }
    let needed: BTreeSet<PathBuf> = needed(&files, &filter)?.into_iter().cloned().collect();
    if needed.len() * 2 > files.len() {
        return Err(format!(
            "they need {} of its {} files",
            needed.len(),
            files.len()
        ));
    }
    files.retain(|path, _| !needed.contains(path));
    let size = |path: &PathBuf| fs::metadata(path).map_or(0, |file| file.len());
    if files.keys().map(size).sum::<u64>() < WORTHWHILE {
        return Err("the project is small enough to compile whole".into());
    }
    Ok(Plan {
        digests,
        project,
        folder,
        left_out: files,
    })
}

fn project(target: &Path) -> Result<PathBuf, String> {
    let target = fs::canonicalize(target).map_err(|e| format!("{}: {e}", target.display()))?;
    if target.is_file() {
        return Ok(target);
    }
    let mut projects: Vec<PathBuf> = fs::read_dir(&target)
        .map_err(|e| format!("{}: {e}", target.display()))?
        .flatten()
        .map(|entry| entry.path())
        .filter(|path| {
            path.extension()
                .and_then(|kind| kind.to_str())
                .is_some_and(|kind| kind.ends_with("proj") || kind == "sln" || kind == "slnx")
        })
        .collect();
    match (projects.pop(), projects.is_empty()) {
        (Some(only), true) if only.extension().is_some_and(|kind| kind == "csproj") => Ok(only),
        _ => Err(format!("{} does not hold one C# project", target.display())),
    }
}

fn escape(text: &str) -> String {
    let mut out = String::new();
    for c in text.chars() {
        match c {
            '&' => out += "&amp;",
            '<' => out += "&lt;",
            '"' => out += "&quot;",
            '%' | '$' | '@' | '\'' | ';' | '?' | '*' | '(' | ')' => {
                out += &format!("%{:02X}", u32::from(c));
            }
            c => out.push(c),
        }
    }
    out
}

/// Tells MSBuild what to leave out, changing nothing in the project itself.
/// Its output is as deep as `bin/Debug/net`, for tests that look upwards.
fn targets(plan: &Plan, generation: &str) -> String {
    let project = escape(&plan.project.to_string_lossy());
    let mut text = format!(
        "<Project>\n  <PropertyGroup Condition=\"'$(MSBuildProjectFullPath)' == '{project}'\">\n\
         \x20   <CatSlicedBuild>true</CatSlicedBuild>\n    <IntermediateOutputPath>obj/cat/obj/</IntermediateOutputPath>\n\
         \x20   <OutDir>obj/cat/bin/</OutDir>\n  </PropertyGroup>\n\
         \x20 <Target Name=\"CatSlice\" BeforeTargets=\"BeforeBuild\" \
         Condition=\"'$(MSBuildProjectFullPath)' == '{project}'\">\n    <Error Condition=\"'$(CatSliceGeneration)' != '{generation}'\" Text=\"CAT_SLICE_GUARD_MISSING\" />\n    <ItemGroup>\n"
    );
    // One list: MSBuild goes through every file again for each `Remove`.
    let left_out: Vec<String> = plan
        .left_out
        .keys()
        .map(|path| path.strip_prefix(&plan.folder).unwrap_or(path))
        .map(|path| escape(&path.to_string_lossy()))
        .collect();
    text += &format!("      <Compile Remove=\"{}\" />\n", left_out.join(";"));
    text + "    </ItemGroup>\n  </Target>\n</Project>\n"
}

/// Whether a build error can come from a file having been left out: it is in
/// this project and speaks of something one of those files declares.
fn blames_slice(line: &str, plan: &Plan) -> bool {
    let Some((_, message)) = line.split_once(": error ") else {
        return false;
    };
    // The compiler quotes the names it could not make sense of.
    message
        .split('\'')
        .skip(1)
        .step_by(2)
        .flat_map(csharp::words)
        .any(|word| {
            plan.left_out.values().any(|file| {
                file.types.contains(word)
                    || file.extensions.contains(word)
                    || file.mentions.contains(word) && file.labels.contains(&word.to_lowercase())
            })
        })
}

/// Whether the answer is about the files as they are now: the same choice, and
/// the same contents in every file compiled. An edit made during the run could
/// otherwise pass on a mixture that never existed.
fn still_holds(plan: &Plan, filter: &str) -> bool {
    read_all(&plan.folder, digest).is_ok_and(|now| now == plan.digests)
        || self::plan(filter, plan.project.clone())
            .is_ok_and(|again| again.compiled().eq(plan.compiled()))
}

fn ordinary(command: &[String]) -> Result<ExitCode, String> {
    let status = Command::new(&command[0])
        .args(&command[1..])
        .status()
        .map_err(|e| format!("{}: {e}", command[0]))?;
    Ok(exit(status.code()))
}

fn exit(code: Option<i32>) -> ExitCode {
    ExitCode::from(code.and_then(|code| u8::try_from(code).ok()).unwrap_or(1))
}

pub fn command(args: &[String]) -> Result<ExitCode, String> {
    let command = match args.first().map(String::as_str) {
        Some("--") if args.len() > 1 => &args[1..],
        _ => return Err("slice needs a command after --".into()),
    };
    let as_it_is = |why: &str| {
        say!("cat-tool: running it as it is: {why}");
        ordinary(command)
    };
    let (filter, project) = match request(command) {
        Ok(found) => found,
        Err(why) => return as_it_is(&why),
    };
    let folder = project.with_file_name("obj/cat");
    // The files are read only once it's this run's turn.
    let lock = fs::create_dir_all(&folder).and_then(|()| {
        let lock = fs::File::create(folder.join("lock"))?;
        lock.lock()?;
        Ok(lock)
    });
    let _lock = match lock {
        Ok(lock) => lock,
        Err(e) => return as_it_is(&format!("{}: {e}", folder.display())),
    };
    for _ in 0..ATTEMPTS {
        let plan = match plan(&filter, project.clone()) {
            Ok(plan) => plan,
            Err(why) => return as_it_is(&why),
        };
        match run(command, &plan, &folder)? {
            Outcome::Doubt(why) => return as_it_is(&why),
            Outcome::Passed if !still_holds(&plan, &filter) => {
                say!("cat-tool: files changed meanwhile, so the result above doesn't count");
            }
            Outcome::Passed => return Ok(concluded(&plan, Some(0))),
            Outcome::Failed(code) => return Ok(concluded(&plan, code)),
        }
    }
    as_it_is("the files keep changing")
}

fn concluded(plan: &Plan, code: Option<i32>) -> ExitCode {
    say!(
        "cat-tool: the other {} files were not compiled. This slice leaves the ordinary test assembly untouched. Rebuild it before using --no-build.",
        plan.left_out.len()
    );
    exit(code)
}

enum Outcome {
    Passed,
    Failed(Option<i32>),
    /// Leaving files out may have changed the answer.
    Doubt(String),
}

/// MSBuild compares dates, and takes an edit that kept an old one for no edit.
/// Without its assembly it compiles again.
fn forget_other_contents(plan: &Plan, folder: &Path) -> io::Result<()> {
    let mut kept = Sha256::new();
    for (_, digest) in plan.compiled() {
        kept.update(digest);
    }
    let kept = kept.finalize();
    let (record, built) = (folder.join("compiled"), folder.join("obj"));
    if fs::read(&record).is_ok_and(|last| last == kept[..]) {
        return Ok(());
    }
    if built.is_dir() {
        for entry in fs::read_dir(built)? {
            let path = entry?.path();
            if path.extension().is_some_and(|kind| kind == "dll") {
                fs::remove_file(path)?;
            }
        }
    }
    fs::write(record, kept)
}

// SDK projects import obj/<project>.csproj.*.targets even for --no-build.
// Publish before compiling, including for slices that fail. A build that
// started earlier cannot acknowledge a generation it never imported.
fn guard(plan: &Plan, folder: &Path) -> io::Result<String> {
    let name = plan.project.file_name().unwrap().to_string_lossy();
    let path = plan.folder.join("obj").join(format!("{name}.cat.targets"));
    let template = include_str!("slice_guard.targets");
    let (prefix, suffix) = template.split_once("@GENERATION@").unwrap();
    match fs::read_to_string(&path) {
        Ok(previous) if !previous.starts_with(prefix) || !previous.ends_with(suffix) => {
            return Err(io::Error::other("unexpected contents in CAT guard file"));
        }
        Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    let epoch = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_err(io::Error::other)?;
    let generation = format!("{}-{}", std::process::id(), epoch.as_nanos());
    let tmp = folder.join(format!("guard-{generation}.tmp"));
    let mut file = fs::File::create_new(&tmp)?;
    write!(file, "{prefix}{generation}{suffix}")?;
    // An import with a new timestamp would force even an unchanged ordinary
    // test project to recompile. The guard affects admission only.
    file.set_modified(SystemTime::UNIX_EPOCH + Duration::from_secs(1_000_000_000))?;
    drop(file);
    fs::rename(tmp, path)?;
    Ok(generation)
}

fn run(command: &[String], plan: &Plan, folder: &Path) -> Result<Outcome, String> {
    let generation = match guard(plan, folder) {
        Ok(generation) => generation,
        Err(e) => return Ok(Outcome::Doubt(format!("cannot prepare slice guard: {e}"))),
    };
    if let Err(e) = forget_other_contents(plan, folder) {
        return Ok(Outcome::Doubt(format!("{}: {e}", folder.display())));
    }
    // Every project reads this file, and would be compiled again if it were
    // newer than its output. MSBuild notices a changed list by itself.
    let written = fs::File::create(folder.join("slice.targets")).and_then(|mut file| {
        file.write_all(targets(plan, &generation).as_bytes())?;
        file.set_modified(SystemTime::UNIX_EPOCH + Duration::from_secs(1_000_000_000))
    });
    if let Err(e) = written {
        return Ok(Outcome::Doubt(format!("{}: {e}", folder.display())));
    }
    let total = plan.digests.len();
    say!(
        "cat-tool: compiling the {} of {total} files in this project that these tests need",
        plan.compiled().count()
    );
    let mut narrowed = command[..2].to_vec();
    narrowed.push(format!(
        "-p:CustomBeforeMicrosoftCommonTargets={}",
        folder.join("slice.targets").display()
    ));
    narrowed.extend_from_slice(&command[2..]);
    let mut child = Command::new(&narrowed[0])
        .args(&narrowed[1..])
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|e| format!("{}: {e}", narrowed[0]))?;
    let mut doubt = None;
    let mut ran = false;
    let mut stdout = io::stdout();
    for line in BufReader::new(child.stdout.take().ok_or("no output")?).split(b'\n') {
        let line = line.map_err(|e| format!("reading the output: {e}"))?;
        let _ = stdout
            .write_all(&line)
            .and_then(|()| stdout.write_all(b"\n"));
        let line = String::from_utf8_lossy(&line);
        ran |= ["Passed!  -", "Failed!  -", "Skipped! -"]
            .iter()
            .any(|summary| line.contains(summary));
        if line.contains("CAT_SLICE_GUARD_MISSING") {
            doubt = Some("this project does not import the CAT guard".into());
        } else if line.contains("No test matches") || line.contains("No test is available") {
            doubt = Some("it found no tests");
        } else if doubt.is_none() && blames_slice(&line, plan) {
            doubt = Some("the errors may come from leaving files out");
        }
    }
    let status = child.wait().map_err(|e| format!("{}: {e}", narrowed[0]))?;
    if status.success() && !ran && doubt.is_none() {
        doubt = Some("it did not say that any test ran");
    }
    Ok(match doubt.filter(|_| !ran) {
        Some(why) => Outcome::Doubt(why.into()),
        None if status.success() => Outcome::Passed,
        None => Outcome::Failed(status.code()),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_an_error_naming_something_left_out_is_blamed_on_the_slice() {
        let plan = Plan {
            digests: BTreeMap::new(),
            project: PathBuf::new(),
            folder: PathBuf::new(),
            left_out: files(&[("gone", "class Gone { void M() { for (;;) { } } }")]),
        };
        let blamed = |line: &str| blames_slice(line, &plan);
        assert!(blamed(
            "a.cs(1,2): error CS0246: The type 'Gone<X>' could not be found [a.csproj]"
        ));
        assert!(!blamed(
            "a.cs(1,2): error CS0117: 'Kept' has no definition for 'Two' [Gone.csproj]"
        ));
        assert!(!blamed("a.cs(1,2): warning CS0246: 'Gone'"));
    }

    fn files(list: &[(&str, &str)]) -> Files {
        list.iter()
            .map(|(path, text)| (PathBuf::from(path), csharp::read(text)))
            .collect()
    }

    fn chosen(files: &Files, filter: &str) -> Result<Vec<String>, String> {
        let filter = Filter::parse(filter).ok_or("unread")?;
        Ok(needed(files, &filter)?
            .iter()
            .map(|path| path.display().to_string())
            .collect())
    }

    #[test]
    fn a_filter_selects_no_fewer_files_than_it_has_tests() {
        let files = files(&[
            (
                "a",
                "namespace T.Billing; class InvoiceTests { [Fact] void Rounds() { } }",
            ),
            ("b", "namespace T.Crew; class RestTests : Shared { }"),
            (
                "base",
                "namespace T; abstract class Shared { [Fact] void Holds() { } }",
            ),
            (
                "c",
                "namespace T.Crew; class Other { class Inner { [Fact] void Deep() { } } }",
            ),
        ]);
        let got = |filter: &str| chosen(&files, filter).unwrap_or_else(|e| vec![e]);
        assert_eq!(got("FullyQualifiedName~InvoiceT"), ["a"]);
        assert_eq!(got("billing.invoicetests"), ["a"]);
        assert_eq!(
            got("FullyQualifiedName=T.Crew.RestTests.Holds"),
            ["b", "base"]
        );
        assert_eq!(got("FullyQualifiedName~Inner.Deep"), ["c"]);
        assert_eq!(got("FullyQualifiedName~Other+Inner"), ["c"]);
        assert_eq!(
            got("(Category!=Slow)&(FullyQualifiedName~Rounds|FullyQualifiedName~Deep)"),
            ["a", "c"]
        );
        assert_eq!(got("Category=Slow").len(), 4);
        assert_eq!(got("FullyQualifiedName!~Rounds").len(), 4);
        assert_eq!(got("FullyQualifiedName~Rounds\\(x: 1\\)"), ["a"]);
        assert!(chosen(&files, "FullyQualifiedName~Nothing").is_err());
        assert!(Filter::parse("(a").is_none() && Filter::parse("a||b").is_none());
    }

    #[test]
    fn what_a_file_needs_without_naming_it_is_kept() {
        let files = files(&[
            (
                "a",
                "[Collection(\"db\")] class A { void M() { x.Twice(); Helper.Go(); } }",
            ),
            (
                "ext",
                "static class E { static int Twice(this int x) => 1; }",
            ),
            ("helper", "class Helper { Deep d; }"),
            ("deep", "class Deep { }"),
            ("db", "[CollectionDefinition(\"db\")] class Db { }"),
            ("other", "[CollectionDefinition(\"net\")] class Net { }"),
            ("usings", "global using X;"),
            (
                "await",
                "static class W { static X GetAwaiter(this int x) => 1; }",
            ),
            ("unrelated", "class B { }"),
        ]);
        assert_eq!(
            chosen(&files, "FullyQualifiedName~A.M"),
            Ok(["a", "await", "db", "deep", "ext", "helper", "usings"]
                .map(String::from)
                .into())
        );
    }

    #[test]
    fn a_shared_setup_is_found_however_it_is_spelled() {
        let definition = "[CollectionDefinition(Name, Parallel = false)] class Db { const string Name = \"db\"; }";
        let files = files(&[
            ("a", "[Collection(T.Db.Name)] class A1 { }"),
            ("b", "[Collection(\"db\")] class B1 { }"),
            ("c", "[Collection(T.Names.Net)] class C1 { }"),
            ("d", "[Collection(nameof(Db))] class D1 { }"),
            ("db", definition),
            ("names", "class Names { }"),
            ("net", "[CollectionDefinition(Names.Net)] class N { }"),
            ("web", "[CollectionDefinition(\"web\")] class Web { }"),
        ]);
        let got = |filter: &str| chosen(&files, filter).unwrap_or_else(|e| vec![e]);
        assert_eq!(got("FullyQualifiedName~A1"), ["a", "db"]);
        assert_eq!(got("FullyQualifiedName~C1"), ["c", "names", "net"]);
        assert_eq!(got("FullyQualifiedName~D1"), ["d", "db"]);
        assert_eq!(
            chosen(&files, "B1").map(|got| got.contains(&"db".into())),
            Ok(true)
        );
    }

    #[test]
    fn a_test_that_looks_through_the_tests_is_not_narrowed() {
        let files = files(&[
            ("a", "class A { x = typeof(A).Assembly; }"),
            ("b", "class B { x = typeof(Elsewhere).Assembly; }"),
            ("c", "class C { Scan s; }"),
            (
                "scan",
                "class Scan { x = Assembly.GetExecutingAssembly(); }",
            ),
        ]);
        assert!(chosen(&files, "FullyQualifiedName~A").is_err());
        assert_eq!(chosen(&files, "FullyQualifiedName~B"), Ok(vec!["b".into()]));
        assert!(chosen(&files, "FullyQualifiedName~C").is_err());
    }
}
