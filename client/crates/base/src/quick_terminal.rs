//! 퀵 터미널 — 전역 핫키로 뜨는 드롭다운 창(pytmux-790)의 **순수 판정**.
//!
//! OS 를 부르는 쪽은 `gui/src/quick_window.rs` 한 곳이고, 여기는 그쪽이 묻는 것에 값으로만
//! 답한다(계층 규칙 — `base` 에는 UI 의존이 없다):
//!
//! - 설정 줄 넷 — [`QuickSettings`] (`quick-terminal-hotkey`·`-position`·`-size`·`-autohide`).
//! - 창 자리 — [`bounds`]: 화면 사각형 + 가장자리 + 크기(%) → 창 사각형(S3). 그 «화면» 은
//!   모니터 전체가 아니라 **작업 영역**이다 — [`usable_area`] 가 OS 의 답을 재고 못 믿으면
//!   모니터 전체로 떨어진다(S4 · 작업 표시줄·메뉴바·Dock 과 안 겹친다).
//! - 핫키 글 → 조합 — [`parse_hotkey`]. 받는 키 집합은 상류 전역 핫키 감싸개
//!   (`warpui/src/windowing/winit/delegate/global_hotkey.rs` 의 `hotkey_for_keystroke`)가
//!   OS 에 넘길 수 있는 것과 **같다** — 여기서 받고 저기서 못 넘기면 «설정은 받았는데 안
//!   먹는다» 가 된다.
//! - 토글 상태 기계 — [`step`]. 보임/숨김/아직 없음 셋과, 핫키·닫기·포커스 잃음 셋.
//! - 닫기 판정 — [`close_verdict`]. 퀵 창의 «닫기»는 **숨김**이고 그 밖의 창은 종전대로
//!   프로세스를 끝낸다(pytmux-163 의 계약을 깨지 않는다).
//! - 새 창 판정 — [`new_window_verdict`]. 퀵 창의 «새 OS 창»(맥 `Cmd+N` 등)은 **열지 않고
//!   까닭을 말한다**([`new_window_refused_line`]) · 그 밖의 창은 종전대로 연다(pytmux-794 S4).
//!
//! # GUI 만의 것이다 (갈림 ⓒ OS 창 통합)
//!
//! 정본 Textual 클라는 남의 단말 창 안에서 돌아 OS 창도 전역 조합도 쥐지 않는다. 설정 줄은
//! 같은 파일에 적히지만 정본 파서는 모르는 줄을 넘긴다(`config.rs` 머리말) — 선례는
//! `secure-keyboard-entry`(pytmux-794). 갈림 대장에는 명령줄 `--quick` 과 설정 판 줄 셋
//! (`-position`·`-size`·`-autohide`)이 선다.
//!
//! # 한 줄 풀이는 [`QuickSettings::apply`] 한 곳 (S3)
//!
//! 설정 판(`Config` 의 `quick` 칸 · `config.rs` 의 `apply_text`)과 퀵 프로세스의 기동 읽기
//! ([`QuickSettings::parse`])가 **같은 함수**로 한 줄을 푼다 — 둘이 따로 풀면 설정 판에서
//! 고친 값을 퀵 창이 다르게 읽는다. 퀵 프로세스는 창을 **보일 때마다** 파일을 다시 읽어
//! 자리·크기·자동 숨김을 고친다(설정 판에서 바꾼 것이 재시작 없이 먹는다). 핫키만은 기동 때
//! 한 번 등록하므로 바꾸면 다시 띄워야 한다.

/// 퀵 창 크기(가장자리에서 잰 화면의 %) — 기본·하한·상한·설정 판 한 걸음.
pub const SIZE_DEFAULT: u8 = 40;
pub const SIZE_LO: u8 = 10;
pub const SIZE_HI: u8 = 100;
pub const SIZE_STEP: u8 = 5;

/// 설정 줄 이름(설정 파일에 적는 철자 그대로).
pub const KEY_HOTKEY: &str = "quick-terminal-hotkey";
pub const KEY_POSITION: &str = "quick-terminal-position";
pub const KEY_SIZE: &str = "quick-terminal-size";
/// S1(p4 88413)의 철자 — 그때는 위 가장자리뿐이라 «높이» 였다. 좌우 가장자리가 생기며
/// 「가장자리에서 잰 크기」 가 되어 [`KEY_SIZE`] 로 옮겼고, 옛 철자는 **별칭**으로 읽는다
/// (`config.rs` 의 `OPT_ALIASES` — 설정 판이 쓸 때 옛 줄을 갈아 끼운다).
pub const KEY_SIZE_OLD: &str = "quick-terminal-height";
pub const KEY_AUTOHIDE: &str = "quick-terminal-autohide";

/// `quick-terminal-position` 이 받는 값 — **첫 값이 기본**이다(Ghostty 의
/// `quick-terminal-position` 과 같은 낱말 · `center` 는 안 받는다).
pub const POSITIONS: &[&str] = &["top", "bottom", "left", "right"];

/// 퀵 창이 붙는 화면 가장자리.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Edge {
    #[default]
    Top,
    Bottom,
    Left,
    Right,
}

impl Edge {
    /// 설정 파일 철자([`POSITIONS`]). 모르는 값은 `None`.
    pub fn parse(text: &str) -> Option<Self> {
        match text.trim().to_ascii_lowercase().as_str() {
            "top" => Some(Edge::Top),
            "bottom" => Some(Edge::Bottom),
            "left" => Some(Edge::Left),
            "right" => Some(Edge::Right),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Edge::Top => "top",
            Edge::Bottom => "bottom",
            Edge::Left => "left",
            Edge::Right => "right",
        }
    }
}

/// 퀵 터미널 설정 넷.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct QuickSettings {
    /// 핫키 글 그대로(빈 값 = **꺼짐**, 기본). 풀이는 [`parse_hotkey`].
    ///
    /// 기본이 꺼짐인 이유: 전역 핫키는 시스템 전체에서 그 조합을 먹는다. 권고안
    /// `ctrl+backtick` 은 VS Code 의 터미널 토글과 정면으로 겹치고 `win+backtick` 은
    /// Windows Terminal 의 퀘이크 모드와 겹친다 — 사용자가 고르게 둔다(설계 §6 ③).
    pub hotkey: String,
    /// 붙는 가장자리(기본 위).
    pub position: Edge,
    /// 가장자리에서 잰 크기 — 위·아래면 화면 높이의, 왼쪽·오른쪽이면 화면 폭의 %
    /// ([`SIZE_LO`]~[`SIZE_HI`], 기본 [`SIZE_DEFAULT`]).
    pub size_pct: u8,
    /// 포커스를 잃으면 숨길까(기본 켜짐 — Ghostty·iTerm2 핫키 창의 기본과 같다).
    pub autohide: bool,
}

impl Default for QuickSettings {
    fn default() -> Self {
        Self {
            hotkey: String::new(),
            position: Edge::Top,
            size_pct: SIZE_DEFAULT,
            autohide: true,
        }
    }
}

impl QuickSettings {
    /// `set <option> <value>` 한 줄을 먹인다. `option` 이 퀵 터미널 줄이면 `true`(값을 못
    /// 읽었어도 — 그때는 그 칸이 그대로 남는다), 아니면 아무것도 안 하고 `false`.
    ///
    /// `option` 은 `_`↔`-`·대소문자를 가리지 않고, 옛 철자 [`KEY_SIZE_OLD`] 도 받는다 —
    /// `Config` 는 별칭을 접은 뒤 부르지만 [`QuickSettings::parse`] 는 날 줄을 준다.
    pub fn apply(&mut self, option: &str, value: &str) -> bool {
        let option = option.replace('_', "-").to_ascii_lowercase();
        let value = value.trim();
        match option.as_str() {
            KEY_HOTKEY => self.hotkey = value.to_owned(),
            // 모르는 가장자리는 **버린다**(그 칸이 그대로 남는다) — `cursor-style` 과 같은 판정.
            KEY_POSITION => {
                if let Some(edge) = Edge::parse(value) {
                    self.position = edge;
                }
            }
            KEY_SIZE | KEY_SIZE_OLD => {
                // 범위 밖은 **자른다**(버리지 않는다) — `inactive-dim-ratio` 와 같은 규칙.
                if let Ok(n) = value.trim_end_matches('%').trim().parse::<u32>() {
                    self.size_pct = n.clamp(SIZE_LO as u32, SIZE_HI as u32) as u8;
                }
            }
            KEY_AUTOHIDE => self.autohide = on_off(value),
            _ => return false,
        }
        true
    }

    /// 설정 파일 글에서 퀵 줄만 읽는다. 모르는 줄은 넘기고, 못 읽는 값은 기본 그대로다.
    /// (BOM·주석·빈 값·«값은 줄의 나머지 전부» 규칙은 `Config::apply_text` 와 같다.)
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
            let value = words.collect::<Vec<_>>().join(" ");
            if value.is_empty() {
                continue;
            }
            out.apply(option, &value);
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

/// 새 OS 창 요청(`Action::NewOsWindow` — 맥 `Cmd+N` · 모든 OS `Ctrl+Shift+N` · 팔레트
/// `new-os-window` · 메뉴)에 어떻게 답하나.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NewWindowVerdict {
    /// 다중 창 길로 연다(`gui` 의 `multi_window::open_new_from` · pytmux-794 S4).
    Open,
    /// 열지 않고 까닭을 바닥 줄에 띄운다([`new_window_refused_line`]) — 퀵 창.
    Refuse,
}

/// 새 창 판정 — 퀵 창에서만 거절이고 나머지는 전부 종전대로 연다.
///
/// 퀵 전용 프로세스(형태 A′ · 설계 문서 `pytmux/quick_terminal_design_2026-12-07` §2)는 **창이
/// 퀵 창 하나뿐**이다. 거기서 보통 창을 열면 그 창이 다중 창 등록부의 유일한 창이 되어(퀵 창은
/// 등록부에 안 든다 — 닫기가 숨김이라서) 그 창을 닫는 순간 마지막 창 규칙(`multi_window` 의
/// `close_action` → `quit_now`)이 **상주하던 퀵 프로세스까지** 끝낸다. 그래서 열지 않고 말한다.
/// 종전에는 이 갈래가 없어 퀵 창의 `Cmd+N` 이 다중 창 길까지 가서 «붙은 서버가 없다(데모)»
/// 로그 한 줄만 남기고 화면에는 아무 일도 없었다(퀵 프로세스는 등록부의 붙을 곳을 안 세운다 —
/// 실제로는 서버에 붙어 있는데도 · 2026-12-09 맥 실기).
pub fn new_window_verdict(is_quick_window: bool) -> NewWindowVerdict {
    if is_quick_window { NewWindowVerdict::Refuse } else { NewWindowVerdict::Open }
}

/// 퀵 창에서 새 창을 청했을 때 바닥 줄에 띄우는 한 마디(영어 짝은 `i18n/en_gui.rs`).
pub fn new_window_refused_line() -> &'static str {
    crate::i18n::t("퀵 창에서는 새 창을 열지 않습니다 — 새 창은 보통 pytmux-gui 창에서 엽니다")
}

/// [`usable_area`] 가 «작업 영역이 모니터 안에 있다» 를 잴 때 봐주는 폭(논리 픽셀). Windows 는
/// 물리 픽셀을 배율로 나눠 논리로 옮기므로(150% 면 1/3 픽셀 끝수) 모니터와 작업 영역의 같은
/// 끝이 소수점 아래에서 갈릴 수 있다 — 그것을 «밖» 으로 읽지 않는다.
const AREA_SLACK: f32 = 0.5;

/// 퀵 창이 쓸 화면 사각형(S4) — OS 가 알려 준 **작업 영역**(Windows 작업 표시줄 · macOS
/// 메뉴바·Dock 을 뺀 자리)이 믿을 만하면 그것, 아니면 모니터 전체 `display` 다.
///
/// `display`·`work` 는 둘 다 같은 화면 · 같은 좌표계(논리 · 원점 왼쪽 위 — [`bounds`] 와
/// 같다)여야 한다. 상류가 같은 화면을 골라 주지만, 그 약속을 여기서 다시 잰다:
///
/// - `work` 가 없다(그 OS 가 모른다 · 물어보다 실패했다) → `display`.
/// - 유한하지 않은 값이 있다 · 폭이나 높이가 0 이하다 → `display`(창이 점이 되거나 사라진다).
/// - `work` 가 `display` 밖으로 [`AREA_SLACK`] 보다 더 나간다 → `display`. 작업 영역은 정의상
///   모니터 안이다 — 밖이면 **다른 화면**의 작업 영역을 받은 것이고, 그대로 쓰면 창이 엉뚱한
///   모니터로 간다.
/// - 그 밖에는 `work` 를 `display` 안으로 자른 것(봐준 끝수를 걷어낸다).
pub fn usable_area(
    display: (f32, f32, f32, f32),
    work: Option<(f32, f32, f32, f32)>,
) -> (f32, f32, f32, f32) {
    let Some((wx, wy, ww, wh)) = work else { return display };
    if ![wx, wy, ww, wh].iter().all(|v| v.is_finite()) || ww <= 0. || wh <= 0. {
        return display;
    }
    let (dx, dy, dw, dh) = display;
    let inside = wx >= dx - AREA_SLACK
        && wy >= dy - AREA_SLACK
        && wx + ww <= dx + dw + AREA_SLACK
        && wy + wh <= dy + dh + AREA_SLACK;
    if !inside {
        return display;
    }
    let (left, top) = (wx.max(dx), wy.max(dy));
    let (right, bottom) = ((wx + ww).min(dx + dw), (wy + wh).min(dy + dh));
    (left, top, (right - left).max(0.), (bottom - top).max(0.))
}

/// 퀵 창 자리 — 화면(`x, y, 폭, 높이` · 논리 좌표 · **원점은 왼쪽 위**, 상류 `RectF` 와
/// 같다)의 `edge` 가장자리에 붙고, 가장자리에서 잰 크기가 `size_pct`% 인 사각형.
///
/// 위·아래는 폭 100%·높이 `size_pct`%, 왼쪽·오른쪽은 높이 100%·폭 `size_pct`% 다. 크기는
/// [`SIZE_LO`]~[`SIZE_HI`] 로 자르고 1 논리 픽셀 아래로 안 내려간다(설정 읽기가 이미
/// 자르지만 부르는 쪽이 다른 값을 줄 수 있다). 아래·오른쪽은 **화면의 끝에 맞춰** 원점을
/// 옮긴다 — 크기를 반올림한 뒤에 옮겨야 화면 끝과 1픽셀 틈이 안 생긴다.
pub fn bounds(display: (f32, f32, f32, f32), edge: Edge, size_pct: u8) -> (f32, f32, f32, f32) {
    let (x, y, w, h) = display;
    let (w, h) = (w.max(0.), h.max(0.));
    let pct = f32::from(size_pct.clamp(SIZE_LO, SIZE_HI)) / 100.0;
    let along = |full: f32| (full * pct).round().max(1.0);
    match edge {
        Edge::Top => (x, y, w, along(h)),
        Edge::Bottom => {
            let hh = along(h);
            (x, y + h - hh, w, hh)
        }
        Edge::Left => (x, y, along(w), h),
        Edge::Right => {
            let ww = along(w);
            (x + w - ww, y, ww, h)
        }
    }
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
    fn settings_read_their_four_lines_and_nothing_else() {
        let text = "\u{feff}set quick-terminal-hotkey ctrl+backtick\n\
                    # set quick-terminal-size 90\n\
                    set quick-terminal-size 55\n\
                    set quick-terminal-position Bottom\n\
                    set quick_terminal_autohide off\n\
                    set prefix C-a\n\
                    bind x kill-pane\n";
        let got = QuickSettings::parse(text);
        assert_eq!(
            got,
            QuickSettings {
                hotkey: "ctrl+backtick".into(),
                position: Edge::Bottom,
                size_pct: 55,
                autohide: false,
            }
        );
        // 범위 밖은 자르고, 못 읽는 값은 기본으로 남는다.
        assert_eq!(QuickSettings::parse("set quick-terminal-size 5").size_pct, SIZE_LO);
        assert_eq!(QuickSettings::parse("set quick-terminal-size 400").size_pct, SIZE_HI);
        assert_eq!(QuickSettings::parse("set quick-terminal-size 30%").size_pct, 30);
        assert_eq!(QuickSettings::parse("set quick-terminal-size tall").size_pct, SIZE_DEFAULT);
        assert_eq!(QuickSettings::parse(""), QuickSettings::default());
        let fresh = QuickSettings::default();
        assert!(fresh.autohide, "자동 숨김 기본은 켜짐");
        assert_eq!(fresh.position, Edge::Top, "가장자리 기본은 위");
        assert_eq!(fresh.size_pct, SIZE_DEFAULT);
        assert!(fresh.hotkey.is_empty(), "핫키 기본은 꺼짐");
    }

    #[test]
    fn every_position_word_round_trips_and_an_unknown_one_keeps_the_old_edge() {
        assert_eq!(POSITIONS[0], Edge::default().as_str(), "첫 값이 기본이라야 한다(설정 판 차례)");
        for word in POSITIONS {
            let edge = Edge::parse(word).expect(word);
            assert_eq!(edge.as_str(), *word);
            assert_eq!(QuickSettings::parse(&format!("set quick-terminal-position {word}")).position, edge);
        }
        // 오타 하나로 창이 엉뚱한 데 붙지 않는다 — 그 칸은 그대로다(`cursor-style` 과 같은 판정).
        let mut q = QuickSettings { position: Edge::Left, ..Default::default() };
        assert!(q.apply(KEY_POSITION, "center"), "자기 줄이면 값을 못 읽어도 참이다");
        assert_eq!(q.position, Edge::Left);
    }

    #[test]
    fn the_old_height_spelling_still_reads_as_the_size() {
        // S1(p4 88413)에 적어 둔 사람의 줄이 조용히 죽지 않는다.
        assert_eq!(QuickSettings::parse("set quick-terminal-height 55").size_pct, 55);
        let mut q = QuickSettings::default();
        assert!(q.apply("QUICK_TERMINAL_HEIGHT", "70"));
        assert_eq!(q.size_pct, 70);
    }

    #[test]
    fn apply_claims_only_quick_lines() {
        let mut q = QuickSettings::default();
        for (key, value) in [("prefix", "C-a"), ("cursor-style", "bar"), ("quick-terminal", "on")] {
            assert!(!q.apply(key, value), "{key} 는 퀵 줄이 아니다");
        }
        assert_eq!(q, QuickSettings::default(), "남의 줄이 퀵 칸을 바꿨다");
        assert!(q.apply(KEY_AUTOHIDE, "off"));
        assert!(!q.autohide, "자동 숨김 값을 버렸다");
        assert!(q.apply(KEY_AUTOHIDE, "on"));
        assert!(q.autohide);
        assert!(q.apply(KEY_HOTKEY, "  f13 "));
        assert_eq!(q.hotkey, "f13");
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

    /// 퀵 창만 새 창을 거절하고 까닭을 두 언어로 말한다. 대조군: 보통 창은 종전대로 연다
    /// (pytmux-794 S4). 뮤테이션: 판정을 늘 `Open` 으로 · 늘 `Refuse` 로 바꾸면 각각 운다.
    #[test]
    fn only_the_quick_window_refuses_a_new_window_and_says_why() {
        assert_eq!(new_window_verdict(true), NewWindowVerdict::Refuse);
        assert_eq!(new_window_verdict(false), NewWindowVerdict::Open);
        let ko = crate::i18n::with_locale("ko", new_window_refused_line);
        assert!(ko.contains("퀵 창") && ko.contains("새 창"), "{ko}");
        // «붙은 서버가 없다» 류 — 실제로는 붙어 있는데 그 말을 하면 거짓이다(종전 로그의 결함).
        assert!(!ko.contains("서버"), "{ko}");
        let en = crate::i18n::with_locale("en", new_window_refused_line);
        assert_ne!(en, ko, "영어 짝이 없다");
        assert!(!en.chars().any(|c| ('가'..='힣').contains(&c)), "{en}");
        assert!(en.contains("quick terminal"), "{en}");
    }

    /// ★ 기하 표 — 가장자리 넷 × 크기(하한·기본·상한·범위 밖). 화면은 원점이 0 이 아닌
    /// 둘째 모니터 꼴로 둔다(왼쪽 위가 음수 — 원점을 빼먹은 뮤테이션을 잡는다).
    #[test]
    fn the_geometry_table_each_edge_times_each_size() {
        let display = (-1280., 100., 1280., 1000.);
        let (x, y, w, h) = display;
        let cases: &[(Edge, u8, (f32, f32, f32, f32))] = &[
            (Edge::Top, 40, (x, y, w, 400.)),
            (Edge::Top, 100, (x, y, w, h)),
            (Edge::Top, 10, (x, y, w, 100.)),
            (Edge::Bottom, 40, (x, y + 600., w, 400.)),
            (Edge::Bottom, 100, (x, y, w, h)),
            (Edge::Bottom, 25, (x, y + 750., w, 250.)),
            (Edge::Left, 40, (x, y, 512., h)),
            (Edge::Left, 100, (x, y, w, h)),
            (Edge::Left, 10, (x, y, 128., h)),
            (Edge::Right, 40, (x + 768., y, 512., h)),
            (Edge::Right, 100, (x, y, w, h)),
            (Edge::Right, 25, (x + 960., y, 320., h)),
        ];
        for (edge, pct, want) in cases {
            assert_eq!(bounds(display, *edge, *pct), *want, "{edge:?} {pct}%");
        }
    }

    #[test]
    fn the_size_is_clamped_and_the_far_edges_stay_flush() {
        let display = (0., 0., 1000., 1000.);
        // 범위 밖은 자른다 — 0 은 하한(10%), 255 는 상한(100%).
        assert_eq!(bounds(display, Edge::Top, 0), (0., 0., 1000., 100.));
        assert_eq!(bounds(display, Edge::Left, 255), (0., 0., 1000., 1000.));
        assert_eq!(bounds(display, Edge::Right, 0), (900., 0., 100., 1000.));
        // 반올림 뒤에 원점을 옮기므로 아래·오른쪽 끝이 화면 끝과 딱 맞는다(1픽셀 틈 없음).
        let odd = (0., 0., 1366., 767.);
        for pct in [SIZE_LO, 33, SIZE_DEFAULT, 67, SIZE_HI] {
            let (_, by, _, bh) = bounds(odd, Edge::Bottom, pct);
            assert_eq!(by + bh, 767., "아래 {pct}%");
            let (rx, _, rw, _) = bounds(odd, Edge::Right, pct);
            assert_eq!(rx + rw, 1366., "오른쪽 {pct}%");
        }
        // 화면이 0 이어도 창은 1 논리 픽셀 아래로 안 내려가고 음수 크기도 없다.
        assert_eq!(bounds((0., 0., 0., 0.), Edge::Top, 40), (0., 0., 0., 1.));
        assert_eq!(bounds((0., 0., -5., -5.), Edge::Left, 40), (0., 0., 1., 0.));
    }

    /// ★ S4 — 작업 영역 표. 화면은 원점이 0 이 아닌 둘째 모니터 꼴(왼쪽 위가 음수)이다.
    /// 작업 표시줄을 네 가장자리에 하나씩 둔 작업 영역은 **그대로** 쓰인다.
    #[test]
    fn a_work_area_inside_the_monitor_is_used_as_is() {
        let display = (-1920., 0., 1920., 1080.);
        for work in [
            (-1920., 0., 1920., 1032.),  // 작업 표시줄 아래(Windows 기본 48)
            (-1920., 48., 1920., 1032.), // 위
            (-1872., 0., 1872., 1080.),  // 왼쪽
            (-1920., 0., 1872., 1080.),  // 오른쪽
            display,                     // 작업 표시줄 자동 숨김 — 작업 영역 = 모니터
        ] {
            assert_eq!(usable_area(display, Some(work)), work, "{work:?}");
        }
    }

    /// 못 믿는 답은 전부 모니터 전체로 떨어진다 — 창이 점이 되거나 다른 모니터로 가지 않는다.
    #[test]
    fn an_unusable_work_area_falls_back_to_the_whole_monitor() {
        let display = (0., 0., 1920., 1080.);
        for work in [
            None,                                  // OS 가 모른다(X11 · 물어보다 실패)
            Some((0., 0., 0., 1032.)),             // 폭 0
            Some((0., 0., 1920., -10.)),           // 음수 높이
            Some((f32::NAN, 0., 1920., 1032.)),    // 유한하지 않다
            Some((0., 0., f32::INFINITY, 1032.)),
            Some((1920., 0., 1920., 1032.)),       // 오른쪽 모니터의 작업 영역 — 다른 화면이다
            Some((-1., 0., 1920., 1032.)),         // 왼쪽으로 한 픽셀 삐져나간다
            Some((0., 0., 1920., 1081.)),          // 아래로 한 픽셀 삐져나간다
            Some((0., -100., 1920., 1080.)),       // 위 모니터와 걸친다
        ] {
            assert_eq!(usable_area(display, work), display, "{work:?}");
        }
    }

    /// 물리 → 논리 끝수(150% 배율)는 «밖» 이 아니다 — 봐주고, 모니터 안으로 잘라 돌려준다.
    #[test]
    fn rounding_slack_is_forgiven_and_trimmed() {
        let display = (0., 0., 1706.6666, 960.);
        let work = (0., 0., 1706.9, 928.);
        assert_eq!(usable_area(display, Some(work)), (0., 0., 1706.6666, 928.));
        // 봐주는 폭은 반 픽셀까지다 — 그 너머는 다른 화면으로 읽는다.
        assert_eq!(usable_area(display, Some((0., 0., 1707.5, 928.))), display);
    }

    /// macOS — 상류는 Cocoa 의 **왼쪽 아래 원점 · 위로 느는 y** 사각형을
    /// `transform_origin_from_frame_coord_to_rect_coord`(`y' = -(y + h)`)로 뒤집어 넘긴다.
    /// `frame` 과 `visibleFrame` 을 **같은 식**으로 뒤집으면 작업 영역이 메뉴바 아래 · Dock
    /// 위에 정확히 선다(그 식을 여기 그대로 옮겨 잰다 — 한쪽만 뒤집으면 위아래가 바뀐다).
    #[test]
    fn a_flipped_cocoa_visible_frame_sits_below_the_menu_bar_and_above_the_dock() {
        let flip = |(x, y, w, h): (f32, f32, f32, f32)| (x, -(y + h), w, h);
        // 1440×900 · 메뉴바 25 · 아래 Dock 70 → visibleFrame = (0, 70, 1440, 805).
        let frame = (0., 0., 1440., 900.);
        let visible = (0., 70., 1440., 805.);
        let (display, work) = (flip(frame), flip(visible));
        let (x, y, w, h) = usable_area(display, Some(work));
        assert_eq!((x, w, h), (0., 1440., 805.));
        assert_eq!(y - display.1, 25., "위 끝이 메뉴바 높이만큼 내려와야 한다");
        assert_eq!((display.1 + display.3) - (y + h), 70., "아래 끝이 Dock 높이만큼 올라와야 한다");
        // 위 가장자리 퀵 창은 메뉴바 바로 아래, 아래 가장자리 퀵 창은 Dock 바로 위에 붙는다.
        assert_eq!(bounds((x, y, w, h), Edge::Top, 40).1, display.1 + 25.);
        let (_, by, _, bh) = bounds((x, y, w, h), Edge::Bottom, 40);
        assert_eq!(by + bh, display.1 + display.3 - 70.);
    }
}
