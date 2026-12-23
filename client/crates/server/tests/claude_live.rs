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
        let fake = s.state("claude");
        #[cfg(unix)]
        std::os::unix::fs::symlink("/bin/sleep", &fake).unwrap();
        c.type_line(&format!("PATH={}:$PATH claude 300", fake.parent().unwrap().display()));
        wait("가짜 claude 가 안 떴다", &s, || below(s.pid(), "claude").is_some());
        below(s.pid(), "claude").unwrap()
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
        #[cfg(unix)]
        std::os::unix::fs::symlink("/bin/sleep", s.state("claude")).unwrap();
        c.type_line(&format!("PATH={}:$PATH claude 300", s.state("").display()));
        wait("가짜 claude 가 안 떴다", &s, || below(s.pid(), "claude").is_some());
        below(s.pid(), "claude").unwrap()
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

/// 이름을 맞출 폴더에서 도는 Claude 에 서버가 `/rename` 을 치나.
#[test]
fn a_marked_title_keeps_the_rename_out_of_the_prompt() {
    use base64::Engine;
    let s = Server::prepared("cn", false, |_| vec![("PYTMUX_SHELL_INTEGRATION", "0".into())]);
    let mut c = s.attach();
    let home = s.state("").parent().unwrap().to_owned();
    c.cmd("namesync_set", json!({"rules": [{"path": home, "keyword": "app"}]}));
    c.until(|m| m["t"] == "namesync_saved" && m["count"] == 1);
    let go = home.join(if cfg!(windows) { "go.cmd" } else { "go.sh" });
    let (mark, shown) = (home.join("mark"), home.join("shown"));
    let q = |p: &Path| p.display().to_string();
    let text = if cfg!(windows) {
        format!("@echo off\r\nchcp 65001 >nul\r\ntype {}\r\ntype {}\r\nset /p A=\r\necho got-[%A%]\r\n", q(&mark), q(&shown))
    } else {
        format!("cat {} {}; read A; echo \"got-[$A]\"\n", q(&mark), q(&shown))
    };
    std::fs::write(&go, text).unwrap();
    let screen = "\x1b[H\x1b[J⏺ ready\r\n\r\n────────────\r\n❯ \r\n────────────\r\n  ? for shortcuts\x1b[4;3H";
    std::fs::write(&shown, screen).unwrap();
    let mut last = c.seen.iter().find(|m| m["t"] == "layout").unwrap()["active"].as_i64().unwrap();
    for (own, want) in [(false, "got-[/rename app]"), (true, "got-[mine]")] {
        c.cmd("new_window", json!({"cwd": home}));
        let tab = c.until(|m| m["t"] == "layout" && m["active"].as_i64().is_some_and(|p| p > last));
        let pane = tab["active"].as_i64().unwrap();
        last = pane;
        c.type_line(&sh("echo ref=%PYTMUX_PANE_REF%=", "echo ref=$PYTMUX_PANE_REF="));
        let find = |m: &Value| {
            let text = m["rows"].to_string();
            let hex = |s: &&str| s.len() == 16 && s.bytes().all(|b| b.is_ascii_hexdigit());
            text.split("ref=").filter_map(|t| Some(t.split_once('=')?.0)).find(hex).map(str::to_owned)
        };
        let key = find(&c.until(|m| m["pane"] == pane && find(m).is_some())).unwrap();
        let title = base64::engine::general_purpose::STANDARD.encode("제목");
        // 다른 패널의 키로 온 표지는 안 믿는다.
        let key = if own { key } else { "0123456789abcdef".into() };
        std::fs::write(&mark, format!("\x1b]777;pytmux;cc-title;{key};{title}\x07")).unwrap();
        c.type_line(&sh(&format!("cd /d {} & {}", q(&home), q(&go)), &format!("cd {}; sh go.sh", q(&home))));
        c.until(|m| {
            let idle = m["panes_claude"].to_string().contains("\"idle\"");
            m["t"] == "status" && idle && m.to_string().contains("\"app\"")
        });
        if own {
            std::thread::sleep(Duration::from_secs(2));
            c.type_line("mine");
        }
        c.until_text(pane, want);
        c.cmd("kill_window", json!({}));
    }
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