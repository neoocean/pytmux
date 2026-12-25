//! 다시 칠하지 않는 호스트(번들 OpenConsole)에서 크기를 바꾼 뒤. 바이트 모양은 실 OpenConsole
//! 1.24 에서 뜬 것이다: 폭을 줄여도 0바이트가 오고, 그 뒤의 에코는 호스트가 옮긴 커서 자리의
//! `CSI 줄;칸 H` 로 시작한다.

use vt::pane::{Pane, PaneOptions};

const ROWS: usize = 8;

fn pane(forwards: bool) -> Pane {
    let mut p = Pane::new(20, ROWS, PaneOptions::default());
    p.set_host_forwards_queries(forwards);
    p
}

fn all(p: &Pane) -> Vec<String> {
    (0..p.history_len() + p.rows()).map(|y| p.row_text(y).unwrap().trim_end().to_owned()).collect()
}

fn cursor(p: &Pane) -> (usize, usize) {
    let c = p.main_screen().cursor();
    (c.x, c.y)
}

/// 크기를 바꾼 뒤의 첫 CUP 은 커서 줄이 아니다 — 실 OpenConsole 1.24 는 줄인 직후 쿡드 리드 줄을
/// 그 **시작**부터 다시 그린다(alienware 2026-12-25 · 그대로 뜬 바이트). 종전에는 그 CUP 을 커서
/// 줄로 읽어 맞는 화면을 한 줄 밀어 올렸다(pytmux-1069). 다시 접은 화면이 이미 호스트의 자리다.
/// 정본 `tests/test_conpty_reflow.py` 와 같은 차례다.
#[test]
fn the_first_cup_after_a_resize_is_the_hosts_repaint_not_its_cursor_line() {
    let prompt = "wjkim@ALIENWARE C:\\Users\\wjkim\\r1069\\tree>";
    let a = "A".repeat(70);
    let mut p = Pane::new(28, 40, PaneOptions::default());
    p.set_host_forwards_queries(true);
    p.feed(
        format!(
            "Microsoft Windows [Version 10.0.26300.9974]\r\n(c) Microsoft Corporation. All rights reserved.\r\n\r\n\
             {prompt}echo {a}\r\n{a}\r\n\r\n{prompt}echo BBBBBBBBBB"
        )
        .as_bytes(),
    );
    let narrow = all(&p);
    p.resize(118, 40);
    assert_eq!(cursor(&p), (57, 6)); // 실기의 호스트 커서
    p.feed(b"\x1b[7;43H\x1b[J\x1b[7;43Hecho BBBBBBBBBB\x1b[K\x1b[7;58HX\x1b[7;59H");
    assert_eq!(all(&p)[6], format!("{prompt}echo BBBBBBBBBBX"));
    p.resize(28, 40);
    assert_eq!(cursor(&p), (2, 16)); // 실기의 호스트 커서
    p.feed(b"\x1b[16;15H\x1b[J\x1b[16;15Hecho BBBBBBBBBBX\x1b[17;3H");
    assert_eq!(p.history_len(), 0);
    assert_eq!(all(&p)[..16], narrow[..16]);
    assert_eq!(all(&p)[16], "BX");
    assert_eq!(cursor(&p), (2, 16));
}

/// 줄이 같으면 아무것도 안 옮긴다.
#[test]
fn nothing_moves_when_the_lines_agree() {
    let mut p = pane(true);
    p.feed(b"a\r\nb\r\n>");
    p.resize(10, ROWS);
    p.feed(b"\x1b[3;2Hx");
    assert_eq!(p.history_len(), 0);
    assert_eq!(all(&p), ["a", "b", ">x", "", "", "", "", ""]);
}

/// 호스트는 커서 위의 긴 줄도 다시 접는다(실 OpenConsole 1.24: 78→39열에서 배너와 앞 명령 줄이 접혀
/// `CSI 15;11 H` 가 왔다 — 우리 커서는 11줄째였다). 종전에는 커서 줄만 접고 그 CUP 에 맞춰 내렸다.
/// 이제 화면 전체를 호스트처럼 다시 접으므로(pytmux-1069 · `Screen::reflow`) 줄이 처음부터 같고,
/// 잘리던 배너 뒤쪽도 남는다. 그 CUP 은 아무것도 안 옮긴다.
#[test]
fn lines_above_the_cursor_refold_like_the_host() {
    let mut p = pane(true);
    p.feed(b"a long banner line\r\nout-1\r\nABCDEFGHIJKLMNOP>");
    p.resize(10, ROWS);
    assert_eq!(all(&p)[..6], ["a long ban", "ner line", "out-1", "ABCDEFGHIJ", "KLMNOP>", ""]);
    assert_eq!(cursor(&p), (7, 4));
    // 호스트에서도 배너가 두 줄이 됐다 — 같은 자리다.
    p.feed(b"\x1b[5;8Hdir\x1b[5;11H\r\nout-2");
    assert_eq!(p.history_len(), 0);
    assert_eq!(all(&p), ["a long ban", "ner line", "out-1", "ABCDEFGHIJ", "KLMNOP>dir", "out-2", "", ""]);
    p.feed(b"\x1b[8;6Hx");
    assert_eq!(all(&p)[3..], ["ABCDEFGHIJ", "KLMNOP>dir", "out-2", "", "     x"]);
}

/// 칸이 다른 CUP 은 앱이 제 뜻으로 아래 줄에 쓰는 것이다(바닥의 상태 줄). 커서 줄은 그대로다.
#[test]
fn a_lower_cup_at_another_column_is_the_apps_own() {
    let mut p = pane(true);
    p.feed(b"a\r\nb\r\n>");
    p.resize(10, ROWS);
    p.feed(b"\x1b[6;1Hstatus");
    assert_eq!(p.history_len(), 0);
    assert_eq!(all(&p), ["a", "b", ">", "", "", "status", "", ""]);
}

/// 내리면 바닥의 글이 밀려날 때는 안 내린다. 잃는 글이 없다.
#[test]
fn a_lower_host_line_never_pushes_text_off_the_bottom() {
    let mut p = pane(true);
    p.feed(b"a\r\nb\r\n>");
    p.feed(format!("\x1b[{ROWS};1Hfooter\x1b[3;2H").as_bytes());
    p.resize(10, ROWS);
    p.feed(b"\x1b[5;2Hx");
    assert_eq!(p.history_len(), 0);
    assert_eq!(all(&p), ["a", "b", ">", "", " x", "", "", "footer"]);
}

/// 바닥에서 접히면 위 줄이 스크롤백으로 밀린다. 잃는 글은 없다.
#[test]
fn folding_at_the_bottom_scrolls() {
    let mut p = pane(true);
    for i in 0..ROWS - 1 {
        p.feed(format!("r{i}\r\n").as_bytes());
    }
    p.feed(b"0123456789abcdefghij");
    p.feed(b"\x08\x08\x08\x08\x08");
    p.resize(8, ROWS);
    let want: Vec<String> = (0..ROWS - 1).map(|i| format!("r{i}")).collect();
    assert_eq!(all(&p)[..ROWS - 1], want[..]);
    assert_eq!(all(&p)[ROWS - 1..], ["01234567", "89abcdef", "ghij"]);
    assert_eq!(cursor(&p), (14 % 8, ROWS - 2));
}

/// 다시 칠하는 호스트(시스템 conhost)는 정본대로다: 잘리고, CUP 은 그냥 CUP 이다.
#[test]
fn a_repainting_host_is_left_alone() {
    let mut p = pane(false);
    p.feed(b"banner\r\n\r\nABCDEFGHIJKLMNOP>");
    p.resize(10, ROWS);
    assert_eq!(all(&p)[..3], ["banner", "", "ABCDEFGHIJ"]);
    p.feed(b"\x1b[1;8Hx");
    assert_eq!(p.history_len(), 0);
    assert_eq!(all(&p)[0], "banner x");
}

/// 적어 둔 화면을 이어 붙인 뒤에도 같다(재시작).
#[test]
fn an_adopted_screen_follows_the_host_once() {
    let mut p = pane(true);
    p.feed(b"a\r\nb\r\nc\r\n>");
    p.expect_host_cursor();
    p.feed(b"\x1b[2;2Hx");
    assert_eq!(p.history_len(), 2);
    assert_eq!(all(&p)[..4], ["a", "b", "c", ">x"]);
}
