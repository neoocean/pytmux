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

/// 커서 줄은 호스트처럼 접히고, 첫 CUP 이 말한 줄에 맞춰 위 줄이 스크롤백으로 간다.
#[test]
fn the_first_cup_after_a_resize_places_the_cursor_line() {
    let mut p = pane(true);
    p.feed(b"banner\r\n\r\nout-1\r\n\r\nABCDEFGHIJKLMNOP>");
    assert_eq!(cursor(&p), (17, 4));
    p.resize(10, ROWS);
    assert_eq!(all(&p), ["banner", "", "out-1", "", "ABCDEFGHIJ", "KLMNOP>", "", ""]);
    assert_eq!(cursor(&p), (7, 5));
    // 호스트는 커서 줄을 둘째 줄로 옮겼다.
    p.feed(b"\x1b[2;8Hdir\x1b[2;11H");
    assert_eq!(p.history_len(), 4);
    assert_eq!(all(&p)[..7], ["banner", "", "out-1", "", "ABCDEFGHIJ", "KLMNOP>dir", ""]);
    assert_eq!(cursor(&p), (9, 1));
    // 한 번뿐이다. 그 뒤의 CUP 은 앱의 것이다.
    p.feed(b"\x1b[1;1H");
    assert_eq!((p.history_len(), cursor(&p)), (4, (0, 0)));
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

/// 호스트는 커서 위의 긴 줄도 다시 접어 커서 줄이 내려간다(실 OpenConsole 1.24: 78→39열에서 배너와
/// 앞 명령 줄이 접혀 `CSI 15;11 H` 가 왔다 — 우리 커서는 11줄째였다). 접힌 커서 줄을 통째로 그 줄로
/// 내린다. 셸이 이어 쓰는 글이 프롬프트 뒤에 붙는다.
#[test]
fn a_lower_host_line_pulls_the_cursor_line_down() {
    let mut p = pane(true);
    p.feed(b"a long banner line\r\nout-1\r\nABCDEFGHIJKLMNOP>");
    p.resize(10, ROWS);
    assert_eq!(all(&p)[..5], ["a long ban", "out-1", "ABCDEFGHIJ", "KLMNOP>", ""]);
    assert_eq!(cursor(&p), (7, 3));
    // 호스트에서는 배너가 두 줄이 됐다. 칸은 우리 커서와 같다.
    p.feed(b"\x1b[5;8Hdir\x1b[5;11H\r\nout-2");
    assert_eq!(p.history_len(), 0);
    assert_eq!(all(&p), ["a long ban", "out-1", "", "ABCDEFGHIJ", "KLMNOP>dir", "out-2", "", ""]);
    // 한 번뿐이다.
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
