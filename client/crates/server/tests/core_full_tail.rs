//! 다시 붙은 클라가 받는 묶음의 꼬리 순서 — 정본(`_send_full_inner`)처럼 **종류마다** 묶이나.
//!
//! 정본은 `status` 뒤에 blocks(전 패널) → cwd(전 패널) → claude(전 패널)를 보낸다. blocks·cwd 의
//! 순서는 블랙박스(`tests/test_blackbox_attach_snapshot.py`)가 두 서버에서 잰다. Claude 꼬리는
//! Claude 패널이 있어야 나와서 여기서 잰다 — 진짜 `claude` 는 띄우지 않는다.

mod live;

use std::path::Path;

use live::{Client, Server};
use serde_json::{Value, json};
use server::features::claude::transcript;

const CAPS: [&str; 3] = ["blocks", "cwd", "claude"];
const TAIL: [&str; 3] = ["blocks", "cwd", "claude"];

/// `hit` 인 프레임을 이미 봤으면 그것, 아니면 올 때까지 읽는다. 안 오면 그동안 온 것을 적는다.
#[track_caller]
fn seen(c: &mut Client, what: &str, hit: impl Fn(&Value) -> bool) -> Value {
    loop {
        if let Some(m) = c.seen.iter().find(|m| hit(m)) {
            return m.clone();
        }
        if c.try_recv().is_none() {
            let rest: Vec<&Value> = c.seen.iter().filter(|m| TAIL.iter().any(|k| m["t"] == *k)).collect();
            panic!("{what} 가 안 왔다(시험 전제). 받은 꼬리 종류: {rest:?}");
        }
    }
}

#[test]
fn the_tail_of_a_full_resync_goes_out_kind_by_kind() {
    // cwd(OSC 7) · Claude 화면 — 한 패널에 꼬리 세 종류가 다 생긴다(Claude 패널의 blocks 는 턴 목록이다).
    let screen = "\x1b]7;file://host/w/proj\x1b\\\
                  \x1b[H\x1b[J⏺ ready\r\n\r\n────────────\r\n❯ \r\n────────────\r\n  ? for shortcuts\x1b[4;3H";
    let s = Server::prepared("ft", false, |home| {
        // 기록 파일은 패널 셸의 작업 폴더 이름으로 찾는다. 그 폴더의 여러 표기마다 하나씩 둔다.
        let root = home.join("claude/projects");
        let line = json!({"type": "user", "cwd": home, "message": {"content": "hi"}}).to_string();
        for name in transcript::cwd_variants(&home.to_string_lossy()) {
            let dir = transcript::project_dir_for(&name, &root);
            std::fs::create_dir_all(&dir).unwrap();
            std::fs::write(dir.join("s1.jsonl"), format!("{line}\n")).unwrap();
        }
        vec![("PYTMUX_SHELL_INTEGRATION", "0".into())]
    });
    let home = s.state("").parent().unwrap().to_owned();
    let (go, shown) = (home.join(if cfg!(windows) { "go.cmd" } else { "go.sh" }), home.join("shown"));
    let q = |p: &Path| p.display().to_string();
    // 화면을 그리고 입력을 기다리는 가짜 Claude.
    let text = if cfg!(windows) {
        format!("@echo off\r\nchcp 65001 >nul\r\ntype {}\r\nset /p A=\r\n", q(&shown))
    } else {
        format!("cat {}; read A\n", q(&shown))
    };
    std::fs::write(&go, text).unwrap();
    std::fs::write(&shown, screen).unwrap();

    let hello = json!({"t": "hello", "proto": 1, "cols": 80, "rows": 24, "caps": CAPS});
    let mut a = s.open(hello.clone());
    a.until(|m| m["t"] == "status");
    let first = a.seen.iter().find(|m| m["t"] == "layout").unwrap()["active"].as_i64().unwrap();
    a.cmd("new_window", json!({"cwd": home}));
    let tab = a.until(|m| m["t"] == "layout" && m["active"].as_i64().is_some_and(|p| p > first));
    let pane = tab["active"].as_i64().unwrap();
    let run = if cfg!(windows) { format!("cd /d {} & {}", q(&home), q(&go)) } else { format!("cd {}; sh go.sh", q(&home)) };
    a.type_line(&run);
    // 전제: 그 패널에 세 종류가 다 생겼다(먼저 붙은 클라가 방송으로 받는다).
    seen(&mut a, "cwd", |m| m["t"] == "cwd" && m["pane"] == pane && m["cwd"] == "/w/proj");
    seen(&mut a, "claude 꼬리", |m| m["t"] == "claude" && m["pane"] == pane && m["tail"].as_str().is_some_and(|t| t.contains("hi")));
    seen(&mut a, "blocks", |m| m["t"] == "blocks" && m["pane"] == pane && m["blocks"].is_array());

    // 늦게 붙은 클라의 묶음: `status` 에 붙어 오는 꼬리를 종류가 끊길 때까지 모은다.
    let mut b = s.open(hello);
    b.until(|m| m["t"] == "status");
    let mut kinds: Vec<String> = Vec::new();
    while kinds.last().is_none_or(|k| k != "claude") {
        let m = b.try_recv().expect("꼬리를 읽다 끊겼다");
        let kind = m["t"].as_str().unwrap_or_default().to_owned();
        assert!(TAIL.contains(&&kind[..]), "꼬리가 claude 없이 끝났다: {kinds:?} 다음에 {m}");
        assert_eq!(m["pane"], pane, "{m}");
        kinds.push(kind);
    }
    // 패널마다 엮으면 blocks → claude → cwd 라, claude 에서 멈춘 목록에 cwd 가 없다.
    assert_eq!(kinds, TAIL, "정본의 순서는 blocks → cwd → claude 다");
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}
