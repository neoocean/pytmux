//! Claude 의 SessionEnd 훅으로 이슈를 놓는 길과, 은퇴한 상태줄 다리의 뒤치다꺼리. 정본 `issuehook`.
//!
//! 의도한 차이: 정본의 훅은 파이썬 스크립트이고 여기서는 이 이진의 하위명령이다(`panehelper`).

use std::fs;
use std::path::Path;

use pty::Env;
use serde_json::{Value, json};

use crate::ipc::publish::write_private_atomic;
use crate::persist::json::dumps;

/// 훅 하위명령과 그 사건.
pub const HOOK: &str = "issue-hook";
pub const SESSION_END: &str = "session-end";
/// 훅 하나가 claude 를 붙잡아 두는 최대 시간(초).
const LIMIT: u64 = 5;
const SETTINGS: &str = "PYTMUX_CC_ISSUE_SETTINGS";

/// 훅 설정을 얹어 `claude` 를 띄우는 cmd 명령. 못 얹으면 `None` 이고 그냥 `claude` 를 띄운다.
pub fn windows_command(cc: &Path, exe: &Path, env: &mut Env) -> Option<String> {
    let dirs = env.get("PATH")?;
    if !std::env::split_paths(dirs).any(|d| !d.as_os_str().is_empty() && d.join("claude.exe").is_file()) {
        return None;
    }
    let path = std::path::absolute(cc.join("issue-lifecycle.json")).ok()?;
    // PTY 가 argv 를 부호화한 뒤에 cmd 가 이 경로를 편다. 그때 뜻이 바뀌는 글자는 못 싣는다.
    let text = path.to_str().filter(|p| !p.contains(['"', '%', '!', '\r', '\n']))?;
    let hook = json!({
        "type": "command", "command": exe.to_str()?, "args": [HOOK, SESSION_END], "timeout": LIMIT,
    });
    let body = dumps(&json!({"hooks": {"SessionEnd": [{"hooks": [hook]}]}}));
    if fs::read(&path).ok().as_deref() != Some(body.as_bytes()) {
        fs::create_dir_all(cc).ok()?;
        write_private_atomic(&path, body.as_bytes()).ok()?;
    }
    env.set(SETTINGS, format!("\"{text}\""));
    Some(format!("claude.exe --settings %{SETTINGS}%"))
}

/// 훅이 받은 사건이 정말 실행의 끝인가. `/clear` 와 `/resume` 는 프로세스를 살려 둔다.
pub fn really_ended(raw: &[u8]) -> bool {
    let v: Value = serde_json::from_slice(raw).unwrap_or_default();
    v["reason"].as_str().is_some_and(|r| r != "clear" && r != "resume")
}

/// 은퇴한 상태줄 다리가 `cc` 에 남긴 것을 치우고 지운 이름들을 준다. 이슈 훅의 설정은 안 건드린다.
pub fn retire_statusline_bridge(cc: &Path) -> Vec<&'static str> {
    let mut gone = Vec::new();
    if fs::remove_file(cc.join("bin/claude")).is_ok() {
        gone.push("bin/claude");
    }
    // 비었을 때만 지워진다.
    let _ = fs::remove_dir(cc.join("bin"));
    for (dir, name) in [("sl", "sl/"), ("titled", "titled/")] {
        let dir = cc.join(dir);
        if fs::symlink_metadata(&dir).is_ok_and(|m| m.is_dir()) && fs::remove_dir_all(&dir).is_ok() {
            gone.push(name);
        }
    }
    // 우리 것이라고 가릴 수 있을 때만 지운다.
    let ours = |p: &Path| fs::read_to_string(p).is_ok_and(|t| t.contains("ccbridge.py"));
    let settings = cc.join("settings.json");
    if ours(&settings) && fs::remove_file(&settings).is_ok() {
        gone.push("settings.json");
    }
    let names = cc.join("namesync.json");
    if names.is_file() && fs::remove_file(&names).is_ok() {
        gone.push("namesync.json");
    }
    gone
}