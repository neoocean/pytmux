//! sixel 해독 — DCS `q` 본문을 흘러오는 대로 받아 RGBA 로 푼다. 정본 `sixelgfx.py`.
//!
//! 토크나이저는 `ESC P <P1>;<P2>;<P3> q` 머리를 보면 [`SixelDecoder::new`] 로 하나 만들고, 본문을
//! [`SixelDecoder::feed`] 로 조각조각 먹인 뒤 ST 에서 [`SixelDecoder::finish`] 를 부른다. 조각이
//! 어디서 끊겨도 결과가 같다. `feed` 는 실패하지 않는다 — 오류를 담아 두고 나머지를 버린다.
//!
//! 상한(값은 정본 그대로): 한 변 [`MAX_SIDE`] · 본문 [`MAX_INPUT`] · 칠하기 일 [`MAX_WORK`] ·
//! 숫자 9 자리. 넘으면 그 그림은 통째로 실패한다. 메모리는 칠한 범위만큼만 잡는다.

use super::{GfxError, MAX_IMAGE_BYTES, MAX_SIDE, Result};

pub const MAX_INPUT: usize = 4 << 20;
pub const MAX_WORK: usize = 6_000_000;
pub const MAX_REGISTERS: usize = 256;
const MAX_DIGITS: usize = 9;
/// 명령 하나의 매개변수 글 길이 상한 — 9 자리 숫자 다섯과 세미콜론 넷.
const MAX_PARAM_TEXT: usize = 5 * MAX_DIGITS + 4;
const SIDE: usize = MAX_SIDE as usize;

const TOO_LARGE: GfxError = GfxError::new("EFBIG", "image too large");
const PARAM_TOO_LARGE: GfxError = GfxError::new("EFBIG", "sixel parameter too large");

/// VT340 기본 팔레트(0..15 · RGB 백분율).
const VT340: [(u32, u32, u32); 16] = [
    (0, 0, 0),
    (20, 20, 80),
    (80, 13, 13),
    (20, 80, 20),
    (80, 20, 80),
    (20, 80, 80),
    (80, 80, 20),
    (53, 53, 53),
    (26, 26, 26),
    (33, 33, 60),
    (60, 26, 26),
    (33, 60, 33),
    (60, 33, 60),
    (33, 60, 60),
    (60, 60, 33),
    (80, 80, 80),
];

type Rgba = [u8; 4];

fn pct(v: u32) -> u8 {
    (v.min(100) * 255 / 100) as u8
}

fn rgb_pct(r: u32, g: u32, b: u32) -> Rgba {
    [pct(r), pct(g), pct(b), 255]
}

/// 파이썬 `colorsys.hls_to_rgb` 그대로(식의 차례까지 — 끝자리가 갈리지 않게).
fn hls(h: u32, l: u32, s: u32) -> Rgba {
    const ONE_THIRD: f64 = 1.0 / 3.0;
    const ONE_SIXTH: f64 = 1.0 / 6.0;
    const TWO_THIRD: f64 = 2.0 / 3.0;
    // DEC 의 색상각은 파랑=0 · 빨강=120 · 초록=240 이라 표준(빨강=0)으로 240 돌린다.
    let h = f64::from((h % 360 + 240) % 360) / 360.0;
    let l = f64::from(l.min(100)) / 100.0;
    let s = f64::from(s.min(100)) / 100.0;
    let byte = |v: f64| (v * 255.0).round_ties_even() as u8;
    if s == 0.0 {
        return [byte(l), byte(l), byte(l), 255];
    }
    let m2 = if l <= 0.5 { l * (1.0 + s) } else { l + s - (l * s) };
    let m1 = 2.0 * l - m2;
    let v = |hue: f64| {
        let hue = hue.rem_euclid(1.0);
        if hue < ONE_SIXTH {
            m1 + (m2 - m1) * hue * 6.0
        } else if hue < 0.5 {
            m2
        } else if hue < TWO_THIRD {
            m1 + (m2 - m1) * (TWO_THIRD - hue) * 6.0
        } else {
            m1
        }
    };
    [byte(v(h + ONE_THIRD)), byte(v(h)), byte(v(h - ONE_THIRD)), 255]
}

/// `1;2;;3` → [1, 2, 0, 3].
fn nums(text: &[u8]) -> Result<Vec<u32>> {
    if text.len() > MAX_PARAM_TEXT {
        return Err(PARAM_TOO_LARGE);
    }
    text.split(|b| *b == b';').map(|p| number(p, PARAM_TOO_LARGE)).collect()
}

/// 9 자리까지의 숫자(빈 글 = 0). u32 에 늘 든다.
fn number(digits: &[u8], err: GfxError) -> Result<u32> {
    if digits.len() > MAX_DIGITS {
        return Err(err);
    }
    Ok(digits.iter().fold(0, |n, b| n * 10 + u32::from(b - b'0')))
}

/// 조각 끝에 걸린 미완성 명령(`#…` · `"…` · `!…`)이 시작하는 자리.
fn tail_start(s: &[u8]) -> Option<usize> {
    let mut i = s.len();
    while i > 0 && (s[i - 1].is_ascii_digit() || s[i - 1] == b';') {
        i -= 1;
    }
    let at = i.checked_sub(1)?;
    match s[at] {
        b'#' | b'"' => Some(at),
        b'!' if !s[i..].contains(&b';') => Some(at),
        _ => None,
    }
}

/// 다 푼 그림.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SixelImage {
    pub width: u32,
    pub height: u32,
    pub rgba: Vec<u8>,
}

#[derive(Debug)]
pub struct SixelDecoder {
    transparent: bool,
    /// 세로 배율(비트 하나가 칠하는 픽셀 줄 수).
    pan: usize,
    /// 가로 배율.
    pad: usize,
    palette: Vec<Rgba>,
    fill: Rgba,
    color: Rgba,
    /// 픽셀 줄마다 RGBA(칠한 데까지만).
    rows: Vec<Vec<u8>>,
    x: usize,
    /// 지금 띠의 맨 위 픽셀 줄.
    band: usize,
    width: usize,
    raster: (usize, usize),
    painted: bool,
    size: usize,
    work: usize,
    carry: Vec<u8>,
    error: Option<GfxError>,
    finished: bool,
}

impl SixelDecoder {
    /// `params` = DCS 의 P1;P2;P3(빠진 것은 0).
    pub fn new(params: &[i64]) -> Self {
        let p = |i: usize| params.get(i).copied().unwrap_or(0);
        let mut palette: Vec<Rgba> = VT340.iter().map(|&(r, g, b)| rgb_pct(r, g, b)).collect();
        palette.resize(MAX_REGISTERS, [0, 0, 0, 255]);
        let transparent = p(1) == 1;
        Self {
            transparent,
            pan: match p(0) {
                2 => 5,
                3 | 4 => 3,
                7..=9 => 1,
                _ => 2,
            },
            pad: 1,
            fill: if transparent { [0; 4] } else { palette[0] },
            color: palette[0],
            palette,
            rows: Vec::new(),
            x: 0,
            band: 0,
            width: 0,
            raster: (0, 0),
            painted: false,
            size: 0,
            work: 0,
            carry: Vec::new(),
            error: None,
            finished: false,
        }
    }

    /// 담아 둔 오류(있으면 이 그림은 실패다).
    pub fn error(&self) -> Option<GfxError> {
        self.error
    }

    pub fn feed(&mut self, s: &[u8]) {
        if self.error.is_some() || self.finished || s.is_empty() {
            return;
        }
        self.size = self.size.saturating_add(s.len());
        if self.size > MAX_INPUT {
            self.fail(GfxError::new("EFBIG", "sixel data too long"));
            return;
        }
        let joined;
        let mut s = s;
        if !self.carry.is_empty() {
            let mut c = std::mem::take(&mut self.carry);
            c.extend_from_slice(s);
            joined = c;
            s = &joined;
        }
        if let Some(at) = tail_start(s) {
            if s.len() - at > 1 + MAX_PARAM_TEXT {
                self.fail(PARAM_TOO_LARGE); // 숫자만 끝없이 — 명령이 아니다
                return;
            }
            self.carry = s[at..].to_vec();
            s = &s[..at];
        }
        if let Err(e) = self.parse(s) {
            self.fail(e);
        }
    }

    /// ST 가 왔다 — 남은 조각을 마저 읽고 그림을 낸다. 칠한 것이 없으면 `None`.
    pub fn finish(&mut self) -> Result<Option<SixelImage>> {
        if !self.finished {
            self.finished = true;
            let tail = std::mem::take(&mut self.carry);
            if self.error.is_none()
                && let Err(e) = self.parse(&tail)
            {
                self.fail(e);
            }
        }
        self.take_result()
    }

    fn fail(&mut self, e: GfxError) {
        self.error = Some(e);
        self.rows = Vec::new(); // 모은 픽셀도 즉시 놓는다
        self.carry = Vec::new();
    }

    fn parse(&mut self, s: &[u8]) -> Result<()> {
        let mut i = 0;
        while let Some(&b) = s.get(i) {
            i += 1;
            let args = |semi: bool| {
                let n = s[i..].iter().take_while(|b| b.is_ascii_digit() || (semi && **b == b';'));
                i + n.count()
            };
            match b {
                b'?'..=b'~' => self.sixel(b - b'?', 1)?,
                b'!' => {
                    let end = args(false);
                    let n = number(&s[i..end], GfxError::new("EFBIG", "sixel repeat too large"))?;
                    i = end;
                    // 데이터 글자가 없으면 반복할 것이 없어 무시한다.
                    if let Some(&c @ b'?'..=b'~') = s.get(i) {
                        i += 1;
                        self.sixel(c - b'?', n.max(1) as usize)?;
                    }
                }
                b'#' => {
                    let end = args(true);
                    let n = nums(&s[i..end])?;
                    i = end;
                    self.set_color(&n);
                }
                b'"' => {
                    let end = args(true);
                    let n = nums(&s[i..end])?;
                    i = end;
                    self.set_raster(&n)?;
                }
                b'$' => self.x = 0,
                b'-' => {
                    self.x = 0;
                    self.band += 6 * self.pan;
                    if self.band >= SIDE {
                        return Err(TOO_LARGE);
                    }
                }
                _ => {}
            }
        }
        Ok(())
    }

    fn set_color(&mut self, n: &[u32]) {
        let idx = n.first().copied().unwrap_or(0) as usize % MAX_REGISTERS;
        if let [_, u, a, b, c, ..] = *n {
            match u {
                1 => self.palette[idx] = hls(a, b, c),
                2 => self.palette[idx] = rgb_pct(a, b, c),
                _ => {} // 그 밖의 좌표계는 무시(스펙)
            }
        }
        self.color = self.palette[idx];
    }

    fn set_raster(&mut self, n: &[u32]) -> Result<()> {
        let at = |i: usize| n.get(i).copied().unwrap_or(0) as usize;
        if !self.painted {
            if at(0) != 0 {
                self.pan = at(0).min(5);
            }
            if at(1) != 0 {
                self.pad = at(1).min(5);
            }
        }
        let (w, h) = (at(2).saturating_mul(self.pad), at(3).saturating_mul(self.pan));
        if w > SIDE || h > SIDE {
            return Err(TOO_LARGE);
        }
        self.raster = (w, h);
        Ok(())
    }

    /// 데이터 값 `v`(6 비트 · 낮은 비트가 위)를 `n` 번 칠한다.
    fn sixel(&mut self, v: u8, n: usize) -> Result<()> {
        let (x0, x1) = (self.x, self.x.saturating_add(n.saturating_mul(self.pad)));
        if x1 > SIDE {
            return Err(TOO_LARGE);
        }
        self.x = x1;
        self.work += 1 + v.count_ones() as usize * self.pan;
        if self.work > MAX_WORK {
            return Err(GfxError::new("EFBIG", "sixel data too complex"));
        }
        if v == 0 {
            return Ok(());
        }
        let top = self.band + (v.ilog2() as usize + 1) * self.pan;
        if top > SIDE {
            return Err(TOO_LARGE);
        }
        if self.rows.len() < top {
            self.rows.resize_with(top, Vec::new);
        }
        let (a, b) = (x0 * 4, x1 * 4);
        for bit in (0..6).filter(|bit| v >> bit & 1 == 1) {
            let y = self.band + bit * self.pan;
            for row in &mut self.rows[y..y + self.pan] {
                while row.len() < a {
                    row.extend_from_slice(&self.fill);
                }
                if row.len() < b {
                    row.resize(b, 0);
                }
                for px in row[a..b].chunks_exact_mut(4) {
                    px.copy_from_slice(&self.color);
                }
            }
        }
        self.width = self.width.max(x1);
        self.painted = true;
        Ok(())
    }

    fn take_result(&mut self) -> Result<Option<SixelImage>> {
        if let Some(e) = self.error {
            return Err(e);
        }
        if !self.painted {
            return Ok(None);
        }
        let (mut w, mut h) = (self.width, self.rows.len());
        if !self.transparent {
            // 불투명이면 래스터 속성의 크기가 바닥이다.
            w = w.max(self.raster.0);
            h = h.max(self.raster.1);
        }
        if w * h * 4 > MAX_IMAGE_BYTES {
            return Err(TOO_LARGE);
        }
        let stride = w * 4;
        let rows = std::mem::take(&mut self.rows);
        self.painted = false; // 결과는 한 번만 낸다
        let mut rgba = Vec::with_capacity(stride * h);
        for y in 0..h {
            let row = rows.get(y).map_or(&[][..], |r| &r[..r.len().min(stride)]);
            rgba.extend_from_slice(row);
            for _ in 0..(stride - row.len()) / 4 {
                rgba.extend_from_slice(&self.fill);
            }
        }
        Ok(Some(SixelImage { width: w as u32, height: h as u32, rgba }))
    }
}
