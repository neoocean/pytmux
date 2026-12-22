//! 유니코드 정규화 NFC — 정본 `unicodedata.normalize("NFC", …)` 와 같은 답.
//!
//! 표는 파이썬에서 뽑은 것이고(`tables.rs`), 한글 음절은 산식으로 푼다(UAX #15 §3.12).

use std::borrow::Cow;

use super::tables::{COMBINING_CLASS, COMPOSE, DECOMPOSE};

const S_BASE: u32 = 0xAC00;
const L_BASE: u32 = 0x1100;
const V_BASE: u32 = 0x1161;
const T_BASE: u32 = 0x11A7;
const L_COUNT: u32 = 19;
const V_COUNT: u32 = 21;
const T_COUNT: u32 = 28;
const S_COUNT: u32 = L_COUNT * V_COUNT * T_COUNT;

fn combining_class(ch: char) -> u8 {
    let o = u32::from(ch);
    let at = COMBINING_CLASS.partition_point(|&(_, hi, _)| hi < o);
    match COMBINING_CLASS.get(at) {
        Some(&(lo, _, class)) if lo <= o => class,
        _ => 0,
    }
}

/// 표준 분해(끝까지 푼 것)를 `out` 에 붙인다.
fn decompose(ch: char, out: &mut Vec<(char, u8)>) {
    let s = u32::from(ch).wrapping_sub(S_BASE);
    if s < S_COUNT {
        let t = s % T_COUNT;
        let parts = [
            L_BASE + s / (V_COUNT * T_COUNT),
            V_BASE + s % (V_COUNT * T_COUNT) / T_COUNT,
            T_BASE + t,
        ];
        let n = if t == 0 { 2 } else { 3 };
        out.extend(
            parts
                .iter()
                .take(n)
                .filter_map(|&o| char::from_u32(o))
                .map(|c| (c, 0)),
        );
        return;
    }
    match DECOMPOSE.binary_search_by_key(&ch, |&(c, _)| c) {
        Ok(at) => {
            let parts = DECOMPOSE.get(at).map_or("", |&(_, s)| s);
            out.extend(parts.chars().map(|c| (c, combining_class(c))));
        }
        Err(_) => out.push((ch, combining_class(ch))),
    }
}

fn compose(a: char, b: char) -> Option<char> {
    let (x, y) = (u32::from(a), u32::from(b));
    let l = x.wrapping_sub(L_BASE);
    let v = y.wrapping_sub(V_BASE);
    if l < L_COUNT && v < V_COUNT {
        return char::from_u32(S_BASE + (l * V_COUNT + v) * T_COUNT);
    }
    let s = x.wrapping_sub(S_BASE);
    let t = y.wrapping_sub(T_BASE);
    if s < S_COUNT && s % T_COUNT == 0 && 0 < t && t < T_COUNT {
        return char::from_u32(x + t);
    }
    let at = COMPOSE
        .binary_search_by_key(&(a, b), |&(p, q, _)| (p, q))
        .ok()?;
    COMPOSE.get(at).map(|&(_, _, c)| c)
}

/// NFC 로 정규화한다. U+0300 미만뿐인 글은 이미 NFC 라 그대로 돌려준다.
pub fn nfc(text: &str) -> Cow<'_, str> {
    if text.chars().all(|c| c < '\u{300}') {
        return Cow::Borrowed(text);
    }
    let mut parts: Vec<(char, u8)> = Vec::with_capacity(text.len());
    for ch in text.chars() {
        decompose(ch, &mut parts);
    }
    // 결합 클래스가 0 이 아닌 구간마다 안정 정렬한다.
    for run in parts.split_mut(|&(_, class)| class == 0) {
        run.sort_by_key(|&(_, class)| class);
    }
    let mut out: Vec<char> = Vec::with_capacity(parts.len());
    let mut starter: Option<usize> = None;
    // 밑글자 뒤로 안 합쳐진 글자의 마지막 클래스. `None` = 밑글자 바로 뒤.
    let mut last: Option<u8> = None;
    for (ch, class) in parts {
        if last.is_none_or(|l| l < class)
            && let Some(base) = starter.and_then(|at| out.get_mut(at))
            && let Some(joined) = compose(*base, ch)
        {
            *base = joined;
            continue;
        }
        if class == 0 {
            starter = Some(out.len());
            last = None;
        } else {
            last = Some(class);
        }
        out.push(ch);
    }
    Cow::Owned(out.into_iter().collect())
}
