//! APC `G` 본문 해석 — 제어 키 · base64 · `o=z` · 포맷 검증 · 기능 질의의 답.

use std::collections::BTreeMap;
use std::fmt::Write as _;

use base64::Engine as _;
use base64::alphabet;
use base64::engine::{DecodePaddingMode, GeneralPurpose, GeneralPurposeConfig};
use flate2::{Decompress, FlushDecompress, Status};

use super::{GfxError, MAX_ENCODED, MAX_IMAGE_BYTES, MAX_SIDE, Result, palette, png};

/// 제어 키의 값 — 정수이거나 한 글자.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Val {
    Int(i64),
    Char(char),
}

/// 제어 키 묶음. 없는 키는 정본의 `keys.get(k, 0)` 처럼 0 으로 읽는다.
#[derive(Clone, Debug, Default)]
pub struct Keys(pub(crate) BTreeMap<char, Val>);

impl Keys {
    pub fn int(&self, k: char) -> i64 {
        match self.0.get(&k) {
            Some(Val::Int(v)) => *v,
            _ => 0,
        }
    }

    pub fn ch(&self, k: char) -> Option<char> {
        match self.0.get(&k) {
            Some(Val::Char(c)) => Some(*c),
            _ => None,
        }
    }

    pub fn has(&self, k: char) -> bool {
        self.0.contains_key(&k)
    }

    /// 있으면 그 값, 없으면 `default`(0 을 «없음» 과 가르는 자리용).
    pub(crate) fn int_or(&self, k: char, default: i64) -> i64 {
        if self.has(k) { self.int(k) } else { default }
    }

    pub(crate) fn set_int(&mut self, k: char, v: i64) {
        self.0.insert(k, Val::Int(v));
    }
}

const MALFORMED: GfxError = GfxError::new("EINVAL", "malformed control data");
const OUT_OF_RANGE: GfxError = GfxError::new("EINVAL", "value out of range");
const TOO_LARGE: GfxError = GfxError::new("EFBIG", "image too large");
pub(crate) const MAX_U32: i64 = u32::MAX as i64;

/// 파이썬 `int(v, 10)` 이 받는 글(앞뒤 공백 · 부호 · 숫자 사이의 `_`). 바깥 `None` = 숫자가
/// 아니다, 안쪽 `None` = i64 를 넘는다.
fn py_int(v: &str) -> Option<Option<i64>> {
    let v = v.trim_matches(|c: char| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c));
    let (neg, digits) = match v.as_bytes().first()? {
        b'-' => (true, &v[1..]),
        b'+' => (false, &v[1..]),
        _ => (false, v),
    };
    let mut n: Option<i64> = Some(0);
    let mut count = 0usize;
    let mut last_digit = false;
    for b in digits.bytes() {
        match b {
            b'0'..=b'9' => {
                n = n.and_then(|n| n.checked_mul(10)?.checked_add(i64::from(b - b'0')));
                count += 1;
                last_digit = true;
            }
            b'_' if last_digit => last_digit = false,
            _ => return None,
        }
    }
    // 4300 자리를 넘는 글은 파이썬이 변환 자체를 거절한다(ValueError).
    if !last_digit || count > 4300 {
        return None;
    }
    Some(n.map(|n| if neg { -n } else { n }))
}

/// `k=v,k=v;payload` → (키, 본문).
pub fn parse_command(body: &str) -> Result<(Keys, &str)> {
    let (ctrl, payload) = body.split_once(';').unwrap_or((body, ""));
    let mut keys = Keys::default();
    for item in ctrl.split(',').filter(|i| !i.is_empty()) {
        let (k, v) = item.split_once('=').ok_or(MALFORMED)?;
        let mut kc = k.chars();
        let (Some(k), None) = (kc.next(), kc.next()) else { return Err(MALFORMED) };
        if v.is_empty() {
            return Err(MALFORMED);
        }
        if matches!(k, 'a' | 't' | 'o' | 'd' | 'e') {
            let mut vc = v.chars();
            let (Some(c), None) = (vc.next(), vc.next()) else { return Err(MALFORMED) };
            keys.0.insert(k, Val::Char(c));
            continue;
        }
        let n = py_int(v).ok_or(MALFORMED)?.ok_or(OUT_OF_RANGE)?;
        // z = 층 · H/V = 상대 배치 칸 오프셋만 부호가 있다.
        let ok = if matches!(k, 'z' | 'H' | 'V') {
            i32::try_from(n).is_ok()
        } else {
            (0..=MAX_U32).contains(&n)
        };
        if !ok {
            return Err(OUT_OF_RANGE);
        }
        keys.0.insert(k, Val::Int(n));
    }
    Ok((keys, payload))
}

/// 엄격한 base64 — 패딩은 우리가 채운 뒤 정식 모양을 요구하고, 남는 비트는 정본처럼 눈감는다.
const B64: GeneralPurpose = GeneralPurpose::new(
    &alphabet::STANDARD,
    GeneralPurposeConfig::new()
        .with_decode_allow_trailing_bits(true)
        .with_decode_padding_mode(DecodePaddingMode::RequireCanonical),
);

/// 정본 `len(글)` — 글자 수. 본문은 거의 언제나 ASCII 다.
pub(crate) fn char_len(s: &str) -> usize {
    if s.is_ascii() { s.len() } else { s.chars().count() }
}

pub(crate) fn b64(text: &str) -> Result<Vec<u8>> {
    const BAD: GfxError = GfxError::new("EINVAL", "bad base64 data");
    if !text.is_ascii() {
        return Err(BAD);
    }
    let r = match text.len() % 4 {
        0 => B64.decode(text),
        // kitty 는 패딩 생략을 받는다.
        r => {
            let mut t = String::with_capacity(text.len() + 3);
            t.push_str(text);
            t.push_str(&"==="[r - 1..]);
            B64.decode(t)
        }
    };
    r.map_err(|_| BAD)
}

/// 한 번에 늘리는 출력 조각 — 거짓 크기가 큰 할당을 부르지 못하게 받은 만큼만 자란다.
const INFLATE_STEP: usize = 64 * 1024;

/// zlib 스트림 하나를 조각조각 푼다. 출력은 `limit` 바이트를 넘지 않는다.
pub(crate) struct Inflater {
    d: Decompress,
    pub(crate) eof: bool,
}

pub(crate) enum InflateError {
    /// 깨진 zlib 자료.
    Bad,
    /// 출력이 상한에 닿았다(더 있을 수 있다).
    Full,
}

impl Inflater {
    pub(crate) fn new() -> Self {
        Self { d: Decompress::new(true), eof: false }
    }

    /// `input` 을 풀어 `out` 뒤에 붙인다 → 안 쓴 입력 바이트 수. `out` 이 `limit` 에 닿으면 `Full`.
    pub(crate) fn feed(
        &mut self,
        mut input: &[u8],
        out: &mut Vec<u8>,
        limit: usize,
    ) -> std::result::Result<usize, InflateError> {
        while !self.eof {
            if out.len() >= limit {
                return Err(InflateError::Full);
            }
            let start = out.len();
            out.resize(limit.min(start + INFLATE_STEP), 0);
            let (in0, out0) = (self.d.total_in(), self.d.total_out());
            let r = self.d.decompress(input, &mut out[start..], FlushDecompress::None);
            let used = (self.d.total_in() - in0) as usize;
            let made = (self.d.total_out() - out0) as usize;
            out.truncate(start + made);
            input = input.get(used..).unwrap_or(&[]);
            match r {
                Ok(Status::StreamEnd) => self.eof = true,
                Ok(_) if used == 0 && made == 0 => break, // 입력을 다 먹었다
                Ok(_) => {}
                // 해독기가 앞서 읽다 만난 오류라도 상한만큼 이미 나왔으면 «넘쳤다» 가 먼저다.
                Err(_) if out.len() >= limit => return Err(InflateError::Full),
                Err(_) => return Err(InflateError::Bad),
            }
        }
        if out.len() >= limit { Err(InflateError::Full) } else { Ok(input.len()) }
    }
}

/// `o=z` — `limit + 1` 바이트까지만 푼다. 넘으면 `EFBIG`, 덜 끝났으면 `EINVAL`.
fn inflate(data: &[u8], limit: usize) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    let mut inf = Inflater::new();
    match inf.feed(data, &mut out, limit + 1) {
        Ok(_) if inf.eof => Ok(out),
        Ok(_) => Err(GfxError::new("EINVAL", "truncated zlib data")),
        Err(InflateError::Full) => Err(TOO_LARGE),
        Err(InflateError::Bad) => Err(GfxError::new("EINVAL", "bad zlib data")),
    }
}

fn check_side(w: i64, h: i64) -> Result<()> {
    if w <= 0 || h <= 0 {
        return Err(GfxError::new("EINVAL", "bad image size"));
    }
    if w > MAX_SIDE || h > MAX_SIDE {
        return Err(TOO_LARGE);
    }
    Ok(())
}

/// 픽셀당 바이트.
pub(crate) fn bpp(fmt: i64) -> Option<usize> {
    match fmt {
        8 => Some(1),
        16 => Some(2),
        24 => Some(3),
        32 => Some(4),
        _ => None,
    }
}

/// 색인 포맷이 펼쳐진 뒤의 포맷(8 → 24 · 16 → 32). 그 밖은 자기 자신.
pub(crate) fn raw_fmt(fmt: i64) -> i64 {
    match fmt {
        8 => 24,
        16 => 32,
        f => f,
    }
}

/// 색인 바이트(`f=8`) 또는 색인+알파(`f=16`) → RGB / RGBA.
pub(crate) fn expand_indexed(data: &[u8], fmt: i64) -> Vec<u8> {
    if fmt == 16 {
        data.chunks_exact(2)
            .flat_map(|p| {
                let [r, g, b] = palette::indexed_rgb(p[0]);
                [r, g, b, p[1]]
            })
            .collect()
    } else {
        data.iter().flat_map(|i| palette::indexed_rgb(*i)).collect()
    }
}

/// 전송 키 + base64 본문 → (fmt, w, h, 압축을 푼 바이트). 매체 검사는 부르는 쪽 몫이다.
pub fn decode_image(keys: &Keys, payload: &str, frame: bool) -> Result<(i64, u32, u32, Vec<u8>)> {
    let fmt = keys.int_or('f', 32);
    let px = bpp(fmt);
    if px.is_none() && fmt != 100 {
        return Err(GfxError::new("EINVAL", "unknown format"));
    }
    let deflated = match keys.ch('o') {
        None => false,
        Some('z') => true,
        Some(_) => return Err(GfxError::new("EINVAL", "unknown compression")),
    };
    let png_frame = frame && fmt == 100;
    let limit = if png_frame { png::MAX_BYTES } else { MAX_IMAGE_BYTES };
    if char_len(payload) > limit.div_ceil(3) * 4 {
        return Err(TOO_LARGE);
    }
    let mut raw = b64(payload)?;
    let Some(px) = px else {
        if deflated {
            raw = inflate(&raw, limit)?;
        }
        if raw.len() > limit {
            return Err(TOO_LARGE);
        }
        let (w, h) = png::size(&raw, png_frame)?;
        check_side(i64::from(w), i64::from(h))?;
        return Ok((fmt, w, h, raw));
    };
    let (w, h) = (keys.int('s'), keys.int('v'));
    check_side(w, h)?;
    let area = (w * h) as usize;
    let expected = area * px;
    if area * bpp(raw_fmt(fmt)).unwrap_or(4) > MAX_IMAGE_BYTES {
        return Err(TOO_LARGE);
    }
    if deflated {
        raw = inflate(&raw, expected)?;
    }
    if raw.len() < expected {
        return Err(GfxError::new("ENODATA", "insufficient image data"));
    }
    if raw.len() > expected {
        return Err(GfxError::new("EINVAL", "too much image data"));
    }
    Ok((fmt, w as u32, h as u32, raw))
}

/// 청크로 모으는 base64 글의 상한 — PNG 프레임만 더 작다.
pub(crate) fn encoded_limit(keys: &Keys) -> usize {
    if keys.ch('a') == Some('f') && keys.int('f') == 100 {
        png::MAX_BYTES.div_ceil(3) * 4
    } else {
        MAX_ENCODED
    }
}

/// `a=d` 가 아는 `d=` 값(소문자).
pub(crate) const DELETE_MODES: &str = "aincpxyzrf";

/// 기능 질의(`a=q,e=<동작>`)의 답에 붙일 키 — `,e=T,C=1,U=1` 꼴. kitty 의 목록·순서를 따르되 우리가
/// 그 값을 실제로 받는 것만 남긴다. 모르는 동작이면 빈 글(= 미지원).
pub fn feature_keys(keys: &Keys) -> String {
    let Some(act) = keys.ch('e').filter(|c| "tTqpdfac".contains(*c)) else {
        return String::new();
    };
    let mut out = format!(",e={act}");
    let int = |out: &mut String, k: char, ok: &dyn Fn(i64) -> bool| {
        let v = keys.int(k);
        if v != 0 && ok(v) {
            let _ = write!(out, ",{k}={v}");
        }
    };
    let chr = |out: &mut String, k: char, ok: &dyn Fn(char) -> bool| {
        if let Some(c) = keys.ch(k).filter(|c| ok(*c)) {
            let _ = write!(out, ",{k}={c}");
        }
    };
    let any = |_: i64| true;
    let one = |v: i64| v == 1;
    let side = |v: i64| v <= MAX_SIDE;
    if "tTqf".contains(act) {
        chr(&mut out, 't', &|c| c == 'd');
        chr(&mut out, 'o', &|c| c == 'z');
        int(&mut out, 'f', &|v| matches!(v, 24 | 32 | 100) || (act != 'f' && matches!(v, 8 | 16)));
        int(&mut out, 's', &side);
        int(&mut out, 'v', &side);
        int(&mut out, 'N', &one);
        if act == 'f' {
            for k in "xycrzY".chars() {
                int(&mut out, k, &any);
            }
            int(&mut out, 'X', &one);
        }
    }
    match act {
        'T' | 'p' => {
            for k in "xywhXYcr".chars() {
                int(&mut out, k, &any);
            }
            int(&mut out, 'C', &one);
            int(&mut out, 'U', &one);
            for k in "zPQHV".chars() {
                int(&mut out, k, &any);
            }
        }
        'd' => {
            chr(&mut out, 'd', &|c| DELETE_MODES.contains(c.to_ascii_lowercase()));
            for k in "xyz".chars() {
                int(&mut out, k, &any);
            }
        }
        'a' => {
            int(&mut out, 's', &|v| v <= 3);
            for k in "vrcz".chars() {
                int(&mut out, k, &any);
            }
        }
        'c' => {
            for k in "rcxywhXY".chars() {
                int(&mut out, k, &any);
            }
            int(&mut out, 'C', &one);
        }
        _ => {}
    }
    out
}
