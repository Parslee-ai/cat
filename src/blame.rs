//! Whose failure is it? Facts Git already holds, so a participant need not
//! work out again that main was broken before it arrived.

use crate::fingerprint::Parts;
use crate::record::Event;
use crate::{git, Run};
use std::collections::BTreeSet;

/// What this checkout changed since it left the main branch, committed or not.
/// Paths are from the top of the repository.
struct Change {
    base: String,
    paths: BTreeSet<String>,
}

/// `None` is "cannot tell", which is never reported as "nothing changed".
fn change() -> Option<Change> {
    let main = git(&["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
        .or_else(|| {
            git(&[
                "rev-parse",
                "--verify",
                "--symbolic-full-name",
                "origin/main",
            ])
        })
        .or_else(|| git(&["rev-parse", "--verify", "--symbolic-full-name", "main"]))?;
    let base = git(&["merge-base", "HEAD", &main])?;
    let mut paths = BTreeSet::new();
    for args in [
        &["diff", "--name-only", "--no-renames", "-z", &base][..],
        &[
            "ls-files",
            "--others",
            "--exclude-standard",
            "--full-name",
            "-z",
            ":/",
        ],
    ] {
        let output = std::process::Command::new("git").args(args).output().ok()?;
        if !output.status.success() {
            return None;
        }
        let text = String::from_utf8(output.stdout).ok()?;
        paths.extend(text.split('\0').filter(|p| !p.is_empty()).map(String::from));
    }
    Some(Change { base, paths })
}

/// Says a failure is not this checkout's when it changed none of the inputs.
pub fn explain(inputs: &Parts, run: &Run, key: &str, events: &[Event]) -> Vec<String> {
    let mut said = Vec::new();
    let here = crate::worktree();
    let others: BTreeSet<&str> = events
        .iter()
        .filter(|event| event.key == key && event.status == "fail" && event.worktree != here)
        .map(|event| event.worktree.as_str())
        .collect();
    if !others.is_empty() {
        let count = others.len();
        let s = if count == 1 { "" } else { "s" };
        said.push(format!(
            "the same inputs also failed in {count} other checkout{s}"
        ));
    }
    // A command that asks Git about commits can fail for a change to any file.
    if run.tools.iter().any(|tool| tool.starts_with("git ")) {
        return said;
    }
    let Some(change) = change() else {
        return said;
    };
    let prefix = git(&["rev-parse", "--show-prefix"]).unwrap_or_default();
    let mine: Vec<&String> = change
        .paths
        .iter()
        .filter(|path| match path.strip_prefix(&prefix) {
            Some(path) => {
                inputs.contains_key(path) || removed(path, &run.inputs) || listed(path, &run.names)
            }
            None => false,
        })
        .collect();
    let base = &change.base[..change.base.len().min(10)];
    if mine.is_empty() {
        said.push(format!(
            "this checkout changed none of its declared inputs since {base} on the main branch, \
             so the cause is there or on this machine, not in your change"
        ));
    } else {
        let names: Vec<&str> = mine.iter().take(3).map(|path| path.as_str()).collect();
        let more = mine.len() - names.len();
        let more = if more > 0 {
            format!(" and {more} more")
        } else {
            String::new()
        };
        said.push(format!(
            "inputs this checkout changed since {base}: {}{more}",
            names.join(", ")
        ));
    }
    said
}

/// Git's list does not say added or edited, so an edit there counts too:
/// blaming this checkout less often than possible is the safe mistake.
fn listed(path: &str, names: &[String]) -> bool {
    names.iter().any(|folder| {
        let folder = folder.trim_end_matches("/**").trim_end_matches('/');
        path.strip_prefix(folder)
            .is_some_and(|rest| rest.starts_with('/'))
    })
}

/// A deleted file is in no list of today's inputs, but may have been one.
fn removed(path: &str, declared: &[String]) -> bool {
    !std::path::Path::new(path).exists()
        && declared.iter().any(|input| {
            let fixed = input.split('*').next().unwrap_or_default();
            let fixed = if fixed.len() < input.len() {
                fixed.rsplit_once('/').map_or("", |(folder, _)| folder)
            } else {
                input.trim_end_matches('/')
            };
            fixed.is_empty()
                || path == fixed
                || path
                    .strip_prefix(fixed)
                    .is_some_and(|rest| rest.starts_with('/'))
        })
}
