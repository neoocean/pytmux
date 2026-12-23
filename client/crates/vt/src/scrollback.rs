//! 스크롤백. 정본 `nativescreen.py` 의 `PackedRow`·`_PackedHistory`.
//!
//! 화면 밖으로 밀린 행은 더 안 고쳐지므로 행 하나를 바이트열 하나로 굳힌다. 정본의 꼴(표지 글자·
//! `chr(열)` 런 배열)은 파이썬 객체를 줄이려던 것이라 안 옮기고 새로 짰다:
//!
//! ```text
//! 깃발(1) · 칸 수(가변 정수) · [끝 빈칸 수] · [글 길이] · 글 · [런: 칸 수 + 스타일]…
//! ```
//!
//! - 글은 UTF-8 이고, 넓은 글자의 뒤칸은 `0xFF` 한 바이트, 군집은 `0xFE` 로 앞뒤를 싼다. 둘 다
//!   UTF-8 에 없는 바이트라 헷갈리지 않고, 폭 표 없이도 칸으로 되돌아온다.
//! - 온 행이 기본 스타일이면 런이 없다. 줄 끝의 기본 빈칸은 개수만 적는다.

use std::collections::VecDeque;
use std::sync::Arc;

use crate::screen::attrs::{Color, REVERSE, Style, StyleTable};
use crate::screen::cell::{CLUSTER, Cell, CellText, ClusterTable, Row, SPACE, STUB};

/// 행 하나가 평균으로 쓸 수 있는 바이트. 행 상한 × 이 값이 바이트 상한이다.
pub const ROW_BUDGET: usize = 1536;
pub const LIMIT_DEFAULT: usize = 10_000;
pub const LIMIT_MIN: usize = 100;
pub const LIMIT_MAX: usize = 100_000;

const F_WRAPPED: u8 = 1;
/// 안 쓴 칸의 기본 셀이 반전이다(DECSCNM 이 켜진 때 밀려난 행).
const F_REVERSED: u8 = 2;
const F_RUNS: u8 = 4;
const F_MARKS: u8 = 8;
const F_PAD: u8 = 16;

const M_STUB: u8 = 0xff;
const M_CLUSTER: u8 = 0xfe;

/// 행 객체·할당 머리의 몫.
const ROW_OVERHEAD: usize = 48;

/// history-limit 을 허용 범위로 접는다. `None` 은 기본값.
pub fn clamp_history_limit(value: Option<i64>) -> usize {
    match value {
        None => LIMIT_DEFAULT,
        Some(n) => n.clamp(LIMIT_MIN as i64, LIMIT_MAX as i64) as usize,
    }
}

fn put_varint(out: &mut Vec<u8>, mut v: usize) {
    while v >= 0x80 {
        out.push(v as u8 | 0x80);
        v >>= 7;
    }
    out.push(v as u8);
}

fn get_varint(buf: &[u8], pos: &mut usize) -> usize {
    let (mut v, mut shift) = (0usize, 0u32);
    while let Some(&b) = buf.get(*pos) {
        *pos += 1;
        v |= ((b & 0x7f) as usize) << shift;
        shift += 7;
        if b & 0x80 == 0 || shift > 28 {
            break;
        }
    }
    v
}

pub struct PackedRow {
    data: Box<[u8]>,
    /// 이 행의 스타일이 가리키는 링크 주소(거의 언제나 없다).
    links: Option<Box<[Arc<str>]>>,
}

struct Header<'a> {
    flags: u8,
    /// 글이 덮는 칸 수(끝 빈칸 뺀 것).
    cells: usize,
    pad: usize,
    text: &'a [u8],
    runs: &'a [u8],
}

impl PackedRow {
    /// 화면 행을 굳힌다. `scratch` 는 되풀이 할당을 줄이는 작업 버퍼다.
    pub(crate) fn pack(
        row: &Row,
        styles: &StyleTable,
        clusters: &ClusterTable,
        reversed: bool,
        scratch: &mut Vec<u8>,
    ) -> PackedRow {
        let mut n = row.len.min(row.cells.len());
        while n > 0 && row.cells[n - 1].is_empty() {
            n -= 1;
        }
        let written = n;
        let blank = Cell { ch: SPACE, st: 0 };
        while n > 0 && row.cells[n - 1] == blank {
            n -= 1;
        }
        let pad = written - n;
        let cells = &row.cells[..n];
        let out = scratch;
        out.clear();
        let mut flags = if row.wrapped { F_WRAPPED } else { 0 };
        if reversed {
            flags |= F_REVERSED;
        }
        if pad > 0 {
            flags |= F_PAD;
        }
        // 거의 모든 행: 아스키뿐이고 스타일이 하나다. 한 번 훑어 갈래를 정한다.
        let first = cells.first().map_or(0, |c| c.st);
        let (mut ascii, mut same) = (true, true);
        for c in cells {
            ascii &= c.ch.wrapping_sub(0x20) < 0x5f;
            same &= c.st == first;
        }
        // 안 쓴 칸(EMPTY)은 아스키 판정에서 떨어지므로 아래 느린 길이 기본 셀로 채운다.
        let has_runs = !(same && first == 0 && (ascii || !reversed));
        if has_runs {
            flags |= F_RUNS;
        }
        out.push(flags);
        put_varint(out, n);
        if pad > 0 {
            put_varint(out, pad);
        }
        let mut links: Vec<Arc<str>> = Vec::new();
        let text_at = out.len();
        if ascii {
            if has_runs {
                put_varint(out, n);
            }
            out.extend(cells.iter().map(|c| c.ch as u8));
        } else {
            let mut marks = false;
            let mut utf8 = [0u8; 4];
            for c in cells {
                if c.ch == STUB {
                    out.push(M_STUB);
                    marks = true;
                    continue;
                }
                match clusters.text(c.ch) {
                    CellText::Cluster(s) if c.ch & CLUSTER != 0 => {
                        out.push(M_CLUSTER);
                        out.extend_from_slice(s.as_bytes());
                        out.push(M_CLUSTER);
                        marks = true;
                    }
                    CellText::Char(ch) => {
                        out.extend_from_slice(ch.encode_utf8(&mut utf8).as_bytes());
                    }
                    _ => out.push(b' '),
                }
            }
            if marks {
                out[0] |= F_MARKS;
            }
            if has_runs {
                let len = out.len() - text_at;
                let mut head = Vec::with_capacity(5);
                put_varint(&mut head, len);
                out.splice(text_at..text_at, head);
            }
        }
        if has_runs {
            let default = Style { flags: if reversed { REVERSE } else { 0 }, ..Style::default() };
            let mut i = 0;
            while i < n {
                let head = cells[i];
                let mut j = i + 1;
                while j < n && cells[j].st == head.st && cells[j].is_empty() == head.is_empty() {
                    j += 1;
                }
                let mut style = if head.is_empty() { default } else { styles.get(head.st) };
                if style.link != 0 {
                    style.link = match styles.links.get(style.link as usize - 1) {
                        Some(url) => match links.iter().position(|l| Arc::ptr_eq(l, url)) {
                            Some(k) => k as u32 + 1,
                            None => {
                                links.push(url.clone());
                                links.len() as u32
                            }
                        },
                        None => 0,
                    };
                }
                put_varint(out, j - i);
                encode_style(&style, out);
                i = j;
            }
        }
        PackedRow {
            data: out.as_slice().into(),
            links: (!links.is_empty()).then(|| links.into_boxed_slice()),
        }
    }

    fn header(&self) -> Header<'_> {
        let buf = &self.data[..];
        let flags = buf.first().copied().unwrap_or(0);
        let mut pos = 1;
        let cells = get_varint(buf, &mut pos);
        let pad = if flags & F_PAD != 0 { get_varint(buf, &mut pos) } else { 0 };
        let (text, runs): (&[u8], &[u8]) = if flags & F_RUNS != 0 {
            let len = get_varint(buf, &mut pos);
            let end = (pos + len).min(buf.len());
            (buf.get(pos..end).unwrap_or(&[]), buf.get(end..).unwrap_or(&[]))
        } else {
            (buf.get(pos..).unwrap_or(&[]), &[])
        };
        Header { flags, cells, pad, text, runs }
    }

    /// 다음 줄과 이어진 줄인가(자동 줄바꿈).
    pub fn wrapped(&self) -> bool {
        self.data.first().is_some_and(|f| f & F_WRAPPED != 0)
    }

    /// 쓰인 칸 수(정본의 `len(row)`).
    pub fn len(&self) -> usize {
        let h = self.header();
        h.cells + h.pad
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn links(&self) -> &[Arc<str>] {
        self.links.as_deref().unwrap_or(&[])
    }

    /// 칸을 왼쪽부터 차례로 낸다(쓰인 칸까지만).
    pub fn cells(&self) -> PackedCells<'_> {
        let h = self.header();
        PackedCells {
            text: h.text,
            pos: 0,
            left: h.cells,
            pad: h.pad,
            runs: h.runs,
            run_pos: 0,
            run_left: 0,
            style: Style::default(),
            marks: h.flags & F_MARKS != 0,
        }
    }

    /// 안 쓴 칸의 스타일.
    pub fn default_style(&self) -> Style {
        let rev = self.data.first().is_some_and(|f| f & F_REVERSED != 0);
        Style { flags: if rev { REVERSE } else { 0 }, ..Style::default() }
    }

    /// 뒤칸도 군집도 없는 행의 글(칸 = 글자). 검색의 지름길이다.
    pub fn plain_text(&self) -> Option<(&str, usize)> {
        let h = self.header();
        if h.flags & F_MARKS != 0 {
            return None;
        }
        std::str::from_utf8(h.text).ok().map(|s| (s, h.pad))
    }

    /// 이 행이 쥔 바이트의 추정.
    pub fn nbytes(&self) -> usize {
        ROW_OVERHEAD + self.data.len() + self.links.as_ref().map_or(0, |l| l.len() * 16)
    }
}

fn encode_style(s: &Style, out: &mut Vec<u8>) {
    let ul = s.ul_kind != 0 || !s.ul_color.is_default();
    let mask = (!s.fg.is_default()) as u8
        | ((!s.bg.is_default()) as u8) << 1
        | ((s.flags != 0) as u8) << 2
        | (ul as u8) << 3
        | ((s.link != 0) as u8) << 4;
    out.push(mask);
    if mask & 1 != 0 {
        s.fg.encode(out);
    }
    if mask & 2 != 0 {
        s.bg.encode(out);
    }
    if mask & 4 != 0 {
        out.push(s.flags);
    }
    if ul {
        out.push(s.ul_kind);
        s.ul_color.encode(out);
    }
    if s.link != 0 {
        put_varint(out, s.link as usize);
    }
}

fn decode_style(buf: &[u8], pos: &mut usize) -> Style {
    let byte = |pos: &mut usize| {
        let b = buf.get(*pos).copied().unwrap_or(0);
        *pos += 1;
        b
    };
    let mut s = Style::default();
    let mask = byte(pos);
    if mask & 1 != 0 {
        s.fg = Color::decode(buf, pos);
    }
    if mask & 2 != 0 {
        s.bg = Color::decode(buf, pos);
    }
    if mask & 4 != 0 {
        s.flags = byte(pos);
    }
    if mask & 8 != 0 {
        s.ul_kind = byte(pos);
        s.ul_color = Color::decode(buf, pos);
    }
    if mask & 16 != 0 {
        s.link = get_varint(buf, pos) as u32;
    }
    s
}

/// 굳힌 행의 칸 순회.
pub struct PackedCells<'a> {
    text: &'a [u8],
    pos: usize,
    left: usize,
    pad: usize,
    runs: &'a [u8],
    run_pos: usize,
    run_left: usize,
    style: Style,
    marks: bool,
}

impl<'a> Iterator for PackedCells<'a> {
    type Item = (CellText<'a>, Style);

    #[inline]
    fn next(&mut self) -> Option<Self::Item> {
        if self.left == 0 {
            if self.pad == 0 {
                return None;
            }
            self.pad -= 1;
            return Some((CellText::Char(' '), Style::default()));
        }
        self.left -= 1;
        if self.run_left == 0 && self.run_pos < self.runs.len() {
            self.run_left = get_varint(self.runs, &mut self.run_pos);
            self.style = decode_style(self.runs, &mut self.run_pos);
        }
        self.run_left = self.run_left.saturating_sub(1);
        let b = *self.text.get(self.pos)?;
        if b < 0x80 {
            self.pos += 1;
            return Some((CellText::Char(b as char), self.style));
        }
        if self.marks && b == M_STUB {
            self.pos += 1;
            return Some((CellText::Stub, self.style));
        }
        if self.marks && b == M_CLUSTER {
            let start = self.pos + 1;
            let len = self.text[start..].iter().position(|&c| c == M_CLUSTER)?;
            self.pos = start + len + 1;
            let s = std::str::from_utf8(&self.text[start..start + len]).unwrap_or(" ");
            return Some((CellText::Cluster(s), self.style));
        }
        let width = if b >= 0xf0 { 4 } else if b >= 0xe0 { 3 } else { 2 };
        let end = (self.pos + width).min(self.text.len());
        let c = std::str::from_utf8(&self.text[self.pos..end])
            .ok()
            .and_then(|s| s.chars().next())
            .unwrap_or(' ');
        self.pos = end;
        Some((CellText::Char(c), self.style))
    }
}

/// 위로 밀려난 행들. 0 = 가장 옛 행.
pub struct Scrollback {
    rows: VecDeque<PackedRow>,
    limit: usize,
    nbytes: usize,
    dropped: u64,
    scratch: Vec<u8>,
}

impl Scrollback {
    pub fn new(limit: usize) -> Scrollback {
        Scrollback { rows: VecDeque::new(), limit, nbytes: 0, dropped: 0, scratch: Vec::new() }
    }

    pub fn len(&self) -> usize {
        self.rows.len()
    }

    pub fn is_empty(&self) -> bool {
        self.rows.is_empty()
    }

    pub fn limit(&self) -> usize {
        self.limit
    }

    /// 상한에 밀려 맨 위에서 버린 행의 누적 수. 줄지 않고, [`clear`](Self::clear) 는 안 센다.
    /// 절대 행의 원점이 그만큼 내려온 것이라 패널이 차이를 읽어 제 좌표를 당긴다.
    pub fn dropped(&self) -> u64 {
        self.dropped
    }

    pub fn nbytes(&self) -> usize {
        self.nbytes
    }

    pub fn get(&self, i: usize) -> Option<&PackedRow> {
        self.rows.get(i)
    }

    pub fn iter(&self) -> impl DoubleEndedIterator<Item = &PackedRow> + ExactSizeIterator {
        self.rows.iter()
    }

    pub(crate) fn push(
        &mut self,
        row: &Row,
        styles: &StyleTable,
        clusters: &ClusterTable,
        reversed: bool,
    ) {
        if self.limit == 0 {
            self.dropped += 1;
            return;
        }
        let packed = PackedRow::pack(row, styles, clusters, reversed, &mut self.scratch);
        if self.rows.len() >= self.limit {
            self.drop_oldest();
        }
        self.nbytes += packed.nbytes();
        self.rows.push_back(packed);
        let budget = self.limit.saturating_mul(ROW_BUDGET);
        while self.nbytes > budget && self.rows.len() > 1 {
            self.drop_oldest();
        }
    }

    pub(crate) fn newest(&self) -> Option<&PackedRow> {
        self.rows.back()
    }

    /// 마지막에 넣은 행을 도로 뺀다.
    pub(crate) fn pop_newest(&mut self) {
        if let Some(r) = self.rows.pop_back() {
            self.nbytes -= r.nbytes();
        }
    }

    fn drop_oldest(&mut self) {
        if let Some(old) = self.rows.pop_front() {
            self.nbytes -= old.nbytes();
            self.dropped += 1;
        }
    }

    pub fn clear(&mut self) {
        self.rows = VecDeque::new();
        self.nbytes = 0;
    }
}
