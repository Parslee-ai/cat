//! What a result depends on, reduced to digests.

use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::Path;
use std::process::Command;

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
}
