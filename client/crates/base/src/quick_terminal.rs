//! 퀵 터미널 — 전역 핫키로 뜨는 드롭다운 창(pytmux-790)의 **순수 판정**.
//!
//! OS 를 부르는 쪽은 `gui/src/quick_window.rs` 한 곳이고, 여기는 그쪽이 묻는 것에 값으로만
//! 답한다(계층 규칙 — `base` 에는 UI 의존이 없다):
//!
//! - 설정 줄 셋 — [`QuickSettings`] (`quick-terminal-hotkey`·`-height`·`-autohide`).
//! - 핫키 글 → 조합 — [`parse_hotkey`]. 받는 키 집합은 상류 전역 핫키 감싸개
//!   (`warpui/src/windowing/winit/delegate/global_hotkey.rs` 의 `hotkey_for_keystroke`)가
//!   OS 에 넘길 수 있는 것과 **같다** — 여기서 받고 저기서 못 넘기면 «설정은 받았는데 안
//!   먹는다» 가 된다.
//! - 토글 상태 기계 — [`step`]. 보임/숨김/아직 없음 셋과, 핫키·닫기·포커스 잃음 셋.
//! - 닫기 판정 — [`close_verdict`]. 퀵 창의 «닫기»는 **숨김**이고 그 밖의 창은 종전대로
//!   프로세스를 끝낸다(pytmux-163 의 계약을 깨지 않는다).
//!
//! # GUI 만의 것이다 (갈림 ⓒ OS 창 통합)
//!
//! 정본 Textual 클라는 남의 단말 창 안에서 돌아 OS 창도 전역 조합도 쥐지 않는다. 설정 줄은
//! 같은 파일에 적히지만 정본 파서는 모르는 줄을 넘긴다(`config.rs` 머리말) — 선례는
//! `secure-keyboard-entry`(pytmux-794). 갈림 대장의 줄은 명령줄 `--quick` 하나다.
//!
//! # 왜 설정을 `Config` 가 아니라 여기서 읽나 (S1 임시)
//!
//! 이 조각을 만든 날 `config.rs` 를 병렬 작업이 쥐고 있었다. 그래서 같은 `set <이름> <값>`
//! 문법을 **이 세 줄에 한해** 여기서 읽는다(BOM·주석·빈 값 규칙은 `Config::apply_text` 와
//! 같게). 퀵 프로세스는 이 값을 **기동 때 한 번** 읽으므로 런타임 `set`·`source-file` 이
//! 못 닿는 것은 지금 손해가 없다. 설정 판 줄로 올릴 때(S2) `Config` 의 필드로 옮긴다.

/// 퀵 창 높이(화면 높이의 %) — 기본·하한·상한.
pub const HEIGHT_DEFAULT: u8 = 40;
pub const HEIGHT_LO: u8 = 10;
pub const HEIGHT_HI: u8 = 100;

/// 설정 줄 이름 셋(설정 파일에 적는 철자 그대로).
pub const KEY_HOTKEY: &str = "quick-terminal-hotkey";
pub const KEY_HEIGHT: &str = "quick-terminal-height";
pub const KEY_AUTOHIDE: &str = "quick-terminal-autohide";

/// 퀵 터미널 설정 세 줄.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct QuickSettings {
    /// 핫키 글 그대로(빈 값 = **꺼짐**, 기본). 풀이는 [`parse_hotkey`].
    ///
    /// 기본이 꺼짐인 이유: 전역 핫키는 시스템 전체에서 그 조합을 먹는다. 권고안
    /// `ctrl+backtick` 은 VS Code 의 터미널 토글과 정면으로 겹치고 `win+backtick` 은
    /// Windows Terminal 의 퀘이크 모드와 겹친다 — 사용자가 고르게 둔다(설계 §6 ③).
    pub hotkey: String,
    /// 화면 높이의 % ([`HEIGHT_LO`]~[`HEIGHT_HI`], 기본 [`HEIGHT_DEFAULT`]).
    pub height_pct: u8,
    /// 포커스를 잃으면 숨길까(기본 켜짐 — Ghostty·iTerm2 핫키 창의 기본과 같다).
    pub autohide: bool,
}

impl Default for QuickSettings {
    fn default() -> Self {
        Self { hotkey: String::new(), height_pct: HEIGHT_DEFAULT, autohide: true }
    }
}

impl QuickSettings {
    /// 설정 파일 글에서 세 줄을 읽는다. 모르는 줄은 넘기고, 못 읽는 값은 기본 그대로다.
    pub fn parse(text: &str) -> Self {
        let mut out = Self::default();
        let text = text.strip_prefix('\u{feff}').unwrap_or(text);
        for line in text.lines() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let mut words = line.split_whitespace();
            if words.next() != Some("set") {
                continue;
            }
            let Some(option) = words.next() else { continue };
            // 값은 줄의 나머지 전부(`Config::apply_text` 와 같다). 빈 값은 그 줄을 넘긴다.
            let value = words.collect::<Vec<_>>().join(" ");
            if value.is_empty() {
                continue;
            }
            match option.replace('_', "-").to_ascii_lowercase().as_str() {
                KEY_HOTKEY => out.hotkey = value.trim().to_owned(),
                KEY_HEIGHT => {
                    // 범위 밖은 **자른다**(버리지 않는다) — `inactive-dim-ratio` 와 같은 규칙.
                    if let Ok(n) = value.trim().trim_end_matches('%').parse::<u32>() {
                        out.height_pct = n.clamp(HEIGHT_LO as u32, HEIGHT_HI as u32) as u8;
                    }
                }
                KEY_AUTOHIDE => out.autohide = on_off(&value),
                _ => {}
            }
        }
        out
    }

    /// 설정 파일을 찾아 읽는다(탐색 차례는 `Config::path` 그대로). 없으면 기본값.
    pub fn load() -> Self {
        crate::config::Config::path()
            .and_then(|path| std::fs::read_to_string(path).ok())
            .map(|text| Self::parse(&text))
            .unwrap_or_default()
    }
}

/// `on`/`true`/`1`/`yes` 를 참으로 — `config.rs` 의 같은 이름 함수와 같은 목록이다.
fn on_off(value: &str) -> bool {
    matches!(value.trim().to_ascii_lowercase().as_str(), "on" | "true" | "1" | "yes")
}

/// 전역 핫키 하나 — 수정키 넷 + 키 이름(상류 `Keystroke.key` 와 같은 철자).
///
/// Meta 칸이 없는 것은 상류가 전역 핫키에서 Meta 를 Alt 로 접기 때문이다
/// (`warpui_core/src/core/app.rs` 의 `register_global_shortcut`) — 여기서 미리 접어 둔다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Hotkey {
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
    /// Windows 키 · ⌘ (상류 `Keystroke.cmd`).
    pub cmd: bool,
    pub key: String,
}

impl Hotkey {
    /// 사람이 읽는 표기(`ctrl+alt+``). 오류·알림 문구에 쓴다.
    pub fn label(&self) -> String {
        let mut parts: Vec<&str> = Vec::new();
        if self.ctrl {
            parts.push("ctrl");
        }
        if self.alt {
            parts.push("alt");
        }
        if self.shift {
            parts.push("shift");
        }
        if self.cmd {
            parts.push("super");
        }
        let key = match self.key.as_str() {
            " " => "space",
            other => other,
        };
        parts.push(key);
        parts.join("+")
    }
}

/// 상류가 OS 에 넘길 수 있는 **한 글자** 키(`hotkey_for_keystroke` 의 한 글자 갈래).
/// 대문자는 소문자로 접은 뒤 견준다 — Shift 는 수정키로만 적는다.
const SINGLE_CHARS: &str = "`~-_=+0123456789!@#$%^&*()abcdefghijklmnopqrstuvwxyz[{]}\\|;'\",<.>/? ";

/// 상류가 OS 에 넘길 수 있는 **이름** 키(`hotkey_for_keystroke` 의 특수키 갈래와 같은 표).
const NAMED: &[&str] = &[
    "backspace", "tab", "enter", "up", "down", "left", "right", "home", "end", "pageup",
    "pagedown", "insert", "delete", "escape", "numpadenter", "f1", "f2", "f3", "f4", "f5", "f6",
    "f7", "f8", "f9", "f10", "f11", "f12", "f13", "f14", "f15", "f16", "f17", "f18", "f19", "f20",
];

/// 사람이 적기 쉬운 별명 → 위 표의 철자.
const ALIASES: &[(&str, &str)] = &[
    ("backtick", "`"),
    ("backquote", "`"),
    ("grave", "`"),
    ("space", " "),
    ("esc", "escape"),
    ("return", "enter"),
    ("del", "delete"),
    ("bs", "backspace"),
    ("pgup", "pageup"),
    ("pgdn", "pagedown"),
    ("minus", "-"),
    ("equal", "="),
    ("equals", "="),
    ("comma", ","),
    ("period", "."),
    ("slash", "/"),
    ("semicolon", ";"),
    ("quote", "'"),
    ("backslash", "\\"),
];

/// 수정키 없이도 받는 키 — 어느 앱도 안 쓰는 F13~F20 뿐이다. 그 밖의 키를 수정키 없이
/// 전역으로 쥐면 **모든 앱에서 그 키가 사라진다**(`a` 하나를 적으면 아무 데서도 `a` 를 못 친다).
const BARE_OK: &[&str] = &["f13", "f14", "f15", "f16", "f17", "f18", "f19", "f20"];

/// 핫키 글 하나를 읽는다. `Ok(None)` = **꺼짐**(빈 값 · `off` · `none`).
///
/// 문법: 수정키를 `+`(또는 `-`)로 잇고 마지막에 키 하나 — `ctrl+backtick` · `ctrl+alt+t` ·
/// `C-M-t`(tmux 철자) · `f13`. 수정키 낱말: `ctrl`/`control`/`c` · `alt`/`option`/`opt`/
/// `meta`/`m`(Alt 로 접힌다) · `shift`/`s` · `super`/`win`/`cmd`/`command`. 대소문자는 안 가린다.
///
/// 오류는 사용자에게 그대로 보일 문장이다(무엇이 틀렸고 무엇을 적을 수 있나).
pub fn parse_hotkey(text: &str) -> Result<Option<Hotkey>, String> {
    let text = text.trim();
    let lower = text.to_ascii_lowercase();
    if lower.is_empty() || lower == "off" || lower == "none" {
        return Ok(None);
    }
    let tokens = split_tokens(text);
    let (key_token, mods) = tokens.split_last().expect("빈 글은 위에서 걸렀다");
    let mut hotkey = Hotkey { ctrl: false, alt: false, shift: false, cmd: false, key: String::new() };
    for token in mods {
        match token.to_ascii_lowercase().as_str() {
            "ctrl" | "control" | "c" => hotkey.ctrl = true,
            "alt" | "option" | "opt" | "meta" | "m" => hotkey.alt = true,
            "shift" | "s" => hotkey.shift = true,
            "super" | "win" | "cmd" | "command" => hotkey.cmd = true,
            other => {
                return Err(format!(
                    "`{text}`: 수정키 `{other}` 를 모릅니다 (ctrl · alt · shift · super 중 하나)"
                ));
            }
        }
    }
    hotkey.key = key_name(key_token).ok_or_else(|| {
        format!(
            "`{text}`: 키 `{key_token}` 는 전역 핫키로 쓸 수 없습니다 \
             (글자·숫자·기호 한 개, backtick, space, f1~f20, 방향키 따위)"
        )
    })?;
    let bare = !(hotkey.ctrl || hotkey.alt || hotkey.shift || hotkey.cmd);
    if bare && !BARE_OK.contains(&hotkey.key.as_str()) {
        return Err(format!(
            "`{text}`: 수정키 없이는 f13~f20 만 쓸 수 있습니다 — 그 밖의 키를 전역으로 쥐면 \
             모든 앱에서 그 키가 사라집니다 (예: ctrl+backtick)"
        ));
    }
    Ok(Some(hotkey))
}

/// `ctrl+alt+-` · `C--` 처럼 **키 자리에 구분자가 와도** 갈리게 자른다: 구분자는 맨 앞
/// 글자가 아닌 자리에서만, 그리고 그 뒤에 글이 남을 때만 구분자다.
fn split_tokens(text: &str) -> Vec<String> {
    let mut tokens = Vec::new();
    let mut rest = text;
    loop {
        let mut cut = None;
        for (i, ch) in rest.char_indices().skip(1) {
            if (ch == '+' || ch == '-') && i + ch.len_utf8() < rest.len() {
                cut = Some(i);
                break;
            }
        }
        match cut {
            Some(i) => {
                tokens.push(rest[..i].to_owned());
                rest = &rest[i + 1..];
            }
            None => {
                tokens.push(rest.to_owned());
                return tokens;
            }
        }
    }
}

/// 키 낱말 하나 → 상류 철자. 모르면 `None`.
fn key_name(token: &str) -> Option<String> {
    let lower = token.to_ascii_lowercase();
    if let Some((_, to)) = ALIASES.iter().find(|(from, _)| *from == lower) {
        return Some((*to).to_owned());
    }
    if NAMED.contains(&lower.as_str()) {
        return Some(lower);
    }
    let mut chars = token.chars();
    let ch = chars.next()?;
    if chars.next().is_some() {
        return None;
    }
    let ch = ch.to_ascii_lowercase();
    SINGLE_CHARS.contains(ch).then(|| ch.to_string())
}

/// 퀵 창의 지금 상태.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum QuickState {
    /// 아직 안 만들었다 — **첫 핫키에서 만든다**. 상류에는 «숨긴 채 만든다» 칸이 없어서
    /// 미리 만들고 숨기면 기동 때 한 프레임 번쩍인다(설계 §1-2).
    #[default]
    Absent,
    Shown,
    Hidden,
}

/// 퀵 창에 일어나는 일.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum QuickEvent {
    /// 전역 핫키가 눌렸다. `focused` = 그 순간 퀵 창이 앞(키를 받는 창)이었나.
    Hotkey { focused: bool },
    /// OS 가 창을 닫으려 한다(Alt+F4 · 작업 표시줄 «창 닫기»).
    CloseRequested,
    /// 퀵 창이 포커스를 잃었다. `autohide` = 설정 `quick-terminal-autohide`.
    FocusLost { autohide: bool },
}

/// 상태 기계가 시키는 일 — OS 를 부르는 쪽이 이것대로 한다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum QuickEffect {
    /// 창을 만들고(서버에 붙고) 보인다.
    Create,
    /// 보이고 앞으로 가져온다.
    Show,
    /// 숨긴다 — 프로세스·접속·화면 상태(스크롤·IME)는 그대로 산다.
    Hide,
    Nothing,
}

/// 한 걸음. 규칙:
///
/// - 핫키: 없음 → 만듦 · 숨김 → 보임 · 보이고 앞 → 숨김 · **보이는데 뒤 → 앞으로**(자동 숨김을
///   끈 사람이 다른 창을 누른 뒤 핫키를 누르면 숨기지 않고 불러온다 — 두 번 누르게 하지 않는다).
/// - 닫기: 보이면 숨김(프로세스를 안 끝낸다) · 아니면 무동작.
/// - 포커스 잃음: 자동 숨김이 켜져 있고 보이면 숨김 · 아니면 무동작.
pub fn step(state: QuickState, event: QuickEvent) -> (QuickState, QuickEffect) {
    use QuickEffect as E;
    use QuickEvent as V;
    use QuickState as S;
    match (state, event) {
        (S::Absent, V::Hotkey { .. }) => (S::Shown, E::Create),
        (S::Hidden, V::Hotkey { .. }) => (S::Shown, E::Show),
        (S::Shown, V::Hotkey { focused: true }) => (S::Hidden, E::Hide),
        (S::Shown, V::Hotkey { focused: false }) => (S::Shown, E::Show),
        (S::Shown, V::CloseRequested) => (S::Hidden, E::Hide),
        (S::Shown, V::FocusLost { autohide: true }) => (S::Hidden, E::Hide),
        (state, _) => (state, E::Nothing),
    }
}

/// OS 의 닫기 요청에 어떻게 답하나.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CloseVerdict {
    /// 숨기고 닫기를 **취소**한다(퀵 창).
    Hide,
    /// 종전대로 프로세스를 끝낸다(`quit_now` · pytmux-163).
    Quit,
}

/// 닫기 판정 — 퀵 창만 숨김이고 나머지는 전부 종전 그대로 종료다.
pub fn close_verdict(is_quick_window: bool) -> CloseVerdict {
    if is_quick_window { CloseVerdict::Hide } else { CloseVerdict::Quit }
}

/// 퀵 창 자리 — 화면(`x, y, 폭, 높이` · 논리 좌표) 위 가장자리에 폭 100% · 높이 `pct`%.
pub fn bounds(display: (f32, f32, f32, f32), height_pct: u8) -> (f32, f32, f32, f32) {
    let (x, y, w, h) = display;
    let pct = height_pct.clamp(HEIGHT_LO, HEIGHT_HI) as f32 / 100.0;
    (x, y, w, (h * pct).round().max(1.0))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hk(ctrl: bool, alt: bool, shift: bool, cmd: bool, key: &str) -> Option<Hotkey> {
        Some(Hotkey { ctrl, alt, shift, cmd, key: key.to_owned() })
    }

    #[test]
    fn an_empty_or_off_hotkey_means_the_feature_is_off() {
        for text in ["", "   ", "off", "OFF", "none"] {
            assert_eq!(parse_hotkey(text), Ok(None), "{text:?}");
        }
        assert_eq!(QuickSettings::default().hotkey, "", "기본은 꺼짐(빈 값)이라야 한다");
    }

    #[test]
    fn the_hotkey_table_reads_the_documented_spellings() {
        assert_eq!(parse_hotkey("ctrl+backtick"), Ok(hk(true, false, false, false, "`")));
        assert_eq!(parse_hotkey("Ctrl+`"), Ok(hk(true, false, false, false, "`")));
        assert_eq!(parse_hotkey("C-M-t"), Ok(hk(true, true, false, false, "t")));
        assert_eq!(parse_hotkey("ctrl+alt+-"), Ok(hk(true, true, false, false, "-")));
        assert_eq!(parse_hotkey("ctrl++"), Ok(hk(true, false, false, false, "+")));
        assert_eq!(parse_hotkey("shift+super+space"), Ok(hk(false, false, true, true, " ")));
        assert_eq!(parse_hotkey("win+F12"), Ok(hk(false, false, false, true, "f12")));
        assert_eq!(parse_hotkey("ctrl+esc"), Ok(hk(true, false, false, false, "escape")));
        // 대문자는 Shift 가 아니다 — Shift 는 수정키로만 적는다.
        assert_eq!(parse_hotkey("ctrl+T"), Ok(hk(true, false, false, false, "t")));
        // 수정키 없이는 F13~F20 만.
        assert_eq!(parse_hotkey("f13"), Ok(hk(false, false, false, false, "f13")));
    }

    #[test]
    fn meta_folds_into_alt_like_the_upstream_registration() {
        // 상류 `register_global_shortcut` 이 Meta 를 Alt 로 접는다 — 여기서 미리 접어야
        // 표기(`label`)와 실제 등록이 같은 조합을 말한다.
        assert_eq!(parse_hotkey("meta+q"), parse_hotkey("alt+q"));
        assert_eq!(parse_hotkey("M-q"), Ok(hk(false, true, false, false, "q")));
    }

    #[test]
    fn invalid_hotkeys_are_refused_with_a_reason() {
        for text in ["a", "f1", "backtick", "ctrl+hyper+t", "ctrl+nosuchkey", "ctrl+가", "ctrl+f21"] {
            let got = parse_hotkey(text);
            assert!(matches!(&got, Err(why) if why.contains(text.trim())), "{text:?} → {got:?}");
        }
    }

    #[test]
    fn every_accepted_key_is_one_the_upstream_can_register() {
        // 상류 `hotkey_for_keystroke` 의 표(한 글자 + 이름)와 같은 집합이라야 한다 — 이 표가
        // 넓으면 «설정은 받았는데 등록이 안 된다» 가 된다. 이름 키는 그 표의 줄 수와 같다.
        assert_eq!(NAMED.len(), 35);
        for (_, to) in ALIASES {
            assert!(
                NAMED.contains(to) || (to.chars().count() == 1 && SINGLE_CHARS.contains(*to)),
                "별명이 표 밖을 가리킨다: {to:?}"
            );
        }
    }

    #[test]
    fn the_label_round_trips_through_the_parser() {
        for text in ["ctrl+backtick", "ctrl+alt+shift+super+f19", "alt+space", "f13", "ctrl+-"] {
            let parsed = parse_hotkey(text).unwrap().unwrap();
            assert_eq!(parse_hotkey(&parsed.label()).unwrap().unwrap(), parsed, "{text}");
        }
        assert_eq!(parse_hotkey("ctrl+backtick").unwrap().unwrap().label(), "ctrl+`");
    }

    #[test]
    fn settings_read_their_three_lines_and_nothing_else() {
        let text = "\u{feff}set quick-terminal-hotkey ctrl+backtick\n\
                    # set quick-terminal-height 90\n\
                    set quick-terminal-height 55\n\
                    set quick_terminal_autohide off\n\
                    set prefix C-a\n\
                    bind x kill-pane\n";
        let got = QuickSettings::parse(text);
        assert_eq!(
            got,
            QuickSettings { hotkey: "ctrl+backtick".into(), height_pct: 55, autohide: false }
        );
        // 범위 밖은 자르고, 못 읽는 값은 기본으로 남는다.
        assert_eq!(QuickSettings::parse("set quick-terminal-height 5").height_pct, HEIGHT_LO);
        assert_eq!(QuickSettings::parse("set quick-terminal-height 400").height_pct, HEIGHT_HI);
        assert_eq!(QuickSettings::parse("set quick-terminal-height 30%").height_pct, 30);
        assert_eq!(QuickSettings::parse("set quick-terminal-height tall").height_pct, HEIGHT_DEFAULT);
        assert_eq!(QuickSettings::parse(""), QuickSettings::default());
        assert!(QuickSettings::default().autohide, "자동 숨김 기본은 켜짐");
    }

    #[test]
    fn toggling_twice_returns_to_where_it_was() {
        let (s, e) = step(QuickState::Absent, QuickEvent::Hotkey { focused: false });
        assert_eq!((s, e), (QuickState::Shown, QuickEffect::Create), "첫 핫키는 창을 만든다");
        let (s, e) = step(s, QuickEvent::Hotkey { focused: true });
        assert_eq!((s, e), (QuickState::Hidden, QuickEffect::Hide));
        let (s, e) = step(s, QuickEvent::Hotkey { focused: false });
        assert_eq!((s, e), (QuickState::Shown, QuickEffect::Show), "두 번째부터는 만들지 않는다");
        let (s, e) = step(s, QuickEvent::Hotkey { focused: true });
        assert_eq!((s, e), (QuickState::Hidden, QuickEffect::Hide));
    }

    #[test]
    fn a_shown_window_behind_another_is_raised_not_hidden() {
        assert_eq!(
            step(QuickState::Shown, QuickEvent::Hotkey { focused: false }),
            (QuickState::Shown, QuickEffect::Show)
        );
    }

    #[test]
    fn closing_hides_and_never_reaches_further() {
        assert_eq!(
            step(QuickState::Shown, QuickEvent::CloseRequested),
            (QuickState::Hidden, QuickEffect::Hide)
        );
        for s in [QuickState::Absent, QuickState::Hidden] {
            assert_eq!(step(s, QuickEvent::CloseRequested), (s, QuickEffect::Nothing));
        }
    }

    #[test]
    fn losing_focus_hides_only_when_autohide_is_on_and_only_once() {
        assert_eq!(
            step(QuickState::Shown, QuickEvent::FocusLost { autohide: true }),
            (QuickState::Hidden, QuickEffect::Hide)
        );
        assert_eq!(
            step(QuickState::Shown, QuickEvent::FocusLost { autohide: false }),
            (QuickState::Shown, QuickEffect::Nothing)
        );
        // 숨기는 그 순간에도 포커스 잃음이 온다 — 두 번 숨기지 않는다.
        for s in [QuickState::Hidden, QuickState::Absent] {
            assert_eq!(step(s, QuickEvent::FocusLost { autohide: true }), (s, QuickEffect::Nothing));
        }
    }

    #[test]
    fn only_the_quick_window_hides_on_close_every_other_window_still_quits() {
        // pytmux-163 대조군: 일반 창의 닫기는 **여전히 프로세스를 끝낸다**.
        assert_eq!(close_verdict(true), CloseVerdict::Hide);
        assert_eq!(close_verdict(false), CloseVerdict::Quit);
    }

    #[test]
    fn the_window_hangs_from_the_top_edge_full_width() {
        assert_eq!(bounds((0., 0., 1920., 1080.), 40), (0., 0., 1920., 432.));
        assert_eq!(bounds((-1280., 100., 1280., 1000.), 100), (-1280., 100., 1280., 1000.));
        // 범위 밖 값도 자른다(설정 읽기가 이미 자르지만 부르는 쪽이 다른 값을 줄 수 있다).
        assert_eq!(bounds((0., 0., 1000., 1000.), 0), (0., 0., 1000., 100.));
    }
}
