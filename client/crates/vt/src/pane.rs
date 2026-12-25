//! 패널 하나의 화면 상태(main/alt·모드·뷰포트·상태 넘기기). 정본 `model.Pane` 의 화면 부분과
//! `serverpty` 의 바이트 훑기(질의 답·2004·2026).
//!
//! 정본의 콜백은 전부 **큐**로 바꿨다. 부르는 쪽이 `feed` 뒤에 걷는다:
//! [`PaneCore::take_replies`](앱에게 돌려줄 바이트) · [`PaneCore::take_events`](셸 블록·OSC
//! 관찰자의 몫) · [`PaneCore::take_clipboard`] · [`PaneCore::take_alerts`].

mod gfx_engine;
mod gfx_hooks;
mod handler;
mod modes;
mod state;

use std::sync::Arc;

use crate::parser::Parser;
use crate::screen::{Clock, RowRef, Screen};
use crate::scrollback::clamp_history_limit;
use crate::wire::{Matcher, SearchError, WireRow, serialize_row};

pub use gfx_hooks::{GfxCtx, GfxOutcome, PaneGfx};
pub use handler::parse_osc_alert;
pub use modes::{KBD_SUPPORTED, SYNC_MAX_DEFER, SYNC_MAX_HOLD};

/// 패널을 만들 때 정하는 것. 정본에서 프로세스 전역이던 것(모호폭·OS 갈래)도 여기서 받는다.
#[derive(Clone)]
pub struct PaneOptions {
    /// 스크롤백 행 상한(`None` = 기본). 만든 뒤에는 안 바뀐다.
    pub history_limit: Option<i64>,
    pub ambiguous_wide: bool,
    /// ConPTY 처럼 호스트가 줄을 미리 접는 환경 — 꽉 찬 줄을 이어진 줄로 어림한다.
    pub prewrap_heuristic: bool,
    /// 단말 질의에 답하나. Windows 는 거짓이다: ConPTY 호스트가 스스로 답하므로 여기서 또 답하면
    /// 그 답이 앱의 키 입력으로 샌다. 키보드 질의만은 늘 답한다.
    pub reply_to_child: bool,
    pub clock: Clock,
}

impl Default for PaneOptions {
    fn default() -> Self {
        PaneOptions {
            history_limit: None,
            ambiguous_wide: false,
            prewrap_heuristic: cfg!(windows),
            reply_to_child: !cfg!(windows),
            clock: Clock::default(),
        }
    }
}

/// 패널이 바깥(셸 블록·OSC 관찰자)에 알리는 일. 일어난 차례대로 쌓인다.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum PaneEvent {
    /// 본 화면이 지워졌다. `history` = 스크롤백까지 비워졌다.
    Erased { history: bool },
    /// 스크롤백이 상한에 닿아 맨 위 `n` 행을 버렸다 — 절대 행이 그만큼 당겨진다.
    ScrollbackDropped { n: usize },
    /// 0/1/2/8 밖의 OSC. 뒤의 값들은 **그 시퀀스가 온 순간**의 자리다.
    Osc { code: String, param: String, history_len: usize, cursor_x: usize, cursor_y: usize, alt: bool },
}

#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Alert {
    /// 파서가 실행한 BEL(OSC 의 종결자는 아니다).
    Bell,
    /// OSC 9 / OSC 777 notify.
    Osc { title: String, body: String },
}

/// 렌더 한 번의 결과.
#[derive(Clone, Debug)]
pub struct Frame {
    pub rows: Vec<Arc<WireRow>>,
    pub cursor: Option<(usize, usize)>,
    /// 다음 행과 이어진 행의 번호(프레임 안).
    pub wrap: Vec<usize>,
    /// 첫 행의 절대 번호.
    pub top: usize,
}

/// 행 캐시의 열쇠 — 하나라도 다르면 전부 다시 만든다.
#[derive(Clone, Copy, PartialEq, Eq)]
struct CacheKey {
    cols: usize,
    lines: usize,
    screen: u64,
    gfx: u64,
}

struct RowCache {
    rows: Vec<Arc<WireRow>>,
    key: CacheKey,
    shift: u64,
}

struct Search {
    query: String,
    matcher: Matcher,
    /// 찾는 절대 행 범위(양끝 포함).
    rows: Option<(usize, usize)>,
}

/// 패널 = 파서 + 화면 상태. 읽기와 조작은 전부 [`PaneCore`] 에 있다(`Deref`).
pub struct Pane {
    parser: Parser,
    core: PaneCore,
}

impl std::ops::Deref for Pane {
    type Target = PaneCore;
    fn deref(&self) -> &PaneCore {
        &self.core
    }
}

impl std::ops::DerefMut for Pane {
    fn deref_mut(&mut self) -> &mut PaneCore {
        &mut self.core
    }
}

pub struct PaneCore {
    cols: usize,
    rows: usize,
    history_limit: usize,
    opts: PaneOptions,
    main: Screen,
    alt: Option<Screen>,
    /// 화면 객체가 바뀔 때마다 오르는 번호(행 캐시가 다른 화면의 행을 못 읽게).
    screen_serial: u64,

    child_wrote: bool,
    scroll: usize,
    last_top: usize,
    dirty: bool,
    feed_seq: u64,
    cache: Option<RowCache>,
    dropped_seen: u64,
    search: Option<Search>,
    match_abs: Option<usize>,

    modes: modes::Modes,
    kbd_main: Vec<u32>,
    kbd_alt: Vec<u32>,
    mok: u32,

    host_forwards_queries: bool,
    /// 크기를 바꾸면 제 버퍼를 다시 접는 호스트(ConPTY — 번들·시스템 둘 다 · pytmux-1075 · 정본
    /// `Pane._host_reflows`). 질의를 넘기는 호스트는 이것과 상관없이 늘 다시 접는다.
    host_reflows: bool,
    /// 진짜 접힘 표식(`wrapped`)을 한 번이라도 본 패널 — 그 호스트는 표식을 주므로 줄잇기 어림을
    /// 끈다(pytmux-1073 · 정본 `Pane._real_wrap_seen`).
    real_wrap_seen: bool,
    gfx: Option<Box<dyn PaneGfx>>,
    gfx_display_ok: bool,
    cell_px: Option<(u32, u32)>,

    replies: Vec<u8>,
    events: Vec<PaneEvent>,
    clipboard: Option<String>,
    alerts: Vec<Alert>,
    bell: bool,
}

impl Pane {
    pub fn new(cols: usize, rows: usize, opts: PaneOptions) -> Pane {
        Pane { parser: Parser::new(), core: PaneCore::new(cols, rows, opts) }
    }

    /// 바이트를 먹인다. 올려 둔 뷰포트는 보던 줄에 붙어 있게 밀려난 만큼 따라 올린다.
    pub fn feed(&mut self, data: &[u8]) {
        let c = &mut self.core;
        c.child_wrote |= !data.is_empty();
        let pinned = (c.alt.is_none() && c.scroll > 0).then(|| (c.screen_serial, c.pushed_total()));
        self.parser.feed(data, c);
        c.sync_dropped_rows();
        c.gfx_prune();
        if let Some((serial, before)) = pinned
            && c.alt.is_none()
            && c.screen_serial == serial
        {
            // 다시 칠한 줄을 도로 뺐으면 준다([`Screen::watch_repaint`]).
            let after = c.pushed_total();
            let (up, down) = (after.saturating_sub(before), before.saturating_sub(after));
            let scroll = c.scroll.saturating_add(up as usize).saturating_sub(down as usize);
            c.scroll = scroll.min(c.main.history_len());
        }
        c.dirty = true;
        c.feed_seq += 1;
    }

    /// 새 셸 — 화면·모드·검색을 처음으로 되돌린다. 옵션은 그대로다.
    pub fn reinit(&mut self, cols: usize, rows: usize) {
        let old = &mut self.core;
        let mut core = PaneCore::new(cols, rows, old.opts.clone());
        core.gfx = old.gfx.take();
        if let Some(g) = &mut core.gfx {
            g.reset();
        }
        core.gfx_display_ok = old.gfx_display_ok;
        core.cell_px = old.cell_px;
        core.screen_serial = old.screen_serial + 1;
        core.feed_seq = old.feed_seq;
        self.core = core;
        self.parser = Parser::new();
    }
}

impl PaneCore {
    fn new(cols: usize, rows: usize, opts: PaneOptions) -> PaneCore {
        let (cols, rows) = (cols.max(1), rows.max(1));
        let history_limit = clamp_history_limit(opts.history_limit);
        let mut main = Screen::with_history(cols, rows, history_limit);
        main.set_clock(opts.clock.clone());
        main.set_ambiguous_wide(opts.ambiguous_wide);
        PaneCore {
            cols,
            rows,
            history_limit,
            opts,
            main,
            alt: None,
            screen_serial: 0,
            child_wrote: false,
            scroll: 0,
            last_top: 0,
            dirty: true,
            feed_seq: 0,
            cache: None,
            dropped_seen: 0,
            search: None,
            match_abs: None,
            modes: modes::Modes::default(),
            kbd_main: Vec::new(),
            kbd_alt: Vec::new(),
            mok: 0,
            host_forwards_queries: false,
            host_reflows: false,
            real_wrap_seen: false,
            gfx: None,
            gfx_display_ok: false,
            cell_px: None,
            replies: Vec::new(),
            events: Vec::new(),
            clipboard: None,
            alerts: Vec::new(),
            bell: false,
        }
    }

    // ── 읽기 ────────────────────────────────────────────────────────────────

    pub fn cols(&self) -> usize {
        self.cols
    }

    pub fn rows(&self) -> usize {
        self.rows
    }

    /// 지금 보이는 화면.
    pub fn screen(&self) -> &Screen {
        self.alt.as_ref().unwrap_or(&self.main)
    }

    fn screen_mut(&mut self) -> &mut Screen {
        self.alt.as_mut().unwrap_or(&mut self.main)
    }

    pub fn main_screen(&self) -> &Screen {
        &self.main
    }

    pub fn alt_active(&self) -> bool {
        self.alt.is_some()
    }

    pub fn history_limit(&self) -> usize {
        self.history_limit
    }

    pub fn history_len(&self) -> usize {
        self.screen().history_len()
    }

    /// 이 패널의 단조 시계(동기화 출력의 시한을 재는 자).
    pub fn now(&self) -> f64 {
        self.opts.clock.now()
    }

    /// 라이브에서 위로 올라간 행 수.
    pub fn scroll(&self) -> usize {
        self.scroll
    }

    /// 마지막 렌더의 첫 행의 절대 번호.
    pub fn last_top(&self) -> usize {
        self.last_top
    }

    pub fn is_dirty(&self) -> bool {
        self.dirty
    }

    pub fn set_dirty(&mut self, on: bool) {
        self.dirty = on;
    }

    /// `feed` 마다 오른다 — 화면 글을 읽는 쪽이 «안 바뀌었다»를 싸게 안다.
    pub fn feed_seq(&self) -> u64 {
        self.feed_seq
    }

    pub fn child_wrote(&self) -> bool {
        self.child_wrote
    }

    pub fn take_replies(&mut self) -> Vec<u8> {
        std::mem::take(&mut self.replies)
    }

    pub fn take_events(&mut self) -> Vec<PaneEvent> {
        std::mem::take(&mut self.events)
    }

    /// 앱이 OSC 52 로 쓴 base64 본문. 걷으면 비워진다.
    pub fn take_clipboard(&mut self) -> Option<String> {
        self.clipboard.take()
    }

    pub fn take_alerts(&mut self) -> Vec<Alert> {
        std::mem::take(&mut self.alerts)
    }

    /// 마지막으로 걷은 뒤 BEL 이 울렸나.
    pub fn take_bell(&mut self) -> bool {
        std::mem::take(&mut self.bell)
    }

    /// 이 패널의 호스트가 자식의 DA1·DSR·CPR 을 스스로 답하지 않고 넘기나(번들 OpenConsole).
    pub fn set_host_forwards_queries(&mut self, on: bool) {
        self.host_forwards_queries = on;
    }

    /// 이 패널의 호스트가 크기를 바꾸면 제 버퍼를 다시 접나(ConPTY · pytmux-1075).
    pub fn set_host_reflows(&mut self, on: bool) {
        self.host_reflows = on;
    }

    pub fn set_ambiguous_wide(&mut self, on: bool) {
        self.opts.ambiguous_wide = on;
        self.main.set_ambiguous_wide(on);
        if let Some(alt) = &mut self.alt {
            alt.set_ambiguous_wide(on);
        }
    }

    /// 사람이 부른 스크롤백 비우기.
    pub fn clear_history(&mut self) {
        self.main.clear_history();
        self.on_history_cleared();
    }

    /// [`Screen::watch_repaint`].
    pub fn watch_repaint(&mut self, secs: f64) {
        self.main.watch_repaint(secs);
    }

    /// [`Screen::expect_host_cursor`]. 적어 둔 화면을 살아 있는 셸에 이어 붙였을 때 부른다.
    pub fn expect_host_cursor(&mut self) {
        self.main.expect_host_cursor();
    }

    // ── 크기·화면 전환 ──────────────────────────────────────────────────────

    pub fn resize(&mut self, cols: usize, rows: usize) {
        self.resize_notify(cols, rows, |_, _| {});
    }

    /// 크기를 바꾸고 `notify(cols, rows)` 로 PTY 에 알린다. 폭을 줄일 때는 **먼저** 알린다 — 앱의
    /// 좁은 폭 다시 그리기가 화면이 좁아지기 전에 시작되게.
    pub fn resize_notify(&mut self, cols: usize, rows: usize, notify: impl FnOnce(usize, usize)) {
        let (cols, rows) = (cols.max(1), rows.max(1));
        if cols == self.cols && rows == self.rows {
            return;
        }
        let shrink = cols < self.cols;
        self.cols = cols;
        self.rows = rows;
        let mut notify = Some(notify);
        if shrink && let Some(f) = notify.take() {
            f(cols, rows);
        }
        // 자식이 아직 아무것도 안 보냈으면 줄바꿈 가드를 안 건다 — 첫 배너가 잘리면 안 돌아온다.
        // 다시 칠하지 않는 호스트는 제 버퍼에서 줄바꿈에 기대어 다시 그리므로 가드를 안 건다(정본
        // `Pane.resize` · pytmux-1069).
        // 시스템 conhost 도 제 버퍼를 다시 접고, 보이는 행을 논리 줄 전체로 다시 칠해 접기를 우리
        // autowrap 에 맡긴다 — 가드가 그 넘침을 잘랐다(pytmux-1075).
        let reflow = self.host_forwards_queries || self.host_reflows;
        let guard = self.child_wrote && !reflow;
        if reflow {
            // 이 호스트는 다시 칠하지 않고 제 버퍼를 다시 접는다 — 우리도 같게 접는다(pytmux-1069).
            // ⛔ 크기를 바꾼 뒤의 첫 CUP 에 줄을 맞추지 않는다: 실 1.24 가 줄인 직후 보내는 첫 CUP 은
            // 커서 줄이 아니라 쿡드 리드 줄의 **시작**(`CSI 16;15H` · 커서는 17행)이라 맞는 화면을 한
            // 줄 밀어 올렸다. 다시 접은 줄이 이미 호스트의 자리다. 그 맞춤은 이어 붙이기(`adopt`)만 쓴다.
            self.main.reflow(rows, cols); // 높이도 호스트처럼(pytmux-1071)
        }
        self.main.resize(rows, cols, guard);
        self.settle_main();
        self.sync_dropped_rows();
        if let Some(alt) = &mut self.alt {
            alt.resize(rows, cols, guard);
        }
        self.settle();
        if let Some(f) = notify {
            f(cols, rows);
        }
        self.dirty = true;
    }

    fn enter_alt(&mut self) {
        if self.alt.is_some() {
            return;
        }
        let mut alt = Screen::new(self.cols, self.rows);
        alt.set_clock(self.opts.clock.clone());
        alt.set_ambiguous_wide(self.opts.ambiguous_wide);
        self.alt = Some(alt);
        self.switched();
    }

    fn leave_alt(&mut self) {
        if self.alt.take().is_some() {
            self.switched();
        }
    }

    fn switched(&mut self) {
        self.screen_serial += 1;
        self.kbd_alt.clear();
        if let Some(g) = &mut self.gfx {
            g.drop_alt();
        }
        self.scroll = 0;
        self.match_abs = None;
    }

    // ── 스크롤 ──────────────────────────────────────────────────────────────

    pub fn scroll_by(&mut self, delta: i64) {
        let at = (self.scroll as i64).saturating_add(delta);
        self.set_scroll(at.max(0) as usize);
    }

    pub fn scroll_to_top(&mut self) {
        self.set_scroll(usize::MAX);
    }

    pub fn scroll_to_live(&mut self) {
        self.set_scroll(0);
    }

    /// 위로 올라간 행 수를 정한다(스크롤백 길이로 자른다).
    pub fn set_scroll(&mut self, rows: usize) {
        self.scroll = rows.min(self.history_len());
        self.dirty = true;
    }

    fn pushed_total(&self) -> u64 {
        self.main.history().map_or(0, |h| h.len() as u64 + h.dropped())
    }

    /// 스크롤백이 버린 행 수를 모아 알리고 제 절대 좌표도 당긴다.
    fn sync_dropped_rows(&mut self) {
        let dropped = self.main.history().map_or(0, |h| h.dropped());
        let n = (dropped - self.dropped_seen) as usize;
        if n > 0 {
            self.dropped_seen = dropped;
            self.match_abs = self.match_abs.and_then(|m| m.checked_sub(n));
            self.events.push(PaneEvent::ScrollbackDropped { n });
        }
    }

    fn on_history_cleared(&mut self) {
        self.scroll = 0;
        self.match_abs = None;
        self.dirty = true;
        self.sync_dropped_rows();
        self.events.push(PaneEvent::Erased { history: true });
    }

    // ── 렌더 ────────────────────────────────────────────────────────────────

    /// 보이는 창의 첫 행의 절대 번호.
    pub fn viewport_start(&self) -> usize {
        self.history_len().saturating_sub(self.scroll)
    }

    /// 다음 행과 이어진 행인가 — 표시가 있고 끝 칸이 아직 차 있을 때만(지워진 줄의 낡은 표시를
    /// 거른다).
    fn is_wrapped(row: &RowRef<'_>, cols: usize) -> bool {
        row.wrapped() && !row.cell(cols - 1).0.is_blank()
    }

    /// 절대 행 `abs` 가 다음 행과 이어졌나.
    pub fn row_wrapped(&self, abs: usize) -> bool {
        let s = self.screen();
        s.abs_row(abs).is_some_and(|r| Self::is_wrapped(&r, s.columns()))
    }

    /// 다음 행과 이어진 행들(창 상대). 진짜 표식이 먼저고, 줄잇기 어림(Windows)은 그 패널이 진짜
    /// 표식을 **한 번도** 못 받았을 때만 더한다(pytmux-1073 · 2026-12-25 alienware 실측: 번들
    /// OpenConsole·시스템 conhost 둘 다 표식을 주고, 그때 어림이 더하는 것은 «폭을 꽉 채운 하드 줄 +
    /// 다음 줄» 의 틀린 잇기뿐이었다. 표식을 안 주는 옛 conhost 에서는 어림이 그대로 남는다).
    fn wrap_rows(&mut self, start: usize) -> Vec<usize> {
        let s = self.screen();
        let (cols, lines) = (s.columns(), s.lines());
        let mut out: Vec<usize> = (0..lines)
            .map_while(|y| s.abs_row(start + y).map(|r| (y, r)))
            .filter(|(_, r)| Self::is_wrapped(r, cols))
            .map(|(y, _)| y)
            .collect();
        if !out.is_empty() {
            self.real_wrap_seen = true;
        }
        if !self.opts.prewrap_heuristic || self.real_wrap_seen {
            return out;
        }
        let s = self.screen();
        // 공백·상자 글자가 아니면 «글이 이어진다»고 어림할 수 있다.
        let glyph = |t: crate::screen::CellText<'_>| {
            !t.is_blank() && t.first().is_some_and(|c| !('\u{2500}'..'\u{25a0}').contains(&c))
        };
        for y in 0..lines.saturating_sub(1) {
            let Some(row) = s.abs_row(start + y) else { break };
            let mut last = row.cell(cols - 1).0;
            if last == crate::screen::CellText::Stub && cols > 1 {
                last = row.cell(cols - 2).0;
            }
            if glyph(last)
                && let Some(next) = s.abs_row(start + y + 1)
                && glyph(next.cell(0).0)
            {
                out.push(y);
            }
        }
        out
    }

    fn serialize(&self, row: RowRef<'_>, cols: usize) -> WireRow {
        let blanks = self
            .gfx
            .as_ref()
            .and_then(|g| g.placeholder_blanks(self.alt_active(), row, cols))
            .unwrap_or_default();
        serialize_row(row, cols, &blanks)
    }

    /// 검색 표시까지 입힌 절대 행 하나(접힌 블록 보기가 창 밖의 행을 읽을 때도 쓴다).
    pub fn serialize_abs_row(&self, abs: usize) -> Option<WireRow> {
        let s = self.screen();
        let mut out = self.serialize(s.abs_row(abs)?, s.columns());
        if let Some(hit) = self.match_abs {
            if hit == abs {
                out = out.reversed();
            }
            if let Some(q) = &self.search
                && q.rows.is_none_or(|(lo, hi)| (lo..=hi).contains(&abs))
            {
                out = out.highlighted(&q.matcher);
            }
        }
        Some(out)
    }

    /// 보이는 창을 직렬화한다. 라이브 뷰면 바뀐 행만 다시 만들고 나머지는 앞 프레임의 행을 나눠
    /// 쥔다.
    pub fn render(&mut self, with_cursor: bool) -> Frame {
        let start = self.viewport_start();
        self.last_top = start;
        let wrap = self.wrap_rows(start);
        let s = self.screen();
        let (cols, lines) = (s.columns(), s.lines());
        let cur = s.cursor();
        let cursor = (with_cursor && self.scroll == 0 && !cur.hidden).then_some((cur.x, cur.y));
        let live = self.scroll == 0 && self.match_abs.is_none();
        let key = CacheKey {
            cols,
            lines,
            screen: self.screen_serial,
            gfx: self.gfx.as_ref().map_or(0, |g| g.placeholder_sig(self.alt_active())),
        };
        let shift = s.dirty_shift();
        let cache = self.cache.take().filter(|c| live && c.key == key);
        let rows: Vec<Arc<WireRow>> = match cache {
            Some(cache) => {
                let moved = usize::try_from(shift.wrapping_sub(cache.shift)).unwrap_or(usize::MAX);
                (0..lines)
                    .map(|y| {
                        // 화면이 k 줄 밀렸으면 안 바뀐 행 y 는 앞 프레임의 y+k 행이다.
                        let kept = y.checked_add(moved).and_then(|i| cache.rows.get(i));
                        match kept {
                            Some(row) if !self.screen().is_dirty(y) => row.clone(),
                            _ => self.serialize_visible(start + y),
                        }
                    })
                    .collect()
            }
            None => (0..lines).map(|y| self.serialize_visible(start + y)).collect(),
        };
        self.cache = live.then(|| RowCache { rows: rows.clone(), key, shift });
        self.screen_mut().clear_dirty();
        Frame { rows, cursor, wrap, top: start }
    }

    fn serialize_visible(&self, abs: usize) -> Arc<WireRow> {
        Arc::new(self.serialize_abs_row(abs).unwrap_or_default())
    }

    /// 라이브 화면의 왼쪽 위를 작은 창으로 읽는다(최대 160열 × 48행). 상태를 안 바꾼다.
    pub fn preview_rows(&self, width: usize, height: usize) -> Vec<WireRow> {
        let s = self.screen();
        let cols = width.min(s.columns()).min(160);
        let lines = height.min(s.lines()).min(48);
        (0..lines)
            .filter_map(|y| s.row(y))
            .map(|row| {
                // 오른쪽 끝에서 넓은 글자가 잘리면 앞칸도 뺀다.
                let cut = cols > 0
                    && cols < s.columns()
                    && row.cell(cols).0 == crate::screen::CellText::Stub;
                self.serialize(row, if cut { cols - 1 } else { cols })
            })
            .collect()
    }

    /// 절대 행 범위의 글(양끝 포함 · 뒤집혀 와도 된다). 이어진 줄은 개행 없이 붙인다.
    pub fn extract_range(&self, y0: i64, x0: i64, y1: i64, x1: i64) -> String {
        let s = self.screen();
        let cols = s.columns();
        let total = s.history_len() + s.lines();
        let ((y0, x0), (y1, x1)) =
            if (y0, x0) > (y1, x1) { ((y1, x1), (y0, x0)) } else { ((y0, x0), (y1, x1)) };
        let row_of = |y: i64| y.clamp(0, total as i64 - 1) as usize;
        let col_of = |x: i64| x.clamp(0, cols as i64 - 1) as usize;
        let (y0, y1) = (row_of(y0), row_of(y1));
        let mut out = String::new();
        for y in y0..=y1 {
            let Some(row) = s.abs_row(y) else { break };
            let sx = if y == y0 { col_of(x0) } else { 0 };
            let ex = if y == y1 { col_of(x1) } else { cols - 1 };
            let text = row.text(sx, ex);
            if y < y1 && Self::is_wrapped(&row, cols) {
                out.push_str(&text);
            } else {
                out.push_str(text.trim_end());
                if y < y1 {
                    out.push('\n');
                }
            }
        }
        out
    }

    /// 절대 행의 글(뒤 공백 뺀 것).
    pub fn row_text(&self, abs: usize) -> Option<String> {
        let s = self.screen();
        let mut t = s.abs_row(abs)?.text(0, s.columns() - 1);
        t.truncate(t.trim_end().len());
        Some(t)
    }

    // ── 검색 ────────────────────────────────────────────────────────────────

    pub fn search_query(&self) -> &str {
        self.search.as_ref().map_or("", |s| &s.query)
    }

    /// 지금 맞은 행의 절대 번호.
    pub fn match_row(&self) -> Option<usize> {
        self.match_abs
    }

    /// 검색 위치를 잊는다(라이브로 돌아갈 때). 검색어는 남아 다음 `n`/`N` 이 이어 쓴다.
    pub fn clear_match(&mut self) {
        self.match_abs = None;
        self.dirty = true;
    }

    /// 찾아서 그 행을 화면 가운데로 옮긴다. `query` 가 비면 앞 검색을 잇는다(그때 `rows` 는 안
    /// 본다). 찾았으면 참. 잘못된 식이면 앞 검색을 그대로 둔다.
    pub fn search(
        &mut self,
        query: &str,
        up: bool,
        rows: Option<(usize, usize)>,
    ) -> Result<bool, SearchError> {
        if !query.is_empty() {
            let matcher = Matcher::new(query)?;
            self.search = Some(Search { query: query.to_owned(), matcher, rows });
            self.match_abs = None;
        }
        let Some(q) = &self.search else { return Ok(false) };
        let s = self.screen();
        let (hist, lines) = (s.history_len(), s.lines());
        let total = (hist + lines) as i64;
        let (mut lo, mut hi) = (0, total - 1);
        if let Some((a, b)) = q.rows {
            lo = lo.max(i64::try_from(a).unwrap_or(i64::MAX));
            hi = hi.min(i64::try_from(b).unwrap_or(i64::MAX));
        }
        let cur = match (self.match_abs, q.rows) {
            (Some(m), _) => m as i64,
            // 범위의 양끝도 찾도록 그 바로 바깥에서 시작한다.
            (None, Some(_)) => if up { hi + 1 } else { lo - 1 },
            (None, None) => total - self.scroll as i64 - 1,
        };
        let hit = |&i: &i64| {
            self.row_text(i as usize).is_some_and(|t| q.matcher.is_match(&t))
        };
        let found = if up {
            (lo..=hi.min(cur - 1)).rev().find(hit)
        } else {
            (lo.max(cur + 1)..=hi).find(hit)
        };
        let Some(found) = found.map(|i| i as usize) else { return Ok(false) };
        self.match_abs = Some(found);
        self.set_scroll(hist.saturating_sub(found.saturating_sub(lines / 2)));
        Ok(true)
    }
}
