//! Claude 프롬프트 편집 키 번역 — M0-번역(pytmux-851). 정본은 `pytmuxlib/claude/editkeys.py`.
//!
//! Claude Code 의 입력기가 **문서로 약속한** 편집 키는 readline 식(Alt+B/F · Ctrl+A/E · Alt+D ·
//! Alt+Backspace · Ctrl+_)뿐이다. Claude 패널이 프롬프트 입력 상태일 때만 사용자가 누른 키를
//! 그 키로 **바꿔** 기존 인코더(`base::keys::encode_kbd`)에 태운다 — 바이트를 여기서 짓지 않으므로
//! kitty 구별 플래그가 켜진 패널은 목적지 키의 `CSI u` 꼴이 저절로 나간다(정본과 같은 길).
//!
//! # 표는 한 벌이다
//!
//! 정본 스펙 `pytmuxlib/spec/claude_edit_keys.json` 의 사본(`tests/fixtures/claude_edit_keys.json` —
//! `scripts/gen_claude_edit_keys.py` 가 옮기고 `check_fixtures.py` 가 낡음을 잰다)을 **런타임에**
//! 읽는다. 목적지를 바꾸는 자리는 스펙 하나다. 여덟 줄 전부 M0-측정(pytmux-850 · v2.1.337 ·
//! Windows ConPTY)이 확인했다(`measured`). 뜻이 바뀌는 줄은 Ctrl+Delete(원래 한 글자 삭제) 하나이고,
//! Home/End → Ctrl+A/E 는 줄 가장자리의 윗/아랫줄 넘어감을 없앤다(정본 `editkeys` 문서).
//! ⛔ Shift+↑/↓ 는 Claude 의 effort 를 바꾸므로 이 표에 넣지 않는다.
//!
//! # «프롬프트 입력 상태» — 정본과 같은 세 조건 ([`prompt_ready`])
//!
//! 1. Claude 패널이다(서버 `panes_claude[].claude` 참값 = `Session::is_claude_pane`).
//! 2. 작성창 인계와 같은 파서가 입력 구획을 찾는다([`crate::prompt_box::input_region`]).
//! 3. 그 구획 곁의 창(위 경계 − `menu_rows_above` … 화면 끝)에 선택 메뉴(`❯ 1.` 꼴 — 정본
//!    `claude._CHOICE_RE`)가 없다. 대화 이력 멀리 위의 `❯ 1. …` 는 세지 않는다(사람 결정 2026-12-09).
//!
//! 하나라도 거짓이면 번역하지 않는다 — 바이트는 종전과 같다.

use std::sync::OnceLock;

use base::keys::{Key, Mods};

/// 표 한 줄이 어느 설정에 걸리나(스펙 `groups`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Group {
    /// `claude-edit-keys on` 일 때.
    Edit,
    /// `claude-edit-undo-key` 가 그 줄의 `from` 일 때.
    Undo,
}

/// 표 한 줄 — 이름(정본 표기)과 그것을 옮긴 키.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Row {
    pub from_name: String,
    pub to_name: String,
    pub from: (Key, Mods),
    pub to: (Key, Mods),
    pub group: Group,
    /// M0-측정이 목적지를 확인했나(아니면 잠정).
    pub measured: bool,
}

/// 정본(Textual) 키 이름 → 우리 `(Key, Mods)`. 표가 쓰는 꼴만 안다 — `ctrl`/`alt` 접두 +
/// 낱글자·이름 키(`left`·`home`·`backspace` …)·`underscore`. Shift 는 우리 [`Mods`] 에 없어 `None`.
pub fn key_of_name(name: &str) -> Option<(Key, Mods)> {
    let mut parts: Vec<&str> = name.split('+').collect();
    let last = parts.pop()?;
    let mut mods = Mods::NONE;
    for m in parts {
        match m {
            "ctrl" => mods.ctrl = true,
            "alt" => mods.alt = true,
            _ => return None,
        }
    }
    let key = match last {
        "underscore" => Key::Char('_'),
        _ => base::keys::from_name(last, false, None)?,
    };
    Some((key, mods))
}

fn parse_table(raw: &str) -> Vec<Row> {
    let doc: serde_json::Value = serde_json::from_str(raw).unwrap_or_default();
    let mut out = Vec::new();
    for r in doc["rows"].as_array().into_iter().flatten() {
        let (Some(from_name), Some(to_name)) = (r["from"].as_str(), r["to"].as_str()) else {
            continue;
        };
        let group = match r["group"].as_str() {
            Some("edit") => Group::Edit,
            Some("undo") => Group::Undo,
            _ => continue,
        };
        let (Some(from), Some(to)) = (key_of_name(from_name), key_of_name(to_name)) else {
            continue; // 시험(`every_spec_row_is_understood`)이 이 건너뜀을 실패로 잡는다
        };
        out.push(Row {
            from_name: from_name.to_owned(),
            to_name: to_name.to_owned(),
            from,
            to,
            group,
            measured: r["measured"].as_bool().unwrap_or(false),
        });
    }
    out
}

/// 원문 사본(시험이 줄 수를 대조한다).
pub const TABLE_JSON: &str = include_str!("../tests/fixtures/claude_edit_keys.json");

/// 선택 메뉴 판정의 창 — 입력 구획 위 경계에서 위로 몇 행까지 보나(스펙 `menu_rows_above` ·
/// 정본 `editkeys.MENU_ROWS_ABOVE`). 사본에 값이 없으면 0(구획과 그 아래만)이고, 시험이 그 빠짐을 잡는다.
pub fn menu_rows_above() -> usize {
    static N: OnceLock<usize> = OnceLock::new();
    *N.get_or_init(|| {
        let doc: serde_json::Value = serde_json::from_str(TABLE_JSON).unwrap_or_default();
        doc["menu_rows_above"].as_u64().unwrap_or(0) as usize
    })
}

/// 번역 표.
pub fn table() -> &'static [Row] {
    static TABLE: OnceLock<Vec<Row>> = OnceLock::new();
    TABLE.get_or_init(|| parse_table(TABLE_JSON))
}

/// 누른 키 → 목적지 키(설정이 그 줄을 끄면·표에 없으면 `None`). 정본 `editkeys.translated`.
///
/// `undo_key` 는 `claude-edit-undo-key` 의 값(`off`·`ctrl+z`) 그대로다.
pub fn translate(key: Key, mods: Mods, edit_on: bool, undo_key: &str) -> Option<(Key, Mods)> {
    table().iter().find(|r| r.from == (key, mods)).and_then(|r| match r.group {
        Group::Edit if edit_on => Some(r.to),
        Group::Undo if undo_key == r.from_name => Some(r.to),
        _ => None,
    })
}

/// 한 행에 선택 메뉴의 선택자(`❯` + 공백* + 숫자+ + `.`/`)` + 공백)가 있나 — 정본 `_CHOICE_RE`
/// (`❯\s*\d+[.)]\s`). ⚠ 숫자는 ASCII 만 본다(정본 `\d` 는 유니코드 십진 숫자 — 메뉴 번호는 ASCII 다).
fn choice_row(line: &str) -> bool {
    let chars: Vec<char> = line.chars().collect();
    for (i, &c) in chars.iter().enumerate() {
        if c != '❯' {
            continue;
        }
        let mut j = i + 1;
        while j < chars.len() && chars[j].is_whitespace() {
            j += 1;
        }
        let digits = j;
        while j < chars.len() && chars[j].is_ascii_digit() {
            j += 1;
        }
        if j == digits {
            continue;
        }
        if j + 1 < chars.len() && matches!(chars[j], '.' | ')') && chars[j + 1].is_whitespace() {
            return true;
        }
    }
    false
}

/// 선택 메뉴가 입력 구획 `region = (위, 아래)` 곁의 창(위 − [`menu_rows_above`] … 화면 끝)에 있나
/// (정본 `editkeys.menu_near_box`).
pub fn menu_near_box(lines: &[String], region: (usize, usize)) -> bool {
    let lo = region.0.saturating_sub(menu_rows_above());
    lines.iter().skip(lo).any(|l| choice_row(l))
}

/// Claude 패널이 **프롬프트 입력 상태**인가(모듈 문서의 세 조건 · 정본 `editkeys.prompt_ready`).
pub fn prompt_ready(claude: bool, lines: &[String], wrap: &[usize], cursor_y: Option<usize>) -> bool {
    if !claude {
        return false;
    }
    let Some(region) = crate::prompt_box::input_region(lines, cursor_y) else {
        return false;
    };
    if menu_near_box(lines, region) {
        return false;
    }
    crate::prompt_box::input_text(lines, wrap, cursor_y).is_some()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_spec_row_is_understood() {
        // 공허 방지 — 표의 줄이 하나라도 이름 다리를 못 건너면 그 줄은 GUI 에서 조용히 죽는다.
        let raw: serde_json::Value = serde_json::from_str(TABLE_JSON).unwrap();
        let n = raw["rows"].as_array().unwrap().len();
        assert!(n >= 7, "표가 너무 작다({n})");
        assert_eq!(table().len(), n, "스펙 줄 중 이름을 못 옮긴 것이 있다: {:?}", table());
        // pytmux-850 실측이 여덟 줄을 다 확인했다 — 사본이 낡으면(잠정 줄) 여기서 운다.
        let unmeasured: Vec<_> = table().iter().filter(|r| !r.measured).map(|r| &r.from_name).collect();
        assert!(unmeasured.is_empty(), "잠정 줄: {unmeasured:?}");
        // Shift+↑/↓ 는 Claude 의 effort 를 바꾼다 — 목적지에 있으면 안 된다.
        assert!(table().iter().all(|r| !r.to_name.starts_with("shift+")), "{:?}", table());
    }

    #[test]
    fn the_names_bridge_to_the_keys_the_view_receives() {
        assert_eq!(key_of_name("ctrl+left"), Some((Key::Left, Mods::CTRL)));
        assert_eq!(key_of_name("home"), Some((Key::Home, Mods::NONE)));
        assert_eq!(key_of_name("ctrl+backspace"), Some((Key::Backspace, Mods::CTRL)));
        assert_eq!(key_of_name("ctrl+h"), Some((Key::Char('h'), Mods::CTRL)));
        assert_eq!(key_of_name("alt+backspace"), Some((Key::Backspace, Mods::ALT)));
        assert_eq!(key_of_name("ctrl+underscore"), Some((Key::Char('_'), Mods::CTRL)));
        assert_eq!(key_of_name("shift+home"), None);
    }

    #[test]
    fn settings_gate_their_groups() {
        let cl = (Key::Left, Mods::CTRL);
        assert_eq!(translate(cl.0, cl.1, true, "off"), Some((Key::Char('b'), Mods::ALT)));
        assert_eq!(translate(cl.0, cl.1, false, "off"), None);
        let z = (Key::Char('z'), Mods::CTRL);
        assert_eq!(translate(z.0, z.1, true, "off"), None, "실행 취소는 옵트인");
        assert_eq!(translate(z.0, z.1, false, "ctrl+z"), Some((Key::Char('_'), Mods::CTRL)));
        assert_eq!(translate(Key::Left, Mods::NONE, true, "ctrl+z"), None, "표 밖 키");
    }

    #[test]
    fn the_menu_window_comes_from_the_spec() {
        let raw: serde_json::Value = serde_json::from_str(TABLE_JSON).unwrap();
        assert!(raw["menu_rows_above"].is_u64(), "사본에 menu_rows_above 가 없다 — gen_claude_edit_keys.py");
        assert_eq!(menu_rows_above() as u64, raw["menu_rows_above"].as_u64().unwrap());
        assert!(menu_rows_above() > 0);
    }

    #[test]
    fn choice_rows_are_menus_and_prompts_are_not() {
        assert!(choice_row(" ❯ 1. Yes"));
        assert!(choice_row("❯1) Opus"));
        assert!(!choice_row("❯ fix teh bug"));
        assert!(!choice_row("❯ 1.5x faster"), "숫자 뒤 `.` 다음이 공백이 아니다");
        assert!(!choice_row("  2. No"));
    }
}
