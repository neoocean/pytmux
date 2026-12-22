//! 커서 이동·개행·스크롤·삽입·삭제·소거. 정본 `nativescreen._NativeBase`·
//! `NativeScrollbackScreen` 의 같은 이름 메서드.

use super::cell::Cell;
use super::{Savepoint, SAVEPOINTS_MAX, Screen, ScreenEvent};

/// 생략·0 은 1 이다.
fn count(n: u32) -> usize {
    (n as usize).max(1)
}

impl Screen {
    // ── 커서 ────────────────────────────────────────────────────────────────

    pub fn carriage_return(&mut self) {
        self.cursor.x = 0;
    }

    fn ensure_hbounds(&mut self) {
        self.cursor.x = self.cursor.x.min(self.columns - 1);
    }

    fn ensure_vbounds(&mut self, use_margins: bool) {
        let (top, bottom) = match self.margins {
            Some(m) if use_margins || self.decom => m,
            _ => (0, self.lines - 1),
        };
        self.cursor.y = self.cursor.y.max(top).min(bottom);
    }

    pub fn cursor_up(&mut self, n: u32) {
        let (top, _) = self.region();
        self.cursor.y = self.cursor.y.saturating_sub(count(n)).max(top);
    }

    pub fn cursor_up1(&mut self, n: u32) {
        self.cursor_up(n);
        self.carriage_return();
    }

    pub fn cursor_down(&mut self, n: u32) {
        let (_, bottom) = self.region();
        self.cursor.y = (self.cursor.y + count(n)).min(bottom);
    }

    pub fn cursor_down1(&mut self, n: u32) {
        self.cursor_down(n);
        self.carriage_return();
    }

    pub fn cursor_back(&mut self, n: u32) {
        if self.cursor.x == self.columns {
            self.cursor.x -= 1;
        }
        self.cursor.x = self.cursor.x.saturating_sub(count(n));
        self.ensure_hbounds();
    }

    pub fn cursor_forward(&mut self, n: u32) {
        self.cursor.x += count(n);
        self.ensure_hbounds();
    }

    pub fn cursor_position(&mut self, line: u32, column: u32) {
        let mut y = count(line) - 1;
        if let Some((top, bottom)) = self.margins
            && self.decom
        {
            y += top;
            if y > bottom {
                return;
            }
        }
        self.cursor.x = count(column) - 1;
        self.cursor.y = y;
        self.ensure_hbounds();
        self.ensure_vbounds(false);
    }

    pub fn cursor_to_column(&mut self, column: u32) {
        self.cursor.x = count(column) - 1;
        self.ensure_hbounds();
    }

    pub fn cursor_to_line(&mut self, line: u32) {
        self.cursor.y = count(line) - 1;
        if self.decom {
            // 의도한 차이: 여백이 없으면 정본은 단언에서 예외가 난다. 위 여백 0 으로 본다.
            self.cursor.y += self.margins.map_or(0, |m| m.0);
        }
        self.ensure_vbounds(false);
    }

    pub fn backspace(&mut self) {
        self.cursor_back(0);
    }

    pub fn tab(&mut self) {
        self.cursor.x = self
            .tabstops
            .range(self.cursor.x + 1..)
            .next()
            .copied()
            .unwrap_or(self.columns - 1);
    }

    pub fn set_tab_stop(&mut self) {
        self.tabstops.insert(self.cursor.x);
    }

    pub fn clear_tab_stop(&mut self, how: u32) {
        match how {
            0 => {
                self.tabstops.remove(&self.cursor.x);
            }
            3 => self.tabstops.clear(),
            _ => {}
        }
    }

    /// 그림을 놓은 뒤의 커서 이동(오른쪽 끝에서 멈춘다).
    pub(crate) fn advance_after_image(&mut self, cols: usize) {
        self.cursor.x = (self.cursor.x + cols).min(self.columns - 1);
        self.mark_cursor_row();
    }

    pub fn save_cursor(&mut self) {
        if self.savepoints.len() >= SAVEPOINTS_MAX {
            self.savepoints.pop_front();
        }
        self.savepoints.push_back(Savepoint {
            cursor: self.cursor,
            pen: self.pen,
            g0: self.g0,
            g1: self.g1,
            charset: self.charset,
            origin: self.decom,
            wrap: self.decawm,
        });
    }

    /// DECRC. 정본처럼 스택에서 꺼내고, 비었으면 원점 모드를 끄고 홈으로 간다.
    pub fn restore_cursor(&mut self) {
        let Some(s) = self.savepoints.pop_back() else {
            self.decom = false;
            self.cursor_position(0, 0);
            return;
        };
        self.g0 = s.g0;
        self.g1 = s.g1;
        self.charset = s.charset;
        self.decom |= s.origin;
        self.decawm |= s.wrap;
        self.cursor = s.cursor;
        self.pen = s.pen;
        self.pen_changed();
        self.ensure_hbounds();
        self.ensure_vbounds(true);
    }

    // ── 개행·스크롤 ─────────────────────────────────────────────────────────

    /// 밀려나는 줄을 스크롤백에 담는다. 영역 맨 윗줄이면 영역의 위치와 무관하게 담는다.
    fn collect(&mut self, y: usize) {
        let Some(history) = &mut self.history else { return };
        if self.history_skip > 0 {
            if self.clock.now() < self.history_hold_until {
                self.history_skip -= 1;
                return;
            }
            self.history_skip = 0;
        }
        history.push(&self.rows[y], &self.styles, &self.clusters, self.decscnm);
    }

    fn rotate_up(&mut self, top: usize, bottom: usize) {
        self.rows[top..=bottom].rotate_left(1);
        self.rows[bottom].clear();
    }

    fn rotate_down(&mut self, top: usize, bottom: usize) {
        self.rows[top..=bottom].rotate_right(1);
        self.rows[top].clear();
    }

    fn note_region_up(&mut self, top: usize, bottom: usize) {
        self.scrolled += 1;
        if self.watch_scroll && !self.is_full_region(top, bottom) {
            let scrolled = self.scrolled;
            self.events.push(ScreenEvent::RegionScrollUp { top, bottom, scrolled });
        }
    }

    pub fn index(&mut self) {
        let (top, bottom) = self.region();
        if self.cursor.y != bottom {
            self.cursor_down(0);
            return;
        }
        self.collect(top);
        if !self.is_full_region(top, bottom) || self.dirty_count >= self.lines {
            self.mark_all();
        } else {
            // 줄이 통째로 한 칸 올라가므로 표시도 같이 민다(`dirty_shift` 머리말).
            if self.dirty[0] {
                self.dirty_count -= 1;
            }
            self.dirty.rotate_left(1);
            self.dirty[bottom] = true;
            self.dirty_count += 1;
            self.dirty_shift += 1;
        }
        self.rotate_up(top, bottom);
        self.note_region_up(top, bottom);
    }

    pub fn reverse_index(&mut self) {
        let (top, bottom) = self.region();
        if self.cursor.y != top {
            self.cursor_up(0);
            return;
        }
        self.history_below |= self.history.is_some();
        self.mark_all();
        self.rotate_down(top, bottom);
        self.note_scroll_down(top, bottom, 1);
    }

    fn note_scroll_down(&mut self, top: usize, bottom: usize, n: usize) {
        if self.watch_scroll {
            let scrolled = self.scrolled;
            self.events.push(ScreenEvent::ScrollDown { top, bottom, n, scrolled });
        }
    }

    pub fn linefeed(&mut self) {
        if self.drawing {
            self.rows[self.cursor.y].wrapped = true;
        }
        self.index();
        if self.lnm {
            self.carriage_return();
        }
    }

    /// NEL(`ESC E`).
    pub fn newline(&mut self) {
        self.index();
        self.carriage_return();
    }

    pub fn scroll_up(&mut self, n: u32) {
        let (top, bottom) = self.region();
        self.mark_all();
        for _ in 0..count(n).min(bottom - top + 1) {
            self.collect(top);
            self.rotate_up(top, bottom);
            self.note_region_up(top, bottom);
        }
    }

    pub fn scroll_down(&mut self, n: u32) {
        let (top, bottom) = self.region();
        self.mark_all();
        let n = count(n).min(bottom - top + 1);
        for _ in 0..n {
            self.rotate_down(top, bottom);
        }
        self.note_scroll_down(top, bottom, n);
    }

    // ── 줄 삽입·삭제 ────────────────────────────────────────────────────────

    pub fn insert_lines(&mut self, n: u32) {
        let (top, bottom) = self.region();
        let y = self.cursor.y;
        if !(top..=bottom).contains(&y) {
            return;
        }
        self.mark_range(y, self.lines);
        let n = count(n).min(bottom - y + 1);
        self.rows[y..=bottom].rotate_right(n);
        for row in &mut self.rows[y..y + n] {
            row.clear();
        }
        self.note_scroll_down(y, bottom, n);
        self.carriage_return();
    }

    pub fn delete_lines(&mut self, n: u32) {
        let (top, bottom) = self.region();
        let y = self.cursor.y;
        if !(top..=bottom).contains(&y) {
            return;
        }
        self.mark_range(y, self.lines);
        let n = count(n).min(bottom - y + 1);
        self.rows[y..=bottom].rotate_left(n);
        for row in &mut self.rows[bottom + 1 - n..=bottom] {
            row.clear();
        }
        if self.watch_scroll {
            let scrolled = self.scrolled;
            self.events.push(ScreenEvent::ScrollUpRegion { top: y, bottom, n, scrolled });
        }
        self.carriage_return();
    }

    // ── 넓은 글자 쌍 ────────────────────────────────────────────────────────

    /// 열 `x` 를 **덮기 전에** 그 자리를 문 넓은 글자 쌍을 빈칸 둘로 끊는다. 반쪽이 남으면 그 줄의
    /// 렌더 폭이 격자 폭과 달라져 뒤가 한 칸씩 밀린다.
    #[inline]
    pub(super) fn break_wide_pair(&mut self, y: usize, x: usize) {
        let row = &self.rows[y];
        if x < self.columns && (row.is_stub(x) || row.is_stub(x + 1)) {
            self.split_pair(y, x, true);
        }
    }

    /// 열 `x` 를 **가로지르는** 쌍만 끊는다(밀고 당기는 연산 — 경계에서 시작하는 쌍은 온전히
    /// 옮겨진다).
    fn break_straddling_pair(&mut self, y: usize, x: usize) {
        self.split_pair(y, x, false);
    }

    fn split_pair(&mut self, y: usize, x: usize, leading: bool) {
        if x >= self.columns {
            return;
        }
        let blank = self.erase_cell();
        let row = &mut self.rows[y];
        if row.is_stub(x) {
            if x > 0 && !row.is_stub(x - 1) {
                row.set(x - 1, blank);
            }
            row.set(x, blank);
        } else if leading && row.is_stub(x + 1) {
            row.set(x, blank);
            row.set(x + 1, blank);
        }
    }

    /// 행 끝에 뒤칸을 잃은 넓은 글자가 남았으면 지운다.
    pub(super) fn break_row_edge(&mut self, y: usize, columns: usize) {
        let Some(last) = columns.checked_sub(1) else { return };
        let cell = self.rows[y].get(last);
        if !cell.is_empty() && self.is_wide_lead(cell) {
            let blank = self.erase_cell();
            self.rows[y].set(last, blank);
        }
    }

    // ── 글자 삽입·삭제·소거 ─────────────────────────────────────────────────

    pub fn insert_characters(&mut self, n: u32) {
        let (x, y, cols) = (self.cursor.x, self.cursor.y, self.columns);
        self.mark(y);
        if x < cols {
            self.break_straddling_pair(y, x);
            let blank = self.materialize(Cell::EMPTY);
            let n = count(n).min(cols - x);
            let row = &mut self.rows[y];
            row.cells.copy_within(x..cols - n, x + n);
            row.cells[x..x + n].fill(Cell::EMPTY);
            // 옮겨 앉은 칸은 원래 안 쓴 칸이었어도 «쓴 칸»이 된다.
            for c in &mut row.cells[x + n..cols] {
                if c.is_empty() {
                    *c = blank;
                }
            }
            row.len = cols;
        }
        self.break_row_edge(y, cols);
        self.report_erased(y, y + 1, 0, cols);
    }

    pub fn delete_characters(&mut self, n: u32) {
        let (x, y, cols) = (self.cursor.x, self.cursor.y, self.columns);
        self.mark(y);
        let n = count(n);
        self.break_straddling_pair(y, x);
        self.break_straddling_pair(y, x + n);
        if x < cols {
            let blank = self.materialize(Cell::EMPTY);
            let n = n.min(cols - x);
            let row = &mut self.rows[y];
            row.cells.copy_within(x + n..cols, x);
            for c in &mut row.cells[x..cols - n] {
                if c.is_empty() {
                    *c = blank;
                }
            }
            row.cells[cols - n..cols].fill(Cell::EMPTY);
            row.len = row.len.max(cols - n);
        }
        self.break_row_edge(y, cols);
        self.report_erased(y, y + 1, 0, cols);
    }

    /// `[lo, hi)` 를 지운다. 양 경계에 걸친 넓은 글자 쌍을 먼저 끊는다.
    fn erase_span(&mut self, y: usize, lo: usize, hi: usize) {
        let hi = hi.min(self.columns);
        if lo >= hi {
            return;
        }
        self.break_wide_pair(y, lo);
        self.break_wide_pair(y, hi - 1);
        let blank = self.erase_cell();
        let row = &mut self.rows[y];
        row.cells[lo..hi].fill(blank);
        row.len = row.len.max(hi);
    }

    pub fn erase_characters(&mut self, n: u32) {
        self.maybe_gc();
        let (x, y) = (self.cursor.x, self.cursor.y);
        self.mark(y);
        self.erase_span(y, x, x + count(n));
        self.report_erased(y, y + 1, x, x + count(n));
    }

    fn report_erased(&mut self, y0: usize, y1: usize, c0: usize, c1: usize) {
        if self.watch_overwrite && y1 > y0 {
            self.events.push(ScreenEvent::Overwrite {
                r0: self.scrolled + y0 as u64,
                r1: self.scrolled + y1 as u64,
                c0,
                c1: c1.min(self.columns),
            });
        }
    }

    pub fn erase_in_line(&mut self, how: u32) {
        self.maybe_gc();
        let (x, y) = (self.cursor.x, self.cursor.y);
        self.mark(y);
        let (lo, hi) = match how {
            0 => (x, self.columns),
            1 => (0, x + 1),
            _ => (0, self.columns),
        };
        self.erase_span(y, lo, hi);
        self.report_erased(y, y + 1, lo, hi);
    }

    /// ED. 통째로 지우는 줄은 **쓰인 칸만** 배경색을 입는다(정본 그대로). ED 3 은 스크롤백도
    /// 비운다.
    pub fn erase_in_display(&mut self, how: u32) {
        self.maybe_gc();
        let (y0, y1) = match how {
            0 => (self.cursor.y + 1, self.lines),
            1 => (0, self.cursor.y),
            2 | 3 => (0, self.lines),
            _ => (0, 0),
        };
        self.mark_range(y0, y1);
        let blank = self.erase_cell();
        for row in &mut self.rows[y0.min(y1)..y1] {
            let n = row.len.min(row.cells.len());
            for c in &mut row.cells[..n] {
                if !c.is_empty() {
                    *c = blank;
                }
            }
        }
        let history_len = self.history_len();
        match how {
            0 | 1 => {
                self.report_erased(y0, y1, 0, self.columns);
                self.erase_in_line(how);
                if how == 0 && self.cursor.y == 0 && self.cursor.x == 0 {
                    // 홈에서의 ED 0 은 화면 전체 지움이다.
                    self.events.push(ScreenEvent::EraseDisplay { how: 0, history_len });
                }
            }
            2 | 3 => self.events.push(ScreenEvent::EraseDisplay { how, history_len }),
            _ => {}
        }
        if how == 3 && self.history.is_some() && (history_len > 0 || self.history_below) {
            self.clear_history();
            self.events.push(ScreenEvent::HistoryCleared);
        }
    }

    /// DECALN — 온 화면을 `E` 로. 스타일은 그대로 둔다.
    pub fn alignment_display(&mut self) {
        self.mark_all();
        let blank = self.materialize(Cell::EMPTY);
        for row in &mut self.rows {
            for c in &mut row.cells {
                let st = if c.is_empty() { blank.st } else { c.st };
                *c = Cell { ch: b'E' as u32, st };
            }
            row.len = row.cells.len();
        }
    }
}
