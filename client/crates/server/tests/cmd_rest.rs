//! 화면과 스레드가 있어야 하는 명령을 격리한 진짜 서버에서 잰다. 진짜 `claude` 는 띄우지 않는다 -
//! 저장해 둔 화면을 찍고 한 줄씩 기다리는 배치가 그 자리를 대신한다.

use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use base64::Engine;
use serde_json::{Value, json};

const LIMIT: Duration = Duration::from_secs(60);

trait Wire: Read + Write {}
impl<T: Read + Write> Wire for T {}

struct Server {
    child: Child,
    home: PathBuf,
}

impl Server {
    fn start(name: &str) -> Self {
        let home = std::env::temp_dir().join(format!("prest-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&home);
        // 이름이 `claude` 인 것은 여기 것만 보이게 한다.
        let bin = home.join("bin");
        std::fs::create_dir_all(&bin).unwrap();
        std::fs::create_dir_all(home.join("claude")).unwrap();
        std::fs::write(home.join("config"), "").unwrap();
        std::fs::write(bin.join("claude.cmd"), "@echo resumed-%2\r\n").unwrap();
        let mut path = vec![bin];
        if cfg!(windows) {
            path.push(PathBuf::from(std::env::var_os("SystemRoot").unwrap()).join("System32"));
        } else {
            path.extend(["/usr/bin", "/bin"].map(PathBuf::from));
        }
        let child = Command::new(env!("CARGO_BIN_EXE_pytmux-server"))
            .arg("server")
            .env("PYTMUX_HOME", &home)
            .env("PYTMUX_CONFIG", home.join("config"))
            .env("CLAUDE_CONFIG_DIR", home.join("claude"))
            .env("LOCALAPPDATA", home.join("local"))
            .env("PATH", std::env::join_paths(path).unwrap())
            .env("PYTMUX_CLAUDE_USAGE_API", "0")
            .env("PYTMUX_PTY_HOST", "0")
            // 셸이 제 블록을 세우면(zsh·bash) 시험이 찍는 블록과 섞인다.
            .env("PYTMUX_SHELL_INTEGRATION", "0")
            .env_remove("PYTMUX")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let s = Self { child, home };
        let end = Instant::now() + LIMIT;
        while s.dial().is_none() || !s.state("default.token").exists() {
            assert!(Instant::now() < end, "서버가 안 떴다: {}", s.log());
            std::thread::sleep(Duration::from_millis(20));
        }
        s
    }

    fn state(&self, name: &str) -> PathBuf {
        // Unix 는 소켓 경로 자체가 상태 파일들의 앞부분이다(`default.sock.token`).
        let unix = cfg!(unix) && name != "default.sock";
        let name = if unix { name.replacen("default", "default.sock", 1) } else { name.into() };
        self.home.join("state").join(name)
    }

    #[cfg(windows)]
    fn dial(&self) -> Option<Box<dyn Wire>> {
        let text = std::fs::read_to_string(self.state("default.port")).ok()?;
        let port: u16 = text.trim().rsplit(|c: char| !c.is_ascii_digit()).next()?.parse().ok()?;
        let s = std::net::TcpStream::connect(("127.0.0.1", port)).ok()?;
        s.set_read_timeout(Some(LIMIT)).ok()?;
        s.set_nodelay(true).ok()?;
        Some(Box::new(s))
    }

    #[cfg(unix)]
    fn dial(&self) -> Option<Box<dyn Wire>> {
        let s = std::os::unix::net::UnixStream::connect(self.state("default.sock")).ok()?;
        s.set_read_timeout(Some(LIMIT)).ok()?;
        Some(Box::new(s))
    }

    fn attach(&self) -> Client {
        let token = std::fs::read_to_string(self.state("default.token")).unwrap();
        let mut c = Client { io: self.dial().unwrap(), pane: 0 };
        c.send(&json!({
            "t": "hello", "proto": 1, "cols": 80, "rows": 24, "token": token.trim(),
            "caps": ["blocks", "zones"],
        }));
        c.pane = c.until("첫 배치", |m| m["t"] == "layout")["active"].as_i64().unwrap_or(0);
        c.until("첫 상태", |m| m["t"] == "status");
        c
    }

    fn log(&self) -> String {
        std::fs::read_to_string(self.state("default.error.log")).unwrap_or_default()
    }

    fn quiet(&self) {
        let log = self.log();
        assert!(!log.contains("Panic:") && !log.contains("Traceback"), "{log}");
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        // 핸들로 끝내므로 번호가 재사용된 남의 것을 안 건드린다.
        let _ = self.child.kill();
        let _ = self.child.wait();
        for _ in 0..50 {
            if std::fs::remove_dir_all(&self.home).is_ok() || !self.home.exists() {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}

struct Client {
    io: Box<dyn Wire>,
    pane: i64,
}

impl Client {
    fn send(&mut self, v: &Value) {
        let body = serde_json::to_vec(v).unwrap();
        self.io.write_all(&(body.len() as u32).to_be_bytes()).unwrap();
        self.io.write_all(&body).unwrap();
    }

    fn cmd(&mut self, action: &str, mut args: Value) {
        args["t"] = "cmd".into();
        args["action"] = action.into();
        self.send(&args);
    }

    fn type_line(&mut self, text: &str) {
        let data = base64::engine::general_purpose::STANDARD.encode(format!("{text}\r"));
        self.send(&json!({"t": "input", "data": data}));
    }

    /// 조건에 맞는 프레임이 올 때까지 읽는다.
    fn until(&mut self, what: &str, hit: impl Fn(&Value) -> bool) -> Value {
        let end = Instant::now() + LIMIT;
        let mut last = Value::Null;
        while Instant::now() < end {
            let mut head = [0; 4];
            let mut body = Vec::new();
            let got = self.io.read_exact(&mut head).and_then(|()| {
                body.resize(u32::from_be_bytes(head) as usize, 0);
                self.io.read_exact(&mut body)
            });
            if got.is_err() {
                break;
            }
            let v: Value = serde_json::from_slice(&body).unwrap();
            if hit(&v) {
                return v;
            }
            last = v;
        }
        panic!("{what}: 기다린 프레임이 안 왔다. 마지막: {last}");
    }

    fn until_text(&mut self, pane: i64, want: &str) -> Value {
        self.until(want, |m| {
            let screen = m["t"] == "screen" || m["t"] == "screen-delta";
            screen && m["pane"] == pane && m["rows"].to_string().contains(want)
        })
    }

    /// 활성 패널의 Claude 칸이 그렇게 될 때까지.
    fn until_claude(&mut self, what: &str, hit: impl Fn(&Value) -> bool) -> Value {
        self.until(what, |m| m["t"] == "status" && hit(m))
    }
}

/// 지금까지 와 있는 프레임을 넘긴다.
fn settle(c: &mut Client, n: u64) {
    c.send(&json!({"t": "ping", "ts": n}));
    c.until("pong", |m| m["t"] == "pong" && m["ts"] == n);
}

fn count_lines(name: &str, n: usize) -> String {
    if cfg!(windows) {
        format!("for /L %i in (1,1,{n}) do @echo {name}-%i-x")
    } else {
        format!("for i in $(seq 1 {n}); do echo {name}-$i-x; done")
    }
}

#[test]
fn searches_find_lines_in_this_pane_and_in_every_tab() {
    let s = Server::start("search");
    let mut c = s.attach();
    let first = c.pane;
    c.type_line(&count_lines("row", 200));
    c.until_text(first, "row-200-x");

    // 라이브 화면 밖의 줄을 정규식으로 찾는다.
    c.cmd("search", json!({"query": r"re:row-5\d-x", "direction": "up"}));
    let hit = c.until("찾은 화면", |m| m["t"] == "screen" && m["scr"].as_i64() > Some(0));
    assert!(hit["rows"].to_string().contains("row-59-x"), "{hit}");
    c.cmd("search", json!({"query": "", "direction": "up"}));
    c.until("다음 것", |m| m["t"] == "screen" && m["scr"].as_i64() > hit["scr"].as_i64());

    // 틀린 정규식은 알리고 화면은 그대로다.
    c.cmd("search", json!({"query": "re:(", "direction": "up"}));
    let n = c.until("알림", |m| m["t"] == "notice");
    assert_eq!((&n["key"], &n["sev"]), (&json!("msg.search_bad_regex"), &json!("warn")));

    c.cmd("new_window", json!({}));
    let second = c.until("새 탭", |m| m["t"] == "layout" && m["panes"][0]["id"] != first);
    let second = second["panes"][0]["id"].as_i64().unwrap();
    c.type_line(&count_lines("other", 60));
    c.until_text(second, "other-60-x");
    c.cmd("search_all", json!({"query": r"re:(row|other)-7-x"}));
    let all = c.until("전역 결과", |m| m["t"] == "search_results");
    let items = all["items"].as_array().unwrap();
    assert_eq!(all["panes"], 2, "{all}");
    let row = items.iter().find(|i| i["pane"] == first && i["text"] == "row-7-x").expect("첫 탭의 줄");
    assert!(items.iter().any(|i| i["pane"] == second && i["text"] == "other-7-x"), "{all}");

    let mut go = row.clone();
    go["query"] = "row-7-x".into();
    c.cmd("search_goto", go);
    let shown = c.until("그 줄", |m| m["t"] == "screen" && m["pane"] == first && m["scr"].as_i64() > Some(0));
    assert!(shown["rows"].to_string().contains("row-7-x"), "{shown}");
    settle(&mut c, 1);
    s.quiet();
}

fn read(io: &mut impl Read) -> Value {
    let mut head = [0; 4];
    io.read_exact(&mut head).unwrap();
    let mut body = vec![0; u32::from_be_bytes(head) as usize];
    io.read_exact(&mut body).unwrap();
    serde_json::from_slice(&body).unwrap()
}

/// 전역 검색은 상류에도 묻는다. 답은 합쳐 오고, 답이 없는 상류는 그렇다고 적힌다.
#[test]
fn a_global_search_asks_upstreams_and_says_who_was_silent() {
    let s = Server::start("far");
    let mut c = s.attach();
    let door = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let at = format!("tcp:{}", door.local_addr().unwrap());
    c.cmd("remote_attach", json!({"endpoint": at}));
    let mut up = door.accept().unwrap().0;
    up.set_read_timeout(Some(LIMIT)).unwrap();
    assert_eq!(read(&mut up)["t"], "hello");
    let send = |up: &mut std::net::TcpStream, v: Value| {
        let body = serde_json::to_vec(&v).unwrap();
        up.write_all(&(body.len() as u32).to_be_bytes()).unwrap();
        up.write_all(&body).unwrap();
    };
    let tab = json!({"index": 0, "name": "w0", "wid": 0, "active": true, "panes": [1]});
    send(&mut up, json!({"t": "status", "session": "far", "boot_id": "b", "windows": [tab], "active_pane": 1}));
    c.until("원격 탭", |m| m["t"] == "status" && m["windows"].as_array().is_some_and(|w| w.len() == 2));
    let asked = |up: &mut std::net::TcpStream| loop {
        let m = read(up);
        if m["action"] == "search_all" {
            break m;
        }
    };

    c.cmd("search_all", json!({"query": "needle"}));
    let q = asked(&mut up);
    assert_eq!((&q["query"], &q["hops"]), (&json!("needle"), &json!(1)));
    let hit = json!({"win": 0, "wid": 7, "pane": 3, "line": 12, "title": "sh", "text": "a needle"});
    let answer = |token: &Value| {
        json!({"t": "search_results", "items": [hit], "panes": 1, "capped_panes": 0, "_req_token": token})
    };
    send(&mut up, answer(&json!("sa:999")));
    send(&mut up, answer(&q["_req_token"]));
    let r = c.until("합친 결과", |m| m["t"] == "search_results");
    assert_eq!((&r["panes"], &r["hosts"][0]["state"], &r["hosts"][0]["n"]), (&json!(2), &json!("ok"), &json!(1)), "{r}");
    let row = &r["items"][0];
    assert_eq!((&row["gwin"], &row["pane"], &row["route"]), (&json!(1), &json!(3), &json!([at])), "{r}");

    c.cmd("search_all", json!({"query": "needle"}));
    asked(&mut up);
    let r = c.until("말이 없는 상류", |m| m["t"] == "search_results");
    assert_eq!((&r["hosts"][0]["state"], &r["items"]), (&json!("timeout"), &json!([])), "{r}");
    s.quiet();
}

/// 폭주하는 동안의 큰 검색이 다른 요청을 막지 않는다.
#[test]
fn a_long_search_leaves_the_core_free() {
    let s = Server::start("long");
    let mut c = s.attach();
    let first = c.pane;
    c.type_line(&count_lines("bulk", 20_000));
    c.until_text(first, "bulk-20000-x");
    let start = Instant::now();
    for _ in 0..20 {
        c.cmd("search", json!({"query": "re:(x+x+)+y", "direction": "up"}));
    }
    settle(&mut c, 7);
    assert!(start.elapsed() < Duration::from_secs(5), "{:?}", start.elapsed());
    s.quiet();
}

#[test]
fn folding_a_block_hides_its_rows_for_this_client_only() {
    let s = Server::start("fold");
    let mut c = s.attach();
    let mut other = s.attach();
    let pane = c.pane;
    // 셸 통합과 같은 표식을 글로 찍는다 - 어느 셸이든 같은 블록이 선다.
    // ConPTY 는 글보다 표식을 먼저 내보내므로, 앞 조각이 화면에 선 뒤에 다음 조각을 찍는다.
    let parts = [
        "\x1b[2J\x1b[Hclean", "\x1b]133;A\x07\x1b]133;B\x07first", "\x1b]133;C\x07hide-1\r\nhide-2\r\nhide-3",
        "\x1b]133;D;0\x07\x1b]133;A\x07\x1b]133;B\x07second", "\x1b]133;C\x07keep-1", "\x1b]133;D;0\x07finished",
    ];
    let run = play(&s, &parts.map(str::to_owned));
    c.type_line(&run);
    for want in ["clean", "first", "hide-3", "second", "keep-1"] {
        c.until_text(pane, want);
        c.type_line("");
    }
    c.until_text(pane, "finished");
    other.until_text(pane, "finished");
    // 처음 붙은 클라는 블록을 통째로 받는다.
    let mut c = s.attach();
    let b = c.until("블록", |m| {
        let done = |b: &Vec<Value>| b.len() == 2 && b.iter().all(|b| b["state"] == "done");
        m["t"] == "blocks" && m["blocks"].as_array().is_some_and(done)
    });
    let first = b["blocks"][0]["start"].clone();
    c.cmd("fold", json!({"pane": pane, "op": "set", "start": first, "folded": true}));
    let f = c.until("접힌 화면", |m| m["t"] == "screen" && m["view"].is_object());
    let rows = f["rows"].to_string();
    assert!(!rows.contains("hide-2") && rows.contains("keep-1") && rows.contains("줄 접힘"), "{f}");
    assert_eq!(f["view"]["folded"], json!([first]));
    other.cmd("redraw", json!({}));
    settle(&mut other, 3);
    c.cmd("fold", json!({"pane": pane, "op": "clear"}));
    // 접힌 동안 밀려 온 화면(다른 클라의 redraw 가 부른 다시 그리기 · 배치가 끝난 뒤의 프롬프트)이
    // 답보다 먼저 줄에 서 있을 수 있다 — 그것들은 아직 `view` 를 달고 있다. 편 화면은 `view` 가 없다.
    let f = c.until("편 화면", |m| m["t"] == "screen" && m["pane"] == pane && m.get("view").is_none_or(Value::is_null));
    assert!(f["rows"].to_string().contains("hide-2"), "{f}");
    s.quiet();
}

fn claude_screen(body: &str, footer: &str) -> String {
    let lines = format!("{body}\r\n\r\n────────────\r\n❯ \r\n────────────\r\n  {footer}");
    let row = lines.split("\r\n").position(|l| l.starts_with('❯')).unwrap() + 1;
    // 지우지 않고 덮어쓴다. 빈 화면이 끼면 그 순간은 Claude 가 아닌 것으로 읽힌다(정본도 같다).
    format!("\x1b[H{}\x1b[K\x1b[J\x1b[{row};3H", lines.replace("\r\n", "\x1b[K\r\n"))
}

/// 저장한 화면을 차례로 찍고, 화면마다 받은 한 줄을 `got.txt` 에 적는 배치.
#[cfg(windows)]
fn play(s: &Server, screens: &[String]) -> String {
    let mut bat = String::from("@echo off\r\nchcp 65001 >nul\r\n");
    for (i, text) in screens.iter().enumerate() {
        std::fs::write(s.home.join(format!("s{i}.txt")), text).unwrap();
        bat += &format!("type \"%~dp0s{i}.txt\"\r\nset A=\r\nset /p A=\r\necho [%A%]>>\"%~dp0got.txt\"\r\n");
    }
    std::fs::write(s.home.join("play.cmd"), bat).unwrap();
    format!("\"{}\"", s.home.join("play.cmd").display())
}

#[cfg(unix)]
fn play(s: &Server, screens: &[String]) -> String {
    let mut sh = String::from("cd \"$(dirname \"$0\")\"\n");
    for (i, text) in screens.iter().enumerate() {
        std::fs::write(s.home.join(format!("s{i}.txt")), text).unwrap();
        sh += &format!("cat s{i}.txt\nread -r A\necho \"[$A]\" >>got.txt\n");
    }
    std::fs::write(s.home.join("play.sh"), sh).unwrap();
    format!("sh '{}'", s.home.join("play.sh").display())
}

fn got(s: &Server, n: usize) -> Vec<String> {
    let end = Instant::now() + LIMIT;
    loop {
        let text = std::fs::read_to_string(s.home.join("got.txt")).unwrap_or_default();
        let lines: Vec<String> = text.lines().map(str::to_owned).collect();
        if lines.len() >= n {
            return lines;
        }
        assert!(Instant::now() < end, "{n} 줄을 기다렸다: {lines:?}\n{}", s.log());
        std::thread::sleep(Duration::from_millis(20));
    }
}

/// 상태줄 · 클리어 큐 · 프롬프트 승격 · 자동 «예» 가 진짜 PTY 를 지나 돈다.
#[test]
fn a_claude_pane_is_followed_and_typed_into() {
    let s = Server::start("claude");
    let mut c = s.attach();
    let pane = c.pane;
    c.cmd("set_prompt_clear_message", json!({"msg": "write it down"}));
    c.cmd("set_claude_auto_yes", json!({"value": true}));
    let busy = "✽ Crunching… (3s · ↑ 1.9k tokens · esc to interrupt)";
    let auto = "⏵⏵ auto mode on (shift+tab to cycle)";
    let run = play(&s, &[
        claude_screen("⏺ ready", "? for shortcuts"),
        claude_screen(busy, "esc to interrupt"),
        claude_screen("⏺ done", auto),
        "\x1b[H\x1b[JDo you want to proceed?\r\n❯ 1. Yes\r\n  2. No\r\n\r\nEsc to cancel · Tab to amend".into(),
        claude_screen("⏺ over", auto),
    ]);
    c.type_line(&run);
    c.until_claude("한가한 화면", |m| m["claude_active"] == true && m["panes_claude"][0]["claude"] == "idle");

    c.cmd("pc_queue_add", json!({"cmd": "queued one"}));
    assert_eq!(got(&s, 1)[0], "[queued one]");
    let st = c.until_claude("일하는 화면", |m| m["panes_claude"][0]["claude"] == "busy");
    assert_eq!((&st["panes_claude"][0]["prompt"], &st["prompt_clear"]), (&json!("queued one"), &json!(true)));

    // 일하는 동안 친 것은 턴이 끝나야 «지금 것» 이 된다. 끝나면 정리 문구가 저절로 들어간다.
    c.type_line("next job");
    assert_eq!(got(&s, 3)[1..3], ["[next job]", "[write it down]"]);
    // 권한 확인 상자에는 Enter 만 들어간다.
    assert_eq!(got(&s, 4)[3], "[]");
    c.cmd("set_prompt_clear", json!({"value": false}));
    c.until_claude("돌아온 화면", |m| {
        let p = &m["panes_claude"][0];
        p["claude"] == "idle" && p["perm_mode"] == "auto" && p["prompt"] == "next job" && m["prompt_clear"] == false
    });

    // (`namesync_get` — 이름 설정 회신 — 은 pytmux-1056 에서 은퇴했다. 은퇴 안내는 정본과 견준 사례
    //  (`cmd.json`)와 `claude_live.rs` 의 실 서버 시험이 잰다.)
    c.cmd("ph_scroll_to", json!({"index": 999, "pane": pane}));
    c.until("못 뛴 알림", |m| m["t"] == "notice");
    for a in ["jump_prompt", "refresh_usage", "pc_queue_clear", "claude_exact", "prompt_sel", "prompt_edit_op", "ime-fix"] {
        c.cmd(a, json!({"pane": pane}));
    }
    settle(&mut c, 9);
    assert_eq!(got(&s, 4).len(), 4, "더 친 것이 없다");
    s.quiet();
}

#[cfg(windows)]
#[test]
fn a_past_session_is_listed_and_resumed_in_its_folder() {
    let s = Server::start("resume");
    let mut c = s.attach();
    let dir = s.home.join("claude").join("projects").join("-w-app");
    std::fs::create_dir_all(&dir).unwrap();
    let line = json!({"type": "user", "cwd": s.home.join("bin"), "message": {"content": "hello there"}});
    std::fs::write(dir.join("abc-1.jsonl"), format!("{line}\n")).unwrap();
    c.cmd("claude_list_sessions", json!({"_req_token": "t1"}));
    let r = c.until("목록", |m| m["t"] == "claude_sessions");
    assert_eq!((&r["_req_token"], &r["sessions"][0]["id"]), (&json!("t1"), &json!("abc-1")), "{r}");

    let first = c.pane;
    c.cmd("claude_resume_session", json!({"session_id": "x & y"}));
    c.cmd("claude_resume_session", json!({"session_id": "abc-1", "cwd": r["sessions"][0]["cwd"]}));
    let tab = c.until("새 탭", |m| m["t"] == "layout" && m["panes"][0]["id"] != first);
    let pane = tab["panes"][0]["id"].as_i64().unwrap();
    c.until_text(pane, "resumed-abc-1");
    s.quiet();
}
