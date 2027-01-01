//! Runs the built tool in real Git worktrees. The command under test appends to
//! a log outside the repository, so the log counts how often it really ran.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::atomic::{AtomicU32, Ordering};

struct Repo {
    root: PathBuf,
}

impl Repo {
    fn new() -> Self {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let name = format!(
            "cat-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::SeqCst)
        );
        let root = std::env::temp_dir().join(name);
        fs::create_dir_all(root.join("a/src")).unwrap();
        let repo = Self { root };
        fs::write(repo.at("a/src/x"), "one").unwrap();
        for args in [
            &["init", "-q"][..],
            &["add", "."],
            &[
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.com",
                "commit",
                "-qm",
                "t",
            ],
            &["worktree", "add", "-q", "../b"],
        ] {
            let done = Command::new("git")
                .args(args)
                .current_dir(repo.at("a"))
                .status();
            assert!(done.unwrap().success(), "git {args:?}");
        }
        repo
    }

    /// The same, with `a` on a branch named `main` whatever Git's default is.
    fn on_main() -> Self {
        let repo = Self::new();
        git_in(&repo, "a", &["branch", "-q", "-M", "main"]);
        repo
    }

    fn at(&self, path: &str) -> PathBuf {
        self.root.join(path)
    }

    fn tool(&self, tree: &str) -> Command {
        let mut command = Command::new(env!("CARGO_BIN_EXE_cat-tool"));
        command
            .current_dir(self.at(tree))
            .env("CAT_STORE", self.at("store"))
            .env("LOG", self.at("log"));
        command
    }

    fn run(&self, tree: &str, options: &[&str], script: &str) -> Output {
        let script = format!("echo ran >> \"$LOG\"; {script}");
        self.tool(tree)
            .args(["run", "check", "--in", "src"])
            .args(options)
            .args(["--", "sh", "-c", &script])
            .output()
            .unwrap()
    }

    fn runs(&self) -> usize {
        fs::read_to_string(self.at("log")).map_or(0, |log| log.lines().count())
    }
}

impl Drop for Repo {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn said(output: &Output) -> String {
    String::from_utf8_lossy(&output.stderr).into_owned()
}

const BUILD: &str = "mkdir -p out && cp src/x out/lib";

#[test]
fn another_worktree_reuses_the_pass_and_gets_its_outputs() {
    let repo = Repo::new();
    assert!(repo.run("a", &["--out", "out"], BUILD).status.success());
    let second = repo.run("b", &["--out", "out"], BUILD);
    assert!(second.status.success());
    assert!(said(&second).contains("reused"), "{}", said(&second));
    assert_eq!(repo.runs(), 1);
    assert_eq!(fs::read_to_string(repo.at("b/out/lib")).unwrap(), "one");
}

#[test]
fn two_worktrees_at_the_same_moment_do_the_work_once() {
    let repo = Repo::new();
    std::thread::scope(|scope| {
        for tree in ["a", "b"] {
            let repo = &repo;
            scope.spawn(move || {
                let done = repo.run(tree, &["--out", "out"], &format!("sleep 1; {BUILD}"));
                assert!(done.status.success());
            });
        }
    });
    assert_eq!(repo.runs(), 1);
}

#[test]
fn a_changed_file_variable_or_tool_runs_again_and_is_named() {
    let repo = Repo::new();
    let options = ["--env", "MODE", "--tool", "cat ../version"];
    fs::write(repo.at("version"), "1").unwrap();
    repo.run("a", &options, "true");
    repo.run("b", &options, "true");
    assert_eq!(repo.runs(), 1);

    fs::write(repo.at("version"), "2").unwrap();
    let tool = repo.run("b", &options, "true");
    assert!(said(&tool).contains("cat ../version"), "{}", said(&tool));

    fs::write(repo.at("b/src/x"), "two").unwrap();
    let file = repo.run("b", &options, "true");
    assert!(said(&file).contains("src/x changed"), "{}", said(&file));

    let output = repo
        .tool("b")
        .env("MODE", "fast")
        .args([
            "run",
            "check",
            "--in",
            "src",
            "--env",
            "MODE",
            "--tool",
            "cat ../version",
        ])
        .args(["--", "sh", "-c", "echo ran >> \"$LOG\"; true"])
        .output()
        .unwrap();
    assert!(said(&output).contains("$MODE changed"), "{}", said(&output));
    assert_eq!(repo.runs(), 4);
}

#[test]
fn a_failure_keeps_its_exit_code_and_is_never_reused() {
    let repo = Repo::new();
    assert_eq!(repo.run("a", &[], "exit 7").status.code(), Some(7));
    assert_eq!(repo.run("a", &[], "exit 7").status.code(), Some(7));
    assert_eq!(repo.runs(), 2);
}

#[test]
fn a_pass_after_a_failure_on_the_same_inputs_is_not_reused() {
    let repo = Repo::new();
    // Fails once, then passes: what a flaky test looks like.
    let script = "test -e \"$LOG.again\" || { touch \"$LOG.again\"; exit 1; }";
    assert!(!repo.run("a", &[], script).status.success());
    let second = repo.run("a", &[], script);
    assert!(second.status.success());
    assert!(said(&second).contains("not saved"), "{}", said(&second));
    repo.run("b", &[], script);
    assert_eq!(repo.runs(), 3);
    let stats = repo.tool("a").arg("stats").output().unwrap();
    let stats = String::from_utf8(stats.stdout).unwrap();
    assert!(stats.contains("check\t3\t0\t0\t1\t"), "{stats}");
}

#[test]
fn a_killed_run_is_not_a_failure_of_its_inputs() {
    let repo = Repo::new();
    let script = "test -e \"$LOG.again\" || { touch \"$LOG.again\"; kill -9 $$; }";
    assert!(!repo.run("a", &[], script).status.success());
    assert!(repo.run("a", &[], script).status.success());
    assert!(said(&repo.run("b", &[], script)).contains("reused"));
    assert_eq!(repo.runs(), 2);
}

#[test]
fn an_input_edited_during_the_run_is_not_saved() {
    let repo = Repo::new();
    let first = repo.run("a", &[], "echo edited > src/x");
    assert!(said(&first).contains("not saved"), "{}", said(&first));
    repo.run("b", &[], "echo edited > src/x");
    assert_eq!(repo.runs(), 2);
}

#[test]
fn doubt_runs_the_command_without_saving() {
    let repo = Repo::new();
    for _ in 0..2 {
        let done = repo.run("a", &["--in", "missing"], "true");
        assert!(done.status.success());
        assert!(said(&done).contains("without saving"), "{}", said(&done));
    }
    assert_eq!(repo.runs(), 2);
    let stats = repo.tool("a").arg("stats").output().unwrap();
    let stats = String::from_utf8(stats.stdout).unwrap();
    assert!(stats.contains("check\t2\t0\t2\t"), "{stats}");
}

#[test]
fn a_damaged_stored_output_is_not_put_back() {
    let repo = Repo::new();
    repo.run("a", &["--out", "out"], BUILD);
    damage(&repo.at("store"));
    let second = repo.run("b", &["--out", "out"], BUILD);
    assert!(said(&second).contains("damaged"), "{}", said(&second));
    assert_eq!(repo.runs(), 2);
    assert_eq!(fs::read_to_string(repo.at("b/out/lib")).unwrap(), "one");
}

fn damage(folder: &Path) {
    for entry in fs::read_dir(folder).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() {
            damage(&path);
        } else if path.ends_with("out/lib") {
            fs::write(path, "bad").unwrap();
        }
    }
}

#[test]
fn shadow_always_runs_and_a_contradiction_ends_reuse() {
    let repo = Repo::new();
    let script = "test ! -e \"$LOG.broken\"";
    repo.run("a", &["--shadow"], script);
    repo.run("b", &["--shadow"], script);
    assert_eq!(repo.runs(), 2);

    // An input nobody declared: exactly what shadow mode is for.
    fs::write(repo.at("log.broken"), "").unwrap();
    let third = repo.run("b", &["--shadow"], script);
    assert!(!third.status.success());
    fs::remove_file(repo.at("log.broken")).unwrap();

    let after = repo.run("a", &[], script);
    assert!(said(&after).contains("never reused"), "{}", said(&after));
    repo.run("a", &[], script);
    assert_eq!(repo.runs(), 5);

    let stats = repo.tool("a").arg("stats").output().unwrap();
    let stats = String::from_utf8(stats.stdout).unwrap();
    assert!(stats.contains("check\t5\t0\t0\t1\t1\t1\t"), "{stats}");
}

#[test]
fn why_gives_the_reason_and_states_its_limits() {
    let repo = Repo::new();
    repo.run("a", &[], "true");
    repo.run("b", &[], "true");
    let output = repo.tool("b").args(["why", "check"]).output().unwrap();
    let text = String::from_utf8(output.stdout).unwrap();
    assert!(text.contains("check reused: pass"), "{text}");
    assert!(text.contains("the pass in a"), "{text}");
    assert!(text.contains("supported"), "{text}");
    assert!(text.contains("not detected"), "{text}");
}

#[test]
fn json_is_one_result_in_the_published_format() {
    let repo = Repo::new();
    let options = ["--tool", "echo tool 1.2"];
    repo.run("a", &options, "true");
    repo.run("b", &options, "true");
    let why = || {
        let output = repo.tool("b").args(["why", "check", "--json"]).output();
        serde_json::from_slice::<serde_json::Value>(&output.unwrap().stdout).unwrap()
    };
    let value = why();
    assert_eq!(value["schema"], 1);
    assert_eq!(value["check"], "check");
    assert_eq!(value["status"], "pass");
    assert_eq!(value["decision"], "reused");
    assert_eq!(value["evidence"]["class"], "supported");
    assert_eq!(value["validity"], "valid");
    assert_eq!(value["authority"], "informational");
    assert_eq!(value["toolchain"], "tool 1.2");
    assert!(value["identity"]["program"].is_string());
    assert!(value["provenance"]["worktree"]
        .as_str()
        .unwrap()
        .ends_with("/a"));
    assert!(value["reason"].as_str().unwrap().contains("the pass in a"));
    assert!(value["limits"].is_array());

    // A failure has no saved record, and an older pass must not stand in for it.
    fs::write(repo.at("b/src/x"), "two").unwrap();
    repo.run("b", &options, "exit 1");
    let value = why();
    assert_eq!(value["status"], "fail");
    assert_eq!(value["validity"], "unknown");
    assert!(value["evidence"].is_null());
}

#[test]
fn only_the_newest_passes_of_a_check_are_kept() {
    let repo = Repo::new();
    for n in 0..7 {
        fs::write(repo.at("a/src/x"), n.to_string()).unwrap();
        repo.run("a", &["--out", "out"], BUILD);
    }
    assert_eq!(repo.runs(), 7);
    for (input, runs) in [("6", 7), ("2", 7), ("0", 8)] {
        fs::write(repo.at("a/src/x"), input).unwrap();
        repo.run("a", &["--out", "out"], BUILD);
        assert_eq!(repo.runs(), runs, "input {input}");
        assert_eq!(fs::read_to_string(repo.at("a/out/lib")).unwrap(), input);
    }
}

#[test]
fn a_shadow_refresh_at_capacity_preserves_every_pass_for_other_worktrees() {
    let repo = Repo::new();
    let options = ["--out", "out"];
    for input in ["one", "two", "three", "four", "five"] {
        fs::write(repo.at("a/src/x"), input).unwrap();
        assert!(repo.run("a", &options, BUILD).status.success());
    }
    // The oldest key already occupies a slot. Verify it again in the other checkout.
    assert!(repo
        .run("b", &["--out", "out", "--shadow"], BUILD)
        .status
        .success());
    assert_eq!(repo.runs(), 6);
    for input in ["one", "two", "three", "four", "five"] {
        fs::write(repo.at("a/src/x"), input).unwrap();
        let result = repo.run("a", &options, BUILD);
        assert!(
            said(&result).contains("reused"),
            "{input}: {}",
            said(&result)
        );
        assert_eq!(fs::read_to_string(repo.at("a/out/lib")).unwrap(), input);
    }
    assert_eq!(repo.runs(), 6);
}

#[test]
fn a_pattern_covers_files_added_later_anywhere_below_it() {
    let repo = Repo::new();
    for tree in ["a", "b"] {
        fs::create_dir_all(repo.at(tree).join("api/one/obj")).unwrap();
        fs::write(repo.at(tree).join("api/one/x.props"), "x").unwrap();
        fs::write(repo.at(tree).join("api/one/code.cs"), tree).unwrap();
    }
    let options = ["--in", "api/**/*.props", "--skip", "obj"];
    repo.run("a", &options, "true");
    // code.cs differs, but nothing named it.
    assert!(said(&repo.run("b", &options, "true")).contains("reused"));

    fs::write(repo.at("b/api/one/obj/made.props"), "x").unwrap();
    assert!(said(&repo.run("b", &options, "true")).contains("reused"));

    fs::write(repo.at("b/api/top.props"), "suppress").unwrap();
    let added = repo.run("b", &options, "true");
    assert!(
        said(&added).contains("api/top.props changed"),
        "{}",
        said(&added)
    );
    assert_eq!(repo.runs(), 2);

    let typo = repo.run("b", &["--in", "api/**/*.prosp"], "true");
    assert!(said(&typo).contains("without saving"), "{}", said(&typo));
}

#[test]
fn a_skipped_name_is_left_out_and_stated_as_a_limit() {
    let repo = Repo::new();
    let script = "mkdir -p src/deep/cache && pwd > src/deep/cache/x";
    for tree in ["a", "b"] {
        fs::create_dir_all(repo.at(tree).join("src/deep")).unwrap();
    }
    let options = ["--skip", "cache"];
    let first = repo.run("a", &options, script);
    assert!(!said(&first).contains("not saved"), "{}", said(&first));
    repo.run("b", &options, script);
    assert_eq!(repo.runs(), 1);

    let output = repo.tool("b").args(["why", "check"]).output().unwrap();
    let text = String::from_utf8(output.stdout).unwrap();
    assert!(text.contains("changes in cache are ignored"), "{text}");

    // Without the option the same files count.
    repo.run("b", &[], "true");
    fs::write(repo.at("b/src/deep/cache"), "x").unwrap();
    repo.run("b", &[], "true");
    assert_eq!(repo.runs(), 3);
}

#[test]
fn a_closed_stderr_does_not_fail_the_command() {
    let repo = Repo::new();
    for _ in 0..2 {
        let (reader, writer) = std::io::pipe().unwrap();
        drop(reader);
        let status = repo
            .tool("a")
            .args(["run", "check", "--in", "src", "--", "true"])
            .stderr(writer)
            .status();
        assert!(status.unwrap().success());
    }
    let stats = repo.tool("a").arg("stats").output().unwrap();
    let stats = String::from_utf8(stats.stdout).unwrap();
    assert!(stats.contains("check\t1\t1\t"), "{stats}");
}

#[test]
fn a_path_outside_the_folder_is_refused() {
    let repo = Repo::new();
    let done = repo.run("a", &["--out", "../b"], "true");
    assert_eq!(done.status.code(), Some(2));
    assert_eq!(repo.runs(), 0);
}

#[test]
fn load_finds_work_started_in_a_worktree_and_names_its_repository() {
    let repo = Repo::new();
    let mut busy = Command::new("sh")
        .args(["-c", "while :; do :; done"])
        .current_dir(repo.at("b/src"))
        .spawn()
        .unwrap();
    let main = fs::canonicalize(repo.at("a")).unwrap();
    let tree = fs::canonicalize(repo.at("b")).unwrap();
    // A crowded machine can leave the loop waiting for a whole sample.
    let mut load = serde_json::Value::Null;
    for _ in 0..10 {
        let output = repo.tool("a").args(["load", "2", "--json"]).output();
        let output = output.unwrap();
        let sample = serde_json::from_slice(&output.stdout);
        let (true, Ok(sample)) = (output.status.success(), sample) else {
            busy.kill().unwrap();
            busy.wait().unwrap();
            panic!("{output:?}");
        };
        load = sample;
        if load["repositories"].get(main.to_str().unwrap()).is_some() {
            break;
        }
    }
    busy.kill().unwrap();
    busy.wait().unwrap();
    let used = &load["repositories"][main.to_str().unwrap()];
    let trees = serde_json::json!([tree.to_str().unwrap()]);
    assert_eq!(used["worktrees"], trees, "{load:#}");
    assert!(used["cores"].as_f64().unwrap() > 0.0, "{load:#}");
}

fn check(repo: &Repo, tree: &str, args: &[&str]) -> (bool, String) {
    let output = repo.tool(tree).arg("check").args(args).output().unwrap();
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    (output.status.success(), text + &said(&output))
}

/// Two checks with different inputs. `lint` fails while `src/x` says "bad".
fn declare(repo: &Repo) {
    fs::write(repo.at("a/docs"), "text").unwrap();
    let file = r#"
[check.lint]
run = 'echo lint >> "$LOG"; ! grep bad src/x'
in = ["src"]
[check.docs]
run = 'echo docs >> "$LOG"; test -s docs'
in = ["docs"]
"#;
    fs::write(repo.at("a/cat.toml"), file).unwrap();
    commit(repo, "a");
    git_in(repo, "b", &["reset", "-q", "--hard", "main"]);
}

fn git_in(repo: &Repo, tree: &str, args: &[&str]) {
    let done = Command::new("git")
        .args(["-c", "user.name=t", "-c", "user.email=t@example.com"])
        .args(args)
        .current_dir(repo.at(tree))
        .status();
    assert!(done.unwrap().success(), "git {args:?}");
}

fn commit(repo: &Repo, tree: &str) {
    git_in(repo, tree, &["add", "."]);
    git_in(repo, tree, &["commit", "-qm", "t"]);
}

#[test]
fn check_report_tracks_the_selected_batch_even_on_failure() {
    let repo = Repo::on_main();
    declare(&repo);
    let read = |name: &str| -> serde_json::Value {
        serde_json::from_slice(&fs::read(repo.at(name)).unwrap()).unwrap()
    };
    assert!(check(&repo, "a/src", &["--report", "../../a.json", "--jobs", "2"]).0);
    let a = read("a.json");
    assert_eq!(a["schema"], 1);
    assert_eq!(a["jobs"], 2);
    assert!(a["elapsed_ms"].is_u64() && a["started_ms"].is_u64());
    assert_eq!(a["checks"]["docs"]["passed"], true);
    fs::write(repo.at("b/src/x"), "bad").unwrap();
    assert!(!check(&repo, "b", &["--report", "../b.json"]).0);
    let b = read("b.json");
    let docs = &b["checks"]["docs"]["event"];
    assert_eq!(docs["decision"], "reused");
    assert!(docs["key"].is_string());
    assert_eq!(docs["key"], a["checks"]["docs"]["event"]["key"]);
    assert_eq!(b["checks"]["lint"]["passed"], false);
    assert_eq!(b["checks"]["lint"]["event"]["status"], "fail");
    assert!(check(&repo, "b", &["docs", "--shadow", "--report", "../s.json"]).0);
    let shadow = read("s.json");
    assert_eq!(shadow["shadow"], true);
    assert_eq!(shadow["declared"], 2);
    assert_eq!(shadow["checks"].as_object().unwrap().len(), 1);
    assert_eq!(shadow["checks"]["docs"]["event"]["agreed"], true);
    assert!(!check(&repo, "a", &["--report", "../a.json"]).0);
    assert_eq!(read("a.json"), a);
    assert!(!check(&repo, "a", &["--list", "--report", "../list.json"]).0);
    assert!(!repo.at("list.json").exists());
}

#[test]
fn check_runs_only_what_a_change_can_affect_in_any_checkout() {
    let repo = Repo::on_main();
    declare(&repo);
    let (passed, text) = check(&repo, "a", &[]);
    assert!(passed, "{text}");
    assert_eq!(repo.runs(), 2);
    let (passed, text) = check(&repo, "b", &[]);
    assert!(passed && text.contains("ran 0, reused 2"), "{text}");
    fs::write(repo.at("b/docs"), "more").unwrap();
    let (passed, text) = check(&repo, "b", &[]);
    assert!(passed && text.contains("ran 1, reused 1"), "{text}");
    assert_eq!(repo.runs(), 3);
    let (_, text) = check(&repo, "b", &["--shadow", "lint"]);
    assert!(text.contains("ran 1, reused 0"), "{text}");
    assert_eq!(repo.runs(), 4);
}

#[test]
fn one_failure_fails_the_whole_and_the_rest_still_run() {
    let repo = Repo::on_main();
    declare(&repo);
    fs::write(repo.at("a/src/x"), "bad").unwrap();
    let (passed, text) = check(&repo, "a", &[]);
    assert!(!passed && text.contains("failed: lint"), "{text}");
    assert!(text.contains("pass  ran    docs"), "{text}");
    assert!(
        text.contains("changed since") && text.contains("src/x"),
        "{text}"
    );
}

#[test]
fn a_failure_on_main_is_not_blamed_on_the_checkout_that_meets_it() {
    let repo = Repo::on_main();
    declare(&repo);
    fs::write(repo.at("a/src/x"), "bad").unwrap();
    commit(&repo, "a");
    git_in(&repo, "b", &["reset", "-q", "--hard", "main"]);
    fs::write(repo.at("b/docs"), "mine").unwrap();
    let (passed, text) = check(&repo, "b", &["lint"]);
    assert!(!passed && text.contains("not in your change"), "{text}");
    let (_, text) = check(&repo, "a", &["lint"]);
    assert!(text.contains("also failed in 1 other checkout"), "{text}");
    fs::remove_file(repo.at("b/src/x")).unwrap();
    fs::write(repo.at("b/src/y"), "bad").unwrap();
    fs::remove_file(repo.at("b/src/y")).unwrap();
    fs::write(
        repo.at("b/cat.toml"),
        "[check.lint]\nrun = 'false'\nin = ['src']\n",
    )
    .unwrap();
    let (_, text) = check(&repo, "b", &["lint"]);
    assert!(
        !text.contains("not in your change"),
        "deleted input: {text}"
    );
}

#[test]
fn a_mistake_in_the_file_is_an_error_and_never_a_pass() {
    let repo = Repo::on_main();
    for (file, expected) in [
        ("[check.a]\nrun = 'true'\n", "missing field `in`"),
        ("[check.a]\nrun = 'true'\nin = ['src']\nouts = []\n", "outs"),
        ("[check]\n", "declares no checks"),
    ] {
        fs::write(repo.at("a/cat.toml"), file).unwrap();
        let (passed, text) = check(&repo, "a", &[]);
        assert!(!passed && text.contains(expected), "{expected}: {text}");
    }
    declare(&repo);
    let (passed, text) = check(&repo, "a", &["nope"]);
    assert!(!passed && text.contains("no check named nope"), "{text}");
}

#[cfg(target_os = "macos")]
#[test]
fn enforcing_refuses_an_undeclared_file_and_the_network() {
    let repo = Repo::on_main();
    declare(&repo);
    fs::write(repo.at("a/one.txt"), "1").unwrap();
    for (options, script, passes) in [
        (&["--enforce"][..], "cat src/x", true),
        (&["--enforce"], "cat docs", false),
        (&["--enforce", "--in", "docs"], "cat docs", true),
        (&["--enforce", "--in", "*.txt"], "cat one.txt", true),
        (&["--enforce", "--in", "*.txt"], "cat docs", false),
        (&["--enforce"], "git ls-files", false),
        (
            &["--enforce", "--tool", "git ls-files"],
            "git ls-files",
            true,
        ),
        (&["--enforce", "--tool", "git ls-files"], "git log", false),
        (
            &["--enforce", "--tool", "git rev-parse HEAD"],
            "git log",
            true,
        ),
        (
            &["--enforce", "--tool", "git rev-parse HEAD"],
            "git ls-files",
            false,
        ),
        (&["--enforce"], "nc -z -G 2 1.1.1.1 53", false),
        (&[], "cat docs", true),
    ] {
        let output = repo.run("a", options, script);
        let text = said(&output);
        assert_eq!(
            output.status.success(),
            passes,
            "{options:?} {script}: {text}"
        );
    }
}

#[cfg(target_os = "macos")]
#[test]
fn inputs_lists_what_a_command_and_its_children_read() {
    let repo = Repo::on_main();
    declare(&repo);
    let output = repo
        .tool("a")
        .args(["inputs", "--", "sh", "-c", "cat src/x > /dev/null; exit 3"])
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&output.stdout).into_owned();
    assert_eq!(
        (text.as_str(), output.status.code()),
        ("src/x\n", Some(3)),
        "{}",
        said(&output)
    );
}

#[test]
fn a_file_added_to_a_listed_folder_is_a_change_and_an_edit_there_is_not() {
    let repo = Repo::on_main();
    declare(&repo);
    fs::create_dir_all(repo.at("a/list/deep")).unwrap();
    fs::write(repo.at("a/list/one"), "1").unwrap();
    let reused = |options: &[&str]| said(&repo.run("a", options, "true")).contains("reused");
    let (flat, deep) = (["--names", "list"], ["--names", "list/**"]);
    assert!(!reused(&flat) && reused(&flat) && !reused(&deep) && reused(&deep));
    fs::write(repo.at("a/list/one"), "2").unwrap();
    assert!(reused(&flat) && reused(&deep));
    fs::write(repo.at("a/list/deep/new"), "").unwrap();
    assert!(reused(&flat) && !reused(&deep));
    fs::write(repo.at("a/list/new"), "").unwrap();
    assert!(!reused(&flat) && !reused(&deep));
}

#[cfg(target_os = "macos")]
#[test]
fn an_observed_entry_works_as_written_and_sees_a_new_file() {
    let repo = Repo::on_main();
    fs::create_dir_all(repo.at("a/list")).unwrap();
    for name in 0..6 {
        fs::write(repo.at(&format!("a/list/{name}.txt")), "good").unwrap();
    }
    let script = "! cat list/*.txt | grep -q bad";
    let output = repo
        .tool("a")
        .args(["inputs", "--toml", "words", "--", "sh", "-c", script])
        .output()
        .unwrap();
    let entry = String::from_utf8_lossy(&output.stdout).into_owned();
    assert!(
        entry.contains("in = [\"list/*.txt\"]\nnames = [\"list\"]"),
        "{entry}{}",
        said(&output)
    );
    fs::write(repo.at("a/cat.toml"), entry).unwrap();
    let check = || repo.tool("a").arg("check").output().unwrap();
    let first = check();
    assert!(first.status.success(), "{}", said(&first));
    let again = String::from_utf8_lossy(&check().stdout).into_owned();
    assert!(again.contains("reused 1"), "{again}");
    fs::write(repo.at("a/list/new.txt"), "bad").unwrap();
    assert!(!check().status.success());
}

#[cfg(target_os = "macos")]
#[test]
fn an_observed_entry_names_what_the_command_asked_git() {
    let repo = Repo::on_main();
    for (script, listed, commits) in [
        ("cat src/x; git ls-files", true, false),
        ("cat src/x; git log -p", false, true),
        ("cat src/x", false, false),
    ] {
        let output = repo
            .tool("a")
            .args(["inputs", "--toml", "x", "--", "sh", "-c", script])
            .output()
            .unwrap();
        let text = String::from_utf8_lossy(&output.stdout).into_owned();
        assert!(text.contains("in = "), "{script}: {text}{}", said(&output));
        let tools = text
            .lines()
            .find(|line| line.starts_with("tools"))
            .unwrap_or("");
        assert_eq!(tools.contains("git ls-files"), listed, "{text}");
        assert_eq!(tools.contains("git rev-parse HEAD"), commits, "{text}");
    }
}

#[cfg(target_os = "macos")]
#[test]
fn a_saved_python_copy_counts_as_its_source() {
    let repo = Repo::on_main();
    fs::write(repo.at("a/src/helper.py"), "").unwrap();
    fs::create_dir_all(repo.at("a/src/__pycache__")).unwrap();
    fs::write(repo.at("a/src/__pycache__/helper.cpython-314.pyc"), "").unwrap();
    let output = repo
        .tool("a")
        .args([
            "inputs",
            "--",
            "cat",
            "src/__pycache__/helper.cpython-314.pyc",
        ])
        .output()
        .unwrap();
    assert_eq!(String::from_utf8_lossy(&output.stdout), "src/helper.py\n");
}

#[test]
fn a_cat_tool_run_by_a_check_answers_for_itself() {
    let repo = Repo::on_main();
    let tool = env!("CARGO_BIN_EXE_cat-tool");
    let toml = format!(
        "[check.outer]\nrun = \"\"\"'{tool}' run inner --in src -- grep -q one src/x\"\"\"\nin = [\"cat.toml\"]\n"
    );
    fs::write(repo.at("a/cat.toml"), toml).unwrap();
    let check = || repo.tool("a").arg("check").output().unwrap();
    assert!(check().status.success());
    let why = repo.tool("a").args(["why", "inner"]).output().unwrap();
    assert!(
        why.status.success(),
        "the inner run has a record of its own"
    );
}

#[test]
fn an_input_edited_while_a_check_runs_is_not_saved() {
    let repo = Repo::on_main();
    let toml = "[check.x]\nrun = \"echo more >> src/x\"\nin = [\"src\"]\n";
    fs::write(repo.at("a/cat.toml"), toml).unwrap();
    for _ in 0..2 {
        let output = repo.tool("a").arg("check").output().unwrap();
        assert!(!output.status.success());
        let text = String::from_utf8_lossy(&output.stdout);
        assert!(
            text.contains("ran 1, reused 0") && text.contains("inconclusive"),
            "{text}"
        );
    }
    let edited = fs::read_to_string(repo.at("a/src/x")).unwrap();
    fs::write(repo.at("a/src/x"), "one").unwrap();
    let output = repo.tool("a").arg("check").output().unwrap();
    assert!(
        String::from_utf8_lossy(&output.stdout).contains("ran 1, reused 0"),
        "{edited}"
    );
}

#[cfg(target_os = "macos")]
#[test]
fn a_check_that_asks_git_for_edits_sees_one_in_a_file_it_never_read() {
    let repo = Repo::on_main();
    fs::write(repo.at("a/other"), "same").unwrap();
    git_in(&repo, "a", &["add", "other"]);
    git_in(
        &repo,
        "a",
        &[
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-qm",
            "o",
        ],
    );
    for (script, name) in [
        ("cat src/x; git diff --quiet", "index"),
        (
            "cat src/x; git log -1 > /dev/null; git diff HEAD --quiet",
            "commit",
        ),
    ] {
        let output = repo
            .tool("a")
            .args(["inputs", "--toml", name, "--", "sh", "-c", script])
            .output()
            .unwrap();
        fs::write(repo.at("a/cat.toml"), output.stdout).unwrap();
        let check = || repo.tool("a").arg("check").output().unwrap();
        let first = check();
        assert!(
            first.status.success(),
            "{}",
            String::from_utf8_lossy(&first.stdout)
        );
        assert!(String::from_utf8_lossy(&check().stdout).contains("reused 1"));
        fs::write(repo.at("a/other"), "edited").unwrap();
        assert!(!check().status.success(), "{name}: the edit was hidden");
        fs::write(repo.at("a/other"), "same").unwrap();
    }
}

#[cfg(target_os = "macos")]
#[test]
fn a_check_of_what_a_branch_changed_may_read_whatever_it_changed() {
    let repo = Repo::on_main();
    let options = [
        "--enforce",
        "--tool",
        "git rev-parse HEAD",
        "--tool",
        "git diff HEAD",
    ];
    let output = repo.run("a", &options, "cat docs");
    assert!(!output.status.success(), "docs does not exist yet");
    fs::write(repo.at("a/docs"), "new").unwrap();
    git_in(&repo, "a", &["add", "docs"]);
    assert!(repo.run("a", &options, "cat docs").status.success());
}

#[test]
fn a_check_that_both_passed_and_failed_on_the_same_inputs_always_runs() {
    let repo = Repo::on_main();
    let flag = repo.at("flag");
    let toml = format!(
        "[check.x]\nrun = \"test ! -e '{}'\"\nin = [\"src\"]\n",
        flag.display()
    );
    fs::write(repo.at("a/cat.toml"), toml).unwrap();
    let check = |options: &[&str]| {
        let output = repo.tool("a").arg("check").args(options).output().unwrap();
        String::from_utf8_lossy(&output.stdout).to_string()
    };
    assert!(check(&[]).contains("ran 1, reused 0"));
    assert!(check(&[]).contains("ran 0, reused 1"));
    fs::write(&flag, "").unwrap();
    assert!(check(&["--shadow"]).contains("FAIL"));
    fs::remove_file(&flag).unwrap();
    assert!(check(&[]).contains("ran 1, reused 0"));
    assert!(check(&[]).contains("ran 1, reused 0"));
}

#[test]
fn a_reused_check_puts_its_output_back() {
    let repo = Repo::on_main();
    let toml = "[check.x]\nrun = \"cp src/x made\"\nin = [\"src\"]\nout = [\"made\"]\n";
    fs::write(repo.at("a/cat.toml"), toml).unwrap();
    let check = || repo.tool("a").arg("check").output().unwrap();
    assert!(check().status.success());
    let made = fs::read(repo.at("a/made")).unwrap();
    fs::remove_file(repo.at("a/made")).unwrap();
    assert!(String::from_utf8_lossy(&check().stdout).contains("reused 1"));
    assert_eq!(fs::read(repo.at("a/made")).unwrap(), made);
}

#[cfg(target_os = "macos")]
#[test]
fn a_file_git_does_not_track_is_refused_until_declared() {
    let repo = Repo::on_main();
    fs::write(repo.at("a/.gitignore"), "ignored\n").unwrap();
    git_in(&repo, "a", &["add", ".gitignore"]);
    git_in(
        &repo,
        "a",
        &[
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-qm",
            "i",
        ],
    );
    fs::create_dir(repo.at("a/new")).unwrap();
    for file in ["ignored", "untracked", "new/file"] {
        fs::write(repo.at("a").join(file), "good").unwrap();
        let mut options = vec![
            "--enforce",
            "--tool",
            "git rev-parse HEAD",
            "--tool",
            "git diff HEAD",
        ];
        let script = format!("cat src/x && grep -q good {file}");
        assert!(
            !repo.run("a", &options, &script).status.success(),
            "{file} was read undeclared"
        );
        options.extend(["--in", file]);
        assert!(
            repo.run("a", &options, &script).status.success(),
            "{file} was declared"
        );
        fs::write(repo.at("a").join(file), "bad").unwrap();
        assert!(
            !repo.run("a", &options, &script).status.success(),
            "{file}: the edit was hidden"
        );
    }
}

#[cfg(target_os = "macos")]
#[test]
fn an_enforced_check_does_not_retry_its_own_failure_hint() {
    let repo = Repo::on_main();
    // A second invocation would hide the first failure.
    let entry = r#"[check.x]
run = 'echo ran >> "$LOG"; if [ "$(wc -l < "$LOG")" -eq 1 ]; then echo first-fault; exit 1; fi'
in = ["src"]
enforce = true
"#;
    fs::write(repo.at("a/cat.toml"), entry).unwrap();
    let (passed, text) = check(&repo, "a", &["x"]);
    assert!(!passed && text.contains("first-fault"), "{text}");
    assert!(!text.contains("Renew"), "{text}");
    assert_eq!(repo.runs(), 1);
}

#[cfg(target_os = "macos")]
#[test]
fn an_enforced_failure_still_identifies_another_affected_checkout() {
    let repo = Repo::on_main();
    for tree in ["a", "b"] {
        fs::write(
            repo.at(&format!("{tree}/cat.toml")),
            "[check.x]\nrun = 'echo ran >> \"$LOG\"; exit 1'\nin = ['src']\nenforce = true\n",
        )
        .unwrap();
        let (passed, text) = check(&repo, tree, &["x"]);
        assert!(!passed, "{text}");
        if tree == "b" {
            assert!(text.contains("also failed in 1 other checkout"), "{text}");
        }
    }
    assert_eq!(repo.runs(), 2);
}

#[cfg(target_os = "macos")]
#[test]
fn a_stale_entry_gives_the_true_result_and_saves_nothing() {
    let repo = Repo::on_main();
    fs::write(repo.at("a/new"), "good").unwrap();
    let toml = |run: &str| {
        let entry = format!("[check.x]\nrun = \"{run}\"\nin = [\"src\"]\nenforce = true\n");
        fs::write(repo.at("a/cat.toml"), entry).unwrap();
    };
    let check = || {
        let output = repo.tool("a").arg("check").output().unwrap();
        let text = String::from_utf8_lossy(&output.stdout).to_string();
        (output.status.success(), text)
    };
    toml("grep -q good new");
    for _ in 0..2 {
        let (passed, text) = check();
        assert!(
            passed && text.contains("reused 0") && text.contains("Renew"),
            "{text}"
        );
    }
    fs::write(repo.at("a/new"), "bad").unwrap();
    assert!(!check().0, "a real failure stays one");
    toml("grep -q good new; curl -sS --max-time 5 http://192.0.2.1/");
    let (passed, text) = check();
    assert!(
        !passed && !text.contains("timed out"),
        "the network stays refused: {text}"
    );
}

#[cfg(target_os = "macos")]
#[test]
fn what_a_build_leaves_behind_is_not_an_input() {
    let repo = Repo::on_main();
    fs::write(repo.at("a/.gitignore"), "made/\n").unwrap();
    git_in(&repo, "a", &["add", ".gitignore"]);
    let script = "mkdir -p made && cp src/x made/x && cat made/x";
    let output = repo
        .tool("a")
        .args(["inputs", "--toml", "build", "--", "sh", "-c", script])
        .output()
        .unwrap();
    let entry = String::from_utf8_lossy(&output.stdout).to_string();
    assert!(
        entry.contains("\"made\"") && !entry.contains("made/x\","),
        "{entry}"
    );
    fs::write(repo.at("a/cat.toml"), &entry).unwrap();
    let check = || {
        let output = repo.tool("a").arg("check").output().unwrap();
        String::from_utf8_lossy(&output.stdout).to_string()
    };
    let first = check();
    assert!(
        first.contains("ran 1") && !first.contains("Renew"),
        "{first}"
    );
    assert!(check().contains("reused 1"));
    fs::write(repo.at("a/src/x"), "changed").unwrap();
    assert!(check().contains("ran 1"));
    // A tracked file in a folder of that name is no leftover.
    fs::write(repo.at("a/made/kept"), "kept").unwrap();
    git_in(&repo, "a", &["add", "-f", "made/kept"]);
    fs::write(repo.at("a/src/x"), "again").unwrap();
    assert!(check().contains("Renew"));
}

#[test]
fn a_check_that_fails_at_random_is_named_and_runs_whatever_its_inputs() {
    let repo = Repo::on_main();
    let flag = repo.at("flag");
    let toml = format!(
        "[check.x]\nrun = \"test ! -e '{}'\"\nin = [\"src\"]\n",
        flag.display()
    );
    fs::write(repo.at("a/cat.toml"), toml).unwrap();
    let check = |options: &[&str]| {
        let output = repo.tool("a").arg("check").args(options).output().unwrap();
        String::from_utf8_lossy(&output.stdout).to_string()
    };
    check(&[]);
    fs::write(&flag, "").unwrap();
    check(&["--shadow"]);
    fs::remove_file(&flag).unwrap();
    // Other inputs, on which it has only passed.
    fs::write(repo.at("a/src/x"), "other").unwrap();
    for _ in 0..20 {
        let text = check(&[]);
        assert!(
            text.contains("reused 0") && text.contains("always run"),
            "{text}"
        );
    }
    let text = check(&[]);
    assert!(
        text.contains("reused 1") && !text.contains("always run"),
        "{text}"
    );
}

/// Pause one worktree after the initial batch lookup and before the
/// price check. The second worktree can now change what is known.
fn while_queued(contradict: bool) {
    use std::time::{Duration, Instant};
    let repo = Repo::new();
    let config = r#"
[check.price]
run = "grep -qw one src/x && test ! -f ../rejected"
in = ["src"]
[check.barrier]
run = "touch ../ready || exit 1; i=0; while test ! -e ../release; do i=$((i+1)); test $i -lt 600 || exit 1; sleep 0.05; done"
in = ["cat.toml"]
"#;
    for tree in ["a", "b"] {
        fs::write(repo.at(&format!("{tree}/cat.toml")), config).unwrap();
    }
    if contradict {
        fs::write(repo.at("b/src/x"), "other one").unwrap();
        assert!(repo
            .tool("b")
            .args(["check", "price"])
            .output()
            .unwrap()
            .status
            .success());
    }
    assert!(repo
        .tool("a")
        .args(["check", "price"])
        .output()
        .unwrap()
        .status
        .success());
    let child = repo
        .tool("a")
        .args(["check", "--jobs", "1"])
        .stdout(std::process::Stdio::piped())
        .spawn()
        .unwrap();
    let start = Instant::now();
    while !repo.at("ready").exists() && start.elapsed() < Duration::from_secs(15) {
        std::thread::sleep(Duration::from_millis(10));
    }
    let ready = repo.at("ready").exists();
    let changed = if contradict {
        fs::write(repo.at("rejected"), "").unwrap();
        !repo
            .tool("b")
            .args(["check", "price", "--shadow"])
            .output()
            .unwrap()
            .status
            .success()
    } else {
        fs::write(repo.at("a/src/x"), "two").unwrap();
        true
    };
    fs::write(repo.at("release"), "").unwrap();
    let output = child.wait_with_output().unwrap();
    let text = String::from_utf8_lossy(&output.stdout);
    assert!(
        ready && changed && !output.status.success() && text.contains("FAIL  ran    price"),
        "{text}"
    );
}

#[test]
fn queued_check_sees_a_later_edit() {
    while_queued(false);
}

#[test]
fn queued_check_sees_another_worktrees_shadow_failure() {
    while_queued(true);
}

#[test]
fn batches_use_the_root_even_when_called_from_a_subdirectory() {
    let repo = Repo::new();
    fs::write(
        repo.at("a/cat.toml"),
        "[check.price]\nrun='echo ran >> \"$LOG\"'\nin=['x']\n",
    )
    .unwrap();
    fs::write(repo.at("a/x"), "one").unwrap();
    let direct = |dir| {
        repo.tool(dir)
            .args([
                "run",
                "price",
                "--in",
                "x",
                "--",
                "sh",
                "-c",
                r#"echo ran >> "$LOG""#,
            ])
            .output()
            .unwrap()
            .status
            .success()
    };
    assert!(direct("a/src"));
    let (ok, text) = check(&repo, "a/src", &[]);
    assert!(ok && text.contains("pass  ran    price"), "{text}");
    assert!(direct("a"));
    let (ok, text) = check(&repo, "a/src", &[]);
    assert!(ok && text.contains("pass  reused price"), "{text}");
    assert_eq!(fs::read_to_string(repo.at("log")).unwrap(), "ran\nran\n");
}

#[test]
fn a_mixture_of_two_edits_is_not_a_pass() {
    let repo = Repo::new();
    fs::write(repo.at("a/src/y"), "zero").unwrap();
    // Neither (one, zero), (zero, zero) nor (zero, one) satisfies the check.
    // A reader can nevertheless see (one, one).
    let script = "grep -q one src/x && echo zero > src/x && echo one > src/y && grep -q one src/y";
    let output = repo.run("a", &[], script);
    assert_eq!(output.status.code(), Some(2), "{}", said(&output));
    let why = repo
        .tool("a")
        .args(["why", "check", "--json"])
        .output()
        .unwrap();
    let row: serde_json::Value = serde_json::from_slice(&why.stdout).unwrap();
    assert_eq!(row["status"], "unknown");
    assert_eq!(row["validity"], "unknown");
    assert!(row["reason"]
        .as_str()
        .unwrap()
        .contains("changed while it ran"));
}

#[test]
fn a_shadow_with_changed_inputs_cannot_contradict_an_earlier_pass() {
    let repo = Repo::new();
    let script = "if test -e ../edit; then echo two > src/x; exit 7; fi";
    assert!(repo.run("a", &[], script).status.success());
    fs::write(repo.at("edit"), "").unwrap();
    let shadow = repo.run("b", &["--shadow"], script);
    assert_eq!(shadow.status.code(), Some(7));
    assert!(said(&shadow).contains("inconclusive"));
    fs::remove_file(repo.at("edit")).unwrap();
    let next = repo.run("a", &[], script);
    assert!(said(&next).contains("reused"), "{}", said(&next));
    let stats = repo.tool("a").arg("stats").output().unwrap();
    let text = String::from_utf8_lossy(&stats.stdout);
    assert!(text.contains("check\t2\t1\t1\t0\t0\t0\t"), "{text}");
}

#[test]
fn a_missing_input_at_completion_is_inconclusive() {
    let repo = Repo::new();
    let output = repo.run("a", &[], "mv src/x ../x; rmdir src");
    assert_eq!(output.status.code(), Some(2));
    assert!(said(&output).contains("could not be checked again"));
}

#[test]
fn a_busy_key_leaves_the_worker_free_for_another_check() {
    use std::time::{Duration, Instant};
    let repo = Repo::new();
    let config = r#"
[check.first]
run = "echo ran >> ../runs; touch ../locked; i=0; while test ! -e ../release; do i=$((i+1)); test $i -lt 400 || exit 1; sleep 0.05; done"
in = ["src"]
[check.second]
run = "touch ../progress"
in = ["cat.toml"]
"#;
    for tree in ["a", "b"] {
        fs::write(repo.at(&format!("{tree}/cat.toml")), config).unwrap();
    }
    let wait = |name: &str| {
        let start = Instant::now();
        while !repo.at(name).exists() && start.elapsed() < Duration::from_secs(8) {
            std::thread::sleep(Duration::from_millis(10));
        }
        repo.at(name).exists()
    };
    let leader = repo.tool("a").args(["check", "first"]).spawn().unwrap();
    assert!(wait("locked"));
    let follower = repo
        .tool("b")
        .args(["check", "--jobs", "1"])
        .stdout(std::process::Stdio::piped())
        .spawn()
        .unwrap();
    let progressed = wait("progress");
    fs::write(repo.at("release"), "").unwrap();
    assert!(leader.wait_with_output().unwrap().status.success());
    let output = follower.wait_with_output().unwrap();
    let text = String::from_utf8_lossy(&output.stdout);
    assert!(progressed, "independent check waited for the busy key");
    assert!(
        output.status.success() && text.contains("reused first"),
        "{text}"
    );
    assert_eq!(fs::read_to_string(repo.at("runs")).unwrap(), "ran\n");
}

#[test]
fn a_reader_that_leaves_early_does_not_crash_a_report() {
    let repo = Repo::new();
    for args in [&["stats"][..], &["load"], &["load", "--json"]] {
        let (reader, writer) = std::io::pipe().unwrap();
        drop(reader);
        let out = Command::new(env!("CARGO_BIN_EXE_cat-tool"))
            .args(args)
            .current_dir(repo.at("a"))
            .env("CAT_STORE", repo.at("store"))
            .stdout(writer)
            .output()
            .unwrap();
        let error = String::from_utf8_lossy(&out.stderr);
        assert!(out.status.success(), "{args:?}: {error}");
    }
}

#[test]
fn parallel_hits_share_a_fresh_probe_and_reject_a_changed_answer() {
    let repo = Repo::new();
    fs::write(
        repo.at("a/probe"),
        r#"
echo probe >> ../calls
if test -f ../change && test "$(wc -l < ../calls)" -ge 2; then echo two; else echo one; fi
"#,
    )
    .unwrap();
    let mut config = String::new();
    for name in ["first", "second", "third"] {
        config.push_str(&format!(
            r#"
[check.{name}]
run = "echo ran >> ../runs"
in = ["src/*"]
tools = ["sh probe"]
"#
        ));
    }
    fs::write(repo.at("a/cat.toml"), config).unwrap();
    let batch = || {
        repo.tool("a")
            .args(["check", "--jobs", "2"])
            .output()
            .unwrap()
    };
    assert!(batch().status.success());
    fs::write(repo.at("calls"), "").unwrap();
    let warm = batch();
    assert!(warm.status.success());
    assert_eq!(
        String::from_utf8_lossy(&warm.stdout)
            .matches("pass  reused")
            .count(),
        3
    );
    assert_eq!(
        fs::read_to_string(repo.at("calls"))
            .unwrap()
            .lines()
            .count(),
        2
    );
    fs::write(repo.at("calls"), "").unwrap();
    fs::write(repo.at("change"), "").unwrap();
    let changed = batch();
    assert!(changed.status.success());
    assert!(!String::from_utf8_lossy(&changed.stdout).contains("pass  reused"));
    assert_eq!(
        fs::read_to_string(repo.at("runs")).unwrap().lines().count(),
        6
    );
}

#[cfg(unix)]
fn program(path: &Path, script: &str) {
    use std::os::unix::fs::PermissionsExt;
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, format!("#!/bin/sh\n{script}\n")).unwrap();
    fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
}

#[cfg(unix)]
#[test]
fn a_replaced_program_runs_again_though_its_version_is_the_same() {
    let repo = Repo::new();
    let version = "[ \"$1\" = --version ] && echo lint 1.0 && exit 0";
    let path = |bin: &str| {
        let rest = std::env::var("PATH").unwrap();
        format!("{}:{rest}", repo.at(bin).display())
    };
    let lint = |bin: &str, command: &[&str]| {
        repo.tool("a")
            .env("PATH", path(bin))
            .args(["run", "lint", "--in", "src"])
            .args(command)
            .output()
            .unwrap()
    };
    // Named as a tool, and as the command itself.
    for command in [
        &["--tool", "lint --version", "--", "sh", "-c", "lint src"][..],
        &["--", "lint", "src"],
    ] {
        program(&repo.at("one/lint"), &format!("{version}; exit 0"));
        program(&repo.at("two/lint"), &format!("{version}; exit 0"));
        assert!(lint("one", command).status.success());
        let moved = lint("two", command);
        assert!(said(&moved).contains("reused"), "{}", said(&moved));

        program(&repo.at("two/lint"), &format!("{version}; exit 3"));
        let replaced = lint("two", command);
        assert_eq!(replaced.status.code(), Some(3), "{}", said(&replaced));
        assert!(
            said(&replaced).contains("program `lint` changed"),
            "{}",
            said(&replaced)
        );
    }
}

/// The same size, with its modification time put back, as an installer leaves it.
#[cfg(unix)]
#[test]
fn a_remembered_program_is_read_again_once_it_is_touched() {
    let repo = Repo::new();
    let lint = repo.at("bin/lint");
    let run = || {
        repo.tool("a")
            .args(["run", "lint", "--in", "src", "--"])
            .arg(&lint)
            .output()
            .unwrap()
    };
    program(&lint, "exit 0");
    std::thread::sleep(std::time::Duration::from_secs(5));
    let time = fs::metadata(&lint).unwrap().modified().unwrap();
    assert!(run().status.success());
    let scope = fs::read_dir(repo.at("store")).unwrap().next().unwrap();
    let notes = scope.unwrap().path().join("programs");
    // The script and the shell that runs it.
    assert_eq!(fs::read_dir(notes).unwrap().count(), 2);
    assert!(said(&run()).contains("reused"));

    program(&lint, "exit 3");
    let file = fs::File::options().write(true).open(&lint).unwrap();
    file.set_modified(time).unwrap();
    drop(file);
    assert_eq!(run().status.code(), Some(3));
}

#[test]
fn a_run_is_explained_by_the_closest_pass_and_counted_by_input() {
    let repo = Repo::new();
    let fill = |text: &str| {
        for name in ["v", "w", "x", "y"] {
            fs::write(repo.at("a/src").join(name), text).unwrap();
        }
    };
    fill("mine");
    repo.run("a", &[], "true");
    fill("another branch");
    repo.run("a", &[], "true");
    fill("mine");
    fs::write(repo.at("a/src/w"), "edited").unwrap();
    let edited = repo.run("a", &[], "true");
    assert!(
        said(&edited).contains("running: src/w changed since"),
        "{}",
        said(&edited)
    );

    let stats = repo.tool("a").args(["stats", "--changed"]).output();
    let stats = String::from_utf8(stats.unwrap().stdout).unwrap();
    let lines: Vec<&str> = stats.lines().collect();
    assert_eq!(lines[1], "check\tsrc/w\t2\t1", "{stats}");
    assert!(lines.contains(&"check\tsrc/x\t1\t0"), "{stats}");
}

#[cfg(unix)]
#[test]
fn a_new_store_is_closed_to_other_accounts() {
    use std::os::unix::fs::PermissionsExt;
    let repo = Repo::new();
    repo.run("a", &[], "true");
    for entry in fs::read_dir(repo.at("store")).unwrap() {
        let mode = entry.unwrap().metadata().unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o700);
    }
}

#[test]
fn equal_size_preserved_mtime_cannot_hide_a_failure() {
    let repo = Repo::on_main();
    declare(&repo);
    assert!(check(&repo, "a", &[]).0);
    let cached = check(&repo, "a", &[]);
    assert!(
        cached.0 && cached.1.contains("ran 0, reused 2"),
        "{}",
        cached.1
    );
    let file = repo.at("a/src/x");
    let time = fs::metadata(&file).unwrap().modified().unwrap();
    assert_eq!(fs::read(&file).unwrap(), b"one");
    fs::write(&file, "bad").unwrap();
    fs::File::options()
        .write(true)
        .open(&file)
        .unwrap()
        .set_modified(time)
        .unwrap();
    assert_eq!(fs::metadata(&file).unwrap().modified().unwrap(), time);
    let result = check(&repo, "a", &[]);
    assert!(
        !result.0 && result.1.contains("failed: lint"),
        "{}",
        result.1
    );
    assert_eq!(repo.runs(), 3);
}

#[cfg(unix)]
#[test]
fn a_program_named_in_a_run_line_counts_unless_the_repository_holds_it() {
    let repo = Repo::new();
    let path = format!(
        "{}:{}:{}",
        repo.at("a/bin").display(),
        repo.at("bin").display(),
        std::env::var("PATH").unwrap()
    );
    let check = || {
        let done = repo.tool("a").env("PATH", &path).arg("check").output();
        let done = done.unwrap();
        let text = String::from_utf8(done.stdout).unwrap();
        (done.status.success(), text)
    };
    let declare = |run: &str| {
        let text = format!("[check.lint]\nrun = \"{run}\"\nin = [\"src\"]\n");
        fs::write(repo.at("a/cat.toml"), text).unwrap();
    };
    program(&repo.at("bin/lint"), "exit 0");
    declare("lint src");
    assert!(check().1.contains("ran"));
    assert!(check().1.contains("reused"));
    program(&repo.at("bin/lint"), "exit 1");
    assert!(!check().0, "the replaced program was not run");

    // Built by the check itself, and different each time.
    program(&repo.at("a/bin/own"), "exit 0");
    declare("echo \\\"# $$\\\" >> bin/own; own");
    assert!(check().1.contains("ran"));
    assert!(check().1.contains("reused"));
}

/// Installing a tool first is ordinary, and must not turn a pass into a failure.
#[cfg(unix)]
#[test]
fn a_check_that_installs_its_program_passes_and_is_saved_once_it_is_there() {
    let repo = Repo::new();
    fs::create_dir_all(repo.at("bin")).unwrap();
    program(&repo.at("made"), "exit 0");
    let path = format!(
        "{}:{}",
        repo.at("bin").display(),
        std::env::var("PATH").unwrap()
    );
    let run = || {
        let script = "test -e ../bin/own || cp ../made ../bin/own; own";
        let mut command = repo.tool("a");
        command
            .env("PATH", &path)
            .args(["run", "own", "--in", "src"]);
        command.args(["--", "sh", "-c", script]).output().unwrap()
    };
    let first = run();
    assert!(first.status.success(), "{}", said(&first));
    assert!(said(&first).contains("not saved"), "{}", said(&first));
    assert!(run().status.success());
    let third = run();
    assert!(said(&third).contains("reused"), "{}", said(&third));
}

#[cfg(unix)]
#[test]
fn a_program_started_inside_a_script_counts() {
    let repo = Repo::new();
    let path = format!(
        "{}:{}",
        repo.at("bin").display(),
        std::env::var("PATH").unwrap()
    );
    fs::create_dir_all(repo.at("a/scripts")).unwrap();
    fs::write(
        repo.at("a/scripts/all.sh"),
        "set -e\ncd \"$(dirname \"$0\")/..\"\n. scripts/common.sh\nscripts/one\n",
    )
    .unwrap();
    fs::write(repo.at("a/scripts/common.sh"), "sourced src\n").unwrap();
    // In the repository, and so looked into but not counted itself.
    program(&repo.at("a/scripts/one"), "wrapper src");
    program(&repo.at("bin/wrapper"), "exec real \"$@\"");
    for name in ["sourced", "real"] {
        program(&repo.at("bin").join(name), "exit 0");
    }
    let run = |command: &[&str]| {
        repo.tool("a")
            .env("PATH", &path)
            .args(["run", "all", "--in", "src", "--"])
            .args(command)
            .output()
            .unwrap()
    };
    for command in [
        &["bash", "scripts/all.sh"][..],
        &["sh", "-c", "bash scripts/all.sh"],
    ] {
        for name in ["sourced", "real"] {
            let file = repo.at("bin").join(name);
            assert!(run(command).status.success());
            assert!(said(&run(command)).contains("reused"));
            program(&file, "exit 1");
            let replaced = run(command);
            assert!(!replaced.status.success(), "{}", said(&replaced));
            let named = format!("program `{name}` changed");
            assert!(said(&replaced).contains(&named), "{}", said(&replaced));
            program(&file, "exit 0; # again");
        }
    }
}

#[test]
fn a_long_log_is_shortened_without_losing_a_run_or_a_total() {
    let repo = Repo::new();
    repo.run("a", &[], "exit 1");
    fs::write(repo.at("a/src/x"), "two").unwrap();
    repo.run("a", &[], "true");
    assert!(said(&repo.run("a", &[], "exit 0")).contains("running"));
    assert!(said(&repo.run("a", &[], "exit 0")).contains("reused"));
    let scope = fs::read_dir(repo.at("store")).unwrap().next().unwrap();
    let log = scope.unwrap().path().join("events.jsonl");
    let text = fs::read_to_string(&log).unwrap();
    let reused = text.lines().last().unwrap();
    let runs = || -> Vec<String> {
        let text = fs::read_to_string(&log).unwrap();
        let ran = text.lines().filter(|l| l.contains("\"decision\":\"ran\""));
        ran.map(String::from).collect()
    };
    let (before, more) = (runs(), (5 << 20) / reused.len());
    fs::write(
        &log,
        format!("{text}{}", format!("{reused}\n").repeat(more)),
    )
    .unwrap();

    std::thread::scope(|scope| {
        for tree in ["a", "b", "a", "b"] {
            let repo = &repo;
            scope.spawn(move || {
                for _ in 0..5 {
                    repo.run(tree, &[], "exit 0");
                }
            });
        }
    });
    assert!(fs::metadata(&log).unwrap().len() < 2 << 20);
    let after = runs();
    assert_eq!(after[..before.len()], before);
    let stats = repo.tool("a").arg("stats").output().unwrap();
    let stats = String::from_utf8(stats.stdout).unwrap();
    let row: Vec<&str> = stats.lines().nth(1).unwrap().split('\t').collect();
    let count = |at: usize| row[at].parse::<usize>().unwrap();
    // Every event is there: what was written, and 20 runs at once.
    assert_eq!(count(1), after.len());
    assert_eq!(count(1) + count(2), text.lines().count() + more + 20);
}

// The batch reads both inputs before dispatch. One worker and a first
// check with no history put the edit between that read and the lint.
fn moving_batch(next: &str) -> Repo {
    let repo = Repo::on_main();
    let file = r#"
[check.advance]
run = 'cp next src/x'
in = ["next"]
[check.lint]
run = 'echo lint >> "$LOG"; ! grep bad src/x'
in = ["src"]
"#;
    for tree in ["a", "b"] {
        fs::write(repo.at(&format!("{tree}/cat.toml")), file).unwrap();
    }
    fs::write(repo.at("a/next"), next).unwrap();
    fs::write(repo.at("b/src/x"), next).unwrap();
    repo
}

#[test]
fn moving_batch_joins_the_pass_for_the_updated_inputs_in_either_order() {
    for warm in [false, true] {
        let repo = moving_batch("updated");
        if warm {
            assert!(check(&repo, "b", &["lint"]).0);
        }
        let (passed, text) = check(&repo, "a", &["--jobs", "1"]);
        assert!(passed, "{text}");
        assert!(check(&repo, "b", &["lint"]).0);
        assert_eq!(repo.runs(), 1, "warm={warm}: {text}");
        fs::write(repo.at("b/src/x"), "one").unwrap();
        assert!(check(&repo, "b", &["lint"]).0);
        assert_eq!(repo.runs(), 2, "no pass for the old inputs");
    }
}

#[test]
fn moving_batch_cannot_hide_a_failure_or_skip_a_shadow() {
    let repo = moving_batch("bad");
    assert!(check(&repo, "a", &["lint"]).0);
    assert!(!check(&repo, "a", &["--jobs", "1"]).0);
    assert!(!check(&repo, "b", &["lint"]).0);
    assert_eq!(repo.runs(), 3);

    let repo = moving_batch("updated");
    assert!(check(&repo, "b", &["lint"]).0);
    assert!(check(&repo, "a", &["--jobs", "1", "--shadow"]).0);
    assert_eq!(repo.runs(), 2);
}

#[test]
fn moving_batch_stops_after_one_replacement_and_publishes_nothing() {
    let repo = Repo::new();
    fs::write(
        repo.at("a/probe"),
        r#"
if ! test -f ../first; then touch ../first; echo one
elif ! test -f ../second; then touch ../second; echo two
else echo three
fi
"#,
    )
    .unwrap();
    fs::write(
        repo.at("a/cat.toml"),
        r#"
[check.lint]
run = 'echo lint >> "$LOG"'
in = ["src"]
tools = ["sh probe"]
"#,
    )
    .unwrap();
    for expected in [1, 2, 2] {
        let (passed, text) = check(&repo, "a", &[]);
        assert!(passed, "{text}");
        assert_eq!(repo.runs(), expected, "{text}");
    }
}
