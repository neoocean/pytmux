//! 프롬프트 줄과 선택 화면 판정(정본 `claude.py` 의 `claude_prompt*` · `is_selection_cursor` …).

use super::pytext::{rstrip, splitlines, strip};
use super::rx::{chars, rx};

rx!(prompt_line, r"^\s*(?:[│|]\s*)?>\s+(\S.*?)\s*$");
rx!(prompt_mark_line, "^[>❯][ \u{a0}]+\\S");
rx!(select_cursor, r"^❯\s+\d+\.\s");
rx!(
    select_footer,
    r"\bEnter to (?:select|confirm)\b|\bEsc to (?:cancel|exit|go back)\b",
    "i"
);
rx!(select_panel_cursor, r"^\s{0,8}❯\s+\d+\.\s");
rx!(select_stop, r"^[⏺●]\s");
rx!(footer_hint, r"for shortcuts|/help|shift\s*\+\s*tab|esc to|ctrl\s*\+", "i");
rx!(more_rule, r"^[─━═\-]{2,}\s*[↑↓]\s*[0-9]+\s+more\s*[─━═\-]*$");

/// 하단 몇 줄(입력칸 + footer)은 제출된 프롬프트로 안 본다.
const PROMPT_TAIL_SKIP: usize = 3;
/// 선택 커서 판정이 아래로 보는 줄 수.
pub const SELECT_LOOKAHEAD: usize = 40;
/// 프롬프트 마커 줄의 첫 글자 전수 — 스크롤백을 싸게 거르는 데 쓴다.
pub const PROMPT_MARK_FIRST: [char; 2] = ['>', '❯'];
/// 이보다 짧은 가로줄은 구획선이 아니다.
const BOX_RULE_MIN: usize = 3;

pub(super) fn is_footer_hint(s: &str) -> bool {
    footer_hint().is_search(s)
}

/// 가로줄만으로 된 입력 구획선인가.
pub fn is_box_rule(line: &str) -> bool {
    let s = strip(line);
    s.chars().count() >= BOX_RULE_MIN && s.chars().all(|c| "─━═-".contains(c))
}

/// 가려진 줄 수를 적은 구획선(`─── ↑ 19 more ───`)인가.
pub fn is_more_rule(line: &str) -> bool {
    more_rule().is_match(strip(line))
}

/// 화면에서 가장 최근에 제출된 프롬프트 줄(어림).
pub fn prompt(text: &str) -> Option<String> {
    let mut lines = splitlines(text);
    while lines.last().is_some_and(|ln| strip(ln).is_empty()) {
        lines.pop();
    }
    let cutoff = lines.len().saturating_sub(PROMPT_TAIL_SKIP);
    lines[..cutoff].iter().rev().find_map(|line| {
        let src = chars(line);
        let cand = prompt_line().match_at(&src, 0)?.text(1, &src)?;
        let cand = strip(&cand);
        (cand.chars().count() >= 2).then(|| cand.to_owned())
    })
}

/// 이 줄이 제출된 프롬프트 줄인가. `prev` 는 윗줄(모르면 `None`) — 구획선이면 입력칸이다.
pub fn is_prompt_mark_line(text: &str, prev: Option<&str>) -> bool {
    prompt_mark_line().is_match(text) && !prev.is_some_and(is_box_rule)
}

/// `❯ 1. …` 모양의 줄인가(아래 안내는 안 본다).
pub fn is_select_cursor_shape(text: &str) -> bool {
    select_cursor().is_match(text)
}

/// 선택 목록의 커서 줄인가 — `after` 는 그 아래 줄들(위 → 아래)이다.
pub fn is_selection_cursor<S: AsRef<str>>(text: &str, after: &[S]) -> bool {
    if !is_select_cursor_shape(text) {
        return false;
    }
    for ln in after.iter().take(SELECT_LOOKAHEAD) {
        let ln = ln.as_ref();
        if select_footer().is_search(ln) {
            return true;
        }
        if select_stop().is_match(ln) || is_select_cursor_shape(ln) {
            return false;
        }
    }
    false
}

/// 화면 맨 아래에 응답을 기다리는 선택 화면(질문·권한 확인)이 있나.
pub fn select_panel(text: &str) -> bool {
    let lines = splitlines(rstrip(text));
    let tail = |n: usize| &lines[lines.len().saturating_sub(n)..];
    tail(2).iter().any(|ln| select_footer().is_search(ln))
        && tail(SELECT_LOOKAHEAD).iter().any(|ln| select_panel_cursor().is_match(ln))
}

/// 스크롤백 + 화면에서 제출된 프롬프트 줄의 행 번호(위 → 아래).
pub fn prompt_marks<S: AsRef<str>>(texts: &[S]) -> Vec<usize> {
    (0..texts.len())
        .filter(|&i| {
            let ln = texts[i].as_ref();
            is_prompt_mark_line(ln, i.checked_sub(1).map(|p| texts[p].as_ref()))
                && !is_selection_cursor(ln, &texts[i + 1..])
        })
        .collect()
}