//! 글자 그리기. 정본 `draw`·`_draw_chars`·`_draw_ascii`·`_draw_wide`·`_attach_to_base`.
//!
//! 뜨거운 길은 둘이다: 아스키 런은 통째로 쓰고, 한글 음절·한자·가나는 폭 표를 안 보고 두 칸으로
//! 쓴다. 나머지 글자(군집·결합·모호폭)와 IRM·DECAWM 꺼짐은 글자당 길([`Screen::draw_char`])이
//! 다루고, 그것이 의미의 기준이다.

use super::cell::{CLUSTER, Cell, STUB};
use super::charset::Charset;
use super::{Screen, ScreenEvent};
use crate::width;

/// 폭이 2 이고 앞 군집에 이어질 수 없는 글자(정본 `_WIDE_CLASS`).
#[inline]
fn is_plain_wide(cp: u32) -> bool {
    (0xac00..=0xd7a3).contains(&cp)
        || (0x4e00..=0x9fff).contains(&cp)
        || (0x3041..=0x3096).contains(&cp)
        || (0x30a1..=0x30fa).contains(&cp)
        || (0x3400..=0x4dbf).contains(&cp)
}

/// 군집 아닌 한 글자 뒤에도 이어질 수 있는 글자(지역 지시자 · 피부톤).
fn is_regional_or_modifier(ch: char) -> bool {
    matches!(ch, '\u{1F1E6}'..='\u{1F1FF}' | '\u{1F3FB}'..='\u{1F3FF}')
}

impl Screen {
    pub fn draw(&mut self, data: &str) {
        self.maybe_gc();
        self.drawing = true;
        let mut guard = false;
        if self.wrap_guard_until > 0.0 {
            if self.clock.now() < self.wrap_guard_until {
                guard = self.decawm;
            } else {
                self.wrap_guard_until = 0.0;
            }
        }
        if guard {
            self.decawm = false;
        }
        let from = (self.scrolled + self.cursor.y as u64, self.cursor.x);
        self.draw_impl(data);
        if guard {
            self.decawm = true;
        }
        self.drawing = false;
        if self.watch_overwrite {
            self.report_drawn(from.0, from.1);
        }
    }

    /// 방금 그린 칸들을 사각형 셋 이하로 알린다.
    fn report_drawn(&mut self, a0: u64, x0: usize) {
        let (a1, x1) = (self.scrolled + self.cursor.y as u64, self.cursor.x);
        let cols = self.columns;
        let mut hit = |r0, r1, c0, c1: usize| {
            self.events.push(ScreenEvent::Overwrite { r0, r1, c0, c1 });
        };
        if a1 <= a0 {
            let (lo, mut hi) = (x0.min(x1), x0.max(x1));
            if hi == lo {
                hi = lo + 1; // 끝 열에서 같은 칸을 덮어쓴 경우
            }
            hit(a0, a0 + 1, lo, hi.min(cols));
            return;
        }
        hit(a0, a0 + 1, x0, cols);
        if a1 - a0 > 1 {
            hit(a0 + 1, a1, 0, cols);
        }
        hit(a1, a1 + 1, 0, x1.min(cols).max(1));
    }

    fn draw_impl(&mut self, data: &str) {
        let set = if self.charset != 0 { self.g1 } else { self.g0 };
        if set != Charset::Latin1 {
            let mapped: String = data.chars().map(|c| set.map(c)).collect();
            self.draw_text(&mapped);
        } else {
            self.draw_text(data);
        }
        self.mark_cursor_row();
    }

    fn draw_text(&mut self, data: &str) {
        let st = self.pen_id();
        if !self.decawm || self.irm || self.columns < 2 {
            for c in data.chars() {
                self.draw_char(c, st);
            }
            return;
        }
        let b = data.as_bytes();
        let mut i = 0;
        while i < b.len() {
            let c = b[i];
            if c.wrapping_sub(0x20) < 0x5f {
                let run = b[i..].iter().take_while(|v| v.wrapping_sub(0x20) < 0x5f).count();
                self.put_ascii(&b[i..i + run], st);
                i += run;
                continue;
            }
            if c & 0xf0 == 0xe0 && i + 2 < b.len() {
                let cp = (c as u32 & 0xf) << 12
                    | (b[i + 1] as u32 & 0x3f) << 6
                    | (b[i + 2] as u32 & 0x3f);
                if is_plain_wide(cp) {
                    self.put_wide(cp, st);
                    i += 3;
                    continue;
                }
                if (0x2500..=0x259f).contains(&cp) {
                    self.put_narrow(cp, st); // 상자·블록은 모호폭 설정과 무관하게 한 칸이다
                    i += 3;
                    continue;
                }
            }
            let Some(ch) = data.get(i..).and_then(|s| s.chars().next()) else { break };
            self.draw_char(ch, st);
            i += ch.len_utf8();
        }
    }

    /// 자동 줄바꿈 — 떠나는 줄을 «이어짐»으로 표시한다.
    fn wrap_line(&mut self) {
        self.mark_cursor_row();
        self.carriage_return();
        self.linefeed();
    }

    fn put_ascii(&mut self, run: &[u8], st: u32) {
        let mut rest = run;
        while !rest.is_empty() {
            if self.cursor.x >= self.columns {
                self.wrap_line();
            }
            let (x, y) = (self.cursor.x, self.cursor.y);
            let take = (self.columns - x).min(rest.len());
            let last = x + take - 1;
            // 안쪽 쌍은 곧바로 덮이므로 양 끝만 끊는다.
            self.break_wide_pair(y, x);
            if last != x {
                self.break_wide_pair(y, last);
            }
            let row = &mut self.rows[y];
            for (slot, &b) in row.cells[x..x + take].iter_mut().zip(rest) {
                *slot = Cell { ch: b as u32, st };
            }
            row.len = row.len.max(x + take);
            self.cursor.x = x + take;
            rest = &rest[take..];
        }
    }

    fn put_narrow(&mut self, cp: u32, st: u32) {
        if self.cursor.x >= self.columns {
            self.wrap_line();
        }
        let (x, y) = (self.cursor.x, self.cursor.y);
        self.break_wide_pair(y, x);
        self.rows[y].set(x, Cell { ch: cp, st });
        self.cursor.x = x + 1;
    }

    fn put_wide(&mut self, cp: u32, st: u32) {
        if self.cursor.x + 2 > self.columns {
            self.wrap_line(); // 마지막 한 칸은 손대지 않고 넘긴다
        }
        let (x, y) = (self.cursor.x, self.cursor.y);
        self.break_wide_pair(y, x);
        self.break_wide_pair(y, x + 1);
        let row = &mut self.rows[y];
        row.set(x, Cell { ch: cp, st });
        row.set(x + 1, Cell { ch: STUB, st });
        self.cursor.x = x + 2;
    }

    /// 글자 하나를 그리는 기준 길.
    fn draw_char(&mut self, ch: char, st: u32) {
        let w = width::grid_width(ch, self.ambiguous_wide);
        // 군집이 이어지는지를 줄바꿈보다 먼저 본다 — 아니면 군집 한가운데서 줄이 넘어간다.
        // 이어질 수 있는 글자(그림 글자·피부톤·지역 지시자)는 전부 그림 글자 범위 안이다.
        if w > 0 && width::is_pictographic(ch) && self.joins_previous_cell(ch) {
            return;
        }
        let cols = self.columns;
        if self.cursor.x == cols || (w == 2 && self.cursor.x + 2 > cols) {
            if self.decawm {
                self.wrap_line();
            } else if w > 0 {
                self.cursor.x = cols.saturating_sub(w as usize);
            }
        }
        if w < 0 || (w == 0 && !width::attaches_to_previous(ch)) {
            return; // 못 찍는 글자는 건너뛴다(뒤따르는 글자는 그대로 그린다)
        }
        if w == 0 {
            self.attach_to_base(ch, true);
            return;
        }
        if self.irm {
            self.insert_characters(w as u32);
        }
        let (x, y) = (self.cursor.x, self.cursor.y);
        self.break_wide_pair(y, x);
        if w == 2 {
            self.break_wide_pair(y, x + 1);
        }
        let row = &mut self.rows[y];
        row.set(x, Cell { ch: ch as u32, st });
        if w == 2 {
            row.set(x + 1, Cell { ch: STUB, st }); // 한 칸짜리 화면이면 뒤칸 없이 앉는다
        }
        self.cursor.x = (x + w as usize).min(cols);
    }

    /// 커서 바로 앞의 밑글자 칸 — 뒤칸을 건너 되짚고, 줄 맨 앞이면 앞줄의 끝을 본다.
    fn base_cell(&self) -> Option<(usize, usize)> {
        let (mut x, mut y) = (self.cursor.x, self.cursor.y);
        if x == 0 {
            y = y.checked_sub(1)?;
            x = self.columns;
        }
        x -= 1;
        while x > 0 && self.rows[y].is_stub(x) {
            x -= 1;
        }
        Some((y, x))
    }

    fn joins_previous_cell(&mut self, ch: char) -> bool {
        let Some((y, x)) = self.base_cell() else { return false };
        let cell = self.rows[y].get(x);
        if cell.ch & CLUSTER == 0 && !is_regional_or_modifier(ch) {
            return false; // ZWJ 로 끝나려면 군집이거나 ZWJ 그 자체여야 한다
        }
        let prev = self.clusters.text(cell.ch).to_text();
        width::joins_previous(&prev, ch) && self.attach_to_base(ch, false)
    }

    /// 앞 밑글자 칸에 글자를 얹는다. 커서는 VS16 이 한 칸 그림 글자를 두 칸으로 넓힐 때만 움직인다.
    fn attach_to_base(&mut self, ch: char, normalize: bool) -> bool {
        let Some((y, x)) = self.base_cell() else { return false };
        let last = self.rows[y].get(x);
        let last = self.materialize(last);
        let prev = self.clusters.text(last.ch).to_text();
        let mut text = prev.clone();
        text.push(ch);
        if width::widens(&prev, ch, self.ambiguous_wide) {
            let cx = self.cursor.x;
            if !(y == self.cursor.y && x + 1 == cx && cx < self.columns) {
                return true; // 넓힐 자리가 없다 — 한 칸에 두면 클라가 두 칸으로 읽으므로 버린다
            }
            self.break_wide_pair(y, cx);
            let ch = self.clusters.intern(&text);
            let row = &mut self.rows[y];
            row.set(x, Cell { ch, st: last.st });
            row.set(cx, Cell { ch: STUB, st: last.st });
            self.cursor.x = cx + 1;
            return true;
        }
        if normalize {
            text = width::nfc(&text).into_owned();
        }
        let ch = self.clusters.intern(&text);
        self.rows[y].set(x, Cell { ch, st: last.st });
        if y != self.cursor.y {
            self.mark(y); // 앞줄을 고쳤으니 그 줄도 다시 직렬화해야 한다
        }
        true
    }

    /// 뒤칸을 잃은 넓은 글자인가(행 끝 판정).
    pub(super) fn is_wide_lead(&self, cell: Cell) -> bool {
        let text = self.clusters.text(cell.ch);
        let Some(first) = text.first() else { return false };
        if (first as u32) < 0x80 && cell.ch & CLUSTER == 0 {
            return false;
        }
        width::grid_width(first, self.ambiguous_wide) == 2
            || (cell.ch & CLUSTER != 0 && width::vs16_wide(&text.to_text(), self.ambiguous_wide))
    }
}
