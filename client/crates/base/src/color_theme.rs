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
//! 그 위에 **색별 덮어쓰기** 넷(`palette` · `foreground-color` · `background-color` ·
//! `selection-color` — 3조각)이 얹힌다(아래 [`Overrides`]). 같은 GUI 전용 부류다. 정본은 이 줄들을
//! 모르는 옵션으로 **조용히 넘기고**(`keymap.load_config`) 자기 설정 판에서 파일을 고칠 때도 그 줄을
//! 그대로 둔다(`keymap.set_config_option` 은 제 줄만 치환한다) — 설정 파일을 함께 써도 안 깨진다.
//!
//! 표는 **데이터**다(코드 분기 없음) — 테마를 더하는 일은 줄 하나를 더하는 것이다.
//! 첫 줄이 기본이고 그 값은 종전에 박혀 있던 팔레트 그대로다(`gui` 의 시험이 대조한다).
//!
//! 표 밖의 테마는 **Ghostty 테마 파일**에서 읽는다(pytmux-889 · [`ghostty`]) — `theme` 값이 내장
//! 이름이 아니면 경로나 테마 디렉터리의 이름으로 보고 그 파일을 [`Colors`] 로 푼다. 내장 줄도 파일도
//! 같은 [`Colors`] 모양으로 [`apply`] 에 들어가므로 덮어쓰기 규칙은 한 벌이다.

pub mod ghostty;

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

impl ColorTheme {
    /// [`apply`] 가 받는 모양으로 — 내장 줄은 선택·커서 색을 갖지 않는다(반전 · 포커스색).
    #[must_use]
    pub const fn colors(&self) -> Colors {
        Colors { fg: self.fg, bg: self.bg, ansi: self.ansi, selection: None, cursor: None }
    }
}

/// 테마 한 벌의 색 — 내장 표의 줄이든 Ghostty 테마 파일이든 이 모양으로 [`apply`] 에 들어간다.
///
/// `selection`·`cursor` 는 파일 테마만 채울 수 있다(`selection-background` · `cursor-color`).
/// 비어 있으면 종전 그대로다(선택 = 반전 · 커서 = 크롬 포커스색).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Colors {
    pub fg: [u8; 3],
    pub bg: [u8; 3],
    pub ansi: [[u8; 3]; 16],
    pub selection: Option<[u8; 3]>,
    pub cursor: Option<[u8; 3]>,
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
/// 끝의 `auto` 는 표의 칸이 아니라 **OS 외관을 따르는 이름**이다(pytmux-786 2조각).
pub static COLOR_THEME_NAMES: &[&str] =
    &["default", "solarized-dark", "solarized-light", "dracula", AUTO];

/// OS 외관을 따르는 테마 이름.
pub const AUTO: &str = "auto";
/// `auto` 가 OS 가 어두울 때 고르는 표의 이름.
pub const AUTO_DARK: &str = "default";
/// `auto` 가 OS 가 밝을 때 고르는 표의 이름.
pub const AUTO_LIGHT: &str = "solarized-light";

/// **내장** 이름인가(표의 이름이거나 `auto`). 그 밖의 값은 Ghostty 테마 파일로 본다([`ghostty`] · pytmux-889).
#[must_use]
pub fn is_valid(name: &str) -> bool {
    name == AUTO || find(name).is_some()
}

/// 이름과 OS 외관으로 **실제로 쓸 표의 칸**을 고른다 — 창 없이 시험하는 순수 함수.
/// `auto` 는 어두운 OS 에서 [`AUTO_DARK`], 밝은 OS 에서 [`AUTO_LIGHT`]. 모르는 이름은 0(기본).
#[must_use]
pub fn resolve_index(name: &str, os_dark: bool) -> usize {
    if name == AUTO {
        index_of(if os_dark { AUTO_DARK } else { AUTO_LIGHT })
    } else {
        index_of(name)
    }
}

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

// ── 색별 덮어쓰기 (pytmux-786 3조각) ─────────────────────────────────────────
//
// 테마 위에 **한 칸씩** 얹는다 — 테마를 고른 뒤 「빨강만 좀 덜 쨍하게」 같은 손을 대는
// 자리다(Ghostty `palette = N=#rrggbb` · kitty `colorN` 과 같은 결). 설정 키는 넷이다:
//
// - `palette`          — 16색 칸 덮어쓰기. `N=#rrggbb` 를 공백·쉼표로 늘어놓는다(N = 0–15).
// - `foreground-color` — 기본 전경(SGR 39).
// - `background-color` — 기본 배경(SGR 49)과 창 바탕.
// - `selection-color`  — 마우스 선택의 배경. 비우면 종전처럼 **반전**이다.
//
// 뒤의 셋은 `cursor-color`·`status-bg` 와 **같은 표기**(`blue` · `brightblack` · `#rrggbb`)를
// 받는다 — 그 풀이는 `proto::status::color` 한 곳이라 여기(UI·프로토콜 무관 층)는 풀린 값
// ([`Pick`])만 받는다. 이름 색(`blue`)은 **덮어쓴 뒤의** 16색 칸을 가리킨다.
//
// 정본(파이썬 TUI)에는 넷 다 짝이 없다 — `theme` 과 같은 근거(호스트 단말이 팔레트를 쥔다).

/// 덮어쓴 색 하나가 가리키는 것.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Pick {
    /// 직접 적은 RGB(`#rrggbb`).
    Rgb([u8; 3]),
    /// 16색 칸(0–15) — 테마와 `palette` 를 먹인 **뒤의** 값을 쓴다.
    Ansi(usize),
}

/// 테마 위에 얹는 색별 덮어쓰기. 빈 칸(`None`)은 테마 그대로다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Overrides {
    pub ansi: [Option<[u8; 3]>; 16],
    pub fg: Option<Pick>,
    pub bg: Option<Pick>,
    pub selection: Option<Pick>,
}

impl Overrides {
    /// 아무것도 안 덮는다(= 테마 그대로).
    pub const NONE: Overrides = Overrides { ansi: [None; 16], fg: None, bg: None, selection: None };
}

impl Default for Overrides {
    fn default() -> Self {
        Self::NONE
    }
}

/// 캔버스가 실제로 쓰는 색 — 테마에 덮어쓰기를 먹인 결과.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Palette {
    pub fg: [u8; 3],
    pub bg: [u8; 3],
    pub ansi: [[u8; 3]; 16],
    /// 선택 배경. `None` = 반전(종전 동작).
    pub selection: Option<[u8; 3]>,
    /// 테마가 정한 커서 색(Ghostty `cursor-color` · pytmux-889). 사용자 `cursor-color` 가 이것을
    /// 이긴다 — 그 풀이는 뷰가 한다. `None` = 크롬 포커스색(종전 동작).
    pub cursor: Option<[u8; 3]>,
}

/// `#rrggbb` → RGB. 그 밖의 꼴은 `None`.
#[must_use]
pub fn parse_hex(text: &str) -> Option<[u8; 3]> {
    let hex = text.trim().strip_prefix('#')?;
    if hex.len() != 6 || !hex.is_ascii() {
        return None;
    }
    let byte = |i: usize| u8::from_str_radix(&hex[i..i + 2], 16).ok();
    Some([byte(0)?, byte(2)?, byte(4)?])
}

/// `palette` 값을 푼다 — `0=#1d1f21 9=#ff6e6e` (공백·쉼표 어느 쪽으로 갈라도 된다).
///
/// 돌려주는 둘째 값은 **못 읽은 조각**이다. 버리고 조용히 넘어가면 사용자는 자기가 적은 색이
/// 왜 안 먹는지 모른다 — 호출부가 그것을 알린다. 같은 칸을 두 번 적으면 나중 것이 이긴다
/// (설정 파일의 «나중 줄이 이긴다» 와 같은 결).
#[must_use]
pub fn parse_palette(text: &str) -> ([Option<[u8; 3]>; 16], Vec<String>) {
    let mut out = [None; 16];
    let mut bad = Vec::new();
    for token in text.split(|c: char| c.is_whitespace() || c == ',').filter(|t| !t.is_empty()) {
        let parsed = token.split_once('=').and_then(|(n, color)| {
            let n: usize = n.trim().parse().ok()?;
            (n < 16).then_some(())?;
            Some((n, parse_hex(color)?))
        });
        match parsed {
            Some((n, rgb)) => out[n] = Some(rgb),
            None => bad.push(token.to_owned()),
        }
    }
    (out, bad)
}

/// 테마 + 덮어쓰기 → 캔버스가 쓸 색. 순서: 16색 칸을 먼저 덮고, 전경·배경·선택의 이름 색은
/// **덮은 뒤의** 칸을 본다(`palette 4=#…` 와 `background-color blue` 를 함께 적으면 그 파랑이다).
///
/// 테마가 파일이면 차례는 `default` 값 → 파일이 적은 줄 → 이 덮어쓰기다(pytmux-889 D3 · Ghostty 의
/// «테마 먼저, 사용자 설정이 위» 와 같다). 앞의 둘은 [`ghostty::ThemeFile::colors`] 가 이미 접었다.
#[must_use]
pub fn apply(theme: &Colors, o: &Overrides) -> Palette {
    let mut ansi = theme.ansi;
    for (slot, over) in ansi.iter_mut().zip(o.ansi.iter()) {
        if let Some(rgb) = over {
            *slot = *rgb;
        }
    }
    let pick = |p: Pick| match p {
        Pick::Rgb(rgb) => rgb,
        Pick::Ansi(i) => ansi[i.min(15)],
    };
    Palette {
        fg: o.fg.map_or(theme.fg, pick),
        bg: o.bg.map_or(theme.bg, pick),
        ansi,
        selection: o.selection.map(pick).or(theme.selection),
        cursor: theme.cursor,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn color_theme_names_match_the_table() {
        let from_table: Vec<&str> = COLOR_THEMES.iter().map(|t| t.name).collect();
        assert_eq!(from_table[..], COLOR_THEME_NAMES[..from_table.len()]);
        assert_eq!(COLOR_THEME_NAMES.last(), Some(&AUTO));
        assert_eq!(COLOR_THEME_NAMES.len(), from_table.len() + 1);
    }

    #[test]
    fn unknown_theme_falls_back_to_the_default_slot() {
        assert_eq!(index_of("nope"), 0);
        assert_eq!(index_of("dracula"), 3);
        assert!(find("nope").is_none());
    }

    #[test]
    fn auto_follows_the_os_appearance_and_others_ignore_it() {
        assert_eq!(COLOR_THEMES[resolve_index("auto", true)].name, "default");
        assert_eq!(COLOR_THEMES[resolve_index("auto", false)].name, "solarized-light");
        // 고정 테마는 OS 가 어떻든 그대로다.
        assert_eq!(COLOR_THEMES[resolve_index("dracula", false)].name, "dracula");
        assert_eq!(COLOR_THEMES[resolve_index("dracula", true)].name, "dracula");
        assert_eq!(resolve_index("nope", false), 0);
        assert!(is_valid("auto") && is_valid("dracula") && !is_valid("nope"));
        // 어두운 쪽은 어둡고 밝은 쪽은 밝다(표가 뒤바뀌면 운다).
        let lum = |c: [u8; 3]| u32::from(c[0]) + u32::from(c[1]) + u32::from(c[2]);
        assert!(lum(COLOR_THEMES[resolve_index("auto", true)].bg) < 3 * 128);
        assert!(lum(COLOR_THEMES[resolve_index("auto", false)].bg) > 3 * 128);
    }

    #[test]
    fn palette_text_sets_only_the_slots_it_names_and_reports_the_rest() {
        let (slots, bad) = parse_palette("1=#ff0000, 15=#ABCDEF  x=#000000 16=#000000 3=red 4=#12345");
        assert_eq!(slots[1], Some([0xff, 0, 0]));
        assert_eq!(slots[15], Some([0xab, 0xcd, 0xef]));
        assert_eq!(slots.iter().filter(|s| s.is_some()).count(), 2);
        assert_eq!(bad, ["x=#000000", "16=#000000", "3=red", "4=#12345"]);
        // 같은 칸을 두 번 — 나중 것이 이긴다. 빈 값은 아무것도 안 덮는다.
        assert_eq!(parse_palette("2=#000001 2=#000002").0[2], Some([0, 0, 2]));
        assert_eq!(parse_palette("  ").0, [None; 16]);
        assert!(parse_palette("").1.is_empty());
    }

    #[test]
    fn overrides_land_on_top_of_the_theme_and_names_see_the_overridden_slots() {
        let theme = &COLOR_THEMES[0].colors();
        // 아무것도 안 덮으면 테마 그대로(선택은 반전 = None).
        let same = apply(theme, &Overrides::NONE);
        assert_eq!((same.fg, same.bg, same.ansi, same.selection), (theme.fg, theme.bg, theme.ansi, None));

        let mut o = Overrides::NONE;
        o.ansi[4] = Some([1, 2, 3]);
        o.fg = Some(Pick::Rgb([9, 9, 9]));
        o.bg = Some(Pick::Ansi(4)); // 이름 색 = 덮은 뒤의 칸
        o.selection = Some(Pick::Ansi(1));
        let p = apply(theme, &o);
        assert_eq!(p.ansi[4], [1, 2, 3]);
        assert_eq!(p.ansi[5], theme.ansi[5], "안 적은 칸은 테마 그대로");
        assert_eq!(p.fg, [9, 9, 9]);
        assert_eq!(p.bg, [1, 2, 3]);
        assert_eq!(p.selection, Some(theme.ansi[1]));
    }

    #[test]
    fn a_theme_selection_and_cursor_stay_under_the_user_overrides() {
        // 파일 테마가 준 선택·커서 색(pytmux-889) — 덮어쓰기가 없으면 그것, 있으면 덮어쓰기.
        let theme = Colors { selection: Some([7, 7, 7]), cursor: Some([8, 8, 8]), ..COLOR_THEMES[0].colors() };
        let p = apply(&theme, &Overrides::NONE);
        assert_eq!((p.selection, p.cursor), (Some([7, 7, 7]), Some([8, 8, 8])));
        let o = Overrides { selection: Some(Pick::Rgb([1, 1, 1])), ..Overrides::NONE };
        assert_eq!(apply(&theme, &o).selection, Some([1, 1, 1]), "사용자 selection-color 가 위");
        // 내장 줄은 둘 다 비어 있다(선택 = 반전 · 커서 = 포커스색 — 종전 그대로).
        let builtin = apply(&COLOR_THEMES[3].colors(), &Overrides::NONE);
        assert_eq!((builtin.selection, builtin.cursor), (None, None));
    }
}
