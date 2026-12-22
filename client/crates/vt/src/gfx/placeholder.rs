//! kitty 유니코드 플레이스홀더(`U=1`) — 셀 글자를 그림 조각으로 읽는 법. 정본 `kittyplaceholder.py`.
//!
//! 앱은 그림을 가상 배치로만 만들고, 설 자리에 `U+10EEEE` + 결합 분음 부호(줄·열·id 최상위 바이트)를
//! 찍는다. 전경색 = 그림 id 아래 24 비트, 밑줄색 = 배치 id. 서버가 그 칸들을 읽어 보통 배치로 바꾼다.
//!
//! 화면은 칸마다 [`PhCell::parse`] 를 불러 `Some` 인 것만 모아 넘긴다 — 이 모듈은 격자 모양을 모른다.

use super::palette::FG_BG_256;

pub const PLACEHOLDER: char = '\u{10EEEE}';

/// 줄·열 번호 분음 부호(차례 = 번호 · 오름차순). 출처와 뽑은 규칙은 정본 머리말(Unicode 데이터).
#[rustfmt::skip]
pub const DIACRITICS: [u32; 297] = [
    0x0305, 0x030D, 0x030E, 0x0310, 0x0312, 0x033D, 0x033E, 0x033F, 0x0346, 0x034A,
    0x034B, 0x034C, 0x0350, 0x0351, 0x0352, 0x0357, 0x035B, 0x0363, 0x0364, 0x0365,
    0x0366, 0x0367, 0x0368, 0x0369, 0x036A, 0x036B, 0x036C, 0x036D, 0x036E, 0x036F,
    0x0483, 0x0484, 0x0485, 0x0486, 0x0487, 0x0592, 0x0593, 0x0594, 0x0595, 0x0597,
    0x0598, 0x0599, 0x059C, 0x059D, 0x059E, 0x059F, 0x05A0, 0x05A1, 0x05A8, 0x05A9,
    0x05AB, 0x05AC, 0x05AF, 0x05C4, 0x0610, 0x0611, 0x0612, 0x0613, 0x0614, 0x0615,
    0x0616, 0x0617, 0x0657, 0x0658, 0x0659, 0x065A, 0x065B, 0x065D, 0x065E, 0x06D6,
    0x06D7, 0x06D8, 0x06D9, 0x06DA, 0x06DB, 0x06DC, 0x06DF, 0x06E0, 0x06E1, 0x06E2,
    0x06E4, 0x06E7, 0x06E8, 0x06EB, 0x06EC, 0x0730, 0x0732, 0x0733, 0x0735, 0x0736,
    0x073A, 0x073D, 0x073F, 0x0740, 0x0741, 0x0743, 0x0745, 0x0747, 0x0749, 0x074A,
    0x07EB, 0x07EC, 0x07ED, 0x07EE, 0x07EF, 0x07F0, 0x07F1, 0x07F3, 0x0816, 0x0817,
    0x0818, 0x0819, 0x081B, 0x081C, 0x081D, 0x081E, 0x081F, 0x0820, 0x0821, 0x0822,
    0x0823, 0x0825, 0x0826, 0x0827, 0x0829, 0x082A, 0x082B, 0x082C, 0x082D, 0x0951,
    0x0953, 0x0954, 0x0F82, 0x0F83, 0x0F86, 0x0F87, 0x135D, 0x135E, 0x135F, 0x17DD,
    0x193A, 0x1A17, 0x1A75, 0x1A76, 0x1A77, 0x1A78, 0x1A79, 0x1A7A, 0x1A7B, 0x1A7C,
    0x1B6B, 0x1B6D, 0x1B6E, 0x1B6F, 0x1B70, 0x1B71, 0x1B72, 0x1B73, 0x1CD0, 0x1CD1,
    0x1CD2, 0x1CDA, 0x1CDB, 0x1CE0, 0x1DC0, 0x1DC1, 0x1DC3, 0x1DC4, 0x1DC5, 0x1DC6,
    0x1DC7, 0x1DC8, 0x1DC9, 0x1DCB, 0x1DCC, 0x1DD1, 0x1DD2, 0x1DD3, 0x1DD4, 0x1DD5,
    0x1DD6, 0x1DD7, 0x1DD8, 0x1DD9, 0x1DDA, 0x1DDB, 0x1DDC, 0x1DDD, 0x1DDE, 0x1DDF,
    0x1DE0, 0x1DE1, 0x1DE2, 0x1DE3, 0x1DE4, 0x1DE5, 0x1DE6, 0x1DFE, 0x20D0, 0x20D1,
    0x20D4, 0x20D5, 0x20D6, 0x20D7, 0x20DB, 0x20DC, 0x20E1, 0x20E7, 0x20E9, 0x20F0,
    0x2CEF, 0x2CF0, 0x2CF1, 0x2DE0, 0x2DE1, 0x2DE2, 0x2DE3, 0x2DE4, 0x2DE5, 0x2DE6,
    0x2DE7, 0x2DE8, 0x2DE9, 0x2DEA, 0x2DEB, 0x2DEC, 0x2DED, 0x2DEE, 0x2DEF, 0x2DF0,
    0x2DF1, 0x2DF2, 0x2DF3, 0x2DF4, 0x2DF5, 0x2DF6, 0x2DF7, 0x2DF8, 0x2DF9, 0x2DFA,
    0x2DFB, 0x2DFC, 0x2DFD, 0x2DFE, 0x2DFF, 0xA66F, 0xA67C, 0xA67D, 0xA6F0, 0xA6F1,
    0xA8E0, 0xA8E1, 0xA8E2, 0xA8E3, 0xA8E4, 0xA8E5, 0xA8E6, 0xA8E7, 0xA8E8, 0xA8E9,
    0xA8EA, 0xA8EB, 0xA8EC, 0xA8ED, 0xA8EE, 0xA8EF, 0xA8F0, 0xA8F1, 0xAAB0, 0xAAB2,
    0xAAB3, 0xAAB7, 0xAAB8, 0xAABE, 0xAABF, 0xAAC1, 0xFE20, 0xFE21, 0xFE22, 0xFE23,
    0xFE24, 0xFE25, 0xFE26, 0x10A0F, 0x10A38, 0x1D185, 0x1D186, 0x1D187, 0x1D188, 0x1D189,
    0x1D1AA, 0x1D1AB, 0x1D1AC, 0x1D1AD, 0x1D242, 0x1D243, 0x1D244,
];

/// 셀의 색. 격자는 `38;5;n` 을 팔레트의 RGB 로 담아 번호를 잃는다 — 그래서 [`PhColor::Rgb`] 는
/// «트루컬러 값» 과 «그 RGB 를 갖는 팔레트 번호» 를 다 후보로 낸다.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash)]
pub enum PhColor {
    #[default]
    Default,
    /// 기본 16 색 이름(`30`~`37`·`90`~`97`)의 256 색 번호.
    Named(u8),
    /// `0xRRGGBB`.
    Rgb(u32),
}

impl PhColor {
    /// 정본 격자의 색 글(`default` · 이름 · 6 자리 hex)에서.
    pub fn from_name(s: &str) -> Self {
        const NAMES: [&str; 8] =
            ["black", "red", "green", "brown", "blue", "magenta", "cyan", "white"];
        let find = |s: &str| NAMES.iter().position(|n| *n == s).map(|i| i as u8);
        if let Some(i) = find(s) {
            return Self::Named(i);
        }
        if let Some(i) = s.strip_prefix("bright").and_then(find) {
            return Self::Named(i + 8);
        }
        if s.len() == 6 && s.bytes().all(|b| b.is_ascii_hexdigit()) {
            return u32::from_str_radix(s, 16).map_or(Self::Default, Self::Rgb);
        }
        Self::Default
    }

    /// 그 색이 뜻할 수 있는 id 후보(앞이 먼저).
    pub(crate) fn ids(self) -> Vec<u32> {
        match self {
            Self::Default => Vec::new(),
            Self::Named(i) => vec![u32::from(i)],
            Self::Rgb(v) => {
                let pal = (0..256u32).filter(|i| FG_BG_256[*i as usize] == v && *i != v);
                std::iter::once(v).chain(pal).collect()
            }
        }
    }
}

/// 플레이스홀더 칸 하나(잇기 규칙을 적용하기 전). 빠진 번호는 `None`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PhCell {
    pub x: i64,
    pub fg: PhColor,
    pub ul: PhColor,
    pub row: Option<u16>,
    pub col: Option<u16>,
    pub msb: Option<u16>,
}

impl PhCell {
    /// 셀 글이 플레이스홀더면 해석한다. 분음 부호가 아닌 글자를 만나면 거기서 멈춘다.
    pub fn parse(x: i64, data: &str, fg: PhColor, ul: PhColor) -> Option<Self> {
        let rest = data.strip_prefix(PLACEHOLDER)?;
        let mut out = [None; 3];
        for (slot, ch) in out.iter_mut().zip(rest.chars()) {
            match DIACRITICS.binary_search(&(ch as u32)) {
                Ok(i) => *slot = Some(i as u16),
                Err(_) => break,
            }
        }
        Some(Self { x, fg, ul, row: out[0], col: out[1], msb: out[2] })
    }
}

/// 잇기 규칙을 적용한 칸.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Scanned {
    pub x: i64,
    pub fg: PhColor,
    pub ul: PhColor,
    pub row: i64,
    pub col: i64,
    pub msb: u32,
}

/// 한 행의 칸들(순서 무관) → 왼쪽 잇기 규칙을 적용한 값(열 오름차순).
pub(crate) fn scan_line(cells: &[PhCell], columns: i64) -> Vec<Scanned> {
    let mut cells: Vec<&PhCell> = cells.iter().filter(|c| (0..columns).contains(&c.x)).collect();
    cells.sort_by_key(|c| c.x);
    let mut out: Vec<Scanned> = Vec::with_capacity(cells.len());
    for c in cells {
        let (mut row, mut col) = (c.row.map(i64::from), c.col.map(i64::from));
        let mut msb = c.msb.map(u32::from);
        if let Some(p) = out.last().filter(|p| {
            p.x == c.x - 1
                && p.fg == c.fg
                && p.ul == c.ul
                && row.is_none_or(|r| r == p.row)
                && msb.is_none_or(|m| m == p.msb)
        }) {
            row = row.or(Some(p.row));
            col = col.or(Some(p.col + 1));
            msb = msb.or(Some(p.msb));
        }
        out.push(Scanned {
            x: c.x,
            fg: c.fg,
            ul: c.ul,
            row: row.unwrap_or(0),
            col: col.unwrap_or(0),
            msb: msb.unwrap_or(0),
        });
    }
    out
}

/// 가상 배치의 상자(칸) — `c`/`r` 중 빠진 것은 그림 종횡비로 채운다.
pub(crate) fn box_size(cols: i64, rows: i64, sw: i64, sh: i64, cell: (i64, i64)) -> (i64, i64) {
    let ceil = |a: i128, b: i128| -> i64 {
        let v = (a + b - 1) / b.max(1);
        i64::try_from(v).unwrap_or(i64::MAX).max(1)
    };
    let (cw, ch) = (i128::from(cell.0), i128::from(cell.1));
    let (sw, sh) = (i128::from(sw), i128::from(sh));
    match (cols, rows) {
        (0, 0) => (ceil(sw, cw), ceil(sh, ch)),
        (c, 0) => (c, ceil(i128::from(c) * cw * sh, sw * ch)),
        (0, r) => (ceil(i128::from(r) * ch * sw, sh * cw), r),
        both => both,
    }
}

/// 상자 안 `row` 줄 · `[col0, col0+n)` 열이 덮는 그림 조각 → (앞에서 뺀 칸, 칸 수, src). 상자 밖이나
/// 여백에만 걸친 칸은 빼고, 남는 것이 없으면 `None`.
pub fn tile(
    src: [i64; 4],
    bx: (i64, i64),
    cell: (i64, i64),
    row: i64,
    col0: i64,
    n: i64,
) -> Option<(i64, i64, [i64; 4])> {
    let [sx, sy, sw, sh] = src;
    let (cols, rows) = bx;
    if !(0..rows).contains(&row) || sw <= 0 || sh <= 0 {
        return None;
    }
    let (mut lo, mut hi) = (col0.max(0), (col0 + n).min(cols));
    if lo >= hi {
        return None;
    }
    let (bw, bh) = ((cols * cell.0) as f64, (rows * cell.1) as f64);
    let (fw, fh) = (sw as f64, sh as f64);
    let s = (bw / fw).min(bh / fh);
    let ox = (bw - fw * s) / 2.0;
    let oy = (bh - fh * s) / 2.0;
    // 파이썬 round() 는 반을 짝수로 보낸다.
    let edge = |k: i64, px: i64, o: f64, start: i64, len: i64| {
        let v = (((k * px) as f64 - o) / s).round_ties_even() as i64;
        start.saturating_add(v).clamp(start, start + len)
    };
    let ex = |k: i64| edge(k, cell.0, ox, sx, sw);
    let ey = |k: i64| edge(k, cell.1, oy, sy, sh);
    let (y0, y1) = (ey(row), ey(row + 1));
    if y1 <= y0 {
        return None;
    }
    while lo < hi && ex(lo + 1) <= ex(lo) {
        lo += 1;
    }
    while hi > lo && ex(hi) <= ex(hi - 1) {
        hi -= 1;
    }
    if lo >= hi {
        return None;
    }
    let (x0, x1) = (ex(lo), ex(hi));
    Some((lo - col0, hi - lo, [x0, y0, (x1 - x0).max(1), (y1 - y0).max(1)]))
}
