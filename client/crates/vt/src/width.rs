//! 글자 폭과 문자소 군집. 정본 `cellwidth.py`(와 `nativescreen.py` 의 결합 판정·NFC).
//!
//! 정본은 모호폭을 프로세스 전역으로 두지만 여기서는 **인자**다(`wide`). 폭·범주·정규화
//! 표는 파이썬(`wcwidth`·`unicodedata`)에서 뽑아 굽는다(`tables.rs`) — 다른 표를 쓰면 격자가
//! 갈린다.
//!
//! # 의도한 차이
//! 정본의 `cluster_cells`·`char_advance` 는 메모이즈돼 있고 모호폭을 바꿀 때 그 메모를 안
//! 비운다(바꾸기 전에 물은 글자는 옛 값이 남는다). 여기에는 메모가 없어 늘 지금 설정의 값이다.

mod nfc;
#[rustfmt::skip]
mod tables;

pub use nfc::nfc;

/// ZWJ — 이 글자로 끝나는 셀은 군집이 아직 안 끝났다.
pub const ZWJ: char = '\u{200d}';
/// VS16 — 앞 그림 글자를 2칸 컬러 이모지로 그리라는 표시.
pub const VS16: char = '\u{fe0f}';

/// `tables::PROPS` 의 비트. 아래 두 비트는 `wcwidth + 1` 이다.
const WIDTH_MASK: u8 = 0b0011;
const AMBIGUOUS: u8 = 0b0100;
const COMBINING: u8 = 0b1000;
/// 표에 없는 글자 = 폭 1 · 모호폭 아님 · 결합 아님.
const DEFAULT_PROPS: u8 = 2;

fn props(ch: char) -> u8 {
    let o = u32::from(ch);
    match o {
        0x20..=0x7E => return DEFAULT_PROPS,
        // 한글 음절 · CJK 통합 한자 — 가장 잦은 넓은 글자(표와 같은지는 전수 시험이 잰다).
        0xAC00..=0xD7A3 | 0x4E00..=0x9FFF => return 3,
        _ => {}
    }
    let at = tables::PROPS.partition_point(|&(_, hi, _)| hi < o);
    match tables::PROPS.get(at) {
        Some(&(lo, _, p)) if lo <= o => p,
        _ => DEFAULT_PROPS,
    }
}

/// `wcwidth` 와 같은 값: -1(못 찍는 글자) · 0 · 1 · 2. 모호폭은 1 이다.
pub fn wcwidth(ch: char) -> i8 {
    (props(ch) & WIDTH_MASK) as i8 - 1
}

/// 격자가 글자를 앉힐 때의 폭(정본 `nativescreen._wcwidth`). `wide` 면 모호폭 1 이 2 가 된다.
/// 0 과 -1 은 그대로다.
pub fn grid_width(ch: char, wide: bool) -> i8 {
    let p = props(ch);
    let w = (p & WIDTH_MASK) as i8 - 1;
    if wide && w == 1 && p & AMBIGUOUS != 0 {
        2
    } else {
        w
    }
}

/// East Asian Ambiguous 인가. 선·블록(U+2500–259F)은 격자 한 칸을 지키려고 뺀다.
pub fn is_ambiguous(ch: char) -> bool {
    props(ch) & AMBIGUOUS != 0
}

/// 몇 칸으로 그리나(1 또는 2). 폭 0·-1 도 1 이다. `wide` 면 모호폭이 2 다(폭 0 이라도).
pub fn char_cells(ch: char, wide: bool) -> usize {
    let p = props(ch);
    if p & WIDTH_MASK == 3 || (wide && p & AMBIGUOUS != 0) {
        2
    } else {
        1
    }
}

/// 다음 글자를 몇 칸 밀어내나. 폭 0 글자는 0 이다(못 찍는 글자는 1).
pub fn char_advance(ch: char, wide: bool) -> usize {
    if wcwidth(ch) == 0 {
        0
    } else {
        char_cells(ch, wide)
    }
}

/// 문자소 군집 하나의 칸 수 — 첫 글자가 정한다(VS16 이 붙은 1칸 그림 글자만 2칸). 빈 글은 1.
pub fn cluster_cells(text: &str, wide: bool) -> usize {
    let Some(first) = text.chars().next() else {
        return 1;
    };
    let w = char_cells(first, wide);
    if w == 1 && vs16_wide(text, wide) {
        2
    } else {
        w
    }
}

fn is_modifier(ch: char) -> bool {
    matches!(ch, '\u{1F3FB}'..='\u{1F3FF}')
}

fn is_regional(ch: char) -> bool {
    matches!(ch, '\u{1F1E6}'..='\u{1F1FF}')
}

/// 그림 글자인가 — Extended_Pictographic 의 실용 근사(정본과 같은 범위).
pub fn is_pictographic(ch: char) -> bool {
    matches!(ch,
        '\u{1F000}'..='\u{1FAFF}' | '\u{2600}'..='\u{27BF}' | '\u{2B00}'..='\u{2BFF}'
        | '\u{A9}' | '\u{AE}' | '\u{203C}' | '\u{2049}' | '\u{2122}' | '\u{2139}'
        | '\u{3030}' | '\u{303D}')
}

/// `ch` 가 앞 셀의 군집에 이어지나: ZWJ 뒤 그림 글자 · 피부톤 · 홀수 개 뒤의 지역 지시자.
/// `prev` 는 앞 셀의 글 **전체**다.
pub fn joins_previous(prev: &str, ch: char) -> bool {
    let Some(last) = prev.chars().next_back() else {
        return false;
    };
    if last == ZWJ {
        return is_pictographic(ch);
    }
    if is_modifier(ch) {
        return true;
    }
    is_regional(ch) && prev.chars().rev().take_while(|&c| is_regional(c)).count() % 2 == 1
}

/// 이 군집이 VS16 때문에 2칸인가. 밑글자가 1칸 그림 글자일 때만이다.
pub fn vs16_wide(text: &str, wide: bool) -> bool {
    let mut it = text.chars();
    let Some(first) = it.next() else { return false };
    it.next().is_some()
        && text.contains(VS16)
        && is_pictographic(first)
        && char_cells(first, wide) == 1
}

/// `ch` 를 앞 셀 `prev` 에 얹으면 그 셀이 1칸에서 2칸으로 넓어지나.
pub fn widens(prev: &str, ch: char, wide: bool) -> bool {
    if ch != VS16 || cluster_cells(prev, wide) != 1 {
        return false;
    }
    let mut joined = String::with_capacity(prev.len() + ch.len_utf8());
    joined.push_str(prev);
    joined.push(ch);
    cluster_cells(&joined, wide) == 2
}

/// 이 글자가 앞 셀에 얹히나 — 폭 0 이거나 군집이 이어질 때.
pub fn attaches(prev: &str, ch: char) -> bool {
    wcwidth(ch) == 0 || joins_previous(prev, ch)
}

/// 폭 0 인 글자가 앞 칸의 글자에 **얹히나**(정본 `nativescreen._attaches_to_previous`):
/// 범주 Mn·Me·Cf 와 한글 첫가끝의 중성·종성. 거짓이면 그 글자는 버린다.
pub fn attaches_to_previous(ch: char) -> bool {
    props(ch) & COMBINING != 0
}

/// 합성된 한 줄의 시각 폭 — 글자 수가 아니라 군집을 센다.
pub fn line_cells(text: &str, wide: bool) -> usize {
    let mut width = 0;
    let mut cluster = String::new();
    for ch in text.chars() {
        if !cluster.is_empty() && attaches(&cluster, ch) {
            if widens(&cluster, ch, wide) {
                width += 1;
            }
        } else {
            width += char_cells(ch, wide);
            cluster.clear();
        }
        cluster.push(ch);
    }
    width
}
