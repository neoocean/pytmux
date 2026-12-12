//! Claude 프롬프트 직접 선택 — M1(pytmux-853). 엔진은 **서버에 한 벌**이다
//! (`pytmuxlib/claude/promptsel.py`). 이 모듈이 쥐는 것은 클라가 맞출 셋뿐이다:
//!
//! 1. **키 → 걸음 이름**([`motion_for`]) — 정본 스펙 `pytmuxlib/spec/claude_prompt_sel.json` 의 사본
//!    (`tests/fixtures/claude_prompt_sel.json` — `scripts/gen_claude_prompt_sel.py` 가 옮기고
//!    `check_fixtures.py` 가 낡음을 잰다)을 **런타임에** 읽는다.
//! 2. **능력 낱말** [`CAP`] — 서버가 `server_caps` 로 광고하지 않으면(옛 서버) 키는 종전대로 패널로 간다.
//! 3. **하이라이트 칸** `layout.panes[].psel` 의 관대한 해석([`de_psel`]).
//!
//! Shift+↑/↓ 는 Claude 에서 effort 단계를 바꾸는 키다(실측 v2.1.337) — 선택 걸음으로 서버에 가면
//! 서버는 그것을 ↑↓ 로 **절대 안 보내고** 셀 지도로 환산한 ←/→ 로 보낸다. 거절일 때만 종전 바이트
//! (`fallback`)가 나간다 — 정본과 같은 바이트다.

use std::sync::OnceLock;

use base::keys::{Key, Mods};
use serde::{Deserialize, Deserializer};

/// 원문 사본(시험이 줄 수를 대조한다).
pub const TABLE_JSON: &str = include_str!("../tests/fixtures/claude_prompt_sel.json");

/// 서버 능력 낱말(정본 `promptsel.CAP`).
pub const CAP: &str = "prompt_edit";

/// 스펙을 읽은 표.
#[derive(Debug, Clone, Default)]
pub struct Table {
    /// (누른 키, 걸음 이름) — 선택 문법의 이동 키.
    pub keys: Vec<((Key, Mods), String)>,
    /// Ctrl+A 의 키와 모드별 걸음(`line` 은 없음 = 종전 뜻).
    pub ctrl_a: Option<(Key, Mods)>,
    pub ctrl_a_modes: Vec<(String, Option<String>)>,
    /// 선택이 있을 때만 걸음이 되는 복사 키.
    pub copy: Option<((Key, Mods), String)>,
    pub cap: String,
    /// 직접 편집 M2(pytmux-855) — 선택이 있을 때 연산이 되는 키(`edit.keys`).
    pub edit_keys: Vec<((Key, Mods), String)>,
    /// 되돌리기 키(`edit.undo.key`) — layout `pundo` 가 설 때만.
    pub undo_key: Option<(Key, Mods)>,
    /// 편집 action 이름(`edit.action`) — 능력 광고에 action 으로 실린다.
    pub edit_action: String,
    /// 마우스 몸짓 이름(`mouse.gestures` · pytmux-859).
    pub gestures: Vec<String>,
    /// 클릭 한 번의 몸짓(`mouse.click`).
    pub click: String,
    /// 더블클릭 창(초 · `mouse.double_click_s`).
    pub double_click_s: f64,
}

/// 마우스 몸짓의 자리(pytmux-859) — 패널 내용 좌표 `(행, 열)`. `from` = 끌기의 누른 셀(앵커).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PromptAt {
    pub cell: (u16, u16),
    pub from: Option<(u16, u16)>,
}

/// 뗌 → 몸짓 이름(정본 `promptsel.gesture_for` 와 같은 규칙). 움직였으면 `drag`, 아니면 같은 패널·같은
/// 셀의 직전 클릭이 창 안이면 `word`, 아니면 클릭. `last_click` = `(패널, 셀, 지난 초)` — 지난 초는 그
/// 클릭부터 지금까지(음수면 창 밖으로 본다).
pub fn gesture_for(pane: i64, from: (u16, u16), moved: bool, last_click: Option<(i64, (u16, u16), f64)>) -> String {
    let t = table();
    if moved {
        return "drag".to_owned();
    }
    if let Some((p, cell, ago)) = last_click {
        if p == pane && cell == from && (0.0..=t.double_click_s).contains(&ago) {
            return "word".to_owned();
        }
    }
    t.click.clone()
}

/// 편집 action 의 기본 이름(정본 `promptedit.ACTION`). M1 의 [`CAP`] 은 M1 서버도 광고하므로 가르지 못한다 —
/// 클라는 이 이름이 서버의 action 목록에 있는지로 묻는다.
pub const EDIT_ACTION: &str = "prompt_edit_op";
/// layout 패널 칸 — «되돌릴 수 있다»(정본 `promptedit.UNDO_FIELD`).
pub const UNDO_FIELD: &str = "pundo";
/// 서버 회신의 `t`(정본 `promptedit.REPLY`).
pub const EDIT_REPLY: &str = "prompt_edit";

/// 정본(Textual) 키 이름 → 우리 `(Key, Mods)`. `shift` 는 키 변형(`ShiftLeft` …)으로, `ctrl` 은
/// [`Mods`] 로 옮긴다 — GUI 가 Ctrl+Shift+← 를 `(ShiftLeft, CTRL)` 로 받는 것과 같은 꼴이다.
pub fn key_of_name(name: &str) -> Option<(Key, Mods)> {
    let mut parts: Vec<&str> = name.split('+').collect();
    let last = parts.pop()?;
    let mut mods = Mods::NONE;
    let mut shift = false;
    for m in parts {
        match m {
            "ctrl" => mods.ctrl = true,
            "alt" => mods.alt = true,
            "shift" => shift = true,
            _ => return None,
        }
    }
    Some((base::keys::from_name(last, shift, None)?, mods))
}

fn parse_table(raw: &str) -> Table {
    let doc: serde_json::Value = serde_json::from_str(raw).unwrap_or_default();
    let mut t = Table { cap: doc["cap"].as_str().unwrap_or(CAP).to_owned(), ..Table::default() };
    for r in doc["keys"].as_array().into_iter().flatten() {
        if let (Some(k), Some(m)) = (r["key"].as_str(), r["motion"].as_str()) {
            if let Some(km) = key_of_name(k) {
                t.keys.push((km, m.to_owned()));
            }
        }
    }
    if let Some(obj) = doc["ctrl_a"].as_object() {
        t.ctrl_a = obj.get("key").and_then(|v| v.as_str()).and_then(key_of_name);
        for (mode, v) in obj {
            if mode != "key" {
                t.ctrl_a_modes.push((mode.clone(), v.as_str().map(str::to_owned)));
            }
        }
    }
    if let (Some(k), Some(m)) = (doc["copy"]["key"].as_str(), doc["copy"]["motion"].as_str()) {
        t.copy = key_of_name(k).map(|km| (km, m.to_owned()));
    }
    let edit = &doc["edit"];
    t.edit_action = edit["action"].as_str().unwrap_or(EDIT_ACTION).to_owned();
    for r in edit["keys"].as_array().into_iter().flatten() {
        if let (Some(k), Some(op)) = (r["key"].as_str(), r["op"].as_str()) {
            if let Some(km) = key_of_name(k) {
                t.edit_keys.push((km, op.to_owned()));
            }
        }
    }
    t.undo_key = edit["undo"]["key"].as_str().and_then(key_of_name);
    let mouse = &doc["mouse"];
    t.gestures = mouse["gestures"].as_array().into_iter().flatten().filter_map(|v| v.as_str().map(str::to_owned)).collect();
    t.click = mouse["click"].as_str().unwrap_or("point").to_owned();
    t.double_click_s = mouse["double_click_s"].as_f64().unwrap_or(0.4);
    t
}

/// 선택을 대체할 글자인가 — 인쇄 가능한 확정 글자(수식키 없음). 정본 `promptedit.typed_text`.
pub fn typed_text(key: Key, mods: Mods) -> Option<String> {
    if mods.ctrl || mods.alt {
        return None;
    }
    match key {
        Key::Char(c) if !c.is_control() => Some(c.to_string()),
        _ => None,
    }
}

/// 누른 키 → 편집 연산(아니면 `None` = 종전 길). 정본 `promptedit.op_for` — 선택이 있을 때만
/// delete·cut·replace(인쇄 가능한 확정 글자), 되돌리기는 `pundo` 가 설 때만.
pub fn edit_op_for(key: Key, mods: Mods, selecting: bool, undo_ready: bool) -> Option<String> {
    let t = table();
    if selecting {
        if let Some((_, op)) = t.edit_keys.iter().find(|(km, _)| *km == (key, mods)) {
            return Some(op.clone());
        }
        if typed_text(key, mods).is_some() {
            return Some("replace".to_owned());
        }
    }
    if undo_ready && t.undo_key == Some((key, mods)) {
        return Some("undo".to_owned());
    }
    None
}

/// 표.
pub fn table() -> &'static Table {
    static TABLE: OnceLock<Table> = OnceLock::new();
    TABLE.get_or_init(|| parse_table(TABLE_JSON))
}

/// 누른 키 → 걸음 이름(아니면 `None` = 종전 길). 정본 `promptsel.motion_for`.
///
/// `ctrl_a_mode` 는 `claude-edit-ctrl-a` 의 값(`line`·`smart`·`select-all`). Ctrl+C 는 선택이
/// 서 있을 때(`selecting`)만 복사 걸음이다 — 선택이 없으면 종전 뜻(^C)이다.
pub fn motion_for(key: Key, mods: Mods, ctrl_a_mode: &str, selecting: bool) -> Option<String> {
    let t = table();
    if let Some((_, m)) = t.keys.iter().find(|(km, _)| *km == (key, mods)) {
        return Some(m.clone());
    }
    if t.ctrl_a == Some((key, mods)) {
        return t.ctrl_a_modes.iter().find(|(mode, _)| mode == ctrl_a_mode).and_then(|(_, m)| m.clone());
    }
    if let Some((km, m)) = &t.copy {
        if *km == (key, mods) && selecting {
            return Some(m.clone());
        }
    }
    None
}

/// 스펙의 설정 기본값(`select`·`ctrl_a`) — GUI `base::Config` 의 기본이 이것과 같은지 시험이 대조한다.
pub fn spec_default(setting: &str) -> Option<String> {
    let doc: serde_json::Value = serde_json::from_str(TABLE_JSON).ok()?;
    doc["settings"][setting]["default"].as_str().map(str::to_owned)
}

/// 거절 때 서버가 패널에 쓸 종전 바이트(`fallback`) — base64(정본 `promptsel.client_key`).
pub fn fallback_b64(bytes: &[u8]) -> String {
    crate::command::b64_encode(bytes)
}

/// `psel` 의 관대한 해석 — `[행, 열0, 열1]`(정수 · 열0 < 열1)만 받고 나머지 줄은 버린다.
pub fn parse_psel(v: &serde_json::Value) -> Vec<(u16, u16, u16)> {
    let mut out = Vec::new();
    for item in v.as_array().into_iter().flatten().take(4096) {
        let Some(a) = item.as_array() else { continue };
        if a.len() != 3 {
            continue;
        }
        let n: Vec<Option<u16>> = a.iter().map(|x| x.as_u64().and_then(|n| u16::try_from(n).ok())).collect();
        if let [Some(r), Some(x0), Some(x1)] = n[..] {
            if x0 < x1 {
                out.push((r, x0, x1));
            }
        }
    }
    out
}

/// serde 의 `deserialize_with` — 어떤 모양이 와도 레이아웃 전체를 실패시키지 않는다.
pub fn de_psel<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<(u16, u16, u16)>, D::Error> {
    let v = serde_json::Value::deserialize(d)?;
    Ok(parse_psel(&v))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_spec_key_is_understood() {
        let raw: serde_json::Value = serde_json::from_str(TABLE_JSON).unwrap();
        let n = raw["keys"].as_array().unwrap().len();
        assert!(n >= 10, "표가 너무 작다({n})");
        assert_eq!(table().keys.len(), n, "스펙 키 중 이름을 못 옮긴 것이 있다: {:?}", table().keys);
        assert!(table().ctrl_a.is_some() && table().copy.is_some());
        assert_eq!(table().cap, CAP);
        let ek = raw["edit"]["keys"].as_array().unwrap().len();
        assert_eq!(table().edit_keys.len(), ek, "편집 키 중 이름을 못 옮긴 것이 있다");
        assert_eq!(table().edit_action, EDIT_ACTION);
        assert_eq!(raw["edit"]["undo_field"].as_str(), Some(UNDO_FIELD));
        assert_eq!(raw["edit"]["reply"].as_str(), Some(EDIT_REPLY));
        assert!(table().undo_key.is_some());
    }

    #[test]
    fn edit_ops_follow_the_spec() {
        assert_eq!(edit_op_for(Key::Backspace, Mods::NONE, true, false).as_deref(), Some("delete"));
        assert_eq!(edit_op_for(Key::Delete, Mods::NONE, true, false).as_deref(), Some("delete"));
        assert_eq!(edit_op_for(Key::Char('x'), Mods::CTRL, true, false).as_deref(), Some("cut"));
        assert_eq!(edit_op_for(Key::Char('x'), Mods::CTRL, false, false), None, "선택 없는 Ctrl+X 는 종전");
        assert_eq!(edit_op_for(Key::Char('x'), Mods::NONE, true, false).as_deref(), Some("replace"));
        assert_eq!(edit_op_for(Key::Char('한'), Mods::NONE, true, false).as_deref(), Some("replace"));
        assert_eq!(edit_op_for(Key::Enter, Mods::NONE, true, false), None);
        assert_eq!(edit_op_for(Key::Char('x'), Mods::NONE, false, false), None);
        assert_eq!(edit_op_for(Key::Char('z'), Mods::CTRL, false, true).as_deref(), Some("undo"));
        assert_eq!(edit_op_for(Key::Char('z'), Mods::CTRL, false, false), None);
    }

    #[test]
    fn the_names_bridge_to_the_keys_the_view_receives() {
        assert_eq!(key_of_name("shift+left"), Some((Key::ShiftLeft, Mods::NONE)));
        assert_eq!(key_of_name("ctrl+shift+right"), Some((Key::ShiftRight, Mods::CTRL)));
        assert_eq!(key_of_name("ctrl+shift+end"), Some((Key::ShiftEnd, Mods::CTRL)));
        assert_eq!(key_of_name("ctrl+a"), Some((Key::Char('a'), Mods::CTRL)));
    }

    #[test]
    fn motions_follow_the_spec_and_settings() {
        assert_eq!(motion_for(Key::ShiftUp, Mods::NONE, "smart", false).as_deref(), Some("up"));
        assert_eq!(motion_for(Key::ShiftLeft, Mods::CTRL, "smart", false).as_deref(), Some("word_left"));
        assert_eq!(motion_for(Key::ShiftHome, Mods::CTRL, "smart", false).as_deref(), Some("start"));
        let ca = (Key::Char('a'), Mods::CTRL);
        assert_eq!(motion_for(ca.0, ca.1, "line", false), None, "line = 종전 뜻");
        assert_eq!(motion_for(ca.0, ca.1, "smart", false).as_deref(), Some("ctrl_a"));
        assert_eq!(motion_for(ca.0, ca.1, "select-all", false).as_deref(), Some("select_all"));
        let cc = (Key::Char('c'), Mods::CTRL);
        assert_eq!(motion_for(cc.0, cc.1, "smart", false), None, "선택이 없으면 ^C");
        assert_eq!(motion_for(cc.0, cc.1, "smart", true).as_deref(), Some("copy"));
        assert_eq!(motion_for(Key::Left, Mods::NONE, "smart", true), None);
    }

    #[test]
    fn the_mouse_table_follows_the_spec() {
        assert_eq!(table().gestures, ["point", "drag", "word"]);
        assert_eq!(table().click, "point");
        assert!((0.2..=0.6).contains(&table().double_click_s));
        assert_eq!(gesture_for(1, (3, 4), true, None), "drag");
        assert_eq!(gesture_for(1, (3, 4), false, None), "point");
        assert_eq!(gesture_for(1, (3, 4), false, Some((1, (3, 4), 0.3))), "word");
        assert_eq!(gesture_for(1, (3, 4), false, Some((1, (3, 4), 0.9))), "point", "늦은 두 번째");
        assert_eq!(gesture_for(1, (3, 4), false, Some((1, (3, 5), 0.1))), "point", "다른 셀");
        assert_eq!(gesture_for(1, (3, 4), false, Some((2, (3, 4), 0.1))), "point", "다른 패널");
    }

    #[test]
    fn psel_is_parsed_defensively() {
        let v = serde_json::json!([[1, 2, 5], [1, 5, 2], ["x", 1, 2], [2, 0, 3, 4], [-1, 0, 1]]);
        assert_eq!(parse_psel(&v), vec![(1, 2, 5)]);
        assert_eq!(parse_psel(&serde_json::json!("nope")), vec![]);
    }
}
