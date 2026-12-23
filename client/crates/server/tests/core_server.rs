//! 진짜 이진을 격리된 홈에서 띄우고 소켓으로 셸을 쓴다. 정본 클라와의 대조는 `tests/test_blackbox_*`
//! 가 `PYTMUX_SERVER_BIN` 으로 한다.

mod live;

use std::io::Write;
use std::time::{Duration, Instant};

use live::{LIMIT, Server};
use serde_json::json;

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
    for t in types {
        for v in &junk {
            let mut m = json!({"t": t});
            for k in keys {
                m[k] = v.clone();
            }
            c.send(&m);
            m["data"] = "QQ==".into();
            c.send(&m);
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
        }
    }
    for v in junk {
        c.send(&json!({"t": v}));
    }
    c.send(&json!({"t": "ping", "ts": 7}));
    c.until(|m| m["t"] == "pong" && m["ts"] == 7);
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.attach();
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