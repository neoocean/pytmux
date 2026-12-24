//! 진짜 이진을 격리된 홈에서 띄우고 소켓으로 셸을 쓴다. 정본 클라와의 대조는 `tests/test_blackbox_*`
//! 가 `PYTMUX_SERVER_BIN` 으로 한다.

mod live;

use std::io::Write;
use std::time::{Duration, Instant};

use live::{Client, LIMIT, Server};
use serde_json::{Value, json};
use server::cmd::table::TABLE;
use server::diag::errlog::TRACEBACK_HEAD;

/// 서버나 세션을 끝낸다. 그 길은 `core_restart.rs` 와 블랙박스 `session_end` 가 잰다.
const ENDS: [&str; 3] = ["kill_server", "restart_server", "kill_session"];
/// 패널·탭을 닫는다. 닫을 것을 만들어 두고 맨 끝에 보낸다.
const CLOSERS: [&str; 3] = ["kill_pane", "kill_window", "close_window"];
/// `p4` 를 부른다 — 이 상자의 Perforce 서버에 닿는다. 가짜 `p4` 로는 `feat_p4changes.rs` 가 잰다.
const P4: [&str; 2] = ["request_p4_changes", "request_p4_describe"];

/// 오류 로그에서 **트레이스백이 든** 블록마다 머리줄과 그 다음 줄. 정본 시험의 판정
/// (`tests/blackbox_cmd.py` 의 `error_blocks`)과 같은 규칙이다 — 설계된 진단 블록은 안 센다.
fn raised(log: &str) -> Vec<String> {
    log.split("\n==== ")
        .filter(|b| b.contains(TRACEBACK_HEAD))
        .map(|b| b.lines().take(2).collect::<Vec<_>>().join(" · "))
        .collect()
}

/// 앞서 보낸 것을 서버가 다 처리했다. 한 연결의 프레임은 차례대로 처리된다.
fn settle(c: &mut Client, n: usize) {
    c.send(&json!({"t": "ping", "ts": n}));
    c.until(|m| m["t"] == "pong" && m["ts"] == n);
}

#[test]
fn a_client_types_splits_and_closes_a_shell() {
    let s = Server::start("shell");
    let mut c = s.attach();
    assert_eq!(c.seen[0]["t"], "server_caps");
    let first = c.seen.iter().find(|m| m["t"] == "layout").unwrap()["panes"][0]["id"].as_i64().unwrap();
    // 친 줄에는 없는 글이 나와야 셸이 실행한 것이다.
    let line = if cfg!(windows) { "set /a 1200+34" } else { "echo $((1200+34))" };
    c.type_line(line);
    c.until_text(first, "1234");

    c.cmd("split", json!({"orient": "lr"}));
    let two = c.until(|m| m["t"] == "layout" && m["panes"].as_array().is_some_and(|p| p.len() == 2));
    let ids: Vec<i64> = two["panes"].as_array().unwrap().iter().filter_map(|p| p["id"].as_i64()).collect();
    let second = *ids.iter().find(|p| **p != first).unwrap();
    // 새 패널이 활성이다. 키가 거기로 간다.
    c.type_line(line);
    c.until_text(second, "1234");
    c.type_line("exit");
    let one = c.until(|m| m["t"] == "layout" && m["panes"].as_array().is_some_and(|p| p.len() == 1));
    assert_eq!(one["panes"][0]["id"], first);

    // 두 번째 클라도 지금 화면을 처음부터 받는다.
    let mut d = s.attach();
    let shown = d.seen.iter().any(|m| m["t"] == "screen" && m["rows"].to_string().contains("1234"));
    if !shown {
        d.until_text(first, "1234");
    }
    s.stop();
    c.until(|m| m["t"] == "bye");
}

#[test]
fn junk_from_a_client_neither_stops_the_server_nor_panics() {
    let s = Server::start("junk");
    let mut c = s.attach();
    let junk = [
        json!(null), json!(-1), json!(u64::MAX), json!(i64::MIN), json!(1e308), json!("x"), json!([]),
        json!({"a": [1]}),
    ];
    let types = ["input", "resize", "focus", "scroll", "set_ambig", "cmd", "img-get", "hello", "nope"];
    let keys = ["data", "pane", "cols", "rows", "delta", "kbd_release", "action", "cell_w", "cell_h", "on"];
    // 읽어 가며 보낸다. 안 읽으면 잘못된 크기가 만든 큰 화면의 재동기가 송신 줄에 쌓여 8MiB 를 넘고,
    // 서버는 이 클라를 밀린 클라로 끊는다(맥에서 다른 시험과 함께 돌 때 11MiB 가 쌓였다).
    let mut sent = 0;
    for t in types {
        for v in &junk {
            let mut m = json!({"t": t});
            for k in keys {
                m[k] = v.clone();
            }
            c.send(&m);
            m["data"] = "QQ==".into();
            c.send(&m);
            sent += 1;
            settle(&mut c, sent);
        }
    }
    let actions = ["split", "resize_pane", "select_window", "select_pane_id", "copy_range", "swap_pane_to",
        "plugin_overlay", "subscribe_tab_preview", "set_window_size", "request_nc_list"];
    for a in actions {
        for v in &junk {
            let mut m = json!({});
            for k in ["index", "id", "pane", "wid", "orient", "ratio", "name", "value", "path", "on", "x1", "y1"] {
                m[k] = v.clone();
            }
            c.cmd(a, m);
            sent += 1;
            settle(&mut c, sent);
        }
    }
    for v in junk {
        c.send(&json!({"t": v}));
    }
    settle(&mut c, 7);
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    only_handler_errors(&s.log());
    s.attach();
    s.stop();
}

/// 정본은 핸들러가 낸 예외를 `dispatch(cmd)` 자리로 적는다(`int(None)` 같은 형이 틀린 인자). 그 밖의
/// 자리에 트레이스백이 있으면 서버의 결함이다.
#[track_caller]
fn only_handler_errors(log: &str) {
    let odd: Vec<String> = raised(log).into_iter().filter(|b| !b.contains("[dispatch(cmd)]")).collect();
    assert!(odd.is_empty(), "명령 핸들러 밖에서 오류가 났다: {odd:#?}");
}

/// 서버가 광고하는 action 을 인자 없이 하나씩 보낸다. 칸이 없으면 핸들러는 기본값으로 돌거나 조용히
/// 넘어간다(정본과 같다 — 같은 시험이 `tests/test_blackbox_cmd_table.py` 에서 두 서버를 잰다). 오류
/// 로그에 트레이스백을 남기는 action 은 없다.
#[test]
fn no_action_logs_an_error_when_its_arguments_are_missing() {
    let s = Server::start("bare");
    let mut c = s.attach();
    let told: Vec<String> =
        c.seen[0]["actions"].as_array().unwrap().iter().map(|a| a.as_str().unwrap().to_owned()).collect();
    // 표의 이름은 하나도 안 빠지고 광고된다.
    let silent: Vec<&str> = TABLE.iter().map(|r| r.action).filter(|a| !told.iter().any(|t| t == a)).collect();
    assert!(silent.is_empty(), "광고에 없는 표의 이름: {silent:?}");
    let later = |a: &&str| ENDS.contains(a) || CLOSERS.contains(a) || P4.contains(a);
    let first = told.iter().map(String::as_str).filter(|a| !later(a));
    let order = first.chain(["split", "new_window", "new_window"]).chain(CLOSERS);
    for (n, action) in order.enumerate() {
        c.cmd(action, json!({}));
        settle(&mut c, n);
        let bad = raised(&s.log());
        assert!(bad.is_empty(), "{action}: 인자 없는 명령이 오류 로그를 남겼다: {bad:#?}");
    }
    // 기능 스레드로 넘어간 요청(ncd·p4changes)이 끝날 틈.
    std::thread::sleep(Duration::from_millis(500));
    settle(&mut c, 9999);
    assert_eq!(raised(&s.log()), Vec::<String>::new());
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

/// 칸마다 `v` 를 하나씩, 그리고 전부에 넣어 보낸다. 보낸 수를 돌려준다.
fn send_wrong(c: &mut Client, action: &str, keys: &[&str], v: &Value) -> usize {
    let mut all = json!({});
    for key in keys {
        c.cmd(action, json!({*key: v}));
        all[*key] = v.clone();
    }
    c.cmd(action, all);
    keys.len() + 1
}

/// 지금까지 띄운 패널 수. 패널 번호는 띄운 차례다.
fn panes_opened(c: &mut Client) -> i64 {
    c.cmd("request_tree", json!({}));
    let tree = c.until(|m| m["t"] == "tree");
    let windows = tree["sessions"].as_array().unwrap().iter().flat_map(|s| s["windows"].as_array().unwrap());
    let panes = windows.flat_map(|w| w["panes"].as_array().unwrap());
    panes.filter_map(|p| p["id"].as_i64()).max().unwrap()
}

/// 표의 action 마다 읽는 칸에 형이 틀린 값을 넣는다. 패닉은 없고, 오류 로그에 남는 것은 정본이 예외를
/// 내는 인자뿐이다 — 그것도 정본과 같은 자리(`dispatch(cmd)`)로.
#[test]
fn wrong_typed_arguments_only_leave_what_the_original_logs() {
    // 바깥 프로그램을 띄운다: 받은 글을 명령으로 돌리거나 `claude --resume` 를 친다.
    let outside = ["pipe_pane", "claude_resume_session"];
    // 프레임마다 셸을 띄울 수 있다. 값 셋으로 줄여 끝에 보낸다 — 여덟 값을 다 보내면 셸이 290개
    // 뜨고(저장한 탭 배치를 되풀이해 연다), 맥에서는 PTY 가 동나 옆 시험의 서버까지 못 띄운다.
    let spawns = ["load_tab_layout", "new_window", "new_session", "popup_open", "split"];
    let s = Server::start("typed");
    let mut c = s.attach();
    let junk = [json!(null), json!("x"), json!({"a": [1]}), json!(-1), json!(u64::MAX), json!(1e308), json!(true),
        json!([])];
    let skip = |a: &str| ENDS.contains(&a) || CLOSERS.contains(&a) || P4.contains(&a) || outside.contains(&a);
    let mut sent = 0;
    for row in TABLE.iter().filter(|r| !skip(r.action) && !r.keys.is_empty()) {
        if spawns.contains(&row.action) {
            continue;
        }
        for v in &junk {
            sent += send_wrong(&mut c, row.action, row.keys, v);
            settle(&mut c, sent);
        }
    }
    assert_eq!(panes_opened(&mut c), 1, "셸을 띄우는 action 이 더 있다 — `spawns` 에 넣는다");
    for action in spawns {
        let row = server::cmd::table::find(action).unwrap();
        for v in &junk[..3] {
            sent += send_wrong(&mut c, action, row.keys, v);
            settle(&mut c, sent);
        }
    }
    assert!(sent > 1500, "덜 보냈다: {sent}");
    let opened = panes_opened(&mut c);
    assert!((5..48).contains(&opened), "띄운 셸 수가 이상하다: {opened}");
    std::thread::sleep(Duration::from_millis(500));
    settle(&mut c, 0);
    let log = s.log();
    assert!(!log.contains("Panic:"), "{log}");
    only_handler_errors(&log);
    // 정본이 예외를 내는 인자가 실제로 섞여 있다. 비어 있으면 로그를 못 읽은 것이다.
    let seen = raised(&log);
    assert!(seen.iter().any(|b| b.ends_with(" · move_tab")), "{seen:#?}");
    s.attach();
    s.stop();
}

/// 핑을 보낸 적 있는 클라가 30초 넘게 아무것도 안 보내면 끊는다(정본 `_liveness_loop`). 핑을 안 켠
/// 클라는 조용해도 그대로 둔다.
#[test]
fn a_silent_client_is_dropped_only_if_it_ever_pinged() {
    let s = Server::start("idle");
    let mut plain = s.attach();
    let mut pinged = s.attach();
    settle(&mut pinged, 1);
    let began = Instant::now();
    pinged.wait_eof();
    let took = began.elapsed();
    assert!(s.log().contains("idle client evicted"), "조용한 클라를 안 끊었다({took:?}): {}", s.log());
    assert!(took >= Duration::from_secs(30), "너무 일찍 끊었다: {took:?}");
    // 읽기가 시한으로 돌아온 것이 아니라 정말 닫혔다. 살아 있으면 핑에 답이 온다.
    let body = serde_json::to_vec(&json!({"t": "ping", "ts": 2})).unwrap();
    let head = (body.len() as u32).to_be_bytes();
    let _ = pinged.io.write_all(&head).and_then(|()| pinged.io.write_all(&body));
    assert!(pinged.try_recv().is_none(), "끊었다고 적고 연결은 살려 뒀다");
    plain.cmd("request_tree", json!({}));
    plain.until(|m| m["t"] == "tree");
    s.stop();
}

#[test]
fn a_client_that_stops_reading_is_dropped_alone() {
    let s = Server::start("slow");
    let mut ok = s.attach();
    let mut stuck = s.attach();
    // 회신이 요청만큼 크다. 읽지 않으면 송신 줄이 상한(8MiB)을 넘는다.
    let big = json!({"t": "ping", "ts": "x".repeat(500_000)});
    let body = serde_json::to_vec(&big).unwrap();
    for _ in 0..80 {
        let head = (body.len() as u32).to_be_bytes();
        // 끊긴 뒤의 쓰기는 실패한다.
        if stuck.io.write_all(&head).and_then(|()| stuck.io.write_all(&body)).is_err() {
            break;
        }
    }
    let end = Instant::now() + LIMIT;
    while !s.log().contains("slow client dropped") {
        assert!(Instant::now() < end, "밀린 클라가 안 끊겼다: {}", s.log());
        std::thread::sleep(Duration::from_millis(20));
    }
    ok.send(&json!({"t": "ping", "ts": 1}));
    ok.until(|m| m["t"] == "pong" && m["ts"] == 1);
    s.stop();
}

/// 마우스 추적과 키보드 프로토콜을 켠 앱이 끄지 않고 사라지면 서버가 걷는다 — 안 걷으면 셸 프롬프트에
/// 마우스 보고가 글자로 박히고 Ctrl+C 가 `CSI 99;5 u` 로 간다. 살아 있는 앱의 것은 안 걷는다.
/// 전경 프로세스 그룹으로 가르므로 Unix 에서만 잰다(Windows 는 정본도 안 걷는다).
#[cfg(unix)]
#[test]
fn modes_left_on_by_a_dead_app_are_reaped_while_a_live_app_keeps_them() {
    let s = Server::start("stale");
    let mut c = s.attach();
    let pane = c.seen.iter().find(|m| m["t"] == "layout").unwrap()["panes"][0]["id"].as_i64().unwrap();
    // 그 패널의 (마우스, kitty 플래그, modifyOtherKeys). 꺼진 칸은 0 으로 읽는다.
    let modes = move |m: &serde_json::Value| {
        let p = m["panes"].as_array()?.iter().find(|p| p["id"] == pane)?;
        let n = |k: &str| p[k].as_i64().unwrap_or(0);
        (m["t"] == "layout").then(|| (n("mouse"), n("kbd"), n("mok")))
    };
    // 켜고, 엔터를 기다리다, 끄지 않고 끝난다.
    c.type_line(r#"sh -c 'printf "\033[?1000h\033[>1u\033[>4;2m"; read x'"#);
    c.until(|m| modes(m) == Some((1, 1, 2)));

    // 살아 있는 동안은 살피는 주기(2초)가 몇 번 지나도 그대로다.
    let mark = c.seen.len();
    std::thread::sleep(Duration::from_secs(5));
    c.send(&json!({"t": "ping", "ts": "alive"}));
    c.until(|m| m["t"] == "pong" && m["ts"] == "alive");
    let early: Vec<_> = c.seen[mark..].iter().filter(|m| modes(m).is_some_and(|x| x != (1, 1, 2))).collect();
    assert!(early.is_empty(), "켠 앱이 살아 있는데 모드를 걷었다: {early:?}");

    c.type_line("");
    c.until(|m| modes(m) == Some((0, 0, 0)));
    // 화면 모델이 꺼졌다 — 뒤에 붙는 클라도 꺼진 것을 받는다.
    let d = s.attach();
    let now = d.seen.iter().rev().find_map(modes);
    assert_eq!(now, Some((0, 0, 0)));
    s.stop();
}
