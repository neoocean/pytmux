//! 입력 소스 ID → 한/영 — UI·OS 무의존 순수 판정(pytmux-590).
//!
//! OS 에 묻는 것(맥 TIS · 윈도 IMM · 리눅스 입력기 CLI)은 gui `ime.rs` 의 몫이고, **물어서
//! 받은 글을 무슨 뜻으로 읽나**는 여기 한 자리다 — 정본 `pytmuxlib/ime/oskbd.py` 의
//! `is_korean`·`parse_fcitx5`·`parse_ibus`·`win32_source_id` 와 같은 답을 낸다(답지 = `scripts/gen_ime_source.py`
//! → `proto/tests/fixtures/ime_source.json`, 대조 = `proto/tests/ime_source_conformance.rs`).
//!
//! # 리눅스의 한계(정본과 같다)
//!
//! ibus-hangul 은 한/영을 **엔진 안에서** 바꾼다 — 엔진 이름은 `hangul` 그대로라 IBus 에서는
//! 「한글 엔진이 걸려 있다」까지만 안다(그 엔진 안의 영문 모드는 못 가른다). Fcitx5 는 보통 한/영
//! 키가 입력기 자체를 바꾸므로(`keyboard-us` ↔ `hangul`) 정확하다.

/// 한글 입력 소스로 읽는 토큰(소문자 부분 문자열 · 정본 `_KOREAN_TOKENS`). 애플 기본
/// (`com.apple.inputmethod.Korean.2SetKorean`) · 서드파티(구름 han2/han3) · 윈도 합성
/// (`windows.ime.hangul`) · 리눅스 합성(`fcitx5:hangul`·`ibus:hangul`)을 함께 잡는다.
const KOREAN_TOKENS: [&str; 4] = ["korean", "hangul", "han2", "han3"];

/// 입력 소스 ID 가 한글인가(정본 `is_korean`). `None`·빈 글은 한글이 아니다 — 다만 «모름»과
/// «영문»의 구분은 이 함수 밖이다(`None` 이면 배지를 안 그리는 것은 호출부가 정한다).
pub fn is_korean(source_id: Option<&str>) -> bool {
    let Some(s) = source_id.filter(|s| !s.is_empty()) else {
        return false;
    };
    let s = s.to_lowercase();
    KOREAN_TOKENS.iter().any(|t| s.contains(t))
}

fn first_line(out: &str) -> Option<&str> {
    out.lines().map(str::trim).find(|l| !l.is_empty())
}

/// `fcitx5-remote -n` 출력 → 합성 ID `fcitx5:<입력기>`(정본 `parse_fcitx5`).
pub fn parse_fcitx5(out: &str) -> Option<String> {
    first_line(out).map(|n| format!("fcitx5:{n}"))
}

/// `ibus engine` 출력 → 합성 ID `ibus:<엔진>`(정본 `parse_ibus`).
pub fn parse_ibus(out: &str) -> Option<String> {
    first_line(out).map(|n| format!("ibus:{n}"))
}

/// `IME_CMODE_NATIVE` — 변환모드의 「한글(고유 문자)」 비트(imm.h).
pub const IME_CMODE_NATIVE: u32 = 0x0001;

/// 윈도 IMM 두 값 → 한글 조합 모드인가(pytmux-837).
///
/// ☠ **NATIVE 비트만 보면 틀린다.** 입력기가 **닫히면**(open status 0) 변환모드는 NATIVE 를
/// 쥔 채 남는데 자판은 영문으로 들어간다 — 실측(2026-12-08 · 새 Microsoft 한국어 IME):
/// Alt+Tab 으로 우리 창에 돌아온 직후 HIMC·`WM_IME_CONTROL`·TSF 구획이 **셋 다** 변환모드
/// `0x9`(NATIVE|FULLSHAPE)·열림 0 을 돌려줬고, 배지는 `[한]` 인데 `r` 이 그대로 찍혔다.
/// 그래서 **열림과 NATIVE 가 둘 다** 참일 때만 한글이다.
pub fn windows_is_hangul(open: bool, conversion: u32) -> bool {
    open && conversion & IME_CMODE_NATIVE != 0
}

/// 윈도 합성 소스 ID(정본 `win32_source_id` 와 같은 답 — 답지 `gen_ime_source.py`).
pub fn windows_source_id(open: bool, conversion: u32) -> &'static str {
    if windows_is_hangul(open, conversion) {
        "windows.ime.hangul"
    } else {
        "windows.ime.latin"
    }
}

/// 배지 낱말(번역하지 않는다 — 정본과 같은 `한`/`EN`).
pub fn badge_word(source_id: Option<&str>) -> Option<&'static str> {
    source_id.map(|s| if is_korean(Some(s)) { "한" } else { "EN" })
}

/// Explicit source modes suitable for selection. Badge classification has a wider fallback.
pub fn source_mode(id: Option<&str>) -> Option<&'static str> {
    if is_korean(id) {
        return Some("ko");
    }
    match id? {
        "com.apple.keylayout.ABC" | "com.apple.keylayout.US" | "windows.ime.latin"
        | "org.youknowone.inputmethod.Gureum.qwerty" | "fcitx5:keyboard-us"
        | "ibus:xkb:us::eng" => Some("en"),
        _ => None,
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum SourceSelection<'a> {
    Already(&'a str),
    Select(&'a str),
    Unavailable,
}

/// Prefer the last observed source, if it is still selectable.
pub fn select_source<'a>(
    mode: &str,
    current: Option<&'a str>,
    remembered: Option<&'a str>,
    candidates: &[&'a str],
) -> SourceSelection<'a> {
    if !matches!(mode, "ko" | "en") {
        return SourceSelection::Unavailable;
    }
    if let Some(id) = current.filter(|id| source_mode(Some(id)) == Some(mode)) {
        return SourceSelection::Already(id);
    }
    let matches = |id| source_mode(Some(id)) == Some(mode);
    remembered
        .filter(|id| candidates.contains(id) && matches(id))
        .or_else(|| candidates.iter().copied().find(|id| matches(id)))
        .map_or(SourceSelection::Unavailable, SourceSelection::Select)
}

#[cfg(test)]
#[path = "ime_source_tests.rs"]
mod tests;
