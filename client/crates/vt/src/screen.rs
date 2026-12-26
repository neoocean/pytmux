//! 화면 모델(격자·SGR·여백·resize). 정본 `nativescreen.py`.
//!
//! 공개 메서드 이름은 정본의 핸들러 이름과 같다. 인자는 파서가 넘기는 꼴 그대로다: 생략한
//! 매개변수는 0 이고, 뜻이 갈리는 `set_margins` 의 아래쪽만 `Option` 이다.
//!
//! 정본과 다른 점은 표현뿐이다. 행은 8바이트 셀의 연속 배열이고(정본은 희소 dict), 스타일은
//! 번호로 인터닝하며, 훅 콜백 대신 [`ScreenEvent`] 를 쌓아 부른 쪽이 메서드마다 걷는다.

pub mod attrs;
pub(crate) mod cell;
mod charset;
mod clock;
mod draw;
mod edit;

use std::collections::{BTreeSet, VecDeque};
use std::sync::Arc;

use attrs::{BLINK, BOLD, Color, DIM, ITALIC, REVERSE, STRIKE, Style, StyleTable, UNDER};
use cell::{Cell, ClusterTable, Row, SPACE};
use charset::Charset;

pub use cell::CellText;
pub use clock::{Clock, ManualClock};

use crate::scrollback::{PackedCells, PackedRow, Scrollback};

/// 폭을 줄인 직후 자동 줄바꿈을 끄는 시간(초). 옛 폭으로 그린 출력이 연쇄로 접히는 대신 잘린다.
pub const WRAP_GUARD_SEC: f64 = 0.4;

use crate::parser::UL_KIND_BASE;

/// DECSC 스택의 상한. 정본에는 상한이 없다 — `ESC 7` 만 쏟는 출력이 메모리를 끝없이 먹는다.
/// 의도한 차이: 넘으면 가장 옛 것을 버린다.
const SAVEPOINTS_MAX: usize = 4096;

/// 스타일·군집 표를 다시 매기는 첫 문턱.
const TABLE_SOFT_MAX: usize = 4096;

/// 사적 모드는 정본처럼 5비트 밀어 둔다(그래서 `CSI 160 h` 도 DECSCNM 이다).
const LNM: u32 = 20;
const IRM: u32 = 4;
const DECCOLM: u32 = 3 << 5;
const DECSCNM: u32 = 5 << 5;
const DECOM: u32 = 6 << 5;
const DECAWM: u32 = 7 << 5;
const DECTCEM: u32 = 25 << 5;
const DECSDM: u32 = 80 << 5;

/// 화면이 패널에 알리는 일. 정본의 훅(`on_erase_display` 등)이 불리던 자리와 순서 그대로다.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum ScreenEvent {
    /// ED 2/3, 그리고 홈에서의 ED 0. `history_len` 은 지우기 **전** 스크롤백 길이다.
    EraseDisplay { how: u32, history_len: usize },
    /// 앱이 스크롤백을 비웠다(ED 3 · RIS).
    HistoryCleared,
    /// 역스크롤(RI·SD·IL). `scrolled` 는 그때의 카운터.
    ScrollDown { top: usize, bottom: usize, n: usize, scrolled: u64 },
    /// 카운터를 안 올리는 영역 안 위로 밀기(DL).
    ScrollUpRegion { top: usize, bottom: usize, n: usize, scrolled: u64 },
    /// 화면 전체가 아닌 영역의 위로 한 줄(LF·SU). 카운터는 이미 올랐다.
    RegionScrollUp { top: usize, bottom: usize, scrolled: u64 },
    /// 글·지우기가 덮은 사각형 — 절대 줄 `[r0, r1)` × 열 `[c0, c1)`.
    Overwrite { r0: u64, r1: u64, c0: usize, c1: usize },
    /// 단말 질의의 답. 보낼지는 패널이 정한다.
    Reply(Reply),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Reply {
    /// DA1.
    DeviceAttributes,
    /// DSR 5.
    StatusOk,
    /// DSR 6 — 1부터 센 행·열. 줄바꿈 대기 중이면 열이 폭 + 1 이다.
    CursorPosition { row: i64, column: usize },
}

#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub struct Cursor {
    /// `columns` 와 같으면 «다음 글자에서 줄바꿈» 대기 상태다.
    pub x: usize,
    pub y: usize,
    pub hidden: bool,
}

struct Savepoint {
    cursor: Cursor,
    pen: Style,
    g0: Charset,
    g1: Charset,
    charset: u8,
    origin: bool,
    wrap: bool,
}

/// [`Screen::watch_repaint`] 의 상태.
struct RepaintWatch {
    until: f64,
    /// 홈으로 온 뒤 맨 윗줄을 아직 안 떠났다. 값은 홈으로 왔을 때의 그 줄이다.
    top: Option<String>,
    /// 홈부터 커서 이동 없이 칠하고 있다.
    painting: bool,
    /// 스크롤백의 마지막 줄은 칠하던 것이 넘쳐 밀려난 줄이다.
    overflowed: bool,
    /// 이번에 칠하다 딱 한 번 넘쳤을 때의 맨 윗줄. 다음 커서 이동까지만 쥔다
    /// ([`Screen::undo_taller_repaint`]).
    lost: Option<Row>,
}

pub struct Screen {
    columns: usize,
    lines: usize,
    rows: Vec<Row>,
    pub(crate) styles: StyleTable,
    pub(crate) clusters: ClusterTable,
    style_limit: usize,
    cluster_limit: usize,

    cursor: Cursor,
    pen: Style,
    /// 펜의 스타일 번호(펜이 바뀌면 비운다).
    pen_id: Option<u32>,
    erase_id: Option<u32>,
    savepoints: VecDeque<Savepoint>,

    margins: Option<(usize, usize)>,
    lnm: bool,
    irm: bool,
    decom: bool,
    decawm: bool,
    decscnm: bool,
    decsdm: bool,
    saved_columns: Option<usize>,
    tabstops: BTreeSet<usize>,
    charset: u8,
    g0: Charset,
    g1: Charset,
    title: String,
    icon_name: String,

    dirty: Vec<bool>,
    dirty_count: usize,
    dirty_shift: u64,
    scrolled: u64,

    drawing: bool,
    wrap_guard_until: f64,
    clock: Clock,
    ambiguous_wide: bool,

    /// 본 화면만 있다.
    history: Option<Scrollback>,
    /// 정본의 `history.bottom` 이 비었나만 센다(내용은 아무도 안 읽는다).
    history_below: bool,
    repaint: Option<RepaintWatch>,
    /// 다음 CUP 은 호스트의 커서 줄이다([`Screen::expect_host_cursor`]).
    host_cursor: bool,

    events: Vec<ScreenEvent>,
    /// 그림 엔진이 있을 때만 영역 스크롤을 알린다.
    pub(crate) watch_scroll: bool,
    /// sixel 배치가 있을 때만 덮어쓰기를 알린다(그리기가 뜨거운 길이다).
    pub(crate) watch_overwrite: bool,
}

/// 화면 행이든 스크롤백 행이든 같은 꼴로 읽는 손잡이.
#[derive(Clone, Copy)]
pub enum RowRef<'a> {
    Live(LiveRow<'a>),
    Packed(&'a PackedRow),
}

#[derive(Clone, Copy)]
pub struct LiveRow<'a> {
    pub(crate) row: &'a Row,
    pub(crate) screen: &'a Screen,
}

pub enum RowCells<'a> {
    Live { row: LiveRow<'a>, x: usize },
    Packed(PackedCells<'a>),
}

impl<'a> Iterator for RowCells<'a> {
    type Item = (CellText<'a>, Style);

    #[inline]
    fn next(&mut self) -> Option<Self::Item> {
        match self {
            RowCells::Live { row, x } => {
                let c = *row.row.cells.get(*x)?;
                *x += 1;
                Some((row.screen.clusters.text(c.ch), row.screen.style_of(c)))
            }
            RowCells::Packed(p) => p.next(),
        }
    }
}

impl<'a> RowRef<'a> {
    pub fn wrapped(&self) -> bool {
        match self {
            RowRef::Live(r) => r.row.wrapped,
            RowRef::Packed(p) => p.wrapped(),
        }
    }

    /// 있는 칸까지만 낸다. 그 뒤는 [`default_style`](Self::default_style) 의 빈칸이다.
    pub fn cells(&self) -> RowCells<'a> {
        match *self {
            RowRef::Live(row) => RowCells::Live { row, x: 0 },
            RowRef::Packed(p) => RowCells::Packed(p.cells()),
        }
    }

    pub fn default_style(&self) -> Style {
        match self {
            RowRef::Live(r) => r.screen.default_style(),
            RowRef::Packed(p) => p.default_style(),
        }
    }

    /// 스타일의 링크 번호 → 주소.
    pub fn link(&self, s: &Style) -> Option<&'a Arc<str>> {
        let links = match *self {
            RowRef::Live(r) => &r.screen.styles.links[..],
            RowRef::Packed(p) => p.links(),
        };
        links.get((s.link as usize).checked_sub(1)?)
    }

    pub fn cell(&self, x: usize) -> (CellText<'a>, Style) {
        let got = match *self {
            RowRef::Live(row) => RowCells::Live { row, x }.next(),
            RowRef::Packed(p) => p.cells().nth(x),
        };
        got.unwrap_or((CellText::Char(' '), self.default_style()))
    }

    /// 한 번이라도 쓰인 칸인가(ED 는 쓰인 칸만 칠한다). 스크롤백 행은 가운데 빈 데도 쓰인 칸이다.
    pub fn is_written(&self, x: usize) -> bool {
        match self {
            RowRef::Live(r) => !r.row.get(x).is_empty(),
            RowRef::Packed(p) => x < p.len(),
        }
    }

    /// 쓰인 칸 수(정본의 `len(row)`).
    pub fn written(&self) -> usize {
        match self {
            RowRef::Live(r) => {
                r.row.cells.iter().rposition(|c| !c.is_empty()).map_or(0, |x| x + 1)
            }
            RowRef::Packed(p) => p.len(),
        }
    }

    /// 칸 `[sx..=ex]` 의 글 — 넓은 글자의 뒤칸은 건너뛴다(정본 `line_text`).
    pub fn text(&self, sx: usize, ex: usize) -> String {
        let mut out = String::new();
        if ex < sx {
            return out;
        }
        if let RowRef::Packed(p) = self
            && sx == 0
            && let Some((s, pad)) = p.plain_text()
        {
            if s.len() == p.len() - pad {
                out.push_str(&s[..s.len().min(ex + 1)]); // 전부 아스키다 — 바이트 = 칸
            } else {
                out.extend(s.chars().take(ex + 1));
            }
            let have = (p.len() - pad).min(ex + 1);
            out.extend(std::iter::repeat_n(' ', ex + 1 - have));
            return out;
        }
        let mut x = 0;
        for (t, _) in self.cells() {
            if x > ex {
                return out;
            }
            if x >= sx {
                t.push_to(&mut out);
            }
            x += 1;
        }
        out.extend(std::iter::repeat_n(' ', (ex + 1).saturating_sub(x.max(sx))));
        out
    }
}

impl Screen {
    /// 대체 화면(스크롤백 없음).
    pub fn new(columns: usize, lines: usize) -> Screen {
        Screen::build(columns, lines, None)
    }

    /// 본 화면. `history` = 스크롤백 행 상한.
    pub fn with_history(columns: usize, lines: usize, history: usize) -> Screen {
        Screen::build(columns, lines, Some(Scrollback::new(history)))
    }

    fn build(columns: usize, lines: usize, history: Option<Scrollback>) -> Screen {
        let (columns, lines) = (columns.max(1), lines.max(1));
        let mut s = Screen {
            columns,
            lines,
            rows: (0..lines).map(|_| Row::new(columns)).collect(),
            styles: StyleTable::new(),
            clusters: ClusterTable::default(),
            style_limit: TABLE_SOFT_MAX,
            cluster_limit: TABLE_SOFT_MAX,
            cursor: Cursor::default(),
            pen: Style::default(),
            pen_id: None,
            erase_id: None,
            savepoints: VecDeque::new(),
            margins: None,
            lnm: false,
            irm: false,
            decom: false,
            decawm: true,
            decscnm: false,
            decsdm: false,
            saved_columns: None,
            tabstops: BTreeSet::new(),
            charset: 0,
            g0: Charset::Latin1,
            g1: Charset::Vt100,
            title: String::new(),
            icon_name: String::new(),
            dirty: vec![true; lines],
            dirty_count: lines,
            dirty_shift: 0,
            scrolled: 0,
            drawing: false,
            wrap_guard_until: 0.0,
            clock: Clock::default(),
            ambiguous_wide: false,
            history,
            history_below: false,
            repaint: None,
            host_cursor: false,
            events: Vec::new(),
            watch_scroll: false,
            watch_overwrite: false,
        };
        s.reset_tabstops();
        s
    }

    // ── 읽기 ────────────────────────────────────────────────────────────────

    pub fn columns(&self) -> usize {
        self.columns
    }

    pub fn lines(&self) -> usize {
        self.lines
    }

    pub fn cursor(&self) -> Cursor {
        self.cursor
    }

    pub fn title(&self) -> &str {
        &self.title
    }

    pub fn icon_name(&self) -> &str {
        &self.icon_name
    }

    /// 위로 스크롤한 줄 수(단조 증가). 그림 배치의 앵커다.
    pub fn scrolled(&self) -> u64 {
        self.scrolled
    }

    pub fn history(&self) -> Option<&Scrollback> {
        self.history.as_ref()
    }

    pub fn history_len(&self) -> usize {
        self.history.as_ref().map_or(0, Scrollback::len)
    }

    /// 사람이 부른 스크롤백 비우기(`clear-history`). 앱의 ED 3 과 달리 사건을 안 낸다.
    pub fn clear_history(&mut self) {
        if let Some(h) = &mut self.history {
            h.clear();
        }
        self.history_below = false;
    }

    /// 앞으로 `secs` 초 동안 다시 칠하기를 지켜본다. Windows 에서 ConPTY 를 한 줄 늘렸다 되돌리면
    /// 시스템 conhost 나 앱이 화면을 홈부터 다시 칠한다. 그러면 스크롤백에 이미 든 줄이 화면에 또
    /// 나온다. 그 사본만 뺀다.
    ///
    /// 의도한 차이: 정본(`history_skip`)은 그동안 처음 밀려나는 한 줄을 그냥 버린다. 다시 칠하지
    /// 않으면(번들 OpenConsole) 진짜 출력 한 줄을 잃는다.
    pub fn watch_repaint(&mut self, secs: f64) {
        let until = self.clock.now() + secs;
        match &mut self.repaint {
            Some(w) => w.until = until,
            None => {
                self.repaint =
                    Some(RepaintWatch { until, top: None, painting: false, overflowed: false, lost: None });
            }
        }
    }

    /// 호스트의 화면과 줄이 어긋났을 수 있다 — 적어 둔 화면을 살아 있는 셸에 이어 붙였을 때(앞
    /// 서버가 크기를 바꾼 뒤 셸이 아무것도 안 썼을 수 있다). 호스트가 다음 CUP 으로 커서 줄을 말할 때
    /// 맞춘다([`Screen::sync_host_cursor`]). 크기 바꾸기는 이것을 안 쓴다 — 호스트처럼 다시 접는다
    /// ([`Screen::reflow`] · pytmux-1069).
    ///
    /// 의도한 차이: 정본은 맞추지 않는다. 시스템 conhost 는 홈부터 다시 칠해서 필요 없다.
    pub fn expect_host_cursor(&mut self) {
        self.host_cursor = true;
    }

    pub fn row(&self, y: usize) -> Option<RowRef<'_>> {
        self.rows.get(y).map(|row| RowRef::Live(LiveRow { row, screen: self }))
    }

    /// 절대 행(0 = 스크롤백 맨 위).
    pub fn abs_row(&self, i: usize) -> Option<RowRef<'_>> {
        let hist = self.history_len();
        if i < hist {
            self.history.as_ref()?.get(i).map(RowRef::Packed)
        } else {
            self.row(i - hist)
        }
    }

    pub fn is_dirty(&self, y: usize) -> bool {
        self.dirty.get(y).copied().unwrap_or(false)
    }

    /// 화면 전체 스크롤을 «전부 다시»가 아니라 «표시를 한 줄 민다»로 적은 누적 횟수. 행 캐시가
    /// 직전 값과의 차이만큼 캐시를 밀어 읽는다 — 둘이 짝이라 한쪽만 고치면 낡은 행이 나간다.
    pub fn dirty_shift(&self) -> u64 {
        self.dirty_shift
    }

    pub fn clear_dirty(&mut self) {
        self.dirty.fill(false);
        self.dirty_count = 0;
    }

    pub fn origin_mode(&self) -> bool {
        self.decom
    }

    pub fn insert_mode(&self) -> bool {
        self.irm
    }

    pub fn newline_mode(&self) -> bool {
        self.lnm
    }

    /// DECSCNM — 화면 전체 반전.
    pub fn screen_reversed(&self) -> bool {
        self.decscnm
    }

    /// 스크롤 영역(양끝 포함). 안 정했으면 `None`.
    pub fn margins(&self) -> Option<(usize, usize)> {
        self.margins
    }

    pub fn tabstops(&self) -> impl Iterator<Item = usize> {
        self.tabstops.iter().copied()
    }

    pub fn autowrap(&self) -> bool {
        self.decawm
    }

    /// DECSDM(`?80`) — 켜지면 sixel 이 화면 왼쪽 위에 놓이고 스크롤하지 않는다.
    pub fn sixel_display_mode(&self) -> bool {
        self.decsdm
    }

    pub fn pen(&self) -> Style {
        self.pen
    }

    pub fn set_clock(&mut self, clock: Clock) {
        self.clock = clock;
        self.wrap_guard_until = 0.0;
        self.repaint = None;
    }

    /// 모호폭(EAW = A) 글자를 두 칸으로 셀지. 정본은 프로세스 전역이고 여기서는 화면마다 받는다.
    pub fn set_ambiguous_wide(&mut self, on: bool) {
        self.ambiguous_wide = on;
    }

    pub(crate) fn has_events(&self) -> bool {
        !self.events.is_empty()
    }

    /// 쌓인 사건을 걷는다. 메서드 하나를 부른 뒤마다 걷어야 정본의 훅과 순서가 같다.
    pub fn take_events(&mut self) -> Vec<ScreenEvent> {
        std::mem::take(&mut self.events)
    }

    // ── 스타일·표 ───────────────────────────────────────────────────────────

    #[inline]
    pub(crate) fn style_of(&self, c: Cell) -> Style {
        if c.is_empty() { self.default_style() } else { self.styles.get(c.st) }
    }

    /// 안 쓴 칸의 스타일 — DECSCNM 이 켜지면 반전이다.
    pub fn default_style(&self) -> Style {
        Style { flags: if self.decscnm { REVERSE } else { 0 }, ..Style::default() }
    }

    fn pen_id(&mut self) -> u32 {
        match self.pen_id {
            Some(id) => id,
            None => {
                let id = self.styles.intern(self.pen);
                self.pen_id = Some(id);
                id
            }
        }
    }

    fn erase_cell(&mut self) -> Cell {
        let st = match self.erase_id {
            Some(id) => id,
            None => {
                let id = self.styles.intern(self.pen.erased());
                self.erase_id = Some(id);
                id
            }
        };
        Cell { ch: SPACE, st }
    }

    fn pen_changed(&mut self) {
        self.pen_id = None;
        self.erase_id = None;
    }

    /// 안 쓴 칸을 «기본 셀을 쓴 칸»으로 바꾼 값(정본이 `line[x]` 를 읽어 다른 칸에 쓰는 자리).
    fn materialize(&mut self, c: Cell) -> Cell {
        if !c.is_empty() {
            return c;
        }
        let st = if self.decscnm { self.styles.intern(self.default_style()) } else { 0 };
        Cell { ch: SPACE, st }
    }

    /// 표가 문턱을 넘었으면 화면에 남은 것만 남기고 다시 매긴다. 번호를 지역 변수로 든 채
    /// 부르면 안 되므로 공개 연산의 맨 앞에서만 부른다.
    #[inline]
    fn maybe_gc(&mut self) {
        if self.styles.styles.len() > self.style_limit || self.clusters.len() > self.cluster_limit {
            self.gc();
        }
    }

    #[cold]
    fn gc(&mut self) {
        let mut live = vec![false; self.styles.styles.len()];
        for row in &self.rows {
            for c in &row.cells[..row.len.min(row.cells.len())] {
                if let Some(slot) = live.get_mut(c.st as usize) {
                    *slot = true;
                }
            }
        }
        let mut pens: Vec<&mut Style> = vec![&mut self.pen];
        pens.extend(self.savepoints.iter_mut().map(|s| &mut s.pen));
        let remap = self.styles.compact(&live, &mut pens);
        for row in &mut self.rows {
            for c in &mut row.cells {
                c.st = remap.get(c.st as usize).copied().unwrap_or(0);
            }
        }
        self.pen_changed();
        self.clusters.compact(&mut self.rows);
        self.style_limit = (self.styles.styles.len() * 2).max(TABLE_SOFT_MAX);
        self.cluster_limit = (self.clusters.len() * 2).max(TABLE_SOFT_MAX);
    }

    // ── dirty ───────────────────────────────────────────────────────────────

    #[inline]
    fn mark(&mut self, y: usize) {
        if let Some(d) = self.dirty.get_mut(y)
            && !*d
        {
            *d = true;
            self.dirty_count += 1;
        }
    }

    pub(crate) fn mark_cursor_row(&mut self) {
        self.mark(self.cursor.y);
    }

    fn mark_range(&mut self, from: usize, to: usize) {
        for y in from..to.min(self.lines) {
            self.mark(y);
        }
    }

    fn mark_all(&mut self) {
        self.dirty.fill(true);
        self.dirty_count = self.lines;
    }

    // ── 리셋·크기 ───────────────────────────────────────────────────────────

    fn reset_tabstops(&mut self) {
        self.tabstops = (8..self.columns).step_by(8).collect();
    }

    /// RIS(`ESC c`). 저장된 커서 스택은 정본처럼 안 비운다.
    pub fn reset(&mut self) {
        self.mark_all();
        for row in &mut self.rows {
            row.clear();
        }
        self.margins = None;
        self.lnm = false;
        self.irm = false;
        self.decom = false;
        self.decawm = true;
        self.decscnm = false;
        self.decsdm = false;
        self.title.clear();
        self.icon_name.clear();
        self.charset = 0;
        self.g0 = Charset::Latin1;
        self.g1 = Charset::Vt100;
        self.reset_tabstops();
        self.cursor = Cursor::default();
        self.pen = Style::default();
        self.pen_changed();
        self.saved_columns = None;
        if self.history.is_some() {
            self.clear_history();
            self.events.push(ScreenEvent::HistoryCleared);
        }
    }

    /// 크기를 바꾼다. 줄을 다시 접지 않는다(reflow 없음). 행을 줄이면 **아래에서** 버리고, 커서가
    /// 화면 밖으로 나가는 만큼만 위 줄을 스크롤백으로 넘긴다.
    ///
    /// `wrap_guard` 는 «옛 폭으로 그린 것이 있다»는 뜻이다 — 자식이 아직 아무것도 안 보냈으면
    /// 거짓으로 준다(잘린 글자를 다시 그려 줄 앱이 없다).
    pub fn resize(&mut self, lines: usize, columns: usize, wrap_guard: bool) {
        let old_cols = self.columns;
        let lines = if lines == 0 { self.lines } else { lines };
        let columns = if columns == 0 { self.columns } else { columns };
        if lines == self.lines && columns == self.columns {
            return;
        }
        self.maybe_gc();
        if lines < self.lines {
            let off = (self.cursor.y + 1).saturating_sub(lines).min(self.lines - lines);
            self.margins = None;
            if off > 0 {
                self.scroll_up(off as u32);
                self.cursor.y -= off;
            }
            self.rows.truncate(lines);
        } else {
            self.rows.resize_with(lines, || Row::new(self.columns));
        }
        if columns != self.columns {
            for row in &mut self.rows {
                row.resize(columns);
            }
        }
        if columns < self.columns {
            for y in 0..self.rows.len() {
                self.break_row_edge(y, columns); // 뒤칸이 잘려 나간 앞칸
            }
        }
        self.lines = lines;
        self.columns = columns;
        self.dirty.clear();
        self.dirty.resize(lines, true);
        self.dirty_count = lines;
        self.margins = None;
        if columns < old_cols && wrap_guard {
            self.wrap_guard_until = self.clock.now() + WRAP_GUARD_SEC;
        }
        self.reset_tabstops();
    }

    /// DECSTBM. `top` 0 = 생략, `bottom` `None` = 생략(0 과 다르다 — `CSI 0;0 r` 은 무동작이다).
    pub fn set_margins(&mut self, top: u32, bottom: Option<u32>) {
        let Some(bottom) = bottom else {
            if top == 0 {
                self.margins = None;
                return;
            }
            let last = self.margins.map_or(self.lines - 1, |m| m.1);
            return self.apply_margins(top, last);
        };
        self.apply_margins(top, (bottom as usize).saturating_sub(1).min(self.lines - 1));
    }

    fn apply_margins(&mut self, top: u32, bottom: usize) {
        let top = (top as usize).saturating_sub(1).min(self.lines - 1);
        if bottom > top {
            self.margins = Some((top, bottom));
            self.cursor_position(0, 0);
        }
    }

    fn region(&self) -> (usize, usize) {
        self.margins.unwrap_or((0, self.lines - 1))
    }

    fn is_full_region(&self, top: usize, bottom: usize) -> bool {
        top == 0 && bottom == self.lines - 1
    }

    // ── 모드 ────────────────────────────────────────────────────────────────

    pub fn set_mode(&mut self, modes: &[u32], private: bool) {
        self.change_modes(modes, private, true);
    }

    pub fn reset_mode(&mut self, modes: &[u32], private: bool) {
        self.change_modes(modes, private, false);
    }

    fn change_modes(&mut self, modes: &[u32], private: bool, on: bool) {
        let shift = if private { 5 } else { 0 };
        let has = |m: u32| modes.iter().any(|&v| v.checked_shl(shift) == Some(m) && v < 1 << 26);
        self.maybe_gc();
        if private && has(DECSCNM) {
            self.mark_all();
        }
        for (code, slot) in [
            (LNM, &mut self.lnm),
            (IRM, &mut self.irm),
            (DECOM, &mut self.decom),
            (DECAWM, &mut self.decawm),
            (DECSCNM, &mut self.decscnm),
            (DECSDM, &mut self.decsdm),
        ] {
            if has(code) {
                *slot = on;
            }
        }
        if has(DECCOLM) {
            if on {
                self.saved_columns = Some(self.columns);
                self.resize(0, 132, true);
            } else if self.columns == 132
                && let Some(cols) = self.saved_columns.take()
            {
                self.resize(0, cols, true);
            }
            self.erase_in_display(2);
            self.cursor_position(0, 0);
        }
        if has(DECOM) {
            self.cursor_position(0, 0);
        }
        if has(DECSCNM) {
            self.reverse_all(on);
            self.pen.set(REVERSE, on);
            self.pen_changed();
        }
        if has(DECTCEM) {
            self.cursor.hidden = !on;
        }
    }

    /// 쓰인 칸 전부의 반전을 `on` 으로(안 쓴 칸은 기본 스타일이 따라 바뀐다).
    fn reverse_all(&mut self, on: bool) {
        let mut remap: Vec<Option<u32>> = vec![None; self.styles.styles.len()];
        for y in 0..self.rows.len() {
            for x in 0..self.rows[y].cells.len() {
                let c = self.rows[y].cells[x];
                if c.is_empty() {
                    continue;
                }
                let st = match remap.get(c.st as usize).copied().flatten() {
                    Some(st) => st,
                    None => {
                        let mut s = self.styles.get(c.st);
                        s.set(REVERSE, on);
                        let st = self.styles.intern(s);
                        if let Some(slot) = remap.get_mut(c.st as usize) {
                            *slot = Some(st);
                        }
                        st
                    }
                };
                self.rows[y].cells[x].st = st;
            }
        }
    }

    // ── 문자셋·제목 ─────────────────────────────────────────────────────────

    /// 문자셋 지정. UTF-8 모드의 파서는 이것을 안 부른다. IBMPC(`U`)·VAX42(`V`) 표는 안 옮겼다
    /// (정본에서도 부르는 길이 없다).
    pub fn define_charset(&mut self, code: char, mode: char) {
        let set = match code {
            'B' => Charset::Latin1,
            '0' => Charset::Vt100,
            _ => return,
        };
        match mode {
            '(' => self.g0 = set,
            ')' => self.g1 = set,
            _ => {}
        }
    }

    pub fn shift_in(&mut self) {
        self.charset = 0;
    }

    pub fn shift_out(&mut self) {
        self.charset = 1;
    }

    pub fn set_title(&mut self, s: &str) {
        self.title = s.to_owned();
    }

    pub fn set_icon_name(&mut self, s: &str) {
        self.icon_name = s.to_owned();
    }

    /// OSC 8 — 펜에 링크를 건다(`None` = 끝). SGR 0 은 링크를 안 지운다.
    pub fn set_link(&mut self, url: Option<&str>) {
        self.maybe_gc();
        let link = url.map_or(0, |u| self.styles.intern_link(u));
        if self.pen.link != link {
            self.pen.link = link;
            self.pen_changed();
        }
        // 글자를 안 찍고 주소만 바꾸는 출력은 스타일 표를 안 키운다 — 링크 표를 여기서 센다.
        if self.styles.links.len() > self.style_limit {
            self.gc();
        }
    }

    // ── SGR ─────────────────────────────────────────────────────────────────

    pub fn select_graphic_rendition(&mut self, attrs: &[u32]) {
        let mut pen = self.pen;
        let mut it = attrs.iter().copied();
        let base = self.default_style();
        if attrs.is_empty() {
            pen = Style { link: pen.link, ..base };
        }
        while let Some(a) = it.next() {
            match a {
                0 => pen = Style { link: pen.link, ..base },
                1 => pen.set(BOLD, true),
                2 => pen.set(DIM, true),
                3 => pen.set(ITALIC, true),
                4 => {
                    pen.set(UNDER, true);
                    pen.ul_kind = 0;
                }
                5 => pen.set(BLINK, true),
                7 => pen.set(REVERSE, true),
                9 => pen.set(STRIKE, true),
                21 => {
                    pen.set(UNDER, true);
                    pen.ul_kind = 2;
                }
                22 => pen.set(BOLD | DIM, false),
                23 => pen.set(ITALIC, false),
                24 => {
                    pen.set(UNDER, false);
                    pen.ul_kind = 0;
                }
                25 => pen.set(BLINK, false),
                27 => pen.set(REVERSE, false),
                29 => pen.set(STRIKE, false),
                30..=37 => pen.fg = Color::named((a - 30) as u8),
                39 => pen.fg = Color::DEFAULT,
                40..=47 => pen.bg = Color::named((a - 40) as u8),
                49 => pen.bg = Color::DEFAULT,
                59 => pen.ul_color = Color::DEFAULT,
                90..=97 => pen.fg = Color::named((a - 90 + 8) as u8),
                105 => pen.bg = Color::TYPO_MAGENTA,
                100..=107 => pen.bg = Color::named((a - 100 + 8) as u8),
                38 | 48 | 58 => {
                    let color = match it.next() {
                        Some(5) => it.next().and_then(Color::indexed),
                        Some(2) => match (it.next(), it.next(), it.next()) {
                            (Some(r), Some(g), Some(b)) => Some(Color::rgb(r, g, b)),
                            _ => None,
                        },
                        _ => None,
                    };
                    if let Some(c) = color {
                        match a {
                            38 => pen.fg = c,
                            48 => pen.bg = c,
                            _ => pen.ul_color = c,
                        }
                    }
                }
                _ if (UL_KIND_BASE..=UL_KIND_BASE + 5).contains(&a) => {
                    pen.set(UNDER, true);
                    let n = (a - UL_KIND_BASE) as u8;
                    pen.ul_kind = if n == 1 { 0 } else { n };
                }
                _ => {}
            }
        }
        if pen != self.pen {
            self.pen = pen;
            self.pen_changed();
        }
    }

    // ── 질의 ────────────────────────────────────────────────────────────────

    pub fn report_device_attributes(&mut self, mode: u32, private: bool) {
        if mode == 0 && !private {
            self.events.push(ScreenEvent::Reply(Reply::DeviceAttributes));
        }
    }

    pub fn report_device_status(&mut self, mode: u32) {
        match mode {
            5 => self.events.push(ScreenEvent::Reply(Reply::StatusOk)),
            6 => {
                // 의도한 차이: 원점 모드인데 여백이 없으면 정본은 단언에서 예외가 난다. 위 여백 0 으로 본다.
                let top = if self.decom { self.margins.map_or(0, |m| m.0) } else { 0 };
                self.events.push(ScreenEvent::Reply(Reply::CursorPosition {
                    row: self.cursor.y as i64 + 1 - top as i64,
                    column: self.cursor.x + 1,
                }));
            }
            _ => {}
        }
    }

    /// 이 화면에서 BEL 은 아무 일도 안 한다(패널이 듣는다).
    pub fn bell(&mut self) {}
}
