//! ConPTY 를 한 줄 늘렸다 되돌리는 동안의 스크롤백. 바이트 모양은 실 conhost(22631)에서 뜬 것이다.

use vt::pane::{Pane, PaneOptions};

const ROWS: usize = 5;

fn pane() -> Pane {
    Pane::new(20, ROWS, PaneOptions::default())
}

fn all(p: &Pane) -> Vec<String> {
    (0..p.history_len() + ROWS).map(|y| p.row_text(y).unwrap()).collect()
}

/// conhost 가 홈부터 다시 칠한 프레임.
fn frame(rows: &[&str], cursor: &str) -> Vec<u8> {
    format!("\x1b[?25l\x1b[H{}\x1b[K{cursor}\x1b[?25h", rows.join("\x1b[K\r\n")).into_bytes()
}

#[test]
fn a_host_that_does_not_repaint_loses_nothing() {
    let mut p = pane();
    p.watch_repaint(100.0);
    for i in 0..50 {
        p.feed(format!("x{i}\r\n").as_bytes());
    }
    let want: Vec<_> = (0..50).map(|i| format!("x{i}")).chain([String::new()]).collect();
    assert_eq!(all(&p), want);
}

/// 놀고 있는 셸: 늘린 화면(6줄)을 칠하다 맨 윗줄이 넘치고, 되돌린 화면이 그 줄을 다시 보인다.
#[test]
fn an_idle_repaint_leaves_no_copy() {
    // 맨 윗줄이 다 같은 글이거나 비어 있어도 같다.
    for top in [["a", "b"], ["a", "a"], ["", ""]] {
        let mut p = pane();
        let lines = [top[0], top[1], "c", "d", ">"];
        p.feed(lines.join("\r\n").as_bytes());
        for _ in 0..3 {
            p.watch_repaint(100.0);
            p.feed(&frame(&[&lines[..], &[""]].concat(), "\x1b[5;2H"));
            p.feed(&frame(&lines, ""));
        }
        assert_eq!(all(&p), lines);
        assert_eq!(p.history_len(), 0);
    }
}

/// 쏟아지는 중: 이미 밀려난 줄부터 다시 칠한다.
#[test]
fn a_repaint_in_the_middle_of_a_flood_keeps_one_of_each() {
    let mut p = pane();
    p.feed(b"r1\r\nr2\r\nr3\r\nr4\r\nr5");
    p.watch_repaint(100.0);
    p.feed(b"\r\n");
    p.feed(&frame(&["r1", "r2", "r3", "r4", "r5", ""], ""));
    p.feed(b"r6\r\nr7\r\n");
    p.feed(&frame(&["r4", "r5", "r6", "r7", ""], ""));
    p.feed(b"r8\r\nr9");
    assert_eq!(all(&p), ["r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9"]);
}

/// 같은 글이 쏟아질 때 안 바뀐 맨 윗줄을 돌아온 줄로 보면 진짜 줄을 잃는다.
#[test]
fn equal_lines_are_not_mistaken_for_a_copy() {
    let mut p = pane();
    p.feed(b"y\r\n".repeat(8).as_slice());
    let before = p.history_len();
    p.watch_repaint(100.0);
    p.feed(&frame(&["y", "y", "y", "y", ""], ""));
    assert_eq!(p.history_len(), before);
}

/// 지켜보는 때가 아니면 앱이 같은 글을 홈에 다시 써도 스크롤백은 그대로다.
#[test]
fn nothing_is_taken_back_outside_the_window() {
    for watched in [false, true] {
        let mut p = pane();
        p.feed(b"r1\r\nr2\r\nr3\r\nr4\r\nr5\r\nr6");
        if watched {
            p.watch_repaint(0.0);
        }
        p.feed(&frame(&["r1", "r2"], ""));
        assert_eq!(p.history_len(), 1);
    }
}

/// 올려 보던 줄은 사본을 뺀 뒤에도 그 자리다.
#[test]
fn a_scrolled_view_stays_on_its_line() {
    let mut p = pane();
    p.feed(b"r1\r\nr2\r\nr3\r\nr4\r\nr5\r\nr6\r\nr7");
    p.set_scroll(2);
    p.watch_repaint(100.0);
    for f in [frame(&["r3", "r4", "r5", "r6", "r7", ""], ""), frame(&["r3", "r4", "r5", "r6", "r7"], "")] {
        p.feed(&f);
        assert_eq!(p.row_text(p.viewport_start()).unwrap(), "r1");
    }
    assert_eq!(p.history_len(), 2);
}
