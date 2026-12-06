//! **캔버스 색 테마** — 터미널 판(셀 그리드)이 쓰는 16색·기본 전경/배경의 내장 표.
//!
//! # 무엇이고 무엇이 아닌가 (pytmux-786)
//!
//! 설정 `theme` 이 이 표의 이름 하나를 고른다. 바뀌는 것은 **캔버스**(SGR 30–37·90–97 의
//! 열여섯 칸, 기본 전경·배경, 창 바탕)뿐이다. 크롬(탭·상태줄·판)의 의미색은 `gui::theme`
//! 의 것이라 테마를 따라 바뀌지 않는다 — 첫 조각의 범위다.
//!
//! 정본(파이썬 TUI)에는 짝이 없다: 팔레트의 주인이 **호스트 단말**이라 같은 이름의 설정이
//! 저쪽에 있으면 «설정해도 단말이 안 듣는» 거짓말이 된다. 그래서 `font-family` · `cursor-color`
//! 와 같은 GUI 전용 줄이고 갈림은 `proto/tests/common/divergence.rs` 에 ⓑ(픽셀 그림)로 선언한다.
//!
//! 표는 **데이터**다(코드 분기 없음) — 테마를 더하는 일은 줄 하나를 더하는 것이다.
//! 첫 줄이 기본이고 그 값은 종전에 박혀 있던 팔레트 그대로다(`gui` 의 시험이 대조한다).

/// 테마 하나. 색은 `[r, g, b]`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ColorTheme {
    pub name: &'static str,
    /// 기본 전경(SGR 39).
    pub fg: [u8; 3],
    /// 기본 배경(SGR 49)과 창 바탕.
    pub bg: [u8; 3],
    /// ANSI 0–7(어두운 열), 8–15(밝은 열) 차례.
    pub ansi: [[u8; 3]; 16],
}

const fn h(rgb: u32) -> [u8; 3] {
    [(rgb >> 16) as u8, (rgb >> 8) as u8, rgb as u8]
}

/// 내장 테마. **첫 값이 기본**(= 종전 팔레트)이다.
pub static COLOR_THEMES: &[ColorTheme] = &[
    ColorTheme {
        name: "default",
        fg: h(0xc0caf5),
        bg: h(0x1a1b26),
        ansi: [
            h(0x000000), h(0xcd0000), h(0x00cd00), h(0xcdcd00),
            h(0x5252f3), h(0xcd00cd), h(0x00cdcd), h(0xe5e5e5),
            h(0x7f7f7f), h(0xff0000), h(0x00ff00), h(0xffff00),
            h(0x5c5cff), h(0xff00ff), h(0x00ffff), h(0xffffff),
        ],
    },
    ColorTheme {
        name: "solarized-dark",
        fg: h(0x839496),
        bg: h(0x002b36),
        ansi: [
            h(0x073642), h(0xdc322f), h(0x859900), h(0xb58900),
            h(0x268bd2), h(0xd33682), h(0x2aa198), h(0xeee8d5),
            h(0x002b36), h(0xcb4b16), h(0x586e75), h(0x657b83),
            h(0x839496), h(0x6c71c4), h(0x93a1a1), h(0xfdf6e3),
        ],
    },
    ColorTheme {
        name: "solarized-light",
        fg: h(0x657b83),
        bg: h(0xfdf6e3),
        ansi: [
            h(0x073642), h(0xdc322f), h(0x859900), h(0xb58900),
            h(0x268bd2), h(0xd33682), h(0x2aa198), h(0xeee8d5),
            h(0x002b36), h(0xcb4b16), h(0x586e75), h(0x657b83),
            h(0x839496), h(0x6c71c4), h(0x93a1a1), h(0xfdf6e3),
        ],
    },
    ColorTheme {
        name: "dracula",
        fg: h(0xf8f8f2),
        bg: h(0x282a36),
        ansi: [
            h(0x21222c), h(0xff5555), h(0x50fa7b), h(0xf1fa8c),
            h(0xbd93f9), h(0xff79c6), h(0x8be9fd), h(0xf8f8f2),
            h(0x6272a4), h(0xff6e6e), h(0x69ff94), h(0xffffa5),
            h(0xd6acff), h(0xff92df), h(0xa4ffff), h(0xffffff),
        ],
    },
];

/// 설정 화면이 보이는 어휘(`SettingKind::ConfigEnum` 의 값 목록). 표와 같은 차례다
/// (`color_theme_names_match_the_table` 가 잰다).
pub static COLOR_THEME_NAMES: &[&str] = &["default", "solarized-dark", "solarized-light", "dracula"];

/// 이름으로 찾는다. 모르는 이름이면 `None`(호출부는 기본으로 떨어진다).
#[must_use]
pub fn find(name: &str) -> Option<&'static ColorTheme> {
    COLOR_THEMES.iter().find(|t| t.name == name)
}

/// 이름 → 표의 칸. 모르면 0(기본).
#[must_use]
pub fn index_of(name: &str) -> usize {
    COLOR_THEMES.iter().position(|t| t.name == name).unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn color_theme_names_match_the_table() {
        let from_table: Vec<&str> = COLOR_THEMES.iter().map(|t| t.name).collect();
        assert_eq!(from_table, COLOR_THEME_NAMES);
    }

    #[test]
    fn unknown_theme_falls_back_to_the_default_slot() {
        assert_eq!(index_of("nope"), 0);
        assert_eq!(index_of("dracula"), 3);
        assert!(find("nope").is_none());
    }
}
