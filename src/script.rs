//! Which programs a command starts, as far as a shell script says so plainly.
//!
//! It is no parser. A word taken by mistake is rarely a program, and one that is
//! can only cause a run too many. One it misses is as undeclared as before.

use crate::fingerprint::{find_program, outside_repository, remembered, Parts};
use std::collections::BTreeSet;
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};

/// Longer ones are data or generated, and would be read for every check.
const LONGEST: u64 = 1 << 20;
const SHELLS: [&str; 5] = ["sh", "bash", "dash", "zsh", "ksh"];

/// Starts the name of every dependency that is a program's own file.
pub const PROGRAM: &str = "program `";

/// Adds the programs that `text` starts, and those that the scripts among them
/// start in turn. What this repository holds is left out but still looked into:
/// it belongs in the inputs, and may be built by the command itself.
pub fn add_programs(root: &Path, text: &str, parts: &mut Parts) -> io::Result<()> {
    let mut seen = BTreeSet::new();
    // Scripts name the same few programs over and over, and looking one up asks
    // the system about every folder in PATH.
    let mut asked = BTreeSet::new();
    let anywhere = path_is_absolute();
    let mut texts = vec![text.to_string()];
    while let Some(text) = texts.pop() {
        for (folder, words) in commands(&text) {
            let Some((name, rest)) = words.split_first() else {
                continue;
            };
            // Most scripts begin by moving to the top, which cannot be followed.
            let places = [root.join(&folder), root.to_path_buf()];
            if let Some(file) = given_script(name, rest, &places) {
                if seen.insert(file.clone()) {
                    texts.extend(read_script(&file, true));
                }
            }
            let from = if anywhere && !name.contains('/') {
                PathBuf::new()
            } else {
                folder
            };
            let elsewhere = !from.as_os_str().is_empty();
            if !asked.insert((from.clone(), name.clone())) {
                continue;
            }
            let found = find_program(&root.join(from), name)
                .or_else(|| elsewhere.then(|| find_program(root, name)).flatten());
            let Some(file) = found.filter(|file| seen.insert(file.clone())) else {
                continue;
            };
            if outside_repository(root, &file) {
                let digest = remembered(&file)
                    .map_err(|e| io::Error::new(e.kind(), format!("program {name}: {e}")))?;
                parts.insert(format!("{PROGRAM}{name}`"), digest);
            }
            texts.extend(read_script(&file, false));
        }
    }
    Ok(())
}

/// Whether a plain name means the same program in every folder.
fn path_is_absolute() -> bool {
    std::env::var_os("PATH").is_none_or(|all| std::env::split_paths(&all).all(|p| p.is_absolute()))
}

/// The file in `bash check.sh` or `. ./common.sh`.
fn given_script(name: &str, rest: &[String], places: &[PathBuf]) -> Option<PathBuf> {
    let base = name.rsplit('/').next()?;
    if ![".", "source"].contains(&name) && !SHELLS.contains(&base) {
        return None;
    }
    let file = rest.iter().find(|word| !word.starts_with('-'))?;
    let found = places.iter().map(|place| place.join(file));
    found.into_iter().find(|file| file.is_file())
}

/// What to look through in a file: its interpreter and, for a shell script, its
/// text. Nothing for anything else.
fn read_script(path: &Path, is_shell: bool) -> Option<String> {
    let mut file = File::open(path).ok()?;
    let mut start = [0; 2];
    file.read_exact(&mut start).ok()?;
    if (start != *b"#!" && !is_shell) || fs::metadata(path).ok()?.len() > LONGEST {
        return None;
    }
    let text = String::from_utf8(fs::read(path).ok()?).ok()?;
    let interpreter = text
        .strip_prefix("#!")
        .and_then(|text| text.lines().next())
        .unwrap_or_default()
        .trim();
    let shell = is_shell
        || commands(interpreter).iter().any(|(_, words)| {
            let base = words.first().and_then(|word| word.rsplit('/').next());
            base.is_some_and(|base| SHELLS.contains(&base))
        });
    Some(if shell {
        format!("{interpreter}\n{text}")
    } else {
        interpreter.to_string()
    })
}

/// The commands of a script, each with the folder that plain `cd`s have led to.
/// A word with quotes or variables in it ends what is known of its command.
fn commands(script: &str) -> Vec<(PathBuf, Vec<String>)> {
    const BEFORE: [&str; 14] = [
        "if",
        "then",
        "else",
        "elif",
        "while",
        "until",
        "do",
        "!",
        "{",
        "time",
        "exec",
        "env",
        "/usr/bin/env",
        "command",
    ];
    let assigns = |word: &str| {
        word.split_once('=').is_some_and(|(name, _)| {
            !name.is_empty() && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
        })
    };
    let plain = |word: &&str| {
        word.chars()
            .all(|c| c.is_ascii_alphanumeric() || "_-./+".contains(c))
    };
    let script = script.replace("\\\n", " ");
    let mut folder = PathBuf::new();
    let mut found = Vec::new();
    for line in script.lines().filter(|l| !l.trim_start().starts_with('#')) {
        for command in line.split([';', '&', '|', '(', ')', '`']) {
            let words: Vec<String> = command
                .split_whitespace()
                .skip_while(|word| BEFORE.contains(word) || assigns(word) || word.starts_with('-'))
                .take_while(plain)
                .map(String::from)
                .collect();
            match &words[..] {
                [] => continue,
                [cd, to, ..] if cd == "cd" => folder.push(to),
                _ => {}
            }
            found.push((folder.clone(), words));
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::commands;

    #[test]
    fn the_programs_a_script_starts_are_the_first_words_of_its_commands() {
        for (script, expected) in [
            ("python3 scripts/check.py", "python3"),
            (
                "cd web && CI=1 node --test | tee log",
                "cd web/node web/tee",
            ),
            ("if ! lint src; then exit 1; fi", "lint exit fi"),
            (
                "v=$(git rev-parse HEAD)\nenv A=b /opt/x/run",
                "git /opt/x/run",
            ),
            ("\"$TOOL\" src", ""),
            ("# lint; lint\nlint \\\n  src", "lint"),
            ("/usr/bin/env -S node --flag", "node"),
        ] {
            let found: Vec<String> = commands(script)
                .iter()
                .map(|(folder, words)| match words[0].as_str() {
                    "cd" => "cd".into(),
                    name => folder.join(name).display().to_string(),
                })
                .collect();
            assert_eq!(found.join(" "), expected, "{script}");
        }
    }
}
