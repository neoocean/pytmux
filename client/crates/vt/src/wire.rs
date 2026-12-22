//! 와이어 행 `[[글, 스타일], …]`. 정본 `model.py` 의 `_serialize_cells`·`_fill_flanked_gaps`·
//! `_boost_claude_prompt_bar`·`highlight_segs` 와 `serverio._screen_frame`.
//!
//! 행은 [`Arc`] 로 나눠 쥔다. 안 바뀐 행은 앞 프레임과 **같은 할당**이라, 델타 판정은 대개 포인터
//! 비교로 끝나고 JSON 도 행마다 한 번만 짓는다(클라가 여럿이어도).

mod frame;
mod rx;
mod search;

use std::fmt::Write as _;
use std::sync::{Arc, OnceLock};

use crate::screen::attrs::{BOLD, Color, DIM, ITALIC, REVERSE, STRIKE, Style, UNDER};
use crate::screen::{LiveRow, RowRef};

pub use frame::{DELTA_MAX_RATIO, FrameMeta, SentRows, delta_frame, full_frame};
pub use search::{Matcher, SEARCH_MAX_PATTERN, SEARCH_REGEX_PREFIX, SearchError};

/// 배경 틈 메꿈이 보는 공백 런의 최대 길이.
const GAP_FILL_MAX: usize = 16;

/// 와이어에 실리는 스타일. 셀 스타일에서 안 나가는 것(깜빡임 · 밑줄 없는 밑줄색)을 걷은 값이라
/// 같으면 같은 런이다.
#[derive(Clone, PartialEq, Eq, Default, Debug)]
pub struct WireStyle {
    pub fg: Color,
    pub bg: Color,
    /// 밑줄색 — 밑줄이 있을 때만.
    pub ul_color: Color,
    /// `attrs::{BOLD, ITALIC, UNDER, DIM, REVERSE, STRIKE}`.
    pub flags: u8,
    pub ul_kind: u8,
    pub link: Option<Arc<str>>,
}

impl WireStyle {
    pub fn new(s: &Style, link: Option<&Arc<str>>) -> WireStyle {
        let under = s.has(UNDER);
        WireStyle {
            fg: s.fg,
            bg: s.bg,
            ul_color: if under { s.ul_color } else { Color::DEFAULT },
            flags: s.flags & (BOLD | ITALIC | UNDER | DIM | REVERSE | STRIKE),
            ul_kind: if under { s.ul_kind } else { 0 },
            link: link.cloned(),
        }
    }

    /// 그림 플레이스홀더 칸 — 바탕만 지킨다(전경·밑줄색은 그림 번호를 실은 부호다). 반전이면
    /// 보이는 바탕이 전경색이라 그때만 전경도 남긴다.
    fn placeholder(s: &Style, link: Option<&Arc<str>>) -> WireStyle {
        let rev = s.has(REVERSE);
        WireStyle {
            fg: if rev { s.fg } else { Color::DEFAULT },
            bg: s.bg,
            flags: s.flags & REVERSE,
            link: link.cloned(),
            ..WireStyle::default()
        }
    }

    fn write_json(&self, out: &mut String) {
        out.push('{');
        let mut sep = "";
        let mut key = |out: &mut String, k: &str| {
            out.push_str(sep);
            sep = ",";
            out.push('"');
            out.push_str(k);
            out.push_str("\":");
        };
        for (k, c) in [("f", self.fg), ("b", self.bg), ("uc", self.ul_color)] {
            if let Some(name) = c.wire() {
                key(out, k);
                out.push('"');
                out.push_str(&name);
                out.push('"');
            }
        }
        let flags = [("bo", BOLD), ("it", ITALIC), ("un", UNDER), ("di", DIM), ("rv", REVERSE), ("st", STRIKE)];
        for (k, bit) in flags {
            if self.flags & bit != 0 {
                key(out, k);
                out.push('1');
            }
        }
        if self.ul_kind != 0 {
            key(out, "uk");
            let _ = write!(out, "{}", self.ul_kind);
        }
        if let Some(link) = &self.link {
            key(out, "ln");
            write_json_str(out, link);
        }
        out.push('}');
    }
}

#[derive(Clone, PartialEq, Eq, Debug)]
struct Run {
    /// 글에서 이 런이 끝나는 바이트 자리.
    end: usize,
    style: WireStyle,
}

/// 직렬화된 행 하나.
#[derive(Default, Debug)]
pub struct WireRow {
    text: String,
    runs: Vec<Run>,
    json: OnceLock<Box<str>>,
}

impl Clone for WireRow {
    fn clone(&self) -> Self {
        WireRow { text: self.text.clone(), runs: self.runs.clone(), json: OnceLock::new() }
    }
}

impl PartialEq for WireRow {
    fn eq(&self, other: &Self) -> bool {
        self.text == other.text && self.runs == other.runs
    }
}

impl Eq for WireRow {}

impl WireRow {
    /// 행의 글(런을 이은 것 · 넓은 글자의 뒤칸은 없다).
    pub fn text(&self) -> &str {
        &self.text
    }

    pub fn runs(&self) -> impl Iterator<Item = (&str, &WireStyle)> {
        let mut start = 0;
        self.runs.iter().map(move |r| {
            let t = self.text.get(start..r.end).unwrap_or("");
            start = r.end;
            (t, &r.style)
        })
    }

    /// `[[글, 스타일], …]` — 한 번 짓고 간직한다.
    pub fn json(&self) -> &str {
        self.json.get_or_init(|| {
            let mut out = String::with_capacity(self.text.len() + 8 + self.runs.len() * 24);
            out.push('[');
            for (i, (t, s)) in self.runs().enumerate() {
                out.push_str(if i == 0 { "[" } else { ",[" });
                write_json_str(&mut out, t);
                out.push(',');
                s.write_json(&mut out);
                out.push(']');
            }
            out.push(']');
            out.into_boxed_str()
        })
    }

    /// 매치된 행 — 온 행을 반전한다.
    pub fn reversed(mut self) -> WireRow {
        for r in &mut self.runs {
            r.style.flags |= REVERSE;
        }
        self.json = OnceLock::new();
        self
    }

    /// 맞은 곳마다 강조색을 씌운다.
    pub fn highlighted(self, m: &Matcher) -> WireRow {
        let spans = m.spans(&self.text);
        if spans.is_empty() {
            return self;
        }
        let mut runs = Vec::with_capacity(self.runs.len() + spans.len() * 2);
        let mut start = 0;
        let mut si = 0;
        for r in &self.runs {
            let mut cut = start;
            while spans.get(si).is_some_and(|s| s.1 <= start) {
                si += 1;
            }
            for &(s0, s1) in spans[si..].iter().take_while(|s| s.0 < r.end) {
                let (s0, s1) = (s0.max(start), s1.min(r.end));
                if s0 > cut {
                    runs.push(Run { end: s0, style: r.style.clone() });
                }
                let style = WireStyle { fg: Color::BLACK, bg: Color::BROWN, ..r.style.clone() };
                runs.push(Run { end: s1, style });
                cut = s1;
            }
            if cut < r.end {
                runs.push(Run { end: r.end, style: r.style.clone() });
            }
            start = r.end;
        }
        WireRow { text: self.text, runs, json: OnceLock::new() }
    }

    fn close(&mut self, style: WireStyle) {
        self.runs.push(Run { end: self.text.len(), style });
    }

    /// 두 표시 보정. 정본과 같은 차례다.
    fn adjust(&mut self) {
        self.fill_flanked_gaps();
        self.boost_prompt_bar();
    }

    fn run_text(&self, i: usize) -> &str {
        let start = if i == 0 { 0 } else { self.runs[i - 1].end };
        self.text.get(start..self.runs[i].end).unwrap_or("")
    }

    /// 같은 명시 배경 사이에 낀 짧은 기본-배경 공백 런을 그 배경으로 메꾼다 — Claude Code 가 탭
    /// 전개 공백만 기본 배경으로 내보내 회색 블록에 구멍이 뚫려 보인다.
    fn fill_flanked_gaps(&mut self) {
        for i in 1..self.runs.len().saturating_sub(1) {
            let left = self.runs[i - 1].style.bg;
            let mid = &self.runs[i].style;
            if left.is_default()
                || self.runs[i + 1].style.bg != left
                || !mid.bg.is_default()
                || mid.flags & REVERSE != 0
            {
                continue;
            }
            let t = self.run_text(i);
            if t.len() <= GAP_FILL_MAX && t.bytes().all(|b| b == b' ') {
                self.runs[i].style.bg = left;
            }
        }
    }

    /// Claude Code 의 «지나간 프롬프트» 줄(회색 위 회색)의 전경만 그 테마의 본문색으로 올린다.
    /// 색 쌍이 정확히 맞고 글자가 둘 이상일 때만이다.
    fn boost_prompt_bar(&mut self) {
        const DARK: Color = Color::hex(0x505050);
        const LIGHT: Color = Color::hex(0xafafaf);
        for i in 0..self.runs.len() {
            let s = &self.runs[i].style;
            if s.flags & REVERSE != 0 || (s.fg != DARK && s.fg != LIGHT) {
                continue;
            }
            let on = |set: &[u32]| set.iter().any(|&v| Color::hex(v) == s.bg);
            let boost = if s.fg == DARK && on(&[0x373737, 0x464646]) {
                0xffffff
            } else if s.fg == LIGHT && on(&[0xdcdcdc, 0xe8e8e8, 0xf0f0f0, 0xfcfcfc]) {
                0x000000
            } else {
                continue;
            };
            if self.run_text(i).trim().chars().nth(1).is_some() {
                self.runs[i].style.fg = Color::hex(boost);
            }
        }
    }
}

/// 행의 앞 `cols` 칸을 직렬화한다. `blanks` 는 그림이 서는 플레이스홀더 칸(오름차순) — 빈칸으로
/// 보낸다.
pub fn serialize_row(row: RowRef<'_>, cols: usize, blanks: &[usize]) -> WireRow {
    let mut out = match row {
        RowRef::Live(live) if blanks.is_empty() => serialize_live(live, row, cols),
        _ => serialize_any(row, cols, blanks),
    };
    out.adjust();
    out
}

/// 화면 행 — 스타일 **번호**가 바뀔 때만 스타일을 본다.
fn serialize_live(live: LiveRow<'_>, row: RowRef<'_>, cols: usize) -> WireRow {
    let cells = &live.row.cells;
    let mut out = WireRow { text: String::with_capacity(cols + 8), ..WireRow::default() };
    // 안 쓴 칸은 번호가 없다. 실제 번호와 안 겹치는 값으로 센다.
    const UNWRITTEN: u32 = u32::MAX - 1;
    let mut seen = u32::MAX;
    let mut cur: Option<WireStyle> = None;
    for &c in &cells[..cols.min(cells.len())] {
        if c.ch == crate::screen::cell::STUB {
            continue;
        }
        let st = if c.is_empty() { UNWRITTEN } else { c.st };
        if st != seen {
            seen = st;
            let s = live.screen.style_of(c);
            let style = WireStyle::new(&s, row.link(&s));
            if cur.as_ref() != Some(&style)
                && let Some(done) = cur.replace(style)
            {
                out.close(done);
            }
        }
        if c.ch < 0x80 {
            out.text.push(c.ch as u8 as char);
        } else {
            live.screen.clusters.text(c.ch).push_to(&mut out.text);
        }
    }
    if let Some(done) = cur {
        out.close(done);
    }
    out
}

fn serialize_any(row: RowRef<'_>, cols: usize, blanks: &[usize]) -> WireRow {
    let mut out = WireRow { text: String::with_capacity(cols + 8), ..WireRow::default() };
    let mut cur: Option<(Style, bool)> = None;
    let mut cur_wire = WireStyle::default();
    let mut blanks = blanks.iter().copied().peekable();
    let pad = std::iter::repeat((crate::screen::CellText::Char(' '), row.default_style()));
    for (x, (text, style)) in row.cells().chain(pad).take(cols).enumerate() {
        while blanks.next_if(|&b| b < x).is_some() {}
        if text == crate::screen::CellText::Stub {
            continue;
        }
        let blank = blanks.peek() == Some(&x);
        if cur != Some((style, blank)) {
            let make = if blank { WireStyle::placeholder } else { WireStyle::new };
            let wire = make(&style, row.link(&style));
            if cur.is_none() {
                cur_wire = wire;
            } else if wire != cur_wire {
                out.close(std::mem::replace(&mut cur_wire, wire));
            }
            cur = Some((style, blank));
        }
        if blank {
            out.text.push(' ');
        } else {
            text.push_to(&mut out.text);
        }
    }
    if cur.is_some() {
        out.close(cur_wire);
    }
    out
}

/// JSON 문자열 하나를 따옴표까지 적는다(UTF-8 그대로).
pub(crate) fn write_json_str(out: &mut String, s: &str) {
    out.push('"');
    let mut from = 0;
    for (i, b) in s.bytes().enumerate() {
        let esc = match b {
            b'"' => "\\\"",
            b'\\' => "\\\\",
            0..=0x1f => "",
            _ => continue,
        };
        out.push_str(&s[from..i]);
        if esc.is_empty() {
            let _ = write!(out, "\\u{b:04x}");
        } else {
            out.push_str(esc);
        }
        from = i + 1;
    }
    out.push_str(&s[from..]);
    out.push('"');
}
