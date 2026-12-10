//! Ghostty 테마 파일 읽기(pytmux-889)의 시험.
//!
//! 픽스처 셋은 이 저장소가 **직접 지은** 테마다(`crates/base/testdata/ghostty_themes/` — Ghostty 묶음은
//! 라이선스 확인 전이라 안 쓴다): 어두운 것(`pytmux-test-dusk`) · 밝은 것(`pytmux-test-paper` — 표기
//! 갈래를 섞었다) · 줄이 빠진 것(`pytmux-test-partial`). 기대값은 파일을 다시 읽어 만들지 않고
//! **손으로 적은 표**다 — 파서가 틀리면 기대값도 같이 틀리는 자가 되지 않게.

use super::super::{COLOR_THEMES, Overrides, Pick, apply};
use super::*;

const DUSK: &str = include_str!("../../testdata/ghostty_themes/pytmux-test-dusk");
const PAPER: &str = include_str!("../../testdata/ghostty_themes/pytmux-test-paper");
const PARTIAL: &str = include_str!("../../testdata/ghostty_themes/pytmux-test-partial");

fn fixture_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("testdata").join("ghostty_themes")
}

fn fixture(name: &str) -> String {
    fixture_dir().join(name).display().to_string()
}

/// 시험마다 제 몫의 빈 디렉터리(병렬 시험이 서로 안 밟게 — 이름 + pid).
fn scratch(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("pytmux-889-{}-{name}", std::process::id()));
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

const fn h(rgb: u32) -> [u8; 3] {
    [(rgb >> 16) as u8, (rgb >> 8) as u8, rgb as u8]
}

#[test]
fn the_dark_fixture_reads_into_all_sixteen_slots_and_the_defaults() {
    let file = ThemeFile::parse(DUSK);
    let c = file.colors();
    let want: [[u8; 3]; 16] = [
        h(0x101418), h(0xe06c75), h(0x98c379), h(0xe5c07b),
        h(0x61afef), h(0xc678dd), h(0x56b6c2), h(0xabb2bf),
        h(0x5c6370), h(0xff7a85), h(0xb5e890), h(0xffd68a),
        h(0x7cc4ff), h(0xde96f0), h(0x6fd3de), h(0xf2f4f8),
    ];
    assert_eq!(c.ansi, want);
    assert_eq!((c.fg, c.bg), (h(0xd0d6de), h(0x14181d)));
    assert_eq!((c.selection, c.cursor), (Some(h(0x2c3e50)), Some(h(0xf0c674))));
    // 짝 없는 두 줄만 버렸다 — 깨진 줄은 없다.
    assert_eq!(
        file.skipped,
        [
            Skip::Unsupported { line: 21, key: "cursor-text".into() },
            Skip::Unsupported { line: 23, key: "selection-foreground".into() },
        ]
    );
}

#[test]
fn the_light_fixture_reads_every_spelling_ghostty_accepts() {
    // `#` 없는 hex · 값 둘레 따옴표 · `=` 둘레 공백 없음 · `0x` 칸 번호.
    let file = ThemeFile::parse(PAPER);
    let c = file.colors();
    let want: [[u8; 3]; 16] = [
        h(0x2e3440), h(0xb3261e), h(0x2e7d32), h(0x8d6e00),
        h(0x1e5bb8), h(0x8e3fa8), h(0x00796b), h(0xc9ccd1),
        h(0x5f6670), h(0xd93a30), h(0x43a047), h(0xb08900),
        h(0x3b7ddd), h(0xa855c7), h(0x11998a), h(0xffffff),
    ];
    assert_eq!(c.ansi, want);
    assert_eq!((c.fg, c.bg), (h(0x3b4252), h(0xfbfaf6)));
    assert_eq!((c.selection, c.cursor), (Some(h(0xd6e4f5)), Some(h(0x1e5bb8))));
    assert!(file.skipped.is_empty(), "{:?}", file.skipped);
}

#[test]
fn the_partial_fixture_fills_the_missing_lines_from_the_default_theme() {
    let file = ThemeFile::parse(PARTIAL);
    let c = file.colors();
    let base = COLOR_THEMES[0];
    let mut want = base.ansi;
    want[1] = h(0xaa3344);
    want[4] = h(0x3355aa);
    want[12] = h(0x7799ff);
    assert_eq!(c.ansi, want);
    assert_eq!(c.bg, h(0x202020));
    assert_eq!(c.fg, base.fg, "안 적은 전경 = default");
    assert_eq!((c.selection, c.cursor), (None, None), "안 적은 선택·커서 = 종전(반전·포커스색)");
    assert!(file.skipped.is_empty());
}

#[test]
fn broken_lines_are_dropped_alone_and_reported_with_their_line_numbers() {
    let text = "\
palette = 1=#111111
palette = 2=#zzzzzz
palette = 300=#000000
palette = x=#000000
palette = 3
background = darkslategray
foreground = #222222
this line has no equals
cursor-color = cell-foreground
palette = 200=#123456
palette = 0x11=#123456
font-family = Iosevka
palette = 4=#444444
";
    let file = ThemeFile::parse(text);
    // 나머지는 적용된다.
    let c = file.colors();
    assert_eq!((c.ansi[1], c.ansi[4], c.fg), (h(0x111111), h(0x444444), h(0x222222)));
    assert_eq!(c.ansi[2], COLOR_THEMES[0].ansi[2], "깨진 줄의 칸은 기본 그대로");
    assert_eq!(c.bg, COLOR_THEMES[0].bg, "X11 이름은 이번에 안 받는다");
    assert_eq!(c.cursor, None);
    let broken: Vec<usize> = file
        .skipped
        .iter()
        .filter_map(|s| match s {
            Skip::Broken { line, .. } => Some(*line),
            Skip::Unsupported { .. } => None,
        })
        .collect();
    assert_eq!(broken, [2, 3, 4, 5, 6, 8, 9]);
    // 16–255 칸과 비색 키는 «깨짐» 이 아니라 «짝 없음» 이다.
    let unsupported: Vec<(usize, &str)> = file
        .skipped
        .iter()
        .filter_map(|s| match s {
            Skip::Unsupported { line, key } => Some((*line, key.as_str())),
            Skip::Broken { .. } => None,
        })
        .collect();
    assert_eq!(unsupported, [(10, PALETTE_HIGH), (11, PALETTE_HIGH), (12, "font-family")]);

    // 사용자에게 가는 글 — 줄 번호와 글이 그대로 보인다.
    let dir = scratch("broken");
    std::fs::write(dir.join("broken"), text).unwrap();
    let r = resolve("broken", &Lookup { dirs: vec![dir.clone()], home: None });
    assert_eq!(r.errors.len(), 1, "{:?}", r.errors);
    for needle in ["L2 `palette = 2=#zzzzzz`", "L3 ", "L8 `this line has no equals`", "외 1건"] {
        assert!(r.errors[0].contains(needle), "{needle} 가 없다: {}", r.errors[0]);
    }
    assert_eq!(r.notices.len(), 1);
    assert!(r.notices[0].contains("palette 16–255 ×2") && r.notices[0].contains("font-family"), "{:?}", r.notices);
    assert_eq!(r.dark.ansi[4], h(0x444444), "알려도 나머지는 걸린다");
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn comments_blank_lines_empty_values_and_later_lines() {
    let text = "\u{feff}# 주석\n\n  # 들여 쓴 주석\nbackground = #010101\nbackground = #020202\n\
                palette = 5=#050505\nforeground = #0f0f0f\nforeground =\npalette =\npalette = 6=#060606\n";
    let file = ThemeFile::parse(text);
    let c = file.colors();
    assert_eq!(c.bg, h(0x020202), "나중 줄이 이긴다");
    assert_eq!(c.fg, COLOR_THEMES[0].fg, "빈 값 = 기본으로 되돌림");
    assert_eq!(c.ansi[5], COLOR_THEMES[0].ansi[5], "`palette =` 는 앞의 칸을 비운다");
    assert_eq!(c.ansi[6], h(0x060606));
    assert!(file.skipped.is_empty(), "{:?}", file.skipped);
}

#[test]
fn a_missing_theme_falls_back_to_the_default_and_says_so() {
    let default = COLOR_THEMES[0].colors();
    let dir = scratch("missing");
    // 이름 — 찾아 본 곳까지 알린다.
    let r = resolve("no-such-theme", &Lookup { dirs: vec![dir.clone()], home: None });
    assert_eq!((r.dark, r.light, r.follows_os), (default, default, false));
    assert_eq!(r.errors.len(), 1);
    assert!(r.errors[0].contains("no-such-theme") && r.errors[0].contains(&dir.display().to_string()));
    // 절대 경로도 같다.
    let gone = dir.join("gone").display().to_string();
    let r = resolve(&gone, &Lookup::default());
    assert_eq!(r.dark, default);
    assert!(r.errors[0].contains(&gone), "{:?}", r.errors);
    // 디렉터리를 가리키면 파일이 아니다 — 못 찾음.
    let r = resolve(&dir.display().to_string(), &Lookup::default());
    assert_eq!((r.dark, r.errors.len()), (default, 1));
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn an_unreadable_theme_file_falls_back_to_the_default_and_says_so() {
    let dir = scratch("unreadable");
    let path = dir.join("locked");
    std::fs::write(&path, DUSK).unwrap();
    // 읽기를 막는다 — Windows 는 공유 없이 연 핸들(공유 위반), 유닉스는 권한 0.
    #[cfg(windows)]
    let _hold = {
        use std::os::windows::fs::OpenOptionsExt;
        std::fs::OpenOptions::new().read(true).share_mode(0).open(&path).unwrap()
    };
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0)).unwrap();
        if std::fs::read(&path).is_ok() {
            // root 는 권한 0 도 읽는다 — 이 상자에서는 이 갈래를 못 잰다.
            let _ = std::fs::remove_dir_all(dir);
            return;
        }
    }
    let r = resolve(&path.display().to_string(), &Lookup::default());
    assert_eq!(r.dark, COLOR_THEMES[0].colors());
    assert_eq!(r.errors.len(), 1);
    assert!(r.errors[0].contains("못 읽었습니다"), "{:?}", r.errors);
    #[cfg(windows)]
    drop(_hold);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600));
    }
    let _ = std::fs::remove_dir_all(dir);
}

#[test]
fn names_are_looked_up_in_order_and_files_beat_the_builtins() {
    let first = scratch("order-a");
    let second = scratch("order-b");
    std::fs::write(second.join("mine"), "background = #000002\n").unwrap();
    let lookup = Lookup { dirs: vec![first.clone(), second.clone()], home: None };
    assert_eq!(resolve("mine", &lookup).dark.bg, h(0x000002), "둘째 자리에서 찾는다");
    std::fs::write(first.join("mine"), "background = #000001\n").unwrap();
    assert_eq!(resolve("mine", &lookup).dark.bg, h(0x000001), "앞 자리가 이긴다");
    // 공백 든 이름(Ghostty 테마 이름 대부분) · 둘레 따옴표.
    std::fs::write(first.join("Two Words"), "background = #000003\n").unwrap();
    assert_eq!(resolve("Two Words", &lookup).dark.bg, h(0x000003));
    assert_eq!(resolve("\"Two Words\"", &lookup).dark.bg, h(0x000003));
    // D2(2026-12-10 뒤집음 · Ghostty 와 같다) — 대조군: 파일이 없으면 내장 것이고 아무 말도 없다.
    let builtin = super::super::find("dracula").unwrap();
    let r = resolve("dracula", &lookup);
    assert_eq!(r.dark, builtin.colors());
    assert!(r.errors.is_empty() && r.notices.is_empty(), "{r:?}");
    // 디렉터리 어디에든(여기서는 둘째 자리) 같은 이름 파일이 있으면 그것이 이기고, 가렸다고 알린다.
    std::fs::write(second.join("dracula"), "background = #000004\n").unwrap();
    let r = resolve("dracula", &lookup);
    assert_eq!(r.dark.bg, h(0x000004), "디렉터리의 파일이 내장을 이긴다");
    assert_eq!(r.dark.ansi, COLOR_THEMES[0].ansi, "파일이 안 적은 칸은 default — 내장 dracula 와 섞지 않는다");
    assert!(r.errors.is_empty());
    assert_eq!(r.notices.len(), 1, "{:?}", r.notices);
    assert!(r.notices[0].contains("dracula") && r.notices[0].contains(&second.display().to_string()));
    // `auto` 의 이름(`default` · `solarized-light`)도 같은 규칙이다.
    std::fs::write(first.join("solarized-light"), "background = #000005\n").unwrap();
    let r = resolve("auto", &lookup);
    assert_eq!(r.colors(false).bg, h(0x000005), "auto 의 밝은 쪽도 파일이 이긴다");
    assert_eq!(r.colors(true), COLOR_THEMES[0].colors(), "파일 없는 쪽은 내장 그대로");
    // 짝의 각 이름도.
    let r = resolve("light:dracula,dark:default", &lookup);
    assert_eq!((r.colors(false).bg, r.colors(true)), (h(0x000004), COLOR_THEMES[0].colors()));
    let _ = std::fs::remove_dir_all(first);
    let _ = std::fs::remove_dir_all(second);
}

#[test]
fn a_tilde_path_opens_under_home() {
    let home = scratch("home");
    std::fs::create_dir_all(home.join("t")).unwrap();
    std::fs::write(home.join("t").join("x"), "foreground = #0a0a0a\n").unwrap();
    let lookup = Lookup { dirs: Vec::new(), home: Some(home.clone()) };
    assert_eq!(resolve("~/t/x", &lookup).dark.fg, h(0x0a0a0a));
    // 홈을 모르면 못 찾음으로 알린다.
    assert_eq!(resolve("~/t/x", &Lookup::default()).errors.len(), 1);
    let _ = std::fs::remove_dir_all(home);
}

#[test]
fn light_dark_pairs_parse_like_ghostty() {
    use Spec::{One, Pair};
    assert_eq!(parse_spec("light:a,dark:b"), Some(Pair { light: "a", dark: "b" }));
    assert_eq!(parse_spec(" dark: B c , light: A "), Some(Pair { light: "A", dark: "B c" }), "차례·공백");
    assert_eq!(parse_spec("auto"), Some(Pair { light: "solarized-light", dark: "default" }));
    assert_eq!(parse_spec("dracula"), Some(One("dracula")));
    // Windows 경로의 `:` 는 짝이 아니다.
    assert_eq!(parse_spec(r"C:\t\dusk"), Some(One(r"C:\t\dusk")));
    for bad in ["light:a", "dark:b", "light:a,light:b", "light:a,dark:b,dark:c", "light:a,b", "light:,dark:b"] {
        assert_eq!(parse_spec(bad), None, "{bad}");
    }
    let r = resolve("light:a", &Lookup::default());
    assert_eq!((r.dark, r.follows_os, r.errors.len()), (COLOR_THEMES[0].colors(), false, 1));
    assert!(r.errors[0].contains("light:X,dark:Y"));
}

#[test]
fn a_pair_resolves_both_sides_and_the_os_picks_one() {
    let lookup = Lookup { dirs: vec![fixture_dir()], home: None };
    let r = resolve("light:pytmux-test-paper,dark:pytmux-test-dusk", &lookup);
    assert!(r.follows_os && r.errors.is_empty());
    assert_eq!(r.colors(true).bg, h(0x14181d));
    assert_eq!(r.colors(false).bg, h(0xfbfaf6));
    // 경로와 내장 이름을 섞어도 된다.
    let r = resolve(&format!("dark:dracula,light:{}", fixture("pytmux-test-paper")), &Lookup::default());
    assert_eq!(r.colors(true).bg, super::super::find("dracula").unwrap().bg);
    assert_eq!(r.colors(false).bg, h(0xfbfaf6));
    // `auto` 는 종전 그대로(어두움 = default · 밝음 = solarized-light).
    let r = resolve("auto", &Lookup::default());
    assert_eq!(r.colors(true), COLOR_THEMES[0].colors());
    assert_eq!(r.colors(false), super::super::find("solarized-light").unwrap().colors());
    // 한 벌은 OS 를 안 따른다.
    let r = resolve(&fixture("pytmux-test-dusk"), &Lookup::default());
    assert!(!r.follows_os);
    assert_eq!(r.colors(false).bg, h(0x14181d));
    // 짝 양쪽이 같은 파일이면 알림은 한 번.
    let r = resolve("light:pytmux-test-dusk,dark:pytmux-test-dusk", &lookup);
    assert_eq!(r.notices.len(), 1, "{:?}", r.notices);
}

#[test]
fn user_overrides_land_on_top_of_a_theme_file() {
    // 기존 `overrides_land_on_top_of_the_theme…` 와 같은 규칙 — 파일 테마 위에서도.
    let theme = ThemeFile::parse(DUSK).colors();
    let o = Overrides {
        ansi: {
            let mut a = [None; 16];
            a[4] = Some([1, 2, 3]);
            a
        },
        fg: Some(Pick::Rgb([9, 9, 9])),
        bg: Some(Pick::Ansi(4)),
        selection: Some(Pick::Ansi(1)),
    };
    let p = apply(&theme, &o);
    assert_eq!(p.ansi[4], [1, 2, 3], "사용자 palette 가 파일 위");
    assert_eq!(p.ansi[5], h(0xc678dd), "안 덮은 칸은 파일 값");
    assert_eq!(p.fg, [9, 9, 9]);
    assert_eq!(p.bg, [1, 2, 3], "이름 색은 덮은 뒤의 칸");
    assert_eq!(p.selection, Some(h(0xe06c75)), "사용자 selection-color 가 파일의 selection-background 위");
    assert_eq!(p.cursor, Some(h(0xf0c674)), "커서는 파일 값(사용자 cursor-color 는 뷰가 고른다)");
    let none = apply(&theme, &Overrides::NONE);
    assert_eq!((none.fg, none.bg, none.selection), (h(0xd0d6de), h(0x14181d), Some(h(0x2c3e50))));
}
