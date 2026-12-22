//! 화면 메서드를 파서 없이 직접 부른다. 정본과의 전수 대조는 `screen_fixture.rs` 다.

use vt::screen::attrs::{BOLD, Color, REVERSE, UNDER};
use vt::screen::{CellText, Clock, Screen};

fn text(s: &Screen, y: usize) -> String {
    s.row(y).unwrap().text(0, s.columns() - 1).trim_end().to_owned()
}

fn page(s: &Screen) -> Vec<String> {
    (0..s.lines()).map(|y| text(s, y)).collect()
}

/// 줄마다 `L0`·`L1`… 을 적은 화면.
fn numbered(cols: usize, lines: usize, history: usize) -> Screen {
    let mut s = Screen::with_history(cols, lines, history);
    for y in 0..lines {
        s.cursor_position(y as u32 + 1, 1);
        s.draw(&format!("L{y}"));
    }
    s
}

#[test]
fn wrap_is_deferred_and_marks_the_row() {
    let mut s = Screen::new(4, 3);
    s.draw("abcd");
    assert_eq!((s.cursor().x, s.cursor().y), (4, 0));
    assert!(!s.row(0).unwrap().wrapped());
    s.draw("e");
    assert_eq!(page(&s), ["abcd", "e", ""]);
    assert!(s.row(0).unwrap().wrapped());
    // 자동 줄바꿈을 끄면 마지막 칸을 덮는다.
    s.reset_mode(&[7], true);
    s.draw("fghij");
    assert_eq!(text(&s, 1), "efgj");
}

#[test]
fn wide_chars_take_two_cells_and_never_split() {
    let mut s = Screen::new(5, 3);
    s.draw("가나다");
    assert_eq!(page(&s), ["가나", "다", ""]);
    let row = s.row(0).unwrap();
    assert_eq!(row.cell(1).0, CellText::Stub);
    // 뒤칸을 덮으면 앞칸도 지워진다.
    s.cursor_position(1, 2);
    s.draw("x");
    assert_eq!(text(&s, 0), " x나");
    s.cursor_position(1, 3);
    s.erase_characters(1);
    assert_eq!(text(&s, 0), " x");
}

#[test]
fn clusters_attach_to_the_base_cell() {
    let mut s = Screen::new(10, 2);
    s.draw("e\u{301}❤\u{fe0f}|");
    assert_eq!(s.row(0).unwrap().cell(0).0, CellText::Char('é'));
    assert_eq!(s.row(0).unwrap().cell(1).0, CellText::Cluster("❤\u{fe0f}"));
    assert_eq!(s.row(0).unwrap().cell(2).0, CellText::Stub);
    assert_eq!(s.cursor().x, 4);
}

#[test]
fn sgr_sets_and_clears_every_field() {
    let mut s = Screen::new(10, 2);
    s.select_graphic_rendition(&[1, 4, 7, 38, 5, 196, 48, 2, 1, 2, 3]);
    let p = s.pen();
    assert!(p.has(BOLD) && p.has(UNDER) && p.has(REVERSE));
    assert_eq!((p.fg.canon().as_ref(), p.bg.canon().as_ref()), ("ff0000", "010203"));
    s.select_graphic_rendition(&[22, 24, 27, 39, 49]);
    assert_eq!(s.pen(), Screen::new(1, 1).pen());
    // 인자가 모자란 확장색은 무시한다.
    s.select_graphic_rendition(&[38, 2, 1]);
    s.select_graphic_rendition(&[38]);
    assert_eq!(s.pen().fg, Color::DEFAULT);
}

#[test]
fn erase_paints_the_background_only() {
    let mut s = Screen::new(6, 2);
    s.draw("abcdef");
    s.cursor_position(1, 3);
    s.select_graphic_rendition(&[1, 4, 44]);
    s.erase_in_line(0);
    let (t, st) = s.row(0).unwrap().cell(4);
    assert!(t.is_blank());
    assert_eq!(st.bg.canon(), "blue");
    assert!(!st.has(UNDER) && !st.has(BOLD));
    assert_eq!(text(&s, 0), "ab");
    s.erase_in_line(1);
    assert_eq!(text(&s, 0), "");
}

#[test]
fn margins_bound_scrolling_and_line_edits() {
    let mut s = numbered(5, 5, 100);
    s.set_margins(2, Some(4));
    assert_eq!(s.margins(), Some((1, 3)));
    s.cursor_position(4, 1);
    s.index();
    assert_eq!(page(&s), ["L0", "L2", "L3", "", "L4"]);
    assert_eq!(s.abs_row(0).unwrap().text(0, 1), "L1", "영역에서 밀려난 줄도 스크롤백에 담는다");
    s.cursor_position(2, 1);
    s.reverse_index();
    assert_eq!(page(&s), ["L0", "", "L2", "L3", "L4"]);
    s.cursor_position(3, 3);
    s.insert_lines(1);
    assert_eq!(page(&s), ["L0", "", "", "L2", "L4"]);
    s.delete_lines(99);
    assert_eq!(page(&s), ["L0", "", "", "", "L4"]);
    // 영역 밖에서는 아무 일도 없다.
    s.cursor_position(5, 1);
    s.delete_lines(1);
    assert_eq!(text(&s, 4), "L4");
    // 한 줄짜리 영역은 안 받는다.
    s.set_margins(3, Some(3));
    assert_eq!(s.margins(), Some((1, 3)));
    s.set_margins(0, None);
    assert_eq!(s.margins(), None);
}

#[test]
fn origin_mode_is_relative_to_the_margins() {
    let mut s = Screen::new(10, 6);
    s.set_margins(3, Some(5));
    s.set_mode(&[6], true);
    s.cursor_position(1, 1);
    assert_eq!(s.cursor().y, 2);
    s.cursor_position(9, 1); // 영역 밖을 가리키면 무시한다
    assert_eq!(s.cursor().y, 2);
}

#[test]
fn full_scroll_feeds_history_and_shifts_dirty_rows() {
    let mut s = numbered(5, 3, 100);
    s.clear_dirty();
    let shift = s.dirty_shift();
    s.index();
    assert_eq!(page(&s), ["L1", "L2", ""]);
    assert_eq!((s.history_len(), s.scrolled(), s.dirty_shift() - shift), (1, 1, 1));
    assert_eq!([0, 1, 2].map(|y| s.is_dirty(y)), [false, false, true]);
    assert_eq!(s.abs_row(0).unwrap().text(0, 1), "L0");
    s.erase_in_display(3);
    assert_eq!(s.history_len(), 0);
    assert_eq!(text(&s, 0), "", "ED3 은 화면도 지운다");
}

#[test]
fn history_keeps_the_newest_rows_within_the_limit() {
    let mut s = Screen::with_history(8, 2, 100);
    for i in 0..250 {
        s.draw(&format!("n{i}"));
        s.carriage_return();
        s.linefeed();
    }
    let h = s.history().unwrap();
    assert_eq!((h.len(), h.dropped()), (100, 149));
    assert_eq!(s.abs_row(0).unwrap().text(0, 3), "n149");
    s.reset();
    assert_eq!(s.history_len(), 0);
}

#[test]
fn insert_and_delete_characters_shift_the_line() {
    let mut s = Screen::new(6, 1);
    s.draw("abcdef");
    s.cursor_position(1, 2);
    s.insert_characters(2);
    assert_eq!(text(&s, 0), "a  bcd");
    s.delete_characters(3);
    assert_eq!(text(&s, 0), "acd");
    s.set_mode(&[4], false);
    s.draw("XY");
    assert_eq!(text(&s, 0), "aXYcd");
}

#[test]
fn savepoints_stack_and_restore_the_pen() {
    let mut s = Screen::new(10, 4);
    s.select_graphic_rendition(&[31]);
    s.cursor_position(2, 3);
    s.save_cursor();
    s.select_graphic_rendition(&[0]);
    s.cursor_position(4, 4);
    s.save_cursor();
    s.cursor_position(1, 1);
    s.restore_cursor();
    assert_eq!((s.cursor().x, s.cursor().y), (3, 3));
    s.restore_cursor();
    assert_eq!((s.cursor().x, s.cursor().y, s.pen().fg.canon().as_ref()), (2, 1, "red"));
    s.restore_cursor(); // 쌓인 것이 없으면 처음 자리로
    assert_eq!((s.cursor().x, s.cursor().y), (0, 0));
}

#[test]
fn tab_stops() {
    let mut s = Screen::new(20, 1);
    s.tab();
    assert_eq!(s.cursor().x, 8);
    s.clear_tab_stop(3);
    s.cursor_to_column(5);
    s.set_tab_stop();
    s.cursor_to_column(1);
    s.tab();
    assert_eq!(s.cursor().x, 4);
    s.tab();
    assert_eq!(s.cursor().x, 19);
}

#[test]
fn resize_keeps_the_bottom_and_does_not_reflow() {
    let mut s = numbered(6, 5, 100);
    s.resize(3, 6, false);
    assert_eq!(page(&s), ["L2", "L3", "L4"]);
    assert_eq!(s.history_len(), 2);
    s.resize(3, 1, false);
    assert_eq!(page(&s), ["L", "L", "L"]);
    s.resize(4, 6, false);
    assert_eq!(s.lines(), 4);
}

#[test]
fn shrinking_guards_wrap_for_a_moment() {
    let run = |wait: f64| {
        let (clock, hand) = Clock::manual();
        let mut s = Screen::new(10, 3);
        s.set_clock(clock);
        s.resize(3, 5, true);
        hand.advance(wait);
        s.draw("abcdefgh");
        text(&s, 1)
    };
    assert_eq!(run(0.1), "", "옛 폭으로 그린 줄을 다음 줄로 넘기지 않는다");
    assert_eq!(run(0.5), "fgh");
}

#[test]
fn extreme_arguments_are_harmless() {
    let ops: [fn(&mut Screen, u32); 16] = [
        Screen::cursor_up, Screen::cursor_down, Screen::cursor_forward, Screen::cursor_back,
        Screen::cursor_up1, Screen::cursor_down1, Screen::cursor_to_column, Screen::cursor_to_line,
        Screen::insert_characters, Screen::delete_characters, Screen::erase_characters,
        Screen::insert_lines, Screen::delete_lines, Screen::scroll_up, Screen::scroll_down,
        |s, n| s.cursor_position(n, n),
    ];
    for (cols, lines) in [(1, 1), (2, 1), (1, 3), (7, 4)] {
        let mut s = Screen::with_history(cols, lines, 100);
        for n in [0, 1, 2, 9999, u32::MAX] {
            for (i, op) in ops.iter().enumerate() {
                s.draw("가a👍🏽❤\u{fe0f}");
                op(&mut s, n);
                s.set_margins(n, Some(i as u32));
                s.resize(1 + i % 5, 1 + (i * 3) % 7, i % 2 == 0);
                assert!(s.cursor().y < s.lines());
                s.resize(lines, cols, false);
            }
        }
    }
}
