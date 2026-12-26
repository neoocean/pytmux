//! 진짜 서버에서 재는 Claude 의 남은 기능들. 진짜 `claude` 는 띄우지 않는다.

mod live;

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use live::{LIMIT, Server};
use serde_json::{Value, json};

fn sh(windows: &str, posix: &str) -> String {
    if cfg!(windows) { windows } else { posix }.to_owned()
}

/// 이름이 `claude` 인 것은 `bin` 의 것만 보이는 PATH.
fn only(bin: &Path) -> OsString {
    let system = if cfg!(windows) {
        vec![PathBuf::from(std::env::var_os("SystemRoot").unwrap()).join("System32")]
    } else {
        ["/usr/bin", "/bin"].map(PathBuf::from).to_vec()
    };
    std::env::join_paths([bin.to_owned()].into_iter().chain(system)).unwrap()
}

fn script(dir: &Path, windows: &str, posix: &str) {
    std::fs::create_dir_all(dir).unwrap();
    if cfg!(windows) {
        return std::fs::write(dir.join("claude.cmd"), windows).unwrap();
    }
    let file = dir.join("claude");
    std::fs::write(&file, format!("#!/bin/sh\n{posix}\n")).unwrap();
    #[cfg(unix)]
    std::fs::set_permissions(&file, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
}

fn ledger(s: &Server) -> Value {
    let raw = std::fs::read(s.published(".claude-sessions.json")).unwrap_or_default();
    serde_json::from_slice(&raw).unwrap_or_default()
}

fn wait(what: &str, s: &Server, done: impl Fn() -> bool) {
    let end = Instant::now() + LIMIT;
    while !done() {
        assert!(Instant::now() < end, "{what}: {} / {}", s.log(), ledger(s));
        std::thread::sleep(Duration::from_millis(50));
    }
}

/// 이 서버의 셸 아래(또는 셸 자신)에서 `name` 으로 도는 것.
fn below(server: u32, name: &str) -> Option<u32> {
    let rows: Vec<(u32, u32, String)> = pty::proc::ProcessTable::snapshot()
        .unwrap()
        .rows()
        .map(|(pid, parent, name)| (pid, parent, name.to_owned()))
        .collect();
    let mine = |mut pid: u32| {
        for _ in 0..8 {
            match rows.iter().find(|r| r.0 == pid) {
                Some(r) if r.1 == server => return true,
                Some(r) => pid = r.1,
                None => return false,
            }
        }
        false
    };
    // POSIX 의 이름은 명령줄 전체다.
    let is = |line: &str| line.split_whitespace().next().is_some_and(|w| w.ends_with(name));
    rows.iter().find(|r| is(&r.2) && mine(r.0)).map(|r| r.0)
}

/// 명령줄이 `claude …` 인 프로세스를 띄우고 그 pid 를 준다(POSIX). 셸을 그 이름으로 부른다 —
/// `sleep` 은 안 된다: 불린 이름으로 동작을 고르는 coreutils(Ubuntu 26.04)에서는 바로 끝난다.
fn run_fake_claude(s: &Server, c: &mut live::Client) -> u32 {
    let fake = s.state("claude");
    #[cfg(unix)]
    std::os::unix::fs::symlink("/bin/sh", &fake).unwrap();
    // 뒤의 `:` 가 셸을 붙들어 둔다 — 없으면 셸이 `sleep` 으로 갈아탄다.
    std::fs::write(s.state("wait"), "sleep 300\n:\n").unwrap();
    c.type_line(&format!("{} {}", fake.display(), s.state("wait").display()));
    wait("가짜 claude 가 안 떴다", s, || below(s.pid(), "claude").is_some());
    below(s.pid(), "claude").unwrap()
}

/// 붙을 때 이미 화면에 있던 글은 다시 오지 않는다.
fn shows(c: &mut live::Client, pane: i64, want: &str) {
    if !c.seen.iter().any(|m| m["pane"] == pane && m["rows"].to_string().contains(want)) {
        c.until_text(pane, want);
    }
}

#[test]
fn sessions_come_back_after_a_crash_and_not_after_a_kill() {
    let mut s = Server::prepared("cr", false, |home| {
        let bin = home.join("bin");
        script(&bin, "@echo resumed-%2\r\n", "echo resumed-$2");
        let logs = home.join("claude/projects/any");
        std::fs::create_dir_all(&logs).unwrap();
        std::fs::create_dir_all(home.join("claude/sessions")).unwrap();
        let line = json!({"type": "user", "cwd": home, "message": {"content": "hi"}}).to_string();
        for id in ["s1", "s2", "s9"] {
            std::fs::write(logs.join(format!("{id}.jsonl")), &line).unwrap();
        }
        let pane = |id: &str| {
            json!({"type": "pane", "title": id, "cwd": home, "key": id, "claude": {"id": id, "cwd": home, "args": []}})
        };
        let plain = json!({"type": "pane", "title": "plain", "cwd": home, "key": "x"});
        let split = json!({"type": "split", "orient": "tb", "ratio": 0.6, "a": pane("s2"), "b": plain});
        let tab = |name: &str, root| json!({"name": name, "auto_rename": false, "pinned": false, "root": root});
        let data = json!({"version": 1, "sessions": [{"name": "work", "active_index": 1, "tabs": [
            tab("one", pane("s1")), tab("two", split), tab("gone", pane("nothing")),
        ]}]});
        let base = if cfg!(windows) { "default" } else { "default.sock" };
        let file = home.join("state").join(format!("{base}.claude-sessions.json"));
        std::fs::write(file, data.to_string()).unwrap();
        vec![("PATH", only(&bin))]
    });
    let mut c = s.attach();
    let shape = c.seen.iter().rev().find(|m| m["t"] == "layout").unwrap().clone();
    assert_eq!(shape["panes"].as_array().unwrap().len(), 2, "{shape}");
    let st = c.seen.iter().rev().find(|m| m["t"] == "status").unwrap().to_string();
    assert!(st.contains("\"work\"") && st.contains("\"one\"") && st.contains("\"two\"") && !st.contains("\"gone\""), "{st}");
    shows(&mut c, shape["panes"][0]["id"].as_i64().unwrap(), "resumed-s2");
    assert!(s.log().contains("claude_restore_skipped"), "{}", s.log());

    // 도는 Claude 를 흉내낸다. Windows 는 시작 시각으로, POSIX 는 명령줄로 알아본다.
    let shell = if cfg!(windows) {
        below(s.pid(), "cmd.exe").unwrap()
    } else {
        run_fake_claude(&s, &mut c)
    };
    let born = pty::proc::process_identity(shell).unwrap().started.to_string();
    let mark = json!({"pid": shell, "sessionId": "s9", "cwd": s.state(""), "kind": "interactive", "startedAt": 1, "procStart": born});
    let sessions = s.state("").parent().unwrap().join("claude/sessions");
    std::fs::write(sessions.join(format!("{shell}.json")), mark.to_string()).unwrap();
    // 되살리는 중인 패널은 10분 동안 앞 세션을 지킨다. 새 탭의 셸이 그것을 물려받는다.
    c.cmd("new_window", json!({}));
    wait("두 세션이 장부에 남는다", &s, || {
        let l = ledger(&s).to_string();
        l.contains("\"s1\"") && l.contains("\"s2\"") && !l.contains("nothing")
    });

    s.crash_and_start();
    let mut c = s.attach();
    let shape = c.seen.iter().rev().find(|m| m["t"] == "layout").unwrap().clone();
    shows(&mut c, shape["panes"][0]["id"].as_i64().unwrap(), "resumed-s2");

    // 사용자가 닫은 탭은 바로 잊는다. 백업에도 안 남는다.
    c.cmd("kill_window", json!({}));
    wait("닫은 탭이 남았다", &s, || {
        let l = ledger(&s).to_string();
        l.contains("\"s1\"") && !l.contains("\"s2\"")
    });
    let file = s.published(".claude-sessions.json");
    let backup = s.published(".claude-sessions.json.bak");
    assert!(!std::fs::read_to_string(&backup).unwrap().contains("\"s2\""));
    let sees = move || file.exists() || backup.exists();
    assert!(sees());
    s.stop_and(|| assert!(!sees(), "끈 서버의 세션이 남았다"));
}

#[test]
fn a_running_claude_is_written_down_and_forgotten_when_turned_off() {
    let s = Server::prepared("cw", false, |home| {
        std::fs::create_dir_all(home.join("claude/sessions")).unwrap();
        script(&home.join("bin"), "@echo never\r\n", "echo never");
        vec![("PATH", only(&home.join("bin")))]
    });
    let mut c = s.attach();
    c.type_line("echo up-1-");
    c.until(|m| m["rows"].to_string().contains("up-1-"));
    assert_eq!(ledger(&s), Value::Null, "Claude 가 없으면 파일도 없다");
    let pid = if cfg!(windows) {
        below(s.pid(), "cmd.exe").unwrap()
    } else {
        run_fake_claude(&s, &mut c)
    };
    let born = pty::proc::process_identity(pid).unwrap().started.to_string();
    let mark = json!({"pid": pid, "sessionId": "run-1", "cwd": "/w", "startedAt": 1, "procStart": born});
    let sessions = s.state("").parent().unwrap().join("claude/sessions");
    std::fs::write(sessions.join(format!("{pid}.json")), mark.to_string()).unwrap();
    wait("도는 세션이 안 적혔다", &s, || {
        ledger(&s)["sessions"][0]["tabs"][0]["root"]["claude"] == json!({"id": "run-1", "cwd": "/w", "args": []})
    });
    c.cmd("set_claude_restore", json!({"value": false}));
    wait("껐는데 장부가 남았다", &s, || !s.published(".claude-sessions.json").exists());
    c.cmd("set_claude_restore", json!({"value": true}));
    wait("다시 켰는데 안 적는다", &s, || ledger(&s).to_string().contains("run-1"));
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

#[test]
fn the_helper_in_the_shell_reads_and_writes_the_prompt() {
    let s = Server::prepared("cx", false, |home| {
        std::fs::create_dir_all(home.join("state/cc/sl")).unwrap();
        std::fs::write(home.join("state/default.opts.json"), r#"{"plugin_opts":{"claude_edit_exact":true}}"#).unwrap();
        std::fs::write(home.join("state/default.sock.opts.json"), r#"{"plugin_opts":{"claude_edit_exact":true}}"#).unwrap();
        // 도우미가 맡은 일이 없으면 여는 «원래 편집기».
        vec![("VISUAL", sh("cmd /c type", "cat").into())]
    });
    assert!(!s.state("cc/sl").exists(), "은퇴한 다리가 남았다");
    let mut c = s.attach();
    let shape = c.seen.iter().rev().find(|m| m["t"] == "layout").unwrap().clone();
    let pane = shape["panes"][0]["id"].as_i64().unwrap();
    assert_eq!(shape["panes"][0]["exact"], true, "{shape}");
    let run = |file: &Path| sh(&format!("%VISUAL% {}", file.display()), &format!("$VISUAL {}", file.display()));
    let other = s.state("words.txt");
    std::fs::write(&other, "plain-words\n").unwrap();
    c.type_line(&run(&other));
    c.until_text(pane, "plain-words");

    let file = s.state("claude-prompt-1.md");
    // 도우미가 2초 안에 안 뜨면 서버가 일을 거둔다. 프로세스가 늦게 뜨는 상자가 있어 다시 한다.
    let mut ask = |req: i64, body: &str, msg: Value| {
        for _ in 0..12 {
            std::fs::write(&file, body).unwrap();
            let mut msg = msg.clone();
            (msg["pane"], msg["req"]) = (pane.into(), req.into());
            c.cmd("claude_exact", msg);
            // 셸의 입력 줄에는 서버가 쓴 Ctrl+G 가 글자로 남아 있다.
            c.type_line("");
            c.type_line(&run(&file));
            let got = c.until(|m| m["t"] == "claude_exact" && m["req"] == req);
            if got["reason"] != "timeout" {
                return (got, std::fs::read_to_string(&file).unwrap());
            }
            std::thread::sleep(Duration::from_secs(3));
        }
        let rows = c.seen.iter().rev().filter(|m| m["pane"] == pane && m["rows"].is_array()).take(3);
        panic!("도우미가 한 번도 제때 안 떴다: {} {:?}", s.log(), rows.map(|m| m["rows"].to_string()).collect::<Vec<_>>());
    };
    let (got, left) = ask(1, "가나\nb", json!({"op": "read"}));
    assert_eq!((&got["ok"], &got["text"], left.as_str()), (&json!(true), &json!("가나\nb"), "가나\nb"), "{got}");
    let (got, left) = ask(2, "old", json!({"op": "write", "text": "새 글", "expect": "old"}));
    assert_eq!((&got["ok"], &got["text"], left.as_str()), (&json!(true), &json!("새 글"), "새 글"), "{got}");
    let (got, left) = ask(3, "typed more", json!({"op": "write", "text": "x", "expect": "old"}));
    assert_eq!((&got["reason"], &got["text"], left.as_str()), (&json!("changed"), &json!("typed more"), "typed more"));
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

/// 사용량 API 를 껐으면(`PYTMUX_CLAUDE_USAGE_API=0` — 하니스가 세운다) 쓸 자격이 있고 손으로 다시
/// 부르라고 해도 밖으로 안 나간다.
#[test]
fn a_switched_off_usage_api_makes_no_call_even_when_asked() {
    let s = Server::prepared("cu", false, |home| {
        std::fs::create_dir_all(home.join("claude")).unwrap();
        std::fs::write(home.join("claude/.credentials.json"), r#"{"claudeAiOauth":{"accessToken":"fake"}}"#).unwrap();
        // 그래도 나간다면 닿는 곳은 이 상자의 닫힌 포트다. 그 실패는 로그에 남는다.
        vec![("HTTPS_PROXY", "http://127.0.0.1:1".into()), ("NO_PROXY", OsString::new())]
    });
    let mut c = s.attach();
    c.cmd("refresh_usage", json!({}));
    c.until(|m| m["t"] == "status");
    let end = Instant::now() + Duration::from_secs(3);
    while Instant::now() < end {
        assert!(below(s.pid(), "curl.exe").or(below(s.pid(), "curl")).is_none(), "curl 이 떴다");
        assert!(!s.log().contains("usage_api"), "{}", s.log());
        std::thread::sleep(Duration::from_millis(50));
    }
    s.stop();
}

/// 꺼진 채 뜬 서버에서 켜도 그때부터 적는다(정본은 적는 루프가 늘 돌고 설정만 본다).
#[test]
fn the_ledger_starts_when_restore_is_turned_on_later() {
    let s = Server::prepared("co", false, |home| {
        std::fs::create_dir_all(home.join("claude/sessions")).unwrap();
        script(&home.join("bin"), "@echo never\r\n", "echo never");
        for base in ["default", "default.sock"] {
            std::fs::write(home.join(format!("state/{base}.opts.json")), r#"{"claude_restore":false}"#).unwrap();
        }
        vec![("PATH", only(&home.join("bin")))]
    });
    let mut c = s.attach();
    let pid = if cfg!(windows) {
        c.type_line("echo up-1-");
        c.until(|m| m["rows"].to_string().contains("up-1-"));
        below(s.pid(), "cmd.exe").unwrap()
    } else {
        run_fake_claude(&s, &mut c)
    };
    let born = pty::proc::process_identity(pid).unwrap().started.to_string();
    let mark = json!({"pid": pid, "sessionId": "late-1", "cwd": "/w", "startedAt": 1, "procStart": born});
    let sessions = s.state("").parent().unwrap().join("claude/sessions");
    std::fs::write(sessions.join(format!("{pid}.json")), mark.to_string()).unwrap();
    c.cmd("set_claude_restore", json!({"value": true}));
    wait("켰는데 안 적는다", &s, || ledger(&s).to_string().contains("late-1"));
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

/// 이름을 고정한 탭을 되살리면, 리줌된 Claude 가 떠도 그 이름이 그대로다.
///
/// pytmux-1047 은 이것을 이름 동기화의 가드(`mark_restored`)로 지켰다. 그 기능이 pytmux-1056 에서
/// 은퇴해 가드도 걷혔고, 이제는 **가드 없이** 참이어야 한다: 모든 머신·OS 에 맞는 규칙이 그 폴더에
/// 저장돼 있어도 아무 탭 이름도 안 바뀐다 — 같은 폴더의 새 탭에서 뜬 Claude 도(은퇴 전에는 그 탭이
/// 규칙의 이름 `app` 이 됐다). 저장된 규칙은 설정을 다시 써도 `opts.json` 에 읽은 그대로 남는다.
#[test]
fn a_restored_tab_with_a_fixed_name_keeps_it_when_claude_comes_back() {
    let screen = "\x1b[H\x1b[J⏺ ready\r\n\r\n────────────\r\n❯ \r\n────────────\r\n  ? for shortcuts\x1b[4;3H";
    let s = Server::prepared("ck", false, |home| {
        let (bin, shown) = (home.join("bin"), home.join("shown"));
        std::fs::write(&shown, screen).unwrap();
        // 화면을 그리고 입력을 기다리는 가짜 Claude.
        script(
            &bin,
            &format!("@echo off\r\nchcp 65001 >nul\r\ntype {}\r\nset /p A=\r\n", shown.display()),
            &format!("cat {}; read A", shown.display()),
        );
        let logs = home.join("claude/projects/any");
        std::fs::create_dir_all(&logs).unwrap();
        std::fs::create_dir_all(home.join("claude/sessions")).unwrap();
        let line = json!({"type": "user", "cwd": home, "message": {"content": "hi"}}).to_string();
        std::fs::write(logs.join("s1.jsonl"), &line).unwrap();
        let pane = json!({"type": "pane", "title": "mine", "cwd": home, "key": "s1", "claude": {"id": "s1", "cwd": home, "args": []}});
        let tab = json!({"name": "kept", "auto_rename": false, "pinned": false, "root": pane});
        let data = json!({"version": 1, "sessions": [{"name": "work", "active_index": 0, "tabs": [tab]}]});
        let opts = json!({"namesync_auto": true, "plugin_opts": {"namesync_rules": rules(home)}});
        for base in ["default", "default.sock"] {
            std::fs::write(home.join(format!("state/{base}.claude-sessions.json")), data.to_string()).unwrap();
            std::fs::write(home.join(format!("state/{base}.opts.json")), opts.to_string()).unwrap();
        }
        vec![("PATH", only(&bin)), ("PYTMUX_SHELL_INTEGRATION", "0".into())]
    });
    let home = s.state("").parent().unwrap().to_owned();
    let mut c = s.attach();
    let names = |m: &Value| -> Vec<String> {
        m["windows"].as_array().into_iter().flatten().filter_map(|w| Some(w["name"].as_str()?.to_owned())).collect()
    };
    let idle = |m: &Value| m["t"] == "status" && m["panes_claude"].to_string().contains("\"idle\"");
    // 되살린 탭에 리줌된 Claude 가 떴다.
    if !c.seen.iter().any(idle) {
        c.until(idle);
    }
    // 같은 폴더의 새 탭에서 Claude 가 뜬다 — 은퇴 전에는 이 탭의 이름이 규칙의 `app` 으로 바뀌었다.
    let last = c.seen.iter().rev().find(|m| m["t"] == "layout").unwrap()["active"].as_i64().unwrap();
    c.cmd("new_window", json!({"cwd": home}));
    c.until(|m| m["t"] == "layout" && m["active"].as_i64().is_some_and(|p| p > last));
    c.type_line("claude");
    c.until(|m| idle(m) && names(m).len() == 2);
    // 화면을 읽은 다음 바퀴가 여러 번 돌 틈. 그동안 아무 이름도 안 바뀐다.
    std::thread::sleep(Duration::from_secs(2));
    // 설정을 다시 쓰게 한다(평범한 옵션 하나) — 그 상태가 마지막 판이다.
    c.cmd("set_exit_bang", json!({"value": false}));
    let st = c.until(|m| m["t"] == "status" && m["exit_bang"] == false);
    assert_eq!(names(&st)[0], "kept", "{st}");
    let renamed = |m: &Value| names(m).iter().any(|n| n == "app") || m["pane_title"] == "app";
    assert!(!c.seen.iter().any(renamed), "규칙의 이름이 어딘가에 붙었다");
    assert!(st["namesync_auto"].is_null(), "은퇴한 칸이 상태에 실린다: {st}");
    let saved: Value = serde_json::from_slice(&std::fs::read(opts_file(&s)).unwrap()).unwrap();
    assert_eq!(saved["exit_bang"], false, "대조군 — 설정을 다시 썼다: {saved}");
    assert_eq!(saved["plugin_opts"]["namesync_rules"], rules(&home), "저장해 둔 규칙을 잃었다: {saved}");
    assert!(saved.get("namesync_auto").is_none(), "{saved}");
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

/// 사용자가 편집기로 저장해 둔 규칙 — 정제하면 모양이 바뀌는 줄(양끝 공백 · 모르는 칸)을 섞었다.
/// 화면에 모델 서명도 `ctx:N%` 도 없는 Claude(전체화면 Claude 가 그렇다 · pytmux-1107): 상태줄의 모델과
/// 컨텍스트는 그 패널 기록의 마지막 응답에서 온다 — 그리고 기록이 자라면 화면이 그대로여도 따라 바뀐다.
#[test]
fn a_claude_that_names_nothing_on_screen_gets_its_model_and_context_from_the_record() {
    use server::features::claude::transcript;
    use std::io::Write as _;
    let screen = "\x1b[H\x1b[J⏺ ready\r\n\r\n────────────\r\n❯ \r\n────────────\r\n  ? for shortcuts\x1b[4;3H";
    let said = |model: &str, read: u64| {
        let usage = json!({"input_tokens": 12, "cache_creation_input_tokens": 3000, "cache_read_input_tokens": read, "output_tokens": 9});
        json!({"type": "assistant", "message": {"model": model, "usage": usage, "content": [{"type": "text", "text": "답"}]}}).to_string()
    };
    let s = Server::prepared("cm", false, |home| {
        let (bin, shown) = (home.join("bin"), home.join("shown"));
        std::fs::write(&shown, screen).unwrap();
        script(
            &bin,
            &format!("@echo off\r\nchcp 65001 >nul\r\ntype {}\r\nset /p A=\r\n", shown.display()),
            &format!("cat {}; read A", shown.display()),
        );
        vec![("PATH", only(&bin)), ("PYTMUX_SHELL_INTEGRATION", "0".into())]
    });
    let home = s.state("").parent().unwrap().to_owned();
    let mut c = s.attach();
    // 기록 폴더의 이름은 패널 셸의 작업 폴더에서 나온다 — 서버가 보는 그 값을 그대로 쓴다.
    let name = if cfg!(windows) { "cmd.exe" } else { "sh" };
    // 셸이 막 뜬 순간에는 작업 폴더를 아직 못 읽을 수 있다(부하에서 실측) — 읽힐 때까지 기다린다.
    let shell_cwd = || below(s.pid(), name).and_then(pty::proc::process_cwd);
    // 읽힌 그 값을 쥔다 — 한 번 읽혔다고 다음 읽기가 되는 것은 아니다(부하에서 두 번째 읽기가 비었다).
    let seen = std::cell::RefCell::new(None);
    wait("패널 셸의 작업 폴더를 못 읽었다", &s, || {
        *seen.borrow_mut() = shell_cwd();
        seen.borrow().is_some()
    });
    let cwd: std::path::PathBuf = seen.into_inner().expect("셸의 작업 폴더");
    let logs = transcript::project_dir_for(&cwd.to_string_lossy(), &home.join("claude/projects"));
    std::fs::create_dir_all(&logs).unwrap();
    let ask = json!({"type": "user", "cwd": cwd, "message": {"content": "hi"}}).to_string();
    let record = logs.join("s1.jsonl");
    std::fs::write(&record, format!("{ask}\n{}\n", said("claude-fable-5-2", 181_309))).unwrap();
    c.type_line("claude");
    let badges = |m: &Value| -> Vec<(String, String)> {
        let all = m["plugin_badges"].as_array().into_iter().flatten();
        all.filter_map(|b| Some((b["kind"].as_str()?.to_owned(), b["text"].as_str()?.to_owned()))).collect()
    };
    let shows = |model: &'static str, ctx: &'static str| {
        move |m: &Value| m["t"] == "status" && m["claude_model"] == model && m["claude_usage"] == ctx
    };
    let st = c.until(shows("fable-5.2", "ctx:184k"));
    // 호출부까지: 클라가 그리는 것은 `plugin_badges` 다. 모델이 컨텍스트 앞이다.
    let drawn = badges(&st);
    assert_eq!(&drawn[..2], [("model".into(), "fable-5.2".into()), ("ctx".into(), "ctx:184k".into())], "{st}");

    // 화면은 그대로인데 기록이 자랐다(모델을 바꿨고 컨텍스트가 줄었다).
    let mut out = std::fs::File::options().append(true).open(&record).unwrap();
    writeln!(out, "{}", said("claude-haiku-4-5-20251001", 40_488)).unwrap();
    drop(out);
    let st = c.until(shows("haiku-4.5", "ctx:44k"));
    assert!(badges(&st).contains(&("ctx".into(), "ctx:44k".into())), "{st}");
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

fn rules(home: &Path) -> Value {
    json!([{"host": "", "os": "", "path": home, "keyword": "app"}, {"path": " ~/x ", "keyword": " y ", "note": 1}])
}

fn opts_file(s: &Server) -> PathBuf {
    ["default", "default.sock"]
        .iter()
        .map(|b| s.state(&format!("{b}.opts.json")))
        .max_by_key(|p| std::fs::metadata(p).and_then(|m| m.modified()).ok())
        .unwrap()
}

/// 은퇴한 이름 동기화(pytmux-1056)의 옛 클라 action 은 안내로 답하고, 규칙이 맞는 폴더에서 Claude 가
/// 떠도 `/rename` 이 프롬프트에 들어가지 않는다(은퇴 전에는 `got-[/rename app]` 이 찍혔다).
#[test]
fn the_retired_name_sync_answers_with_a_notice_and_types_no_rename() {
    let s = Server::prepared("cn", false, |home| {
        let opts = json!({"plugin_opts": {"namesync_rules": [{"host": "", "os": "", "path": home, "keyword": "app"}]}});
        for base in ["default", "default.sock"] {
            std::fs::write(home.join(format!("state/{base}.opts.json")), opts.to_string()).unwrap();
        }
        vec![("PYTMUX_SHELL_INTEGRATION", "0".into())]
    });
    let mut c = s.attach();
    let home = s.state("").parent().unwrap().to_owned();
    let notice = json!({
        "t": "notice", "sev": "info", "key": "ccmsg.retired_namesync", "kw": {},
        "text": "디렉토리별 이름 동기화(namesync)는 은퇴했습니다. 탭·패널·Claude 세션 이름을 자동으로 바꾸지 않습니다(저장해 둔 규칙은 지우지 않았습니다).",
    });
    let before = std::fs::read(opts_file(&s)).unwrap();
    for (action, args) in [
        ("namesync_set", json!({"rules": [{"path": "/other", "keyword": "other"}], "_req_token": 7})),
        ("namesync_get", json!({"_req_token": 5})),
        ("set_namesync_auto", json!({"value": false})),
        ("plugin_open", json!({"name": "namesync"})),
        ("plugin_cmd", json!({"name": "NSync", "args": ["x"]})),
    ] {
        let mark = c.seen.len();
        c.cmd(action, args);
        let got = c.until(|m| m["t"] == "notice");
        assert_eq!(got, notice, "{action}");
        let old = |m: &Value| m["t"] == "namesync_saved" || m["t"] == "namesync_config";
        assert!(!c.seen[mark..].iter().any(old), "{action}: 옛 회신이 나갔다");
    }
    assert_eq!(std::fs::read(opts_file(&s)).unwrap(), before, "옛 클라의 요청이 opts.json 을 다시 썼다");

    let go = home.join(if cfg!(windows) { "go.cmd" } else { "go.sh" });
    let shown = home.join("shown");
    let q = |p: &Path| p.display().to_string();
    let text = if cfg!(windows) {
        format!("@echo off\r\nchcp 65001 >nul\r\ntype {}\r\nset /p A=\r\necho got-[%A%]\r\n", q(&shown))
    } else {
        format!("cat {}; read A; echo \"got-[$A]\"\n", q(&shown))
    };
    std::fs::write(&go, text).unwrap();
    let screen = "\x1b[H\x1b[J⏺ ready\r\n\r\n────────────\r\n❯ \r\n────────────\r\n  ? for shortcuts\x1b[4;3H";
    std::fs::write(&shown, screen).unwrap();
    let last = c.seen.iter().find(|m| m["t"] == "layout").unwrap()["active"].as_i64().unwrap();
    c.cmd("new_window", json!({"cwd": home}));
    let tab = c.until(|m| m["t"] == "layout" && m["active"].as_i64().is_some_and(|p| p > last));
    let pane = tab["active"].as_i64().unwrap();
    c.type_line(&sh(&format!("cd /d {} & {}", q(&home), q(&go)), &format!("cd {}; sh go.sh", q(&home))));
    c.until(|m| m["t"] == "status" && m["panes_claude"].to_string().contains("\"idle\""));
    // 은퇴 전에는 이 틈에 서버가 `/rename app` 을 쳤다.
    std::thread::sleep(Duration::from_secs(2));
    c.type_line("mine");
    c.until_text(pane, "got-[mine]");
    let renamed = |m: &Value| m["windows"].to_string().contains("\"app\"") || m["pane_title"] == "app";
    assert!(!c.seen.iter().any(renamed), "규칙의 이름이 어딘가에 붙었다");
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

fn claude_state_survives(host: bool) {
    let mut s = Server::start_with(if host { "ch" } else { "ce" }, host);
    let mut c = s.attach();
    let screen = "\x1b[H\x1b[J⏺ ready\r\n\r\n────────────\r\n❯ \r\n────────────\r\n  ? for shortcuts\x1b[4;3H";
    let file = s.state("screen.txt");
    std::fs::write(&file, screen).unwrap();
    // 코드 페이지가 UTF-8 이 아니면 `type` 이 글자를 깨뜨린다.
    c.type_line(&sh(
        &format!("chcp 65001 >nul & type {} & set /p A= & set /p B=", file.display()),
        &format!("cat {}; read A; read B", file.display()),
    ));
    c.until(|m| m["t"] == "status" && m["panes_claude"][0]["claude"] == "idle");
    c.cmd("pc_queue_add", json!({"cmd": "queued one"}));
    let same = |m: &Value| {
        let p = &m["panes_claude"][0];
        m["prompt_clear"] == true && p["prompt"] == "queued one"
    };
    c.until(|m| m["t"] == "status" && same(m));
    s.restart(&mut c);
    let c = s.attach();
    let first = c.seen.iter().find(|m| m["t"] == "status").unwrap();
    assert!(same(first) && !first["panes_claude"][0]["claude"].is_null(), "첫 상태부터 그대로여야 한다: {first}");
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

#[test]
fn claude_state_survives_a_restart_through_the_host() {
    claude_state_survives(true);
}

#[cfg(unix)]
#[test]
fn claude_state_survives_an_exec() {
    claude_state_survives(false);
}