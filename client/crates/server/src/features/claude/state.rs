//! 화면 글 → Claude 상태(정본 `claude.py` 의 상태·확인 상자·권한 모드 부분).
//!
//! 전부 순수 함수다. Claude Code 가 문구를 바꾸면 가장 먼저 손볼 곳이고, 고칠 때는 정본의
//! 같은 이름 함수와 함께 고친다. 왜 이 모양인가는 정본 주석에 있다.

use super::marks::{is_footer_hint, is_prompt_mark_line};
use super::pytext::{lstrip, splitlines, strip};
use super::rx::{chars, rx};

rx!(
    busy_spinner,
    r"…\s*\((?:\d+\s*m\s*)?\d+\s*s|[✽✢✳✶✷✻*·]\s+\w+…|still\s+thinking"
);
rx!(user_line, r"^\s*(?:[│|]\s*)?>");
rx!(code_line, r"^\s*(?:\d+\s*[-+|]|[-+]\s)");
rx!(slash_menu, r"^\s*(?:[│|]\s*)?/[\w-]+(?:\s|$)");
rx!(
    limit_blocked,
    r"\blimit\s+(?:has\s+been\s+)?(?:reached|exceeded)\b|\b(?:reached|hit|exceeded)\s+(?:your|the|a|my)?\s*(?:[\w%]+\s+){0,3}limit\b|\blimit\s+will\s+reset\b",
    "i"
);
rx!(interrupt_mark, r"\bInterrupted(?:\s+·|\s+by user\b)");
rx!(feedback, "How is Claude doing this session", "i");
rx!(welcome, r"Claude Code v\d+\.\d", "i");
rx!(auto_yes_ask, r"Do you want to [^\n]*\?");
rx!(auto_yes_no, r"^\d+[.)]\s*No\b", "i");
rx!(auto_yes_pick, r"^[❯>]\s*\d+[.)]\s*Yes\s*$");
rx!(auto_yes_choice, r"^[ \t]{0,8}(?:[│|][ \t]{0,4})?[>❯]?[ \t]{0,4}\d{1,3}[.)]\s");
rx!(choice, r"❯\s*\d+[.)]\s");

/// 패널의 Claude 상태. 와이어·저장 값은 [`State::as_str`] 이다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Limit,
    Busy,
    Idle,
}

impl State {
    pub fn as_str(self) -> &'static str {
        match self {
            State::Limit => "limit",
            State::Busy => "busy",
            State::Idle => "idle",
        }
    }

    pub fn parse(s: &str) -> Option<State> {
        [State::Limit, State::Busy, State::Idle].into_iter().find(|v| v.as_str() == s)
    }
}

/// 입력 대기로 인정하는 footer 문구(소문자).
const IDLE_ANCHORS: [&str; 7] = [
    "auto mode",
    "plan mode",
    "accept edits",
    "bypass permissions",
    "shift+tab",
    "for shortcuts",
    "for help",
];

/// 사용자 입력 · 소스/diff · 슬래시 메뉴 줄을 뺀 Claude 출력.
fn claude_body(text: &str) -> String {
    let keep: Vec<&str> = splitlines(text)
        .into_iter()
        .filter(|ln| !user_line().is_match(ln) && !code_line().is_match(ln) && !slash_menu().is_match(ln))
        .collect();
    keep.join("\n")
}

/// 사용량 리밋으로 **차단된** 화면인가. 컨텍스트가 찬 것은 아니다([`context_hardstop`]).
pub fn limit(text: &str) -> bool {
    !context_hardstop(text) && limit_blocked().is_search(&claude_body(text))
}

/// 작업 스피너 또는 옛 판의 중단 안내가 있나.
pub fn busy_signal(text: &str) -> bool {
    let low = text.to_lowercase();
    busy_spinner().is_search(text) || low.contains("esc to interrupt") || low.contains("interrupt)")
}

/// 화면 글로 상태를 추정한다. Claude 가 아니면 `None`.
pub fn state(text: &str) -> Option<State> {
    if limit(text) {
        return Some(State::Limit);
    }
    // 권한 모드 footer 는 처리 중에도 보인다 — 반드시 busy 를 먼저 본다.
    if busy_signal(text) {
        return Some(State::Busy);
    }
    let low = text.to_lowercase();
    (text.contains("⏵⏵") || IDLE_ANCHORS.iter().any(|a| low.contains(a))).then_some(State::Idle)
}

/// 이 줄에 esc 중단 표식이 있나.
pub fn is_interrupt_line(line: &str) -> bool {
    interrupt_mark().is_search(line)
}

/// 마지막 턴이 esc 로 중단된 채인가 — 중단 표식 뒤에 제출된 프롬프트가 없을 때만.
pub fn interrupted(text: &str) -> bool {
    let lines = splitlines(text);
    let Some(last) = lines.iter().rposition(|ln| is_interrupt_line(ln)) else {
        return false;
    };
    let trimmed = |i: usize| super::pytext::rstrip(lines[i]);
    !(last + 1..lines.len()).any(|j| is_prompt_mark_line(trimmed(j), Some(trimmed(j - 1))))
}

/// 대화 컨텍스트가 꽉 차 `/compact`·`/clear` 만 남은 화면인가.
pub fn context_hardstop(text: &str) -> bool {
    let low = text.to_lowercase();
    if !low.contains("/compact") && !low.contains("/clear") {
        return false;
    }
    low.contains("context limit reached")
        || (low.contains("context") && low.contains("limit") && low.contains("to continue"))
}

/// 세션 피드백 물음이 떠 있나.
pub fn feedback_prompt(text: &str) -> bool {
    feedback().is_search(text)
}

/// 환영 배너(버전 줄)가 보이나 — 대화가 비워진 신호다.
pub fn has_welcome(text: &str) -> bool {
    welcome().is_search(text)
}

/// 조직 관리 설정 승인 화면이 응답을 기다리고 «예» 에 커서가 있나(Enter 로 확정해도 되나).
pub fn managed_settings_yes(text: &str) -> bool {
    let Some(i) = text.rfind("Managed settings require approval") else {
        return false;
    };
    let live = &text[i..]; // 마지막 것 뒤만 — 앞의 잔상은 안 본다
    live.contains("No, exit Claude Code")
        && splitlines(live)
            .iter()
            .any(|ln| ln.contains("Yes, I trust these settings") && (ln.contains('❯') || lstrip(ln).starts_with('>')))
}

/// [`claude_body`] 와 같지만 번호 붙은 선택지 줄(`> 1. Yes`)은 남긴다.
fn auto_yes_body(text: &str) -> String {
    let keep: Vec<&str> = splitlines(text)
        .into_iter()
        .filter(|ln| {
            !code_line().is_match(ln)
                && !slash_menu().is_match(ln)
                && (!user_line().is_match(ln) || auto_yes_choice().is_match(ln))
        })
        .collect();
    keep.join("\n")
}

/// 권한 확인 상자가 응답을 기다리고 커서가 **맨 `Yes`** 에 있나.
///
/// 범위를 넓히는 긍정(`Yes, and don't ask again …`)과 옮겨 간 커서는 거짓이다 — 사람에게 남긴다.
pub fn auto_yes_ready(text: &str) -> bool {
    let body = chars(&auto_yes_body(text));
    let Some(ask) = auto_yes_ask().find_all(&body).pop() else {
        return false;
    };
    let live: String = body[ask.start()..].iter().collect();
    if !live.to_lowercase().contains("esc to cancel") {
        return false;
    }
    let lines: Vec<&str> = splitlines(&live)
        .into_iter()
        .map(|ln| strip(strip(ln).trim_start_matches(['│', '|', '┃', '╎'])))
        .collect();
    lines.iter().any(|ln| auto_yes_no().is_match(strip(ln.trim_start_matches(['❯', '>']))))
        && lines.iter().any(|ln| auto_yes_pick().is_match(ln))
}

/// Claude 가 사용자의 답을 기다리는 물음·선택으로 끝난 화면인가.
pub fn awaiting_answer(text: &str) -> bool {
    if choice().is_search(text) {
        return true;
    }
    for line in splitlines(text).into_iter().rev() {
        let s = strip(strip(line).trim_matches(['│', '|']));
        if s.is_empty() || s.starts_with('>') || is_footer_hint(s) {
            continue;
        }
        if !s.chars().any(char::is_alphanumeric) {
            continue;
        }
        return s.ends_with('?') || s.ends_with('？');
    }
    false
}

/// 비어 있지 않은 마지막 `lines` 줄 — footer 후보 자리(정본 기본값은 3).
pub fn footer_tail(text: &str, lines: usize) -> String {
    let src: Vec<&str> = splitlines(text).into_iter().filter(|ln| !strip(ln).is_empty()).collect();
    // 파이썬 `src[-0:]` 은 전부다.
    let from = if lines == 0 { 0 } else { src.len().saturating_sub(lines) };
    src[from..].join("\n")
}

pub const FOOTER_TAIL_LINES: usize = 3;

/// 권한 모드: `auto` · `accept` · `bypass` · `plan` · `default`. 안 보이면 `None`.
///
/// `anchored` 면 footer 자리만 본다. **행위를 바꾸는 쪽은 반드시 `true`** 다 — 본문에 그린
/// 가짜 footer 가 판정을 흔들지 못하게.
pub fn perm_mode(text: &str, anchored: bool) -> Option<&'static str> {
    let tail;
    let text = if anchored {
        tail = footer_tail(text, FOOTER_TAIL_LINES);
        &tail
    } else {
        text
    };
    let low = text.to_lowercase();
    let has = |s: &str| low.contains(s);
    if has("bypass permissions") {
        Some("bypass")
    } else if has("auto mode") {
        Some("auto")
    } else if has("accept edits") || has("auto-accept") {
        Some("accept")
    } else if has("plan mode") || text.contains('⏸') {
        Some("plan")
    } else if has("shift+tab to") || has("mode on (shift") || has("for shortcuts") || has("/help for help") {
        Some("default")
    } else {
        None
    }
}

/// 고를 수 있는 권한 모드와 이름표 글 열쇠(정본 `perm_modes`). `bypass` 는 쓸 수 있을 때만.
pub fn perm_modes(current: Option<&str>, bypass_available: bool) -> Vec<(&'static str, &'static str)> {
    let mut out = vec![
        ("auto", "pscreen.perm_auto"),
        ("accept", "pscreen.perm_accept"),
        ("default", "pscreen.perm_default"),
        ("plan", "pscreen.perm_plan"),
    ];
    if bypass_available || current == Some("bypass") {
        out.push(("bypass", "pscreen.perm_bypass"));
    }
    out
}

/// Claude 가 도는데 화면을 못 읽는 상태가 이어지나 → `(처음 본 시각, 미인식 확정)`.
pub fn fmt_unknown_update(
    prev_first: Option<f64>,
    recognized: bool,
    fg_claude: bool,
    now: f64,
    unknown_after: f64,
) -> (Option<f64>, bool) {
    if recognized || !fg_claude {
        return (None, false);
    }
    let first = prev_first.unwrap_or(now);
    (Some(first), now - first >= unknown_after)
}