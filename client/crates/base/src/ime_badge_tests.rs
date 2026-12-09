//! `ime_badge` — 자리 고르기(pytmux-392). 격자만으로 전부 잰다.

use super::*;

/// 글자가 든 칸을 문자열로 그려 `blank` 술어를 만든다. `#` = 글자, `.` = 빈 칸.
fn grid<'a>(rows: &'a [&'a str]) -> impl Fn(usize, usize) -> bool + 'a {
    move |col: usize, row: usize| {
        rows.get(row)
            .and_then(|r| r.chars().nth(col))
            .map(|c| c == '.')
            .unwrap_or(true)
    }
}

#[test]
fn an_empty_row_puts_the_badge_at_the_canon_spot() {
    let rows = ["..........", ".........."];
    let spot = badge_spot(0, 0, 10, 4, 0, grid(&rows)).unwrap();
    assert_eq!((spot.col, spot.row), (6, 0), "오른쪽 끝 정렬이 아니다");
    assert!(!spot.dodged && !spot.overlaps);
}

#[test]
fn the_reserved_right_edge_is_left_alone() {
    // 정본은 탭 닫기 `[x]` 자리를 비운다 — 그 규칙은 그대로 쓴다.
    let rows = [".........."];
    let spot = badge_spot(0, 0, 10, 4, 4, grid(&rows)).unwrap();
    assert_eq!(spot.col, 2);
}

#[test]
fn text_under_the_canon_spot_makes_the_badge_step_left() {
    // 기준 자리(6..10)에 글자가 있다 → 왼쪽으로 조금씩 물러난다.
    let rows = ["......##..", ".........."];
    let spot = badge_spot(0, 0, 10, 4, 0, grid(&rows)).unwrap();
    assert_eq!(spot.row, 0, "같은 줄에 자리가 있는데 줄을 옮겼다");
    assert!(spot.col <= 2, "글자를 안 피했다: col={}", spot.col);
    assert!(spot.dodged, "비켜섰는데 그 사실을 안 남겼다");
    assert!(!spot.overlaps);
}

#[test]
fn a_full_cursor_row_keeps_the_badge_on_that_row() {
    // pytmux-848 — 커서 줄이 통째로 찼어도 **위·아래 줄로 옮기지 않는다**. 옮기면 그 이웃
    // 줄이 비었다 찼다 할 때마다 배지가 줄을 오가며 깜빡인다(제보 2026-12-09). 막혔으면
    // 기준 자리에 겹쳐 그린다.
    let rows = ["..........", "##########", ".........."];
    let spot = badge_spot(1, 0, 10, 4, 0, grid(&rows)).unwrap();
    assert_eq!((spot.col, spot.row), (6, 1), "커서 줄을 떠났다");
    assert!(spot.overlaps, "겹친 사실을 안 남겼다");
}

#[test]
fn neighbour_rows_flipping_do_not_move_the_badge() {
    // 제보의 모양 — 커서 줄은 그대로인데 위·아래 줄만 프레임마다 비었다 찼다 한다.
    // 어느 프레임이든 배지 자리가 **같아야** 깜빡이지 않는다.
    let frames: [[&str; 3]; 3] = [
        ["..........", "##########", ".........."],
        ["##########", "##########", ".........."],
        ["##########", "##########", "##########"],
    ];
    let spots: Vec<_> = frames
        .iter()
        .map(|rows| {
            let s = badge_spot(1, 0, 10, 4, 0, grid(rows)).unwrap();
            (s.col, s.row)
        })
        .collect();
    assert!(spots.iter().all(|&s| s == spots[0]), "프레임마다 자리가 갈린다: {spots:?}");
}

#[test]
fn a_completely_full_pane_still_shows_the_badge() {
    // ⛔ 배지가 사라지면 「지금 한글인가」를 알 길이 없다 — 겹치는 것이 없는 것보다 낫다.
    let rows = ["##########", "##########", "##########"];
    let spot = badge_spot(1, 0, 10, 4, 0, grid(&rows)).unwrap();
    assert_eq!((spot.col, spot.row), (6, 1), "기준 자리로 안 돌아왔다");
    assert!(spot.overlaps, "겹친 사실을 안 남겼다");
}

#[test]
fn a_pane_too_narrow_for_the_badge_draws_nothing() {
    // 정본도 이때는 안 그린다(`badge_span` 이 None) — 그 규칙과 같게 둔다.
    let rows = ["..."];
    assert!(badge_spot(0, 0, 3, 4, 0, grid(&rows)).is_none());
    // 오른쪽 예약이 폭을 다 먹는 경우도 같다.
    assert!(badge_spot(0, 0, 6, 4, 4, grid(&rows)).is_none());
}

#[test]
fn the_badge_stays_inside_the_active_pane() {
    // 좌우 분할에서 활성 패널이 오른쪽이면 왼쪽 패널로 넘어가지 않는다.
    let rows = ["....########", "............"];
    let spot = badge_spot(0, 4, 12, 4, 0, grid(&rows)).unwrap();
    assert!(spot.col >= 4, "남의 패널로 넘어갔다: col={}", spot.col);
}
