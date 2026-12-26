//! 명령 줄의 **인자 자리 후보** — 정본 `PromptScreen._arg_candidates`·`_set_value_candidates`
//! (pytmux-621).
//!
//! 정본 `:` 줄은 이력이 있는 명령(`remote-attach` 등) 뒤 인자 자리에 오면 **최근에 친 인자**를
//! 후보로 띄우고(↑↓ 고르기 · Tab 채우기 · Enter 실행), `set <옵션> ` 뒤 값 자리에 오면 그 옵션의
//! **선택지**를 띄운다. GUI 팔레트는 인자를 노란 글로 받을 뿐 후보가 없었다.
//! `set ` 뒤 **옵션 이름 자리**에는 쓸 수 있는 옵션이 설명과 함께 선다(pytmux-1112).
//!
//! 표 셋(`COMMAND_ARGHIST`·`SET_OPTION_NAMES`·`SET_OPTION_CHOICES`)과 규칙은 정본과 **글자까지** 같아야 한다 —
//! `proto/tests/prompt_args_conformance.rs` 가 정본 함수를 직접 부른 픽스처와 맞댄다.
//!
//! core 에는 IO 가 없다 — 이력의 주인(`proto::arghist` 의 파일)은 뷰이고, 여기는 이력을
//! 함수로 받는다.

/// 이력이 있는 명령 → 그 이력의 버킷(정본 `clientutil.COMMAND_ARGHIST`).
pub static COMMAND_ARGHIST: &[(&str, &str)] = &[
    ("remote-attach", "remote-host"),
    ("remote-new-tab", "remote-host"),
    ("remote-new-window", "remote-host"),
    ("remote-detach", "remote-host"),
    ("layout-save", "layout-name"),
    ("layout-load", "layout-name"),
    ("layout-load-new", "layout-name"),
    ("run-shell", "run-shell"),
    ("send-keys", "send-keys"),
];

/// `set` 이 받는 옵션 이름(정본 `clientutil._SET_OPTION_NAMES` — 차례가 뜻이다).
pub static SET_OPTION_NAMES: &[&str] = &[
    "prefix",
    "mouse",
    "mouse-drag-copy",
    "mouse-drag-threshold",
    "copy-unwrap",
    "mouse-debug",
    "alt-scroll",
    "set-clipboard",
    "ambiguous-width",
    "status",
    "status-bg",
    "status-fg",
    "status-left",
    "status-right",
    "status-format",
    "status-position",
    "status-interval",
    "mode-keys",
    "set-titles",
    "set-titles-string",
    "tab-bar",
    "default-path",
    "remote-title",
    "claude-command",
    "strip-box-drawing",
    "claude-edit-keys",
    "claude-edit-undo-key",
    "claude-edit-select",
    "claude-edit-ctrl-a",
    "desktop-notify",
];

/// 정본에 없는 GUI 만의 `set` 옵션 — 글꼴·색·커서는 정본에서 호스트 단말의 것이다(갈림 ⓑ·ⓒ).
/// 정본 옵션 **뒤에** 선다. 값 선택지는 설정 표([`crate::config::SETTINGS`])의 것을 쓴다.
pub static GUI_SET_OPTIONS: &[&str] = &[
    "theme",
    "font-family",
    "font-family-cjk",
    "font-scale",
    "disable-ligatures",
    "palette",
    "foreground-color",
    "background-color",
    "selection-color",
    "cursor-style",
    "cursor-thickness",
    "cursor-color",
    "cursor-blink",
    "cursor-blink-interval",
    "secure-keyboard-entry",
];

/// 설정 화면에 줄이 없는 옵션의 설명(정본 `setopt.*`). 나머지는 설정 이름을 쓴다.
static SET_OPTION_DESCS: &[(&str, &str)] = &[
    ("status", "상태줄 표시·줄 수"),
    ("status-format", "상태줄 추가 줄 포맷(번호 포맷)"),
    ("mouse-debug", "마우스 진단 로그"),
    ("set-titles-string", "터미널 제목 포맷"),
];

/// `set <옵션>` 의 값 선택지(정본 `clientutil.SET_OPTION_CHOICES` — 차례가 뜻이다).
pub static SET_OPTION_CHOICES: &[(&str, &[&str])] = &[
    ("ambiguous-width", &["auto", "narrow", "wide"]),
    ("alt-scroll", &["on", "off"]),
    ("mouse", &["on", "off"]),
    ("mouse-drag-copy", &["on", "off", "shift"]),
    ("mouse-drag-threshold", &["1", "2", "3", "5", "8"]),
    ("copy-unwrap", &["on", "off"]),
    ("set-clipboard", &["on", "off"]),
    ("mouse-debug", &["on", "off"]),
    ("mode-keys", &["vi", "emacs"]),
    ("tab-bar", &["always", "auto"]),
    ("status-position", &["bottom", "top"]),
    ("remote-title", &["full", "host", "name"]),
    ("status", &["on", "off"]),
    ("set-titles", &["on", "off"]),
    ("desktop-notify", &["on", "off"]),
    ("strip-box-drawing", &["on", "off"]),
    ("claude-edit-keys", &["on", "off"]),
    ("claude-edit-undo-key", &["off", "ctrl+z"]),
    ("claude-edit-select", &["off", "copy", "on"]),
    ("claude-edit-ctrl-a", &["line", "smart", "select-all"]),
];

/// 후보 한 줄의 부류 — 줄 옆에 흐리게 적는 말(정본 `screen.arg_recent`·`screen.arg_choice`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ArgKind {
    /// 예전에 친 인자.
    Recent,
    /// `set` 옵션의 선택지.
    Choice,
    /// `set` 옵션의 이름 — 옆에 적는 말은 그 옵션의 설명이다.
    Option(&'static str),
}

impl ArgKind {
    pub fn label(self) -> &'static str {
        if let ArgKind::Option(name) = self {
            return match SET_OPTION_DESCS.iter().find(|(k, _)| *k == name) {
                Some((_, ko)) => crate::i18n::tc("setopt", ko),
                None => crate::config::setting_label(name),
            };
        }
        crate::i18n::tc(
            "arg",
            match self {
                ArgKind::Recent => "이전 입력",
                _ => "선택지",
            },
        )
    }
}

/// 인자 자리의 후보들. `cmd` 는 **사용자가 친 그대로의** 명령 토큰이다(줄을 다시 짤 때 —
/// 정본 `_arg_cmd`). 후보가 비어도 `Some` 이면 「인자 자리다」라는 뜻이다(그때 정본은 후보
/// 영역을 숨기고 명령 이름 후보도 안 띄운다).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ArgCands {
    pub cmd: String,
    pub items: Vec<(String, ArgKind)>,
}

impl ArgCands {
    /// 그 후보로 채운 줄. 옵션 이름은 뒤에 값이 와야 하므로 공백까지 채운다 — 그 자리에서 값
    /// 후보가 이어진다(정본 `_accept_cand`).
    pub fn filled(&self, pick: usize) -> String {
        let (word, kind) = &self.items[pick];
        let tail = if matches!(kind, ArgKind::Option(_)) { " " } else { "" };
        format!("{} {word}{tail}", self.cmd)
    }

    /// `Enter` 가 하는 일(정본 `on_input_submitted` 의 인자 갈래).
    ///
    /// 옵션 이름은 값이 없으면 실행할 것이 없으니 **채운다**. 값은 부분 인자가 없거나 닫힌
    /// 선택지면 고른 후보로, 자유 글이면 친 그대로 실행한다(오선택 방지).
    pub fn enter(&self, raw: &str, pick: usize) -> ArgEnter {
        let partial = raw.split_whitespace().nth(self.cmd.split_whitespace().count()).is_some();
        match self.items[pick].1 {
            ArgKind::Option(_) => ArgEnter::Fill(self.filled(pick)),
            ArgKind::Recent if partial => ArgEnter::Run(raw.to_owned()),
            _ => ArgEnter::Run(self.filled(pick)),
        }
    }

    /// `rows` 줄짜리 창의 첫 후보 — 고른 줄이 늘 창 안에 든다.
    pub fn window_top(&self, pick: usize, rows: usize) -> usize {
        pick.saturating_sub(rows / 2).min(self.items.len().saturating_sub(rows))
    }
}

/// [`ArgCands::enter`] 의 답.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ArgEnter {
    /// 줄을 이것으로 바꾸고 판은 그대로 둔다.
    Fill(String),
    /// 이 줄을 실행한다.
    Run(String),
}

/// 정본 `norm_sep` — 공백·`_` 를 `-` 로(비교는 소문자로 한 뒤에 한다).
fn norm_sep(s: &str) -> String {
    s.replace([' ', '_'], "-")
}

/// 첫 토큰 → 이력이 있는 정규 명령 이름(정본 `_arghist_canon` — 구분자·대소문자 무시).
pub fn arghist_canon(first: &str) -> Option<&'static str> {
    if first.is_empty() {
        return None;
    }
    let q = norm_sep(&first.to_lowercase());
    COMMAND_ARGHIST.iter().find(|(name, _)| norm_sep(name) == q).map(|(name, _)| *name)
}

/// 그 명령의 이력 버킷(없으면 `None`).
pub fn arghist_bucket(first: &str) -> Option<&'static str> {
    let canon = arghist_canon(first)?;
    COMMAND_ARGHIST.iter().find(|(n, _)| *n == canon).map(|(_, b)| *b)
}

/// 제출된 명령 줄에서 **이력에 남길 (버킷, 인자)** — 정본 `_record_arg`. 대상이 아니면 `None`.
pub fn record_of(line: &str) -> Option<(&'static str, String)> {
    let line = line.trim_start();
    let (first, rest) = line.split_once(char::is_whitespace)?;
    let bucket = arghist_bucket(first)?;
    let arg = rest.trim();
    (!arg.is_empty()).then(|| (bucket, arg.to_owned()))
}

/// 그 옵션의 값 선택지 — 정본 표, 없으면 GUI 만의 옵션을 설정 표에서.
fn choices_of(key: &str) -> Option<&'static [&'static str]> {
    use crate::config::SettingKind;
    if let Some((_, choices)) = SET_OPTION_CHOICES.iter().find(|(k, _)| *k == key) {
        return Some(choices);
    }
    let gui = GUI_SET_OPTIONS.iter().find(|k| **k == key)?;
    match crate::config::SETTINGS.iter().find(|s| s.key == *gui)?.kind {
        SettingKind::ConfigEnum(values) => Some(values),
        SettingKind::ConfigToggle => Some(&["on", "off"]),
        _ => None,
    }
}

/// `set ` 뒤 옵션 **이름** 자리의 후보(정본 `_set_name_candidates`). 그 자리가 아니면 `None`.
///
/// 정확 일치 · 접두 일치 · 중간 일치 차례다. 이름을 다 쳐서 그 옵션만 남았으면 공백을 기다리지
/// 않고 바로 값 후보를 낸다.
fn set_name_candidates(stripped: &str) -> Option<ArgCands> {
    let parts: Vec<&str> = stripped.split_whitespace().collect();
    if !matches!(parts.first()?.to_lowercase().as_str(), "set" | "set-option") || parts.len() > 2 {
        return None;
    }
    if parts.len() == 2 && stripped.ends_with([' ', '\t']) {
        return None;
    }
    let q = norm_sep(&parts.get(1).map(|p| p.to_lowercase()).unwrap_or_default());
    let mut names: Vec<&'static str> = SET_OPTION_NAMES
        .iter()
        .chain(GUI_SET_OPTIONS)
        .copied()
        .filter(|n| n.contains(&q))
        .collect();
    names.sort_by_key(|n| if *n == q { 0 } else if n.starts_with(&q) { 1 } else { 2 });
    if names == [q.as_str()] {
        if let Some(values) = set_value_candidates(&format!("{stripped} ")) {
            return Some(values);
        }
        names.clear();
    }
    Some(ArgCands {
        cmd: parts[0].to_owned(),
        items: names.into_iter().map(|n| (n.to_owned(), ArgKind::Option(n))).collect(),
    })
}

/// `set <옵션> ` 값 자리의 후보(정본 `_set_value_candidates`). 값 자리가 아니면 `None`.
fn set_value_candidates(stripped: &str) -> Option<ArgCands> {
    let parts: Vec<&str> = stripped.split_whitespace().collect();
    if parts.len() < 2 || !matches!(parts[0].to_lowercase().as_str(), "set" | "set-option") {
        return None;
    }
    let key = norm_sep(&parts[1].to_lowercase());
    let choices = choices_of(&key)?;
    // 옵션 이름 뒤에 공백(값 시작)이 있거나 부분 값이 있어야 값 자리다.
    if parts.len() == 2 && !stripped.ends_with([' ', '\t']) {
        return None;
    }
    let partial = parts.get(2).map(|p| p.to_lowercase()).unwrap_or_default();
    let mut matches: Vec<&str> = choices.iter().copied().filter(|c| c.starts_with(&partial)).collect();
    if matches.len() == 1 && matches[0] == partial {
        matches.clear();
    }
    Some(ArgCands {
        cmd: format!("{} {}", parts[0], parts[1]),
        items: matches.into_iter().map(|c| (c.to_owned(), ArgKind::Choice)).collect(),
    })
}

/// 인자 자리면 그 후보(정본 `_arg_candidates`). 아직 명령 이름을 치는 중이면 `None`.
///
/// `history(버킷)` 은 그 버킷의 최근-우선 이력이다(뷰의 `ArgHist::recent`).
pub fn arg_candidates(raw: &str, history: impl Fn(&str) -> Vec<String>) -> Option<ArgCands> {
    let stripped = raw.trim_start();
    if stripped.is_empty() {
        return None;
    }
    let first = stripped.split_whitespace().next()?;
    // 명령 토큰 뒤에 공백(또는 인자)이 있어야 인자 자리다.
    if stripped.len() <= first.len() {
        return None;
    }
    if let Some(found) = set_name_candidates(stripped).or_else(|| set_value_candidates(stripped)) {
        return Some(found);
    }
    let bucket = arghist_bucket(first)?;
    let partial = stripped[first.len()..].trim().to_lowercase();
    let hist = history(bucket);
    let mut matches: Vec<String> = if partial.is_empty() {
        hist
    } else {
        hist.into_iter().filter(|a| a.to_lowercase().starts_with(&partial)).collect()
    };
    if matches.len() == 1 && matches[0].to_lowercase() == partial {
        matches.clear();
    }
    Some(ArgCands {
        cmd: first.to_owned(),
        items: matches.into_iter().map(|a| (a, ArgKind::Recent)).collect(),
    })
}
