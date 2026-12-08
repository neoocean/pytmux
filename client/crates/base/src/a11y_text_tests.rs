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
