use std::io::Write;
use std::process::{Command, Stdio};

fn hook(event: &str) -> String {
    let mut child = Command::new(env!("CARGO_BIN_EXE_cat-tool"))
        .arg("hook")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut stdin = child.stdin.take().unwrap();
    stdin.write_all(event.as_bytes()).unwrap();
    drop(stdin);
    let output = child.wait_with_output().unwrap();
    assert!(output.status.success(), "a hook that fails gets in the way");
    String::from_utf8(output.stdout).unwrap()
}

#[test]
fn an_event_is_answered_with_the_new_command_or_with_nothing() {
    let event = |command: &str| {
        serde_json::json!({
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": { "command": command, "description": "Test" },
        })
        .to_string()
    };
    let answer: serde_json::Value = serde_json::from_str(&hook(&event(
        "cd api && dotnet test Api.Tests --filter Name~A",
    )))
    .unwrap();
    assert_eq!(
        answer["hookSpecificOutput"]["updatedInput"],
        serde_json::json!({
            "command": "cd api && cat-tool slice -- dotnet test Api.Tests --filter Name~A",
            "description": "Test",
        })
    );
    assert_eq!(hook(&event("ls")), "");
    assert_eq!(
        hook(&event("dotnet test Api.Tests --filter A; git push")),
        ""
    );
    assert_eq!(hook("not json"), "");
}
