//! **Ghostty 테마 파일**을 캔버스 테마로 읽는다(pytmux-889).
//!
//! # 형식 (Ghostty 공식 문서 · 2026-12-10 대조 — 항목 표는 이슈 코멘트)
//!
//! 테마 파일은 Ghostty 의 **보통 설정 파일과 같은 문법**이다: `key = value` 줄, `=` 둘레 공백 무시,
//! 값의 둘레 따옴표 허용, `#` 로 시작하는 **줄 전체**만 주석, 빈 줄 무시, 키는 소문자(대소문자 구별),
//! 빈 값(`background =`)은 그 키를 기본값으로 되돌린다.
//!
//! # 무엇을 받나 (결정 D5 — 이슈에 적은 것)
//!
//! | 줄 | 받나 |
//! |---|---|
//! | `palette = N=COLOR` (N 0–15) | 16색 칸 |
//! | `background` · `foreground` | 기본 배경 · 전경 |
//! | `selection-background` | 선택 배경 |
//! | `cursor-color` | 커서 색(사용자 `cursor-color` 가 비었을 때만 — 뷰가 고른다) |
//! | `palette` 16–255 · `selection-foreground` · `cursor-text` · 그 밖의 모든 키 | **짝이 없어 건너뛰고 알린다** |
//! | `=` 없음 · 색 형식 오류 · N 형식 오류 · N ≥ 256 | **깨진 줄로 알린다** |
//!
//! 색은 `#rrggbb`·`rrggbb`(Ghostty 가 받는 hex 두 꼴). X11 색 이름과 `cell-foreground` 같은 특수값은
//! 이번에 안 받는다 — 깨진 줄로 알린다. 테마가 글꼴 같은 비색 옵션을 적어도 **색만** 받는다(테마가 글꼴을
//! 바꾸면 놀랍다 · Ghostty 문서도 신뢰할 수 없는 테마를 경고한다).
//!
//! # 어디서 찾나 (결정 D1·D2)
//!
//! 절대 경로·`~/` 경로는 그 파일이다. 그 밖은 **이름**이라 [`Lookup::dirs`] 차례로 찾고
//! (`ConfigEnv::theme_dirs`), **어디에도 없을 때만** 같은 이름의 내장 테마로 떨어진다 — 디렉터리의
//! 파일이 내장을 이긴다(D2 · 사용자 결정 2026-12-10 으로 뒤집음 · Ghostty 와 같은 차례). 내장 이름이
//! 파일로 가려지면 그 사실을 소식으로 한 번 알린다. `auto` 의 두 이름과 `light:X,dark:Y` 의 각 이름도
//! 같은 규칙이다. 라이트/다크 짝은 Ghostty 문법(둘 다 필수 · 차례 무관 · 공백 무시 · 결정 D4).
//!
//! # 조용한 실패 없음
//!
//! 못 찾음·못 읽음·짝 문법 오류는 **기본 테마로 떨어지고 오류**를 낸다. 깨진 줄은 그 줄만 버리고 오류로,
//! 짝 없는 줄은 소식으로 알린다(결정 D6 — Ghostty 테마 대부분에 `cursor-text` 가 있어 오류로 올리면
//! 기동마다 상태줄을 차지한다). 글은 [`Resolved::errors`]·[`Resolved::notices`] 로 나가고 뷰가 건다.

use super::{AUTO, AUTO_DARK, AUTO_LIGHT, COLOR_THEMES, Colors, find};
use crate::i18n::tf;
use std::path::{Path, PathBuf};

/// 읽다가 버린 줄 하나.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Skip {
    /// 형식이 깨진 줄 — 줄 번호(1부터)와 줄 글.
    Broken { line: usize, text: String },
    /// 읽었지만 pytmux 에 짝이 없는 줄 — 줄 번호와 이름(`cursor-text` · `palette 16–255`).
    Unsupported { line: usize, key: String },
}

/// 테마 파일 한 벌을 읽은 것. 안 적은 칸은 `None` 이다 — [`ThemeFile::colors`] 가 기본 테마로 메운다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ThemeFile {
    pub ansi: [Option<[u8; 3]>; 16],
    pub fg: Option<[u8; 3]>,
    pub bg: Option<[u8; 3]>,
    pub selection: Option<[u8; 3]>,
    pub cursor: Option<[u8; 3]>,
    pub skipped: Vec<Skip>,
}

/// `palette 16–255` — 짝 없는 칸을 한 이름으로 묶는다(256색 테마는 그 줄이 240개다).
const PALETTE_HIGH: &str = "palette 16–255";

impl ThemeFile {
    /// 글을 푼다. 같은 키를 두 번 적으면 **나중 것이 이긴다**(Ghostty 설정과 같다).
    #[must_use]
    pub fn parse(text: &str) -> Self {
        let mut out = Self::default();
        let text = text.strip_prefix('\u{feff}').unwrap_or(text);
        for (i, raw) in text.lines().enumerate() {
            let line = i + 1;
            let trimmed = raw.trim();
            if trimmed.is_empty() || trimmed.starts_with('#') {
                continue;
            }
            let broken = || Skip::Broken { line, text: trimmed.to_owned() };
            let Some((key, value)) = trimmed.split_once('=') else {
                out.skipped.push(broken());
                continue;
            };
            let key = key.trim();
            let value = unquote(value.trim());
            let slot = match key {
                "background" => &mut out.bg,
                "foreground" => &mut out.fg,
                "selection-background" => &mut out.selection,
                "cursor-color" => &mut out.cursor,
                "palette" => {
                    if value.is_empty() {
                        // 되풀이 키의 빈 값 = 목록을 비운다(Ghostty) — 16칸이 기본으로 돌아간다.
                        out.ansi = [None; 16];
                        continue;
                    }
                    match parse_palette_entry(value) {
                        Some((n, rgb)) if n < 16 => out.ansi[n] = Some(rgb),
                        Some(_) => {
                            out.skipped.push(Skip::Unsupported { line, key: PALETTE_HIGH.to_owned() });
                        }
                        None => out.skipped.push(broken()),
                    }
                    continue;
                }
                _ => {
                    out.skipped.push(Skip::Unsupported { line, key: key.to_owned() });
                    continue;
                }
            };
            if value.is_empty() {
                *slot = None; // 빈 값 = 기본으로 되돌린다.
            } else if let Some(rgb) = parse_color(value) {
                *slot = Some(rgb);
            } else {
                out.skipped.push(broken());
            }
        }
        out
    }

    /// 안 적은 칸을 **`default` 테마**로 메운 색(결정 D3 — Ghostty 도 빠진 칸은 자기 기본값이다).
    #[must_use]
    pub fn colors(&self) -> Colors {
        let base = COLOR_THEMES[0];
        let mut ansi = base.ansi;
        for (slot, over) in ansi.iter_mut().zip(self.ansi.iter()) {
            if let Some(rgb) = over {
                *slot = *rgb;
            }
        }
        Colors {
            fg: self.fg.unwrap_or(base.fg),
            bg: self.bg.unwrap_or(base.bg),
            ansi,
            selection: self.selection,
            cursor: self.cursor,
        }
    }
}

/// 둘레 큰따옴표 한 쌍을 벗긴다(`font-family = "JetBrains Mono"` 와 같은 결).
fn unquote(v: &str) -> &str {
    v.strip_prefix('"').and_then(|s| s.strip_suffix('"')).unwrap_or(v)
}

/// `#rrggbb` · `rrggbb` → RGB. 그 밖(X11 이름 · 세 자리 · 특수값)은 `None`.
#[must_use]
pub fn parse_color(text: &str) -> Option<[u8; 3]> {
    let t = text.trim();
    super::parse_hex(&format!("#{}", t.strip_prefix('#').unwrap_or(t)))
}

/// `N=COLOR` — N 은 10진, `0x`·`0o`·`0b` 접두를 받는다(Ghostty). N 은 0–255 이어야 한다.
fn parse_palette_entry(value: &str) -> Option<(usize, [u8; 3])> {
    let (n, color) = value.split_once('=')?;
    let n = n.trim();
    let (digits, radix) = match n.get(..2) {
        Some("0x" | "0X") => (&n[2..], 16),
        Some("0o" | "0O") => (&n[2..], 8),
        Some("0b" | "0B") => (&n[2..], 2),
        _ => (n, 10),
    };
    let n = usize::from_str_radix(digits, radix).ok()?;
    (n < 256).then_some(())?;
    Some((n, parse_color(color)?))
}

/// 이름을 찾을 자리 — 디렉터리 차례와 `~/` 를 펼 홈. 제품은 [`Lookup::from_env`], 시험은 직접 짓는다.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Lookup {
    pub dirs: Vec<PathBuf>,
    pub home: Option<PathBuf>,
}

impl Lookup {
    /// 이 프로세스의 환경에서 — `ConfigEnv::theme_dirs` 의 차례(결정 D1).
    #[must_use]
    pub fn from_env() -> Self {
        let env = crate::config::ConfigEnv::from_env();
        Self { dirs: env.theme_dirs(), home: env.home.clone() }
    }
}

/// `theme` 값이 고르는 것.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Spec<'a> {
    /// 한 벌 — OS 외관과 무관.
    One(&'a str),
    /// 라이트/다크 짝(`light:X,dark:Y` · `auto`).
    Pair { light: &'a str, dark: &'a str },
}

/// `theme` 값을 가른다. `light:`/`dark:` 가 보이는데 짝이 안 맞으면 `None`(호출부가 알린다).
///
/// 경로에 든 `:`(Windows `C:\…`)와 안 섞이게 **조각의 머리**가 `light:`·`dark:` 인지만 본다.
#[must_use]
pub fn parse_spec(value: &str) -> Option<Spec<'_>> {
    let value = unquote(value.trim());
    if value == AUTO {
        return Some(Spec::Pair { light: AUTO_LIGHT, dark: AUTO_DARK });
    }
    let parts: Vec<&str> = value.split(',').map(str::trim).collect();
    fn tagged<'v>(p: &'v str, tag: &str) -> Option<&'v str> {
        p.strip_prefix(tag).map(|r| unquote(r.trim()))
    }
    if !parts.iter().any(|p| tagged(p, "light:").is_some() || tagged(p, "dark:").is_some()) {
        return Some(Spec::One(value));
    }
    if parts.len() != 2 {
        return None;
    }
    let (mut light, mut dark) = (None, None);
    for p in &parts {
        let (slot, name) = if let Some(name) = tagged(p, "light:") {
            (&mut light, name)
        } else if let Some(name) = tagged(p, "dark:") {
            (&mut dark, name)
        } else {
            return None; // 머리 없는 조각
        };
        if slot.replace(name).is_some() {
            return None; // 같은 쪽이 둘
        }
    }
    match (light, dark) {
        (Some(l), Some(d)) if !l.is_empty() && !d.is_empty() => Some(Spec::Pair { light: l, dark: d }),
        _ => None,
    }
}

/// 이름 하나가 가리키는 파일. 경로면 그 파일, 이름이면 디렉터리 차례의 첫 파일.
/// 못 찾으면 `Err(찾아 본 곳)`.
fn locate(name: &str, lookup: &Lookup) -> Result<PathBuf, Vec<PathBuf>> {
    let tilde = name.strip_prefix("~/").or_else(|| name.strip_prefix("~\\"));
    let direct = match tilde {
        Some(rest) => lookup.home.as_ref().map(|h| h.join(rest)),
        None => Path::new(name).is_absolute().then(|| PathBuf::from(name)),
    };
    if let Some(path) = direct {
        return if path.is_file() { Ok(path) } else { Err(vec![path]) };
    }
    if tilde.is_some() {
        return Err(Vec::new()); // `~/` 인데 홈을 모른다
    }
    let tried: Vec<PathBuf> = lookup.dirs.iter().map(|d| d.join(name)).collect();
    tried.iter().find(|p| p.is_file()).cloned().ok_or(tried)
}

/// 고른 테마를 푼 결과 — 두 외관의 색과 사용자에게 걸 글.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Resolved {
    pub dark: Colors,
    pub light: Colors,
    /// OS 외관을 따르나(짝 · `auto`). 아니면 `dark == light` 다.
    pub follows_os: bool,
    /// 오류(상태줄 한 줄 + 이력) — 못 찾음·못 읽음·짝 문법·깨진 줄.
    pub errors: Vec<String>,
    /// 소식(이력에만) — 짝 없는 줄.
    pub notices: Vec<String>,
}

impl Resolved {
    /// 지금 외관이 쓸 색.
    #[must_use]
    pub fn colors(&self, os_dark: bool) -> Colors {
        if os_dark || !self.follows_os { self.dark } else { self.light }
    }
}

/// 한 벌을 푼다 — 파일(경로·디렉터리 차례)이 먼저고, 이름이 어디에도 없을 때만 같은 이름의 내장
/// 테마다(D2 · 2026-12-10 뒤집음). 실패는 기본 테마 + 오류.
fn resolve_one(name: &str, lookup: &Lookup, errors: &mut Vec<String>, notices: &mut Vec<String>) -> Colors {
    let default = COLOR_THEMES[0].colors();
    let path = match locate(name, lookup) {
        Ok(p) => {
            if find(name).is_some() {
                // 내장 이름이 파일로 가려졌다 — 설정 판이 돌리는 그 이름이 다른 색으로 보이는 까닭을
                // 사용자가 알 수 있게(소식 · 이력에만).
                notices.push(tf(
                    "테마 {name}: 같은 이름의 내장 테마 대신 파일을 씁니다 ({path})",
                    &[("name", name), ("path", &p.display().to_string())],
                ));
            }
            p
        }
        Err(tried) => {
            // 파일이 어디에도 없을 때만 내장이다.
            if let Some(t) = find(name) {
                return t.colors();
            }
            let tried: Vec<String> = tried.iter().map(|p| p.display().to_string()).collect();
            let tried = if tried.is_empty() { "—".to_owned() } else { tried.join(" · ") };
            errors.push(tf(
                "테마를 못 찾았습니다: {name} — 기본 테마로 그립니다 (찾아 본 곳: {tried})",
                &[("name", name), ("tried", &tried)],
            ));
            return default;
        }
    };
    let text = match std::fs::read(&path) {
        Ok(bytes) => String::from_utf8_lossy(&bytes).into_owned(),
        Err(e) => {
            errors.push(tf(
                "테마 파일을 못 읽었습니다: {path} ({err}) — 기본 테마로 그립니다",
                &[("path", &path.display().to_string()), ("err", &e.to_string())],
            ));
            return default;
        }
    };
    let file = ThemeFile::parse(&text);
    let (broken, unsupported) = summarize(&file.skipped);
    if let Some(lines) = broken {
        errors.push(tf("테마 {name} 에서 못 읽어 버린 줄: {lines}", &[("name", name), ("lines", &lines)]));
    }
    if let Some(keys) = unsupported {
        notices.push(tf(
            "테마 {name} 에서 pytmux 에 짝이 없어 건너뛴 줄: {keys}",
            &[("name", name), ("keys", &keys)],
        ));
    }
    file.colors()
}

/// 버린 줄을 글 두 줄로 — (깨진 줄, 짝 없는 줄). 길면 앞의 몇 개와 남은 수.
fn summarize(skipped: &[Skip]) -> (Option<String>, Option<String>) {
    const SHOW: usize = 6;
    let broken: Vec<String> = skipped
        .iter()
        .filter_map(|s| match s {
            Skip::Broken { line, text } => Some(format!("L{line} `{text}`")),
            Skip::Unsupported { .. } => None,
        })
        .collect();
    // 짝 없는 줄은 이름으로 묶는다(같은 이름이 여러 줄이면 ×N).
    let mut keys: Vec<(String, usize)> = Vec::new();
    for s in skipped {
        if let Skip::Unsupported { key, .. } = s {
            match keys.iter_mut().find(|(k, _)| k == key) {
                Some((_, n)) => *n += 1,
                None => keys.push((key.clone(), 1)),
            }
        }
    }
    let keys: Vec<String> =
        keys.into_iter().map(|(k, n)| if n > 1 { format!("{k} ×{n}") } else { k }).collect();
    let join = |items: Vec<String>| -> Option<String> {
        if items.is_empty() {
            return None;
        }
        let more = items.len().saturating_sub(SHOW);
        let mut text = items.into_iter().take(SHOW).collect::<Vec<_>>().join(" · ");
        if more > 0 {
            text.push_str(&tf(" 외 {n}건", &[("n", &more.to_string())]));
        }
        Some(text)
    };
    (join(broken), join(keys))
}

/// `theme` 값 → 두 외관의 색 + 알림. 파일은 **지금** 읽는다(설정을 들일 때마다 — 파일을 고치고
/// `source-file` 하면 다시 읽힌다). OS 외관이 바뀔 때는 다시 읽지 않는다(두 벌을 미리 푼다).
#[must_use]
pub fn resolve(value: &str, lookup: &Lookup) -> Resolved {
    let mut errors = Vec::new();
    let mut notices = Vec::new();
    let (dark, light, follows_os) = match parse_spec(value) {
        Some(Spec::One(name)) => {
            let c = resolve_one(name, lookup, &mut errors, &mut notices);
            (c, c, false)
        }
        Some(Spec::Pair { light, dark }) => {
            let d = resolve_one(dark, lookup, &mut errors, &mut notices);
            let l = resolve_one(light, lookup, &mut errors, &mut notices);
            (d, l, true)
        }
        None => {
            errors.push(tf(
                "theme 값의 light:/dark: 짝이 맞지 않습니다: {value} — light:X,dark:Y 로 적습니다. 기본 테마로 그립니다",
                &[("value", value.trim())],
            ));
            let c = COLOR_THEMES[0].colors();
            (c, c, false)
        }
    };
    // 짝의 두 쪽이 같은 파일이면 같은 글이 둘 — 한 번만.
    let dedup = |v: &mut Vec<String>| {
        let mut seen = std::collections::HashSet::new();
        v.retain(|m| seen.insert(m.clone()));
    };
    dedup(&mut errors);
    dedup(&mut notices);
    Resolved { dark, light, follows_os, errors, notices }
}

#[cfg(test)]
#[path = "ghostty_tests.rs"]
mod tests;
