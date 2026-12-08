use super::*;

#[test]
fn apple_and_third_party_korean_sources_read_as_korean() {
    assert!(is_korean(Some("com.apple.inputmethod.Korean.2SetKorean")));
    assert!(is_korean(Some("org.youknowone.inputmethod.Gureum.han2")));
    assert!(!is_korean(Some("com.apple.keylayout.ABC")));
    assert!(!is_korean(None));
}

#[test]
fn linux_input_method_outputs_become_synthetic_ids() {
    assert_eq!(parse_fcitx5("hangul\n").as_deref(), Some("fcitx5:hangul"));
    assert_eq!(parse_fcitx5("\n  \n"), None, "빈 출력은 «모름»이다");
    assert_eq!(parse_ibus("xkb:us::eng\n").as_deref(), Some("ibus:xkb:us::eng"));
    assert!(is_korean(parse_fcitx5("hangul").as_deref()));
    assert!(!is_korean(parse_fcitx5("keyboard-us").as_deref()));
}

#[test]
fn windows_hangul_needs_the_ime_open_and_the_native_bit() {
    // 실측값(pytmux-837 · 2026-12-08) — (열림, 변환모드) → 그때 실제로 패널에 들어간 글자.
    assert!(windows_is_hangul(true, 0x1), "열림 + NATIVE → ㄱ");
    assert!(!windows_is_hangul(true, 0x0), "열림 + 영문 → r");
    assert!(!windows_is_hangul(false, 0x0), "기동 직후(닫힘 · 0) → r");
    assert!(
        !windows_is_hangul(false, 0x9),
        "Alt+Tab 직후: 닫혔는데 NATIVE 가 남았다 → r 이 찍혔다(종전 배지는 [한])"
    );
    assert!(windows_is_hangul(true, 0xfbb), "열림 + 0xfbb(NATIVE 포함) → ㄱ");
    assert_eq!(windows_source_id(true, 0x1), "windows.ime.hangul");
    assert_eq!(windows_source_id(false, 0x9), "windows.ime.latin");
    assert_eq!(badge_word(Some(windows_source_id(false, 0x9))), Some("EN"));
}

#[test]
fn unknown_is_no_badge_not_english() {
    // 모르는 것을 영문이라고 단정하지 않는다 — None 이면 낱말도 없다.
    assert_eq!(badge_word(None), None);
    assert_eq!(badge_word(Some("com.apple.keylayout.ABC")), Some("EN"));
    assert_eq!(badge_word(Some("ibus:hangul")), Some("한"));
}
