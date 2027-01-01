//! What a result depends on, reduced to digests.

use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;

pub fn digest(parts: &[&[u8]]) -> String {
    let mut hash = Sha256::new();
    for part in parts {
        // The length keeps ("ab", "c") and ("a", "bc") apart.
        hash.update((part.len() as u64).to_le_bytes());
        hash.update(part);
    }
    hash.finalize().iter().map(|b| format!("{b:02x}")).collect()
}

/// Each dependency by name, so two runs can be compared one by one.
pub type Parts = BTreeMap<String, String>;

pub fn combine(parts: &Parts) -> String {
    let fields: Vec<&[u8]> = parts
        .iter()
        .flat_map(|(name, digest)| [name.as_bytes(), digest.as_bytes()])
        .collect();
    digest(&fields)
}

/// Adds every file under `path`. A link is its target, never followed, so a
/// link out of the declared inputs cannot bring in an undeclared file unnoticed.
/// Inside a folder, entries named in `skip` are left out.
pub fn add_path(root: &Path, path: &str, skip: &[String], parts: &mut Parts) -> io::Result<()> {
    let full = root.join(path);
    let meta = fs::symlink_metadata(&full)
        .map_err(|e| io::Error::new(e.kind(), format!("input {path}: {e}")))?;
    if meta.is_dir() {
        // Marks the folder itself, so emptying it is a change.
        parts.insert(format!("{path}/"), "dir".into());
        for entry in fs::read_dir(&full)? {
            let name = entry?.file_name();
            let name = name
                .to_str()
                .ok_or_else(|| io::Error::other(format!("a file name in {path} is not UTF-8")))?;
            if !skip.iter().any(|skipped| skipped == name) {
                add_path(root, &format!("{path}/{name}"), skip, parts)?;
            }
        }
    } else if meta.is_symlink() {
        let target = fs::read_link(&full)?;
        let value = digest(&[b"link", target.as_os_str().as_encoded_bytes()]);
        parts.insert(path.into(), value);
    } else if meta.is_file() {
        let mode: &[u8] = if executable(&meta) { b"exec" } else { b"file" };
        parts.insert(path.into(), digest(&[mode, &fs::read(&full)?]));
    } else {
        return Err(io::Error::other(format!("input {path} is not a file")));
    }
    Ok(())
}

/// Adds the files a pattern names. `*` matches within one name and `**` any
/// number of folders. A new file that matches is a change, which listing
/// today's files would miss. Matching nothing is an error, so a mistyped
/// pattern runs the command instead of quietly watching nothing.
pub fn add_pattern(
    root: &Path,
    pattern: &str,
    skip: &[String],
    parts: &mut Parts,
) -> io::Result<()> {
    let names: Vec<&str> = pattern.split('/').collect();
    let fixed = names
        .iter()
        .position(|name| name.contains('*'))
        .unwrap_or(names.len());
    let mut found = Parts::new();
    walk_pattern(
        root,
        &names[..fixed].join("/"),
        &names[fixed..],
        skip,
        &mut found,
    )?;
    if found.is_empty() {
        return Err(io::Error::other(format!("no file matches {pattern}")));
    }
    parts.append(&mut found);
    Ok(())
}

/// Adds which entries a folder holds, not what is in them. A command that
/// lists a folder can read a file nobody had declared because it did not exist.
pub fn add_names(root: &Path, folder: &str, skip: &[String], parts: &mut Parts) -> io::Result<()> {
    let (top, below) = match folder.strip_suffix("/**") {
        Some(top) => (top, true),
        None => (folder.trim_end_matches('/'), false),
    };
    let mut names = Vec::new();
    list(&root.join(top), "", below, skip, &mut names)
        .map_err(|e| io::Error::new(e.kind(), format!("names of {top}: {e}")))?;
    names.sort();
    let fields: Vec<&[u8]> = names.iter().map(|name| name.as_bytes()).collect();
    parts.insert(format!("names in {folder}"), digest(&fields));
    Ok(())
}

fn list(
    folder: &Path,
    under: &str,
    below: bool,
    skip: &[String],
    names: &mut Vec<String>,
) -> io::Result<()> {
    for entry in fs::read_dir(folder)? {
        let entry = entry?;
        let name = entry.file_name();
        let name = name
            .to_str()
            .ok_or_else(|| io::Error::other("a file name is not UTF-8"))?;
        if name == ".git" || skip.iter().any(|skipped| skipped == name) {
            continue;
        }
        let is_folder = entry.file_type()?.is_dir();
        let path = format!("{under}{name}{}", if is_folder { "/" } else { "" });
        if is_folder && below {
            list(&entry.path(), &path, below, skip, names)?;
        }
        names.push(path);
    }
    Ok(())
}

fn walk_pattern(
    root: &Path,
    folder: &str,
    names: &[&str],
    skip: &[String],
    parts: &mut Parts,
) -> io::Result<()> {
    let Some((first, rest)) = names.split_first() else {
        return Ok(());
    };
    for entry in fs::read_dir(root.join(folder))? {
        let entry = entry?;
        let name = entry.file_name();
        let name = name
            .to_str()
            .ok_or_else(|| io::Error::other(format!("a file name in {folder} is not UTF-8")))?;
        if skip.iter().any(|skipped| skipped == name) {
            continue;
        }
        let path = if folder.is_empty() {
            name.to_string()
        } else {
            format!("{folder}/{name}")
        };
        let is_folder = entry.file_type()?.is_dir();
        if *first == "**" {
            if is_folder {
                walk_pattern(root, &path, names, skip, parts)?;
            }
            // `**` can also match no folder at all.
            if let Some((next, after)) = rest.split_first() {
                step(root, &path, name, is_folder, next, after, skip, parts)?;
            }
        } else {
            step(root, &path, name, is_folder, first, rest, skip, parts)?;
        }
    }
    Ok(())
}

#[allow(clippy::too_many_arguments)]
fn step(
    root: &Path,
    path: &str,
    name: &str,
    is_folder: bool,
    pattern: &str,
    rest: &[&str],
    skip: &[String],
    parts: &mut Parts,
) -> io::Result<()> {
    if !name_matches(pattern, name) {
        return Ok(());
    }
    if rest.is_empty() {
        return add_path(root, path, skip, parts);
    }
    if is_folder {
        return walk_pattern(root, path, rest, skip, parts);
    }
    Ok(())
}

pub fn name_matches(pattern: &str, name: &str) -> bool {
    let Some((start, rest)) = pattern.split_once('*') else {
        return pattern == name;
    };
    let Some(name) = name.strip_prefix(start) else {
        return false;
    };
    (0..=name.len())
        .filter(|at| name.is_char_boundary(*at))
        .any(|at| name_matches(rest, &name[at..]))
}

#[cfg(unix)]
fn executable(meta: &fs::Metadata) -> bool {
    use std::os::unix::fs::PermissionsExt;
    meta.permissions().mode() & 0o111 != 0
}

#[cfg(not(unix))]
fn executable(_: &fs::Metadata) -> bool {
    false
}

/// The contents of the program a command starts. Its version can stay the same
/// when it is rebuilt or replaced. Where it is installed does not matter. `None`
/// when there is none: starting it says what is wrong better than this can.
pub fn program(root: &Path, name: &str) -> io::Result<Option<String>> {
    find_program(root, name)
        .map(|path| remembered(&path))
        .transpose()
        .map_err(|e| io::Error::new(e.kind(), format!("program {name}: {e}")))
}

pub fn outside_repository(root: &Path, program: &Path) -> bool {
    let top = root.ancestors().find(|folder| folder.join(".git").exists());
    let folder = program.parent().and_then(|f| fs::canonicalize(f).ok());
    match (top.and_then(|top| fs::canonicalize(top).ok()), folder) {
        (Some(top), Some(folder)) => !folder.starts_with(top),
        _ => true,
    }
}

static PROGRAMS: OnceLock<PathBuf> = OnceLock::new();

/// Where digests of programs are kept between runs.
pub fn remember_programs_in(folder: PathBuf) {
    let _ = PROGRAMS.set(folder);
}

/// A runtime can be over 100 MB, and is read for every check that names it. Its
/// digest is kept for as long as the system says the file was not touched.
pub fn remembered(path: &Path) -> io::Result<String> {
    let before = untouched(path);
    let note = PROGRAMS
        .get()
        .map(|folder| folder.join(digest(&[path.as_os_str().as_encoded_bytes()])));
    if let (Some(before), Some(note)) = (&before, &note) {
        let text = fs::read_to_string(note).unwrap_or_default();
        if let Some((state, found)) = text.split_once('\n') {
            if state == before && found.len() == 64 {
                return Ok(found.into());
            }
        }
    }
    let bytes = match (fs::read(path), &before) {
        // `sudo` may be started but not read. What the system says of it changes
        // whenever the file does, and is enough to tell.
        (Err(e), Some(before))
            if e.kind() == io::ErrorKind::PermissionDenied
                && untouched(path).as_ref() == Some(before) =>
        {
            return Ok(digest(&[b"unreadable", before.as_bytes()]));
        }
        (bytes, _) => bytes?,
    };
    let found = digest(&[&bytes]);
    if let (Some(before), Some(note)) = (before, note) {
        if untouched(path).as_ref() == Some(&before) {
            // Only saves time, so a note that cannot be written is no error.
            let new = note.with_extension(std::process::id().to_string());
            let _ = note.parent().map(fs::create_dir_all);
            let _ = fs::write(&new, format!("{before}\n{found}"));
            let _ = fs::rename(&new, &note);
        }
    }
    Ok(found)
}

/// What the system says about a file's identity and last change. A command can
/// set the modification time back, but not the change time. `None` for a file
/// changed so recently that a second edit could carry the same time.
#[cfg(unix)]
fn untouched(path: &Path) -> Option<String> {
    use std::os::unix::fs::MetadataExt;
    const SETTLED_S: i64 = 3;
    let meta = fs::metadata(path).ok()?;
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .ok()?;
    let now = i64::try_from(now.as_secs()).ok()?;
    (meta.ctime() + SETTLED_S < now).then(|| {
        format!(
            "{} {} {} {}.{} {}.{}",
            meta.dev(),
            meta.ino(),
            meta.size(),
            meta.mtime(),
            meta.mtime_nsec(),
            meta.ctime(),
            meta.ctime_nsec()
        )
    })
}

#[cfg(not(unix))]
fn untouched(_: &Path) -> Option<String> {
    None
}

/// As the system looks it up: a name with a folder is used as it is, any other
/// is the first one in `PATH` that can be started.
pub fn find_program(root: &Path, name: &str) -> Option<PathBuf> {
    let starts = |file: &PathBuf| {
        #[cfg(all(test, unix))]
        tests::PROBES.set(tests::PROBES.get() + 1);
        fs::metadata(file)
            .is_ok_and(|meta| meta.is_file() && (cfg!(not(unix)) || executable(&meta)))
    };
    let folders = if Path::new(name).components().count() > 1 || name.contains('/') {
        vec![PathBuf::new()]
    } else {
        std::env::split_paths(&std::env::var_os("PATH")?).collect()
    };
    folders
        .iter()
        .flat_map(|folder| {
            let suffix = std::env::consts::EXE_SUFFIX;
            let suffixed = (!suffix.is_empty()).then(|| format!("{name}{suffix}"));
            [Some(name.to_string()), suffixed]
                .into_iter()
                .flatten()
                .map(move |name| root.join(folder).join(name))
        })
        .find(starts)
}

/// Runs a command whose output names the tools in use, such as `rustc -vV`.
/// Returns the digest of all it printed, and its first line for people.
pub fn probe(root: &Path, line: &str) -> io::Result<(String, String)> {
    let mut words = line.split_whitespace();
    let tool = words
        .next()
        .ok_or_else(|| io::Error::other("an empty --tool"))?;
    let output = Command::new(tool).args(words).current_dir(root).output()?;
    if !output.status.success() {
        return Err(io::Error::other(format!("`{line}` failed")));
    }
    let printed = String::from_utf8_lossy(&output.stdout);
    let first = printed.lines().map(str::trim).find(|line| !line.is_empty());
    let first = first.unwrap_or(line).to_string();
    Ok((digest(&[&output.stdout, &output.stderr]), first))
}

#[cfg(test)]
mod tests {
    use super::{digest, name_matches};

    #[cfg(unix)]
    thread_local! {
        pub(super) static PROBES: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
    }

    // Even a fully reused check must identify the command. Count actual PATH
    // candidates, including misses, without mutating the test runner's PATH.
    #[cfg(unix)]
    #[test]
    fn repeated_program_lookup_budget() {
        use crate::{identify_in, Memo, Run};
        use std::os::unix::fs::PermissionsExt;
        use std::{env, fs, process};

        const CHILD: &str = "CAT_TEST_LOOKUP_ROOT";
        let Some(root) = env::var_os(CHILD) else {
            let dir = env::temp_dir().join(format!("cat-lookups-{}", process::id()));
            fs::create_dir(&dir).unwrap();
            let bin = dir.join("bin");
            fs::create_dir(&bin).unwrap();
            let result = process::Command::new(env::current_exe().unwrap())
                .args([
                    "--exact",
                    "fingerprint::tests::repeated_program_lookup_budget",
                ])
                .env(CHILD, &dir)
                .env("PATH", env::join_paths([dir.join("empty"), bin]).unwrap())
                .output()
                .unwrap();
            let ran = dir.join("checked").exists();
            fs::remove_dir_all(dir).unwrap();
            assert!(
                ran && result.status.success(),
                "{}",
                String::from_utf8_lossy(&result.stdout)
            );
            return;
        };
        let root = std::path::PathBuf::from(root);
        let tool = root.join("bin/analyzer");
        fs::File::create_new(&tool).unwrap();
        fs::write(&tool, "original").unwrap();
        fs::set_permissions(&tool, fs::Permissions::from_mode(0o755)).unwrap();
        let run = Run {
            command: vec![
                "sh".into(),
                "-c".into(),
                "analyzer; missing; cd src; analyzer; missing; cd ..; ".repeat(64),
            ],
            ..Run::default()
        };
        let identify = || {
            PROBES.set(0);
            let id = identify_in(&run, &root, &Memo::new(), "").unwrap();
            // sh, analyzer, missing and cd, each seeing at most two folders.
            assert!((1..=8).contains(&PROBES.get()), "{} probes", PROBES.get());
            assert!(id.program.contains_key("program `analyzer`"));
            id.key
        };
        let first = identify();
        assert_eq!(first, identify());
        fs::write(&tool, "replaced").unwrap();
        assert_ne!(first, identify());
        fs::File::create_new(root.join("checked")).unwrap();
    }

    #[test]
    fn existing_file_fingerprints_remain_reusable() {
        assert_eq!(
            digest(&[b"file", &[0xa5; 4097]]),
            "4032926a376c158c78ef7f69698dce1c9a92787215d941c550aa7f7a1f17c3ef"
        );
    }

    #[test]
    fn a_star_matches_any_run_of_characters_in_one_name() {
        for (pattern, name, expected) in [
            ("*.props", "Directory.Build.props", true),
            ("*.props", ".props", true),
            ("*.props", "a.props.bak", false),
            ("Directory.*.props", "Directory.Build.props", true),
            ("*", "anything", true),
            ("a*b*c", "a-b-b-c", true),
            ("a*b*c", "a-c-b", false),
            (".editorconfig", ".editorconfig", true),
            (".editorconfig", "x.editorconfig", false),
        ] {
            assert_eq!(name_matches(pattern, name), expected, "{pattern} {name}");
        }
    }

    /// As `sudo` is on macOS: a check whose script starts it would never be reused.
    #[cfg(unix)]
    #[test]
    fn a_program_that_may_not_be_read_is_known_by_what_the_system_says_of_it() {
        use std::fs::{metadata, read, remove_file, set_permissions, write, File, Permissions};
        use std::os::unix::fs::PermissionsExt;
        let file = std::env::temp_dir().join(format!("cat-unreadable-{}", std::process::id()));
        let allow = |mode| set_permissions(&file, Permissions::from_mode(mode)).unwrap();
        let settle = || std::thread::sleep(std::time::Duration::from_secs(5));
        write(&file, "one").unwrap();
        let written = metadata(&file).unwrap().modified().unwrap();
        allow(0o111);
        if read(&file).is_ok() {
            // Nothing is unreadable to root.
            return remove_file(&file).unwrap();
        }
        assert!(
            super::remembered(&file).is_err(),
            "changed too recently to tell"
        );
        settle();
        let first = super::remembered(&file).unwrap();
        assert_eq!(super::remembered(&file).unwrap(), first);
        // As long as before, in the same file, and with its old time put back.
        allow(0o644);
        write(&file, "two").unwrap();
        let edited = File::options().write(true).open(&file).unwrap();
        edited.set_modified(written).unwrap();
        allow(0o111);
        settle();
        assert_ne!(super::remembered(&file).unwrap(), first);
        remove_file(&file).unwrap();
    }
}
