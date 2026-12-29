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
pub fn add_path(root: &Path, path: &str, parts: &mut Parts) -> io::Result<()> {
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
            add_path(root, &format!("{path}/{name}"), parts)?;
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
pub fn probe(root: &Path, line: &str) -> io::Result<String> {
    let mut words = line.split_whitespace();
    let tool = words
        .next()
        .ok_or_else(|| io::Error::other("an empty --tool"))?;
    let output = Command::new(tool).args(words).current_dir(root).output()?;
    if !output.status.success() {
        return Err(io::Error::other(format!("`{line}` failed")));
    }
    Ok(digest(&[&output.stdout, &output.stderr]))
}
