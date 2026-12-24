//! 셸을 살린 채 서버만 바뀐다. Windows 는 pty-host 로, POSIX 는 pty-host 와 제자리 재시작 둘 다.

mod live;

use std::time::{Duration, Instant};

use live::{Client, LIMIT, Server};
use serde_json::{Value, json};

fn sh(windows: &str, posix: &str) -> String {
    if cfg!(windows) { windows } else { posix }.to_owned()
}

fn panes_of(m: &Value) -> Vec<i64> {
    m["panes"].as_array().into_iter().flatten().filter_map(|p| p["id"].as_i64()).collect()
}

fn layout(c: &Client) -> Value {
    c.seen.iter().rev().find(|m| m["t"] == "layout").unwrap().clone()
}

/// 스크롤백까지의 글. 화면 어디에도 없는 글까지 본다.
fn whole(c: &mut Client, pane: i64) -> Vec<String> {
    c.cmd("copy_range", json!({"pane": pane, "y0": 0, "x0": 0, "y1": 1_000_000, "x1": 1000}));
    let got = c.until(|m| m["t"] == "selection");
    let text = got["text"].as_str().unwrap_or_default();
    text.lines().map(|l| l.trim_end().to_owned()).collect()
}

/// 셸의 환경에 심긴 이슈 신원. 셸이 사는 동안 안 바뀐다.
fn pane_ref(c: &mut Client, pane: i64) -> String {
    c.type_line(&sh("echo ref=%PYTMUX_PANE_REF%=", "echo ref=$PYTMUX_PANE_REF="));
    let find = |m: &Value| {
        let text = m["rows"].to_string();
        let found = text.split("ref=").filter_map(|t| Some(t.split_once('=')?.0));
        let hex = |s: &str| s.len() == 16 && s.bytes().all(|b| b.is_ascii_hexdigit());
        found.map(str::to_owned).find(|s| hex(s))
    };
    let m = c.until(|m| m["pane"] == pane && find(m).is_some());
    find(&m).unwrap()
}

fn the_shell_and_its_screen_survive(host: bool) {
    let mut s = Server::start_with(if host { "rh" } else { "re" }, host);
    let mut c = s.attach();
    let first = panes_of(&layout(&c))[0];
    // 변수는 그 셸의 메모리에만 있다. 새 셸이면 빈 값이 나온다.
    c.type_line(&sh("set RSV=kept& echo before-%OS%", "RSV=kept; echo before-$((40+2))"));
    c.until_text(first, &sh("before-Windows_NT", "before-42"));
    let me = pane_ref(&mut c, first);
    c.cmd("split", json!({"orient": "lr"}));
    let two = c.until(|m| m["t"] == "layout" && panes_of(m).len() == 2);
    let second = panes_of(&two).into_iter().find(|p| *p != first).unwrap();
    c.type_line(&sh("set RSV=two& echo second-%OS%", "RSV=two; echo second-$((40+2))"));
    c.until_text(second, &sh("second-Windows_NT", "second-42"));

    // 두 번 해도 된다 — 되살린 상태를 다시 적는다.
    for round in ["one", "two"] {
        s.restart(&mut c);
        c = s.attach();
        let ids = panes_of(&layout(&c));
        assert_eq!(ids.len(), 2, "{round}: {}", s.log());
        assert_eq!(s.who_is(&me)["pane_ref"], me, "{round}: 셸이 제 이름을 잃었다");
        let word = sh("before-Windows_NT", "before-42");
        let rows = whole(&mut c, ids[0]);
        assert!(rows.iter().any(|l| *l == word), "{round}: 앞 화면이 없다: {rows:?}\n{}", s.log());
        // 활성 패널도 그대로다.
        c.type_line(&sh(&format!("echo {round}-[%RSV%]"), &format!("echo {round}-[$RSV]")));
        c.until_text(ids[1], &format!("{round}-[two]"));
        c.cmd("select_pane_id", json!({"id": ids[0]}));
        c.type_line(&sh(&format!("echo {round}-[%RSV%]"), &format!("echo {round}-[$RSV]")));
        c.until_text(ids[0], &format!("{round}-[kept]"));
        c.cmd("select_pane_id", json!({"id": ids[1]}));
    }
    assert!(!s.log().contains("Panic:"), "{}", s.log());
    s.stop();
}

/// 쏟아지는 동안 재시작해도 한 줄도 안 빠진다.
fn output_during_a_restart_is_not_lost(host: bool) {
    let mut s = Server::start_with(if host { "fh" } else { "fe" }, host);
    let mut c = s.attach();
    let n = 6000;
    c.type_line(&sh(
        &format!("for /L %i in (1,1,{n}) do @echo row-%i-"),
        &format!("i=0; while [ $i -lt {n} ]; do i=$((i+1)); echo row-$i-; [ $((i%20)) = 0 ] && sleep 0.01; done"),
    ));
    let pane = panes_of(&layout(&c))[0];
    // 친 줄이 아니라 나온 줄이 보일 때까지.
    c.until(|m| {
        let rows = m["rows"].to_string();
        m["pane"] == pane && rows.match_indices("row-").any(|(i, w)| rows.as_bytes()[i + w.len()].is_ascii_digit())
    });
    s.restart(&mut c);
    c = s.attach();
    let pane = panes_of(&layout(&c))[0];
    let end = Instant::now() + LIMIT;
    let last = format!("row-{n}-");
    let rows = loop {
        let rows = whole(&mut c, pane);
        if rows.iter().any(|l| *l == last) {
            break rows;
        }
        assert!(Instant::now() < end, "출력이 끝나지 않는다: {:?}", rows.last());
        std::thread::sleep(Duration::from_millis(100));
    };
    let have: std::collections::HashSet<&str> = rows.iter().map(String::as_str).collect();
    let lost: Vec<_> = (1..=n).filter(|i| !have.contains(format!("row-{i}-").as_str())).collect();
    let near = lost.first().and_then(|i| rows.iter().position(|l| *l == format!("row-{}-", i - 1)));
    let near = near.map(|i| &rows[i.saturating_sub(3)..(i + 6).min(rows.len())]);
    assert!(lost.is_empty(), "{}줄이 빠졌다: {:?}… 둘레 {near:?}", lost.len(), &lost[..lost.len().min(9)]);
    s.stop();
}

/// 넓을 때 그린 화면을 좁힌 뒤 재시작해도, 셸이 이어 쓰는 줄이 제 줄이다. 번들 OpenConsole 은 폭이
/// 바뀌어도 다시 칠하지 않고 제 버퍼의 줄만 접어 커서 줄이 옮겨 간다. 프롬프트 길이를 못 박아 시험이
/// 도는 경로에 기대지 않는다.
///
/// 커서 위의 줄(배너, 경로 길이를 따르는 첫 명령 줄, 긴 프롬프트에 친 줄)도 호스트에서는 접힌다.
/// 그래서 호스트의 커서 줄은 우리 것보다 **아래**다 — 이 시험은 그 줄로 내려 맞추는 것까지 잰다.
#[cfg(windows)]
#[test]
fn a_narrowed_screen_keeps_its_lines_after_a_restart() {
    // 39열에서 접히는 것(49), 안 접히는 것(12), 78열에서 이미 접힌 것(100).
    for len in [49usize, 12, 100] {
        let mut s = Server::start_with(&format!("rn{len}"), true);
        let mut c = s.attach();
        let first = panes_of(&layout(&c))[0];
        let prompt = format!("{}>", "A".repeat(len - 1));
        c.type_line(&format!("prompt {}$G", "A".repeat(len - 1)));
        c.until_text(first, "A>");
        c.type_line("echo before-%OS%");
        c.until_text(first, "before-Windows_NT");
        c.cmd("split", json!({"orient": "lr"}));
        let two = c.until(|m| m["t"] == "layout" && panes_of(m).len() == 2);
        let second = panes_of(&two).into_iter().find(|p| *p != first).unwrap();
        c.type_line("echo second-%OS%");
        c.until_text(second, "second-Windows_NT");

        for round in ["one", "two"] {
            s.restart(&mut c);
            c = s.attach();
            let ids = panes_of(&layout(&c));
            c.cmd("select_pane_id", json!({"id": ids[0]}));
            let typed = format!("echo {round}-%OS%");
            c.type_line(&typed);
            c.until_text(ids[0], &format!("{round}-Windows_NT"));
            let panes = layout(&c)["panes"].clone();
            let mine = panes.as_array().unwrap().iter().find(|p| p["id"] == ids[0]).unwrap();
            let width = mine["w"].as_u64().unwrap() as usize;
            // 프롬프트의 마지막 화면 줄 뒤에 친 글이 붙는다. 접힌 줄임을 아는 화면은 한 줄로 이어 준다.
            let tail = &prompt[prompt.len() - prompt.len() % width..];
            let rows = whole(&mut c, ids[0]);
            let at = |want: &str| rows.iter().position(|l| l == want);
            let echo = at(&format!("{tail}{typed}")).or_else(|| at(&format!("{prompt}{typed}")));
            let said = at(&format!("{round}-Windows_NT"));
            let ctx = format!("len {len} {round} w {width}: {rows:#?}\n{}", s.log());
            assert!(at("before-Windows_NT").is_some(), "앞 출력이 덮였다 — {ctx}");
            assert!(echo.is_some(), "친 줄이 프롬프트 줄에 없다 — {ctx}");
            assert_eq!(said, echo.map(|i| i + 1), "출력이 친 줄 바로 아래가 아니다 — {ctx}");
            assert!(at("before-Windows_NT") < echo, "{ctx}");
        }
        s.stop();
    }
}

#[test]
fn shells_survive_in_the_host() {
    the_shell_and_its_screen_survive(true);
}

#[test]
fn output_reaches_the_next_server_through_the_host() {
    output_during_a_restart_is_not_lost(true);
}

#[cfg(unix)]
#[test]
fn shells_survive_an_exec() {
    the_shell_and_its_screen_survive(false);
}

#[cfg(unix)]
#[test]
fn output_reaches_the_next_server_through_an_exec() {
    output_during_a_restart_is_not_lost(false);
}

/// 넘길 길이 없으면 거절하고 그대로 산다.
#[cfg(windows)]
#[test]
fn without_a_host_windows_refuses() {
    let s = Server::start_with("no", false);
    let mut c = s.attach();
    assert_eq!(s.control("restart-server"), "unsupported");
    c.cmd("request_restart_check", json!({}));
    let r = c.until(|m| m["t"] == "restart_check");
    assert_eq!((&r["reexec_supported"], &r["host_mode"]), (&json!(false), &json!(false)));
    c.send(&json!({"t": "ping", "ts": 1}));
    c.until(|m| m["t"] == "pong");
    s.stop();
}

/// 손을 탄 재시작 파일로 떠도 서버는 뜬다. 파일은 한 번 읽고 지운다.
#[test]
fn a_damaged_resume_file_still_gives_a_working_server() {
    for (i, text) in [
        "",
        "{\"version\": 2}",
        "{\"version\": 1, \"sessions\": 3}",
        "{\"version\": 1, \"sessions\": [{\"tabs\": [{\"window\": {\"root\": {\"pane\": {\
         \"master_fd\": 0, \"child_pid\": 1, \"cols\": 80, \"rows\": 24}}}}, {\"window\": {\"root\": \
         {\"pane\": {\"host_pane_id\": 99, \"cols\": -5, \"rows\": 1e9}}}}]}]}",
    ]
    .iter()
    .enumerate()
    {
        let s = Server::resumed(&format!("bad{i}"), text);
        let mut c = s.attach();
        c.type_line(&sh("echo up-%OS%", "echo up-$((40+2))"));
        c.until_text(panes_of(&layout(&c))[0], &sh("up-Windows_NT", "up-42"));
        assert!(!s.published(".resume.json").exists());
        s.stop();
    }
}
