//! Puts `cat-tool slice --` in front of a filtered `dotnet test` an agent is
//! about to run, as a hook of the agent's shell tool.
//!
//! It reads only the shell it understands. Anything else, and anything that
//! could commit, push or land, is left exactly as it was written.

use std::io::Read;
use std::process::ExitCode;

const PREFIX: &str = "cat-tool slice -- ";
const OFF: &str = "CAT_TOOL_HOOK=off";
const NOTICE: &str = "cat-tool put `cat-tool slice --` in front of this `dotnet test`. Its output says either \
how many test files it compiled, or that it ran the command as it is. When it compiled only some, a pass covers \
only the tests asked for, and a mistake in any other test file goes unseen: it shows an edit works, not that the \
change can land. To run the command as written, put `CAT_TOOL_HOOK=off` in front of it.";

/// One word of a command: where it starts, what it says, and its text and
/// place when it is a single quoted string.
struct Word {
    start: usize,
    text: String,
    quoted: Option<(usize, String)>,
}

/// The simple commands of a script, or `None` for shell this does not read.
fn commands(script: &str) -> Option<Vec<Vec<Word>>> {
    let bytes = script.as_bytes();
    let mut all: Vec<Vec<Word>> = vec![Vec::new()];
    let mut heredocs: Vec<(bool, String)> = Vec::new();
    let mut at = 0;
    while at < bytes.len() {
        match bytes[at] {
            b'\n' => {
                all.push(Vec::new());
                at += 1;
                for (tabs, end) in heredocs.drain(..) {
                    loop {
                        if at >= script.len() {
                            return None;
                        }
                        let line = script[at..].split('\n').next()?;
                        at += line.len() + 1;
                        let line = if tabs {
                            line.trim_start_matches('\t')
                        } else {
                            line
                        };
                        if line == end {
                            break;
                        }
                    }
                }
            }
            b' ' | b'\t' => at += 1,
            b'\\' if bytes.get(at + 1) == Some(&b'\n') => at += 2,
            b';' | b'|' | b')' => {
                all.push(Vec::new());
                at += 1;
            }
            b'&' if bytes.get(at + 1) != Some(&b'>') => {
                all.push(Vec::new());
                at += 1;
            }
            b'(' if all.last()?.is_empty() => at += 1,
            b'#' => at += script[at..].find('\n').unwrap_or(script.len() - at),
            b'<' if script[at..].starts_with("<<") && !script[at..].starts_with("<<<") => {
                let tabs = bytes.get(at + 2) == Some(&b'-');
                at += if tabs { 3 } else { 2 };
                at += script[at..].len() - script[at..].trim_start_matches(' ').len();
                let (word, next) = word(script, at)?;
                heredocs.push((tabs, word.text));
                at = next;
            }
            // `> log`, `2>&1`, `&>> log`: what it names is not an argument.
            b'<' | b'>' | b'&' => {
                if bytes[at] == b'<' {
                    all.last_mut()?.push(Word {
                        start: at,
                        text: "<".into(),
                        quoted: None,
                    });
                }
                while matches!(bytes.get(at), Some(b'<' | b'>' | b'&' | b'|')) {
                    at += 1;
                }
                while matches!(bytes.get(at), Some(b' ' | b'\t')) {
                    at += 1;
                }
                at = word(script, at)?.1;
            }
            _ => {
                let (word, next) = word(script, at)?;
                at = next;
                // The `2` of `2> log`.
                let stream = word.text.bytes().all(|byte| byte.is_ascii_digit());
                if !(stream && matches!(bytes.get(at), Some(b'<' | b'>'))) {
                    all.last_mut()?.push(word);
                }
            }
        }
    }
    heredocs.is_empty().then_some(all)
}

fn word(script: &str, start: usize) -> Option<(Word, usize)> {
    let bytes = script.as_bytes();
    let mut text = Vec::new();
    let mut quoted = None;
    let mut at = start;
    while let Some(&byte) = bytes.get(at) {
        match byte {
            b' ' | b'\t' | b'\n' | b';' | b'|' | b')' | b'&' | b'<' | b'>' => break,
            // A function, an array or a substitution.
            b'(' | b'`' => return None,
            b'$' if matches!(bytes.get(at + 1), Some(b'(' | b'\'' | b'"')) => return None,
            b'\\' => {
                at += 1;
                text.push(*bytes.get(at)?);
            }
            b'\'' => {
                let length = script[at + 1..].find('\'')?;
                let inner = &script[at + 1..at + 1 + length];
                let next = bytes.get(at + length + 2);
                if at == start && next.is_none_or(|byte| b" \t\n;|&)<>".contains(byte)) {
                    quoted = Some((at + 1, inner.to_string()));
                }
                text.extend(inner.bytes());
                at += length + 1;
            }
            b'"' => {
                let open = at;
                at += 1;
                let mut plain = true;
                loop {
                    match *bytes.get(at)? {
                        b'"' => break,
                        b'`' => return None,
                        b'$' if bytes.get(at + 1) == Some(&b'(') => return None,
                        b'\\' => {
                            plain = false;
                            at += 1;
                            text.push(*bytes.get(at)?);
                        }
                        other => text.push(other),
                    }
                    at += 1;
                }
                let next = bytes.get(at + 1);
                if plain && open == start && next.is_none_or(|byte| b" \t\n;|&)<>".contains(byte)) {
                    quoted = Some((open + 1, script[open + 1..at].to_string()));
                }
            }
            other => text.push(other),
        }
        at += 1;
    }
    if at == start {
        return None;
    }
    let text = String::from_utf8(text).ok()?;
    Some((
        Word {
            start,
            text,
            quoted,
        },
        at,
    ))
}

fn is_setting(word: &str) -> bool {
    word.split_once('=').is_some_and(|(name, _)| {
        !name.is_empty()
            && name
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
    })
}

/// What a path runs: `git` for `/usr/bin/git`.
fn program(word: &str) -> &str {
    word.rsplit('/').next().unwrap_or(word)
}

/// How many words come before the program a command really runs.
fn wrappers(words: &[&str]) -> usize {
    const WRAPPERS: [&str; 15] = [
        "env",
        "command",
        "builtin",
        "exec",
        "nohup",
        "nice",
        "time",
        "sudo",
        "stdbuf",
        "xargs",
        "caffeinate",
        "timeout",
        "gtimeout",
        "then",
        "else",
    ];
    let mut wrapped = false;
    words
        .iter()
        .take_while(|word| {
            let number = word.starts_with(|digit: char| digit.is_ascii_digit());
            let wrapper = WRAPPERS.contains(&program(word));
            wrapped |= wrapper;
            wrapper
                || is_setting(word)
                || wrapped && (number || word.starts_with('-') && **word != "--")
        })
        .count()
}

/// Whether the words before `--` run what follows it, as a machine-wide lock
/// does: `lock run -- dotnet test`.
fn runs_the_rest(before: &[&str]) -> bool {
    const TEXT: [&str; 9] = [
        "echo", "printf", "grep", "rg", "git", "cat", "sed", "awk", "dotnet",
    ];
    let runs = |word: &&str| {
        ["run", "exec"].contains(word) || word.ends_with(".sh") || word.ends_with(".py")
    };
    before
        .first()
        .is_some_and(|first| !TEXT.contains(&program(first)))
        && before.iter().any(runs)
}

/// Whether a command may put work where others get it, or decide that it can go.
fn lands(words: &[&str]) -> bool {
    const GIT: [&str; 10] = [
        "commit",
        "push",
        "merge",
        "rebase",
        "cherry-pick",
        "revert",
        "stash",
        "tag",
        "am",
        "pull",
    ];
    const SCRIPTS: [&str; 9] = [
        "land", "deploy", "publish", "release", "validate", "gate", "push", "merge", "ci",
    ];
    // Wherever `git` stands, since what runs it may be unknown here.
    let git = words.iter().position(|word| program(word) == "git");
    let in_text = |word: &&str| {
        word.split_once("git ").is_some_and(|(_, rest)| {
            rest.split(|letter: char| !letter.is_alphanumeric())
                .any(|word| GIT.contains(&word))
        })
    };
    git.is_some_and(|at| words[at..].iter().any(|word| GIT.contains(word)))
        || words
            .iter()
            .any(|word| ["gh", "az", "glab"].contains(&program(word)))
        || words.iter().any(in_text)
        || words
            .iter()
            .filter(|word| !word.starts_with('-'))
            .take(2)
            .any(|word| {
                program(word)
                    .to_lowercase()
                    .split(|letter: char| !letter.is_alphanumeric())
                    .any(|part| SCRIPTS.contains(&part))
            })
}

/// Where the one `dotnet test` in `script` starts. `Err` leaves it all alone.
fn find(script: &str, base: usize, found: &mut Vec<usize>) -> Result<(), ()> {
    for command in commands(script).ok_or(())? {
        let all: Vec<&str> = command.iter().map(|word| word.text.as_str()).collect();
        let skip = wrappers(&all);
        let (rest, words) = (&command[skip..], &all[skip..]);
        const BLOCKS: [&str; 10] = [
            "for", "while", "until", "function", "case", "select", "do", "{", "eval", "trap",
        ];
        // A program named by a variable could be any program.
        let unknown = |word: &&str| BLOCKS.contains(word) || word.starts_with('$');
        if words.first().is_some_and(unknown) || lands(words) {
            return Err(());
        }
        let from = match words.iter().position(|word| *word == "--") {
            Some(at) if runs_the_rest(&words[..at]) => at + 1 + wrappers(&words[at + 1..]),
            _ => 0,
        };
        let (rest, words) = (&rest[from..], &words[from..]);
        if words.first().is_some_and(unknown) || lands(words) {
            return Err(());
        }
        let Some(first) = words.first() else { continue };
        match program(first) {
            "dotnet" => {
                // Another build or test here may depend on what this one leaves.
                let ["dotnet", "test", project, options @ ..] = words else {
                    return Err(());
                };
                let filtered = options
                    .iter()
                    .any(|word| *word == "--filter" || word.starts_with("--filter="));
                let whole = [".sln", ".slnx", ".dll"]
                    .iter()
                    .any(|end| project.ends_with(end));
                let own = options.iter().any(|word| {
                    ["--no-build", "--collect"]
                        .iter()
                        .any(|own| word.starts_with(own))
                });
                if !filtered || whole || own || project.starts_with('-') {
                    return Err(());
                }
                found.push(base + rest[0].start);
            }
            "bash" | "sh" | "zsh" | "dash" => match words[1..] {
                ["-c" | "-lc", _, ..] => {
                    let (start, inner) = rest[2].quoted.as_ref().ok_or(())?;
                    find(inner, base + start, found)?;
                }
                // A script in a file. Otherwise it is given in a way not read here.
                [file, ..] if !file.starts_with(['-', '<']) => {}
                _ => return Err(()),
            },
            _ => {}
        }
    }
    Ok(())
}

/// The command with the prefix added, or `None` to leave it alone.
fn rewrite(script: &str) -> Option<String> {
    if script.contains("cat-tool") || script.contains(OFF) {
        return None;
    }
    let mut found = Vec::new();
    find(script, 0, &mut found).ok()?;
    let [at] = found[..] else { return None };
    Some(format!("{}{PREFIX}{}", &script[..at], &script[at..]))
}

/// Answers a `PreToolUse` event. It never says whether the command may run:
/// the agent's own permission rules judge the command it gets back.
pub fn command() -> Result<ExitCode, String> {
    let mut event = String::new();
    let _ = std::io::stdin().read_to_string(&mut event);
    if let Some(answer) = answer(&event) {
        out!("{answer}");
    }
    Ok(ExitCode::SUCCESS)
}

fn answer(event: &str) -> Option<serde_json::Value> {
    let event: serde_json::Value = serde_json::from_str(event).ok()?;
    if event.get("tool_name")? != "Bash" {
        return None;
    }
    let mut input = event.get("tool_input")?.as_object()?.clone();
    let command = rewrite(input.get("command")?.as_str()?)?;
    input.insert("command".into(), command.into());
    Some(serde_json::json!({ "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "updatedInput": input,
        "additionalContext": NOTICE,
    }}))
}

#[cfg(test)]
mod tests {
    use super::*;

    const TEST: &str =
        "dotnet test Api.Tests --filter \"FullyQualifiedName~A|FullyQualifiedName~B\"";

    /// `@` marks where the prefix belongs.
    fn goes_at(marked: &str) {
        let marked = marked.replace("TEST", TEST);
        let expected = marked.replacen('@', PREFIX, 1);
        assert_eq!(rewrite(&marked.replacen('@', "", 1)), Some(expected));
    }

    fn left_alone(script: &str) {
        assert_eq!(rewrite(&script.replace("TEST", TEST)), None, "{script}");
    }

    #[test]
    fn a_filtered_test_is_found_however_it_is_run() {
        goes_at("@TEST");
        goes_at("cd api && A=1 B='x y' @TEST 2>&1 | grep -E 'Passed!|Failed!' | tail -1");
        goes_at("(cd api; timeout 600 @TEST > \"$LOG\" 2>&1); echo $?");
        goes_at("python3 lock.py run --owner me -- @TEST &> log");
        goes_at("lock run -- bash -c 'cd api && @TEST' > log 2>&1");
        goes_at("bash -c \"cd $DIR && @dotnet test Api.Tests --filter Name~A\"");
        goes_at("python3 - <<'E'\nopen('dotnet test').write(\"it's $(odd)\")\nE\n@TEST");
        goes_at("cat <<-E > a\n\tx (\n\tE\n# isn't read\ngit diff --stat; @TEST");
        goes_at("@TEST>log 2>&1; tail -3 <log");
        goes_at("2>/dev/null rm -f log; A=1 @TEST 2>&1|tee log");
        goes_at("bash scripts/tests.sh -- @TEST");
        goes_at("git status; git add -A; time env A=1 @TEST");
        goes_at("lock run -- timeout 60 @TEST; bash ./show.sh");
        goes_at("echo é; @dotnet test Api.Tests --filter=Name~A \\\n  -v q");
    }

    #[test]
    fn what_could_land_work_is_left_alone() {
        for script in [
            "TEST && git commit -am done",
            "TEST; git -C .. push",
            "TEST && gh pr merge 5",
            "TEST && ./scripts/land-pr.sh 5",
            "TEST && bash scripts/deploy.sh",
            "bash -c 'TEST && git push'",
            "lock run -- bash -c 'git commit -m x'; TEST",
            "TEST && /usr/bin/git commit -m x",
            "TEST && git commit>log -m x",
            "TEST && git commit>>log",
            "TEST && >log git commit -m x",
            "TEST && git 2>log commit -m x",
            "TEST && git push&>log",
            "TEST && git push&",
            "TEST && ./land.sh>log",
            "TEST && bash<script",
            "TEST && env git commit -m x",
            "TEST && env -u A B=1 /usr/bin/git push",
            "TEST && command git -C .. push",
            "TEST && echo x | xargs git commit -m",
            "TEST && bash -x -c 'git push'",
            "TEST && /bin/bash -c 'git push'",
            "TEST && bash <<< 'git push'",
            "TEST && $GIT commit -m x",
            "TEST && env A=1 B=2 ./scripts/deploy.sh",
            "if true; then git push; fi; TEST",
            "lock run -- env git push; TEST",
            "lock run -- timeout 5 ./land.sh && TEST",
            "TEST && python3 -c 'run(\"git push\")'",
            "TEST && /usr/bin/gh pr merge 5",
            "/usr/bin/dotnet build && TEST",
        ] {
            left_alone(script);
        }
    }

    #[test]
    fn what_is_not_one_plain_filtered_test_is_left_alone() {
        for script in [
            "",
            "echo 'TEST'",
            "echo dotnet test Api.Tests --filter A",
            "echo -- TEST",
            "echo run -- TEST",
            "grep -rn x.sh -- TEST",
            "dotnet test Api.Tests --no-build>log --filter A",
            "dotnet test Api.Tests",
            "dotnet test --filter A",
            "dotnet test App.sln --filter A",
            "dotnet test Api.Tests --no-build --filter A",
            "dotnet build && TEST",
            "TEST; TEST",
            "cat-tool slice -- TEST",
            "CAT_TOOL_HOOK=off TEST",
            "for f in A B; do TEST; done",
            "check() { TEST; }; check",
            "x=$(TEST)",
            "x=`date`; TEST",
            "if TEST; then echo yes; fi",
            "TEST 'unclosed",
            "cat <<E\nTEST",
            "bash -c \"TEST\"",
            "TEST; bash <<'E'\ngit push\nE",
        ] {
            left_alone(script);
        }
    }

    #[test]
    fn the_answer_keeps_the_rest_of_the_call_and_decides_nothing() {
        let event = serde_json::json!({
            "tool_name": "Bash",
            "tool_input": { "command": TEST, "timeout": 600000 },
        });
        let answer = answer(&event.to_string()).unwrap();
        let given = &answer["hookSpecificOutput"];
        assert_eq!(given["updatedInput"]["command"], format!("{PREFIX}{TEST}"));
        assert_eq!(given["updatedInput"]["timeout"], 600000);
        assert_eq!(given.get("permissionDecision"), None);
        assert!(given["additionalContext"]
            .as_str()
            .unwrap()
            .contains("not that the change can land"));
        assert_eq!(super::answer("not json"), None);
        let other = event.to_string().replace("Bash", "Write");
        assert_eq!(super::answer(&other), None);
    }
}
