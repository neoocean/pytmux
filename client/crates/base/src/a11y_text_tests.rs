//! `a11y_text` 표 시험(pytmux-795 S3).

use super::*;

/// 시험용 폭 — 한글·CJK 는 두 칸, 결합 문자는 0, 나머지 한 칸(GUI 는 `proto::compose::char_cells`).
fn cells(ch: char) -> usize {
    match ch {
        '\u{0300}'..='\u{036F}' => 0,
        '\u{1100}'..='\u{115F}' | '\u{AC00}'..='\u{D7A3}' | '\u{4E00}'..='\u{9FFF}' => 2,
        '\u{1F300}'..='\u{1FAFF}' => 2,
        _ => 1,
    }
}

fn rows(rs: &[&str]) -> Vec<String> {
    rs.iter().map(|r| (*r).to_owned()).collect()
}

fn area(rs: &[&str], cursor: Option<(usize, usize)>) -> TextArea {
    TextArea::from_rows(&rows(rs), cursor, cells)
}

/// 행 → 글: 끝 공백·끝 빈 행을 지우고 `\n` 으로 잇는다. 커서 행까지는 남긴다.
#[test]
fn rows_become_newline_joined_text() {
    let table: &[(&[&str], Option<(usize, usize)>, &str, usize)] = &[
        // (행, 커서(열,행), 글, 줄 수)
        (&["$ ls   ", "a  b   ", "", ""], None, "$ ls\na  b", 2),
        (&["$ ls", "a", "$ ", ""], Some((2, 2)), "$ ls\na\n$", 3),
        // 커서가 빈 행 아래쪽에 서 있으면 그 행까지 남긴다(빈 줄 포함).
        (&["out", "", "", ""], Some((0, 2)), "out\n\n", 3),
        // 빈 화면 = 빈 줄 하나.
        (&["   ", ""], None, "", 1),
        (&[], None, "", 1),
        // 커서만 있는 빈 화면 — 그 행까지 빈 줄들.
        (&["", "", ""], Some((0, 1)), "\n", 2),
        // 화면 밖 커서는 무시한다.
        (&["a", ""], Some((0, 9)), "a", 1),
        // 가운데 빈 행은 그대로 줄이다.
        (&["a", "", "b"], None, "a\n\nb", 3),
    ];
    for (rs, cursor, text, lines) in table {
        let a = area(rs, *cursor);
        assert_eq!(a.text(), *text, "행 {rs:?}");
        assert_eq!(a.line_count(), *lines, "행 {rs:?} 의 줄 수");
        assert_eq!(a.len(), a.utf16().len());
    }
}

/// 커서(칸) → 삽입점(UTF-16). 와이드 글자는 두 칸 · BMP 밖 글자는 두 유닛.
#[test]
fn cursor_cells_map_to_utf16_insertion() {
    let table: &[(&[&str], Option<(usize, usize)>, usize)] = &[
        (&["$ ls"], Some((2, 0)), 2),
        (&["$ ls"], Some((0, 0)), 0),
        // 행 끝 너머(지운 공백 자리) → 행 끝.
        (&["$ ", "x"], Some((2, 0)), 1),
        (&["ab", "cd"], Some((40, 1)), 5),
        // 둘째 줄 — 첫 줄 길이 + `\n` 만큼 밀린다.
        (&["ab", "cd"], Some((1, 1)), 4),
        // 한글은 한 글자가 두 칸: 칸 4 는 셋째 글자 앞(UTF-16 2).
        (&["한글로"], Some((4, 0)), 2),
        // 와이드 글자의 오른쪽 반 칸 → 그 글자 앞.
        (&["한글로"], Some((3, 0)), 1),
        // 이모지는 두 칸 · 두 유닛 — 칸 2 는 유닛 2.
        (&["\u{1F600}x"], Some((2, 0)), 2),
        // 결합 문자(폭 0)는 앞 글자에 붙는다: e+◌́ 뒤 칸 1 은 유닛 2.
        (&["e\u{0301}x"], Some((1, 0)), 2),
        // 커서 없음 → 글 끝.
        (&["ab", "cd"], None, 5),
    ];
    for (rs, cursor, want) in table {
        let a = area(rs, *cursor);
        assert_eq!(a.insertion(), *want, "행 {rs:?} 커서 {cursor:?}");
    }
}

/// 줄 ↔ 위치: `\n` 은 그 줄을 끝내는 줄의 것 · 끝과 그 너머는 마지막 줄.
#[test]
fn line_for_index_and_range_for_line_agree() {
    // "ab\n\ncde" — 줄 0 = [0,3) · 줄 1 = [3,4) · 줄 2 = [4,7)
    let a = area(&["ab", "", "cde"], None);
    assert_eq!(a.text(), "ab\n\ncde");
    let lines: &[(usize, usize)] = &[(0, 0), (1, 0), (2, 0), (3, 1), (4, 2), (6, 2), (7, 2), (99, 2)];
    for (index, line) in lines {
        assert_eq!(a.line_for_index(*index), *line, "위치 {index}");
    }
    assert_eq!(a.range_for_line(0), Some((0, 3)));
    assert_eq!(a.range_for_line(1), Some((3, 1)));
    assert_eq!(a.range_for_line(2), Some((4, 3)));
    assert_eq!(a.range_for_line(3), None);
    // 줄마다 범위 안 모든 위치가 그 줄로 돌아온다(양방향 일치).
    for line in 0..a.line_count() {
        let (start, len) = a.range_for_line(line).unwrap();
        for i in start..start + len {
            assert_eq!(a.line_for_index(i), line, "줄 {line} 의 위치 {i}");
        }
    }
    // 빈 글 — 줄 0 하나, 범위 (0,0).
    let empty = area(&[], None);
    assert_eq!(empty.line_for_index(0), 0);
    assert_eq!(empty.range_for_line(0), Some((0, 0)));
    assert_eq!(empty.range_for_line(1), None);
}

/// 범위의 글 — UTF-16 범위 · 넘치면(넘침 산술 포함) `None`.
#[test]
fn string_for_range_is_bounds_checked_in_utf16() {
    let a = area(&["가\u{1F600}b", "c"], None);
    // "가" 1 + 😀 2 + "b" 1 + "\n" 1 + "c" 1 = 6 유닛
    assert_eq!(a.len(), 6);
    let table: &[(usize, usize, Option<&str>)] = &[
        (0, 1, Some("가")),
        (1, 2, Some("\u{1F600}")),
        (3, 3, Some("b\nc")),
        (0, 6, Some("가\u{1F600}b\nc")),
        (6, 0, Some("")),
        (6, 1, None),
        (7, 0, None),
        (usize::MAX, 2, None),
        (1, usize::MAX, None),
    ];
    for (loc, len, want) in table {
        assert_eq!(a.string_for_range(*loc, *len).as_deref(), *want, "범위 ({loc},{len})");
    }
}

/// 삽입점의 줄 — `accessibilityInsertionPointLineNumber`.
#[test]
fn insertion_line_follows_the_cursor_row() {
    assert_eq!(area(&["a", "b", "$ "], Some((2, 2))).insertion_line(), 2);
    assert_eq!(area(&["a", "b", "$ "], Some((0, 0))).insertion_line(), 0);
    assert_eq!(area(&["a", "b"], None).insertion_line(), 1);
    assert_eq!(TextArea::default().insertion_line(), 0);
}

// ── S4 · 범위 → 칸 사각형 · 통지 ─────────────────────────────────────────────────

/// 범위 → 칸 사각형(합집합). 와이드 글자는 두 칸 · BMP 밖 글자는 두 유닛 한 글자 ·
/// 빈 범위는 그 자리 한 칸 · `\n` 을 덮으면 그 줄 폭까지 · 여러 줄은 외접 사각형.
/// 뮤테이션: 사이 줄을 줄 전체로 안 넓히면 · 빈 범위 폭 1 을 빼면 · `\n` 칸을 줄 폭 대신 0 으로
/// 두면 · 와이드 폭을 1 로 세면 떨어진다.
#[test]
fn range_maps_to_the_union_of_its_cells() {
    // 줄 0 "$ ls" (폭 4) · 줄 1 "한글x" (폭 5, 유닛 3) · 줄 2 "" · 줄 3 "\u{1F600}b" (폭 3, 유닛 3)
    let a = area(&["$ ls", "한글x", "", "\u{1F600}b"], None);
    assert_eq!(a.text(), "$ ls\n한글x\n\n\u{1F600}b");
    let r = |col, row, width, height| Some(CellRect { col, row, width, height });
    let table: &[(usize, usize, Option<CellRect>)] = &[
        // 한 줄 안
        (0, 1, r(0, 0, 1, 1)),
        (2, 2, r(2, 0, 2, 1)),
        // 와이드 글자 하나 = 두 칸 · 둘째 글자는 칸 2 부터
        (5, 1, r(0, 1, 2, 1)),
        (6, 2, r(2, 1, 3, 1)),
        // 빈 범위(삽입점) = 그 칸 한 칸 · 줄 끝이면 줄 폭 자리
        (6, 0, r(2, 1, 1, 1)),
        (4, 0, r(4, 0, 1, 1)),
        // `\n` 만 덮으면 그 줄 폭 자리 한 칸
        (4, 1, r(4, 0, 1, 1)),
        // 줄 끝 `\n` 까지 덮으면 줄 폭까지 · 다음 줄로 넘어가지 않는다
        (2, 3, r(2, 0, 2, 1)),
        // 두 줄에 걸치면 외접 사각형: 줄 0 [2,4) ∪ 줄 1 [0,2) = 열 0..4
        (2, 4, r(0, 0, 4, 2)),
        // 사이 줄은 줄 전체 — 줄 0 [3,4) · 줄 1 전체 [0,5) · 줄 2 빈 줄 · 줄 3 [0,2)
        (3, 9, r(0, 0, 5, 4)),
        // BMP 밖 글자는 두 유닛이 한 글자(두 칸)
        (10, 2, r(0, 3, 2, 1)),
        (12, 1, r(2, 3, 1, 1)),
        // 글 끝 = 마지막 줄 폭 자리 · 그 너머는 없다
        (13, 0, r(3, 3, 1, 1)),
        (13, 1, None),
        (usize::MAX, 2, None),
        (1, usize::MAX, None),
    ];
    for (loc, len, want) in table {
        assert_eq!(a.cell_rect_for_range(*loc, *len), *want, "범위 ({loc},{len})");
    }
    // 빈 글 — 삽입점은 (0,0) 한 칸.
    assert_eq!(TextArea::default().cell_rect_for_range(0, 0), r(0, 0, 1, 1));
    assert_eq!(area(&[], None).cell_rect_for_range(0, 1), None);
}

/// 칸 사각형 → 뷰 좌표: 패널 첫 칸 자리 + 칸 × 칸 크기(왼쪽 위 원점 · y 는 아래로).
#[test]
fn cell_rects_become_view_frames() {
    let g = CellGeometry {
        left: 10.0,
        top: 40.0,
        cell_w: 8.0,
        cell_h: 16.0,
    };
    let f = g.frame(CellRect {
        col: 2,
        row: 3,
        width: 4,
        height: 2,
    });
    assert_eq!(
        f,
        Frame {
            x: 26.0,
            y: 88.0,
            width: 32.0,
            height: 32.0
        }
    );
    let a = area(&["$ ls", "ab"], None);
    assert_eq!(
        a.frame_for_range(5, 2, &g),
        Some(Frame {
            x: 10.0,
            y: 56.0,
            width: 16.0,
            height: 16.0
        })
    );
    assert_eq!(a.frame_for_range(99, 0, &g), None);
}

/// 무엇이 바뀌었나 — 글이면 값, 삽입점이면 선택. 모형이 생기거나 사라지면 둘 다.
#[test]
fn change_between_models() {
    let a = area(&["$ l"], Some((3, 0)));
    let b = area(&["$ ls"], Some((4, 0)));
    let moved = area(&["$ l"], Some((1, 0)));
    let c = |value, selection| Change { value, selection };
    assert_eq!(Change::between(Some(&a), Some(&a.clone())), c(false, false));
    assert_eq!(Change::between(Some(&a), Some(&b)), c(true, true));
    assert_eq!(Change::between(Some(&a), Some(&moved)), c(false, true));
    // 글만 바뀌고 삽입점은 그대로(커서 앞 글이 바뀐 제자리 갱신)
    let same_cursor = area(&["$ x"], Some((3, 0)));
    assert_eq!(Change::between(Some(&a), Some(&same_cursor)), c(true, false));
    assert_eq!(Change::between(None, Some(&a)), c(true, true));
    assert_eq!(Change::between(Some(&a), None), c(true, true));
    assert_eq!(Change::between(None, None), c(false, false));
    assert_eq!(c(true, false).bits(), 1);
    assert_eq!(c(false, true).bits(), 2);
    assert_eq!(c(true, true).bits(), 3);
    assert_eq!(c(false, false).bits(), 0);
}

/// 박자 — 바뀐 것이 없으면 아무것도 · 조용하던 뒤 첫 변화는 바로 · 박자 안의 변화는 모아
/// 박자가 지난 첫 물음에서 한 번에.
/// 뮤테이션: 빈 변화도 보내면 · 박자 검사를 빼면 · 모아 둔 것을 버리면 떨어진다.
#[test]
fn notifications_are_throttled_and_coalesced() {
    let c = |value, selection| Change { value, selection };
    let none = Change::default();
    let mut t = NotifyThrottle::new(250);
    assert_eq!(t.offer(none, 0), none, "바뀐 것이 없는데 보냈다");
    assert_eq!(t.offer(c(true, false), 10), c(true, false), "첫 변화가 바로 안 나갔다");
    assert_eq!(t.offer(c(false, true), 50), none, "박자 안에 또 보냈다");
    assert_eq!(t.offer(c(true, false), 100), none);
    assert_eq!(t.offer(none, 200), none);
    // 박자가 지난 첫 물음 — 바뀐 것이 없어도 모아 둔 것이 나간다.
    assert_eq!(t.offer(none, 260), c(true, true), "모아 둔 변화가 묻혔다");
    assert_eq!(t.offer(none, 900), none, "한 번 보낸 것을 또 보냈다");
    // 오래 조용했으면 다음 변화는 바로.
    assert_eq!(t.offer(c(false, true), 1000), c(false, true));
    assert_eq!(NotifyThrottle::DEFAULT_INTERVAL_MS, 250);
}
