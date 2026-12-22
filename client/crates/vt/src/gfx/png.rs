//! 상한 있는 PNG → RGBA 해독. 정본 `pngdecode.py`.
//!
//! 정지 그림은 풀지 않는다 — [`size`] 가 시그니처·청크 구조·CRC·IHDR·IDAT·IEND 만 재고 원본 바이트를
//! 클라에 넘긴다. 픽셀이 필요한 자리(애니메이션 프레임·합성)만 [`decode_rgba`] 를 부른다.
//! 색 유형 0·2·3·4·6, 비트 깊이 1~16, Adam7, 필터 5종을 받는다.

use super::command::{InflateError, Inflater};
use super::{GfxError, MAX_SIDE, Result};

const SIG: &[u8] = b"\x89PNG\r\n\x1a\n";
const ADAM7: [(usize, usize, usize, usize); 7] = [
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
];

/// 풀어도 되는 픽셀 수.
pub const MAX_PIXELS: u64 = 1 << 20;
/// 풀어도 되는 PNG 파일 바이트.
pub const MAX_BYTES: usize = 16 << 20;
const MAX_CHUNKS: usize = 4096;
/// 느린 필터(3·4)가 지나는 바이트 상한. Rust 에서는 느리지 않지만 정본과 같은 그림을 받도록 둔다.
const MAX_SLOW_BYTES: usize = 1 << 18;

const fn bad(msg: &'static str) -> GfxError {
    GfxError::new("EINVAL", msg)
}

const fn big(msg: &'static str) -> GfxError {
    GfxError::new("EFBIG", msg)
}

struct Chunks<'a> {
    rest: &'a [u8],
    started: bool,
}

fn be32(b: &[u8]) -> Option<u32> {
    Some(u32::from_be_bytes(b.get(..4)?.try_into().ok()?))
}

impl<'a> Chunks<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { rest: data, started: false }
    }

    /// 다음 청크 (종류, 자료). 시그니처도 여기서 처음 잰다(정본의 제너레이터와 같은 차례).
    fn next(&mut self) -> Result<Option<([u8; 4], &'a [u8])>> {
        const TRUNCATED: GfxError = bad("truncated PNG");
        if !self.started {
            self.rest = self.rest.strip_prefix(SIG).ok_or(bad("not a PNG"))?;
            self.started = true;
        }
        if self.rest.is_empty() {
            return Ok(None);
        }
        if self.rest.len() < 12 {
            return Err(TRUNCATED);
        }
        let len = be32(self.rest).ok_or(TRUNCATED)? as usize;
        let body = self.rest.get(4..).ok_or(TRUNCATED)?; // 종류 + 자료 + CRC
        if len > 0x7FFF_FFFF || body.len() - 4 < 4 || len > body.len() - 8 {
            return Err(TRUNCATED);
        }
        let (tagged, tail) = body.split_at(4 + len);
        let mut crc = flate2::Crc::new();
        crc.update(tagged);
        if be32(tail) != Some(crc.sum()) {
            return Err(bad("bad PNG checksum"));
        }
        self.rest = &tail[4..];
        Ok(Some(([tagged[0], tagged[1], tagged[2], tagged[3]], &tagged[4..])))
    }
}

struct Header {
    w: u32,
    h: u32,
    depth: usize,
    color: u8,
    interlaced: bool,
}

fn channels(color: u8) -> usize {
    match color {
        2 => 3,
        4 => 2,
        6 => 4,
        _ => 1,
    }
}

fn header(chunks: &mut Chunks) -> Result<Header> {
    let missing = bad("PNG IHDR missing");
    let Some((kind, d)) = chunks.next()? else { return Err(missing) };
    if &kind != b"IHDR" || d.len() != 13 {
        return Err(missing);
    }
    let (w, h) = (be32(d).unwrap_or(0), be32(&d[4..]).unwrap_or(0));
    let (depth, color, comp, filt, inter) = (d[8], d[9], d[10], d[11], d[12]);
    let depth_ok = match color {
        0 => matches!(depth, 1 | 2 | 4 | 8 | 16),
        3 => matches!(depth, 1 | 2 | 4 | 8),
        2 | 4 | 6 => matches!(depth, 8 | 16),
        _ => false,
    };
    if w == 0 || h == 0 || !depth_ok || comp != 0 || filt != 0 || inter > 1 {
        return Err(bad("bad PNG header"));
    }
    Ok(Header { w, h, depth: depth as usize, color, interlaced: inter == 1 })
}

fn check_budget(data: &[u8], w: u32, h: u32) -> Result<()> {
    if data.len() > MAX_BYTES {
        return Err(big("PNG animation input too large"));
    }
    if i64::from(w.max(h)) > MAX_SIDE || u64::from(w) * u64::from(h) > MAX_PIXELS {
        return Err(big("too many PNG animation pixels"));
    }
    Ok(())
}

/// 픽셀을 풀지 않고 겉모양만 재서 (폭, 높이)를 돌려준다. `animation` 이면 청크 끝까지 보는 대신
/// 해독 상한만 잰다(곧 [`decode_rgba`] 가 전부 다시 본다).
pub fn size(data: &[u8], animation: bool) -> Result<(u32, u32)> {
    let mut chunks = Chunks::new(data);
    let Header { w, h, .. } = header(&mut chunks)?;
    if animation {
        check_budget(data, w, h)?;
        return Ok((w, h));
    }
    let (mut idat, mut iend) = (false, false);
    while let Some((kind, _)) = chunks.next()? {
        if iend {
            return Err(bad("data after PNG IEND"));
        }
        idat |= &kind == b"IDAT";
        iend = &kind == b"IEND";
    }
    if !idat || !iend {
        return Err(bad("truncated PNG"));
    }
    Ok((w, h))
}

struct Pass {
    x: usize,
    y: usize,
    dx: usize,
    dy: usize,
    w: usize,
    h: usize,
    rowbytes: usize,
}

fn passes(w: usize, h: usize, bits: usize, interlaced: bool) -> Vec<Pass> {
    let plan: &[_] = if interlaced { &ADAM7 } else { &[(0, 0, 1, 1)] };
    plan.iter()
        .filter(|(x, y, ..)| *x < w && *y < h)
        .map(|&(x, y, dx, dy)| {
            let (pw, ph) = ((w - x).div_ceil(dx), (h - y).div_ceil(dy));
            Pass { x, y, dx, dy, w: pw, h: ph, rowbytes: (pw * bits).div_ceil(8) }
        })
        .collect()
}

struct Inflated {
    raw: Vec<u8>,
    plte: Vec<u8>,
    trns: Option<Vec<u8>>,
}

fn inflate(chunks: &mut Chunks, depth: usize, color: u8, expected: usize) -> Result<Inflated> {
    const EXCESS: GfxError = bad("excess PNG pixel data");
    let mut plte: Option<Vec<u8>> = None;
    let mut trns: Option<Vec<u8>> = None;
    let (mut seen_idat, mut ended_idat, mut iend) = (false, false, false);
    let mut raw = Vec::new();
    let mut inf = Inflater::new();
    let mut count = 1;
    while let Some((kind, chunk)) = chunks.next()? {
        count += 1;
        if count > MAX_CHUNKS {
            return Err(big("too many PNG chunks"));
        }
        if iend {
            return Err(bad("data after PNG IEND"));
        }
        if &kind == b"IDAT" {
            if ended_idat || (color == 3 && plte.is_none()) {
                return Err(bad("bad PNG IDAT order"));
            }
            seen_idat = true;
            match inf.feed(chunk, &mut raw, expected + 1) {
                Ok(0) => {}
                Ok(_) | Err(InflateError::Full) => return Err(EXCESS),
                Err(InflateError::Bad) => return Err(bad("bad PNG zlib data")),
            }
            continue;
        }
        ended_idat = seen_idat;
        match &kind {
            b"PLTE" => {
                let entries = chunk.len() / 3;
                let most = if color == 3 { 1 << depth } else { 256 };
                if seen_idat
                    || plte.is_some()
                    || trns.is_some()
                    || matches!(color, 0 | 4)
                    || chunk.len() % 3 != 0
                    || !(1..=most).contains(&entries)
                {
                    return Err(bad("bad PNG palette"));
                }
                plte = Some(chunk.to_vec());
            }
            b"tRNS" => {
                if seen_idat || trns.is_some() {
                    return Err(bad("bad PNG transparency order"));
                }
                if color == 3 {
                    if plte.as_ref().is_none_or(|p| chunk.len() > p.len() / 3) {
                        return Err(bad("bad PNG palette transparency"));
                    }
                } else if !matches!(color, 0 | 2) || chunk.len() != 2 * channels(color) {
                    return Err(bad("bad PNG transparency"));
                }
                trns = Some(chunk.to_vec());
            }
            b"IEND" => {
                if !chunk.is_empty() {
                    return Err(bad("bad PNG IEND"));
                }
                iend = true;
            }
            k if k[0] & 32 == 0 => return Err(bad("unexpected critical PNG chunk")),
            _ => {}
        }
    }
    if !iend || !inf.eof || raw.len() != expected {
        return Err(bad("truncated PNG pixel data"));
    }
    Ok(Inflated { raw, plte: plte.unwrap_or_default(), trns })
}

fn paeth(a: u8, b: u8, c: u8) -> u8 {
    let (ia, ib, ic) = (i32::from(a), i32::from(b), i32::from(c));
    let (pa, pb, pc) = ((ib - ic).abs(), (ia - ic).abs(), (ia + ib - 2 * ic).abs());
    if pa <= pb && pa <= pc {
        a
    } else if pb <= pc {
        b
    } else {
        c
    }
}

/// 줄 하나의 필터를 제자리에서 푼다. `prev` 는 `row` 와 같은 길이다.
fn unfilter(row: &mut [u8], prev: &[u8], filt: u8, bpp: usize) {
    for i in 0..row.len() {
        let a = if i >= bpp { row[i - bpp] } else { 0 };
        let b = prev[i];
        let c = if i >= bpp { prev[i - bpp] } else { 0 };
        let p = match filt {
            1 => a,
            2 => b,
            3 => ((u16::from(a) + u16::from(b)) / 2) as u8,
            4 => paeth(a, b, c),
            _ => return,
        };
        row[i] = row[i].wrapping_add(p);
    }
}

/// PNG 하나를 RGBA 로 푼다(애니메이션 입력·작업량 상한 안에서).
pub fn decode_rgba(data: &[u8]) -> Result<Vec<u8>> {
    let mut chunks = Chunks::new(data);
    let Header { w, h, depth, color, interlaced } = header(&mut chunks)?;
    check_budget(data, w, h)?;
    let (w, h) = (w as usize, h as usize);
    let nch = channels(color);
    let bits = depth * nch;
    let passes = passes(w, h, bits, interlaced);
    let expected = passes.iter().map(|p| p.h * (p.rowbytes + 1)).sum();
    let Inflated { mut raw, plte, trns } = inflate(&mut chunks, depth, color, expected)?;

    // 픽셀을 만들기 전에 필터 번호와 느린 필터의 일을 먼저 잰다(raw 길이 = expected).
    let (mut pos, mut slow) = (0, 0);
    for p in &passes {
        for _ in 0..p.h {
            match raw[pos] {
                0..=2 => {}
                3 | 4 => slow += p.rowbytes,
                _ => return Err(bad("bad PNG row filter")),
            }
            pos += p.rowbytes + 1;
        }
    }
    if slow > MAX_SLOW_BYTES {
        return Err(big("too much PNG filter work"));
    }

    let entries = plte.len() / 3;
    let levels = (1usize << depth.min(8)) - 1;
    let gray_key = trns.as_ref().filter(|_| color == 0 && depth < 16).map(|t| t[1] as usize & levels);
    let mut rgba = vec![0u8; w * h * 4];
    let bpp = bits.div_ceil(8).max(1);
    let step = if depth == 16 { 2 } else { 1 };
    let mut pos = 0;
    for p in &passes {
        let mut prev = vec![0u8; p.rowbytes];
        for j in 0..p.h {
            let filt = raw[pos];
            let row = &mut raw[pos + 1..pos + 1 + p.rowbytes];
            unfilter(row, &prev, filt, bpp);
            prev.copy_from_slice(row);
            pos += p.rowbytes + 1;
            for i in 0..p.w {
                let px = if depth < 8 {
                    let bit = i * depth;
                    let v = (prev[bit / 8] >> (8 - depth - bit % 8)) as usize & levels;
                    small_sample(v, color, levels, gray_key, &plte, entries, trns.as_deref())?
                } else {
                    let s = &prev[i * nch * step..(i + 1) * nch * step];
                    match color {
                        3 => small_sample(
                            s[0] as usize, color, levels, None, &plte, entries, trns.as_deref(),
                        )?,
                        0 if depth == 8 => {
                            small_sample(s[0] as usize, color, levels, gray_key, &[], 0, None)?
                        }
                        4 => [s[0], s[0], s[0], s[step]],
                        6 => [s[0], s[step], s[2 * step], s[3 * step]],
                        _ => {
                            // 색 유형 0(16비트)·2 의 투명색은 원래 표본(바이트 전부)과 견준다.
                            let clear = trns.as_ref().is_some_and(|t| {
                                if step == 2 { s == &t[..] } else { s.iter().eq(t.iter().skip(1).step_by(2)) }
                            });
                            let a = if clear { 0 } else { 255 };
                            if color == 0 { [s[0], s[0], s[0], a] } else { [s[0], s[step], s[2 * step], a] }
                        }
                    }
                };
                let at = ((p.y + j * p.dy) * w + p.x + i * p.dx) * 4;
                rgba[at..at + 4].copy_from_slice(&px);
            }
        }
    }
    Ok(rgba)
}

/// 회색조(16비트 미만)·팔레트 표본 하나 → RGBA.
fn small_sample(
    v: usize,
    color: u8,
    levels: usize,
    gray_key: Option<usize>,
    plte: &[u8],
    entries: usize,
    trns: Option<&[u8]>,
) -> Result<[u8; 4]> {
    if color == 3 {
        if v >= entries {
            return Err(bad("bad PNG palette index"));
        }
        let a = trns.and_then(|t| t.get(v)).copied().unwrap_or(255);
        return Ok([plte[v * 3], plte[v * 3 + 1], plte[v * 3 + 2], a]);
    }
    let g = (v * 255 / levels) as u8;
    Ok([g, g, g, if gray_key == Some(v) { 0 } else { 255 }])
}
