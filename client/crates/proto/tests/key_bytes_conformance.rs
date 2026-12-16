//! 패널로 나가는 **키 바이트**가 정본과 같은가(§10-21ⓩ2).
//!
//! # 왜 이 축이 없었나
//!
//! 패리티 래칫은 **표면**(명령·설정·화면)을 센다. 그런데 두 클라가 갈릴 수 있는 축이
//! 하나 더 있다 — **패널 안 프로그램에게 보내는 바이트**다. 그 축을 아무도 안 재는 동안
//! 수정자 붙은 커서 키가 통째로 갈려 있었고(우리는 수정자를 버리고 있었다), 제보
//! *"`Ctrl`+`End` 로 맨 아래로 못 간다"* 로 드러났다.
//!
//! 픽스처는 정본에서 뽑는다: `python3 scripts/gen_key_bytes.py`
//! (출처 = `pytmuxlib/clientutil.py` 의 `SPECIAL`).
//!
//! # 이름을 우리 표현으로 옮기는 다리
//!
//! 정본은 `"shift+home"` 처럼 **이름 하나**로 적고, 우리는 `(Key, Mods)` 둘로 쓴다.
//! 그 다리가 아래 `bridge` 다 — 다리 자체가 틀리면 이 오라클이 공허해지므로,
//! **정본의 모든 이름이 다리에 있는지**를 따로 단언한다.

use std::collections::BTreeMap;

use base::keys::{Key, Mods, encode};

fn fixture() -> BTreeMap<String, Vec<u8>> {
    let raw = include_str!("fixtures/key_bytes.json");
    serde_json::from_str(raw).expect("key_bytes.json 을 못 읽는다")
}

/// 정본 이름 → 우리 `(Key, Mods)`. 모르는 이름이면 `None`.
fn bridge(name: &str) -> Option<(Key, Mods)> {
    const CTRL: Mods = Mods { ctrl: true, alt: false };
    const NONE: Mods = Mods::NONE;
    Some(match name {
        "space" => (Key::Char(' '), NONE),
        "enter" => (Key::Enter, NONE),
        "tab" => (Key::Tab, NONE),
        "backspace" => (Key::Backspace, NONE),
        "delete" => (Key::Delete, NONE),
        "escape" => (Key::Escape, NONE),
        "insert" => (Key::Insert, NONE),
        "up" => (Key::Up, NONE),
        "down" => (Key::Down, NONE),
        "left" => (Key::Left, NONE),
        "right" => (Key::Right, NONE),
        "home" => (Key::Home, NONE),
        "end" => (Key::End, NONE),
        "pageup" => (Key::PageUp, NONE),
        "pagedown" => (Key::PageDown, NONE),
        "shift+tab" => (Key::BackTab, NONE),
        "shift+enter" => (Key::ShiftEnter, NONE),
        "shift+escape" => (Key::ShiftEscape, NONE),
        "shift+up" => (Key::ShiftUp, NONE),
        "shift+down" => (Key::ShiftDown, NONE),
        "shift+left" => (Key::ShiftLeft, NONE),
        "shift+right" => (Key::ShiftRight, NONE),
        "shift+home" => (Key::ShiftHome, NONE),
        "shift+end" => (Key::ShiftEnd, NONE),
        // ★ Ctrl 은 우리 쪽에서 **수정자**다(정본은 이름에 접어 넣는다).
        "ctrl+home" => (Key::Home, CTRL),
        "ctrl+end" => (Key::End, CTRL),
        _ => {
            let rest = name.strip_prefix('f')?;
            let n: u8 = rest.parse().ok()?;
            (Key::Function(n), NONE)
        }
    })
}

#[test]
fn every_canonical_key_sends_the_same_bytes() {
    let fx = fixture();
    assert!(fx.len() >= 30, "픽스처가 너무 작다 — 생성기가 헛돌았다({})", fx.len());
    let mut wrong = Vec::new();
    for (name, want) in &fx {
        let Some((key, mods)) = bridge(name) else {
            panic!(
                "정본 이름 '{name}' 이 다리에 없다 — 새 키가 생겼으면 다리에 더할 것\n\
                 (다리를 안 늘리면 그 키는 이 오라클을 **한 번도 안 받는다**)"
            );
        };
        let got = encode(key, mods).unwrap_or_default();
        if &got != want {
            wrong.push(format!("{name}: 정본 {want:?} · 우리 {got:?}"));
        }
    }
    assert!(
        wrong.is_empty(),
        "패널로 나가는 바이트가 정본과 다르다:\n  {}\n\
         두 클라가 같은 키에 다른 바이트를 보내면 패널 안 앱이 다르게 움직인다.",
        wrong.join("\n  ")
    );
}

#[test]
fn the_modifier_cursor_keys_are_actually_in_the_fixture() {
    // ★ 공허 방지 — 이 여덟이 곧 제보의 자리다. 픽스처에서 빠지면 위 단언이 그 부류를
    //   **한 번도 안 재고** 통과한다.
    let fx = fixture();
    for name in [
        "shift+home", "shift+end", "shift+left", "shift+right",
        "shift+up", "shift+down", "ctrl+home", "ctrl+end",
    ] {
        assert!(fx.contains_key(name), "{name} 이 정본 표에 없다");
    }
}

#[test]
fn a_modified_cursor_key_is_not_the_bare_one() {
    // 종전 우리 코드가 그랬다 — 수정자를 버리고 **맨 키와 같은 바이트**를 보냈다.
    // 그러면 패널 안 앱은 `Ctrl`+`End` 를 그냥 `End` 로 받는다(제보 그대로).
    let bare_end = encode(Key::End, Mods::NONE).unwrap();
    let ctrl_end = encode(Key::End, Mods { ctrl: true, alt: false }).unwrap();
    assert_ne!(bare_end, ctrl_end, "Ctrl+End 가 End 와 같은 바이트다");
    let bare_home = encode(Key::Home, Mods::NONE).unwrap();
    let shift_home = encode(Key::ShiftHome, Mods::NONE).unwrap();
    assert_ne!(bare_home, shift_home, "Shift+Home 이 Home 과 같은 바이트다");
}

// ── 수식 키 격자(pytmux-608) ─────────────────────────────────────────────────────────
//
// `scripts/gen_key_grid.py` 가 수식 × 키 격자의 칸마다 «호스트 단말 바이트 → Textual XTermParser →
// 정본 `key_to_bytes`» 로 정본이 패널에 보내는 바이트를 뽑았다. 같은 조합의 `encode` 가 그것과 같아야 한다.

/// 정본이 그 조합을 **받을 수 없어** GUI 만 xterm 바이트를 보내는 칸(허용 갈림 ⓐ — 단말이 못 준다).
/// (칸 이름 술어, 왜). 걸린 칸이 더는 안 갈리면 그것도 실패다(낡은 예외).
const CANON_CANNOT: &[(&str, &str)] = &[(
    "f3+mods",
    "Textual 이 `CSI 1;N R`(수식 F3)를 **커서 위치 보고(CPR)**로 읽어 삼킨다 — 정본은 수식 F3 를 못 받는다. \
     GUI 는 정본이 받을 수 있었다면 보냈을 xterm 바이트를 보낸다",
)];

fn grid() -> Vec<serde_json::Value> {
    let v: serde_json::Value = serde_json::from_str(include_str!("fixtures/key_grid.json"))
        .expect("key_grid.json 을 못 읽는다 — python3 scripts/gen_key_grid.py");
    v["rows"].as_array().expect("rows").clone()
}

fn canon_cannot(row: &serde_json::Value) -> Option<&'static str> {
    let modded = ["shift", "ctrl", "alt"].iter().any(|m| row[*m].as_bool() == Some(true));
    (row["key"] == "f3" && modded).then_some(CANON_CANNOT[0].0)
}

/// 칸 → GUI 가 그 키에서 받는 (Key, Mods) — `gui::key_from_keystroke` 와 같은 길(`from_name`).
fn grid_key(row: &serde_json::Value) -> (Key, Mods) {
    let key = row["key"].as_str().unwrap();
    let shift = row["shift"].as_bool().unwrap();
    // 상류는 Shift 를 글자에 접어 준다(대문자) — 글자 아닌 키만 shift 칸을 본다.
    let name = if shift && key.chars().all(|c| c.is_ascii_alphabetic()) && key.len() == 1 {
        key.to_ascii_uppercase()
    } else {
        key.to_owned()
    };
    let k = base::keys::from_name(&name, shift, name.chars().next()).expect("이름을 모른다");
    (k, Mods { ctrl: row["ctrl"].as_bool().unwrap(), alt: row["alt"].as_bool().unwrap() })
}

#[test]
fn every_grid_chord_sends_the_canonical_bytes() {
    let rows = grid();
    let mut wrong = Vec::new();
    let mut stale: Vec<&str> = CANON_CANNOT.iter().map(|c| c.0).collect();
    for row in &rows {
        if row["chrome"].as_bool() == Some(true) {
            continue; // 정본이 패널로 보내기 전에 먹는 키 — 바이트를 안 잰다
        }
        let chord = row["chord"].as_str().unwrap();
        let want: Vec<u8> = serde_json::from_value(row["bytes"].clone()).unwrap();
        let (key, mods) = grid_key(row);
        let got = encode(key, mods).unwrap_or_default();
        match (got == want, canon_cannot(row)) {
            (true, _) => {}
            (false, Some(tag)) => stale.retain(|s| *s != tag),
            (false, None) => wrong.push(format!("{chord}: 정본 {want:?} · 우리 {got:?}")),
        }
    }
    assert!(
        wrong.is_empty(),
        "수식 키가 정본과 다른 바이트를 보낸다({}칸 중 {}):\n  {}",
        rows.len(),
        wrong.len(),
        wrong.join("\n  ")
    );
    assert!(stale.is_empty(), "CANON_CANNOT 줄이 더는 안 갈린다 — 지울 것: {stale:?}");
}

/// 공허 방지 — 격자가 수식 부류마다 실제로 무언가를 보내는 칸을 갖는다.
#[test]
fn the_key_grid_covers_every_modifier_class() {
    let rows = grid();
    assert!(rows.len() >= 200, "격자가 {}칸뿐이다", rows.len());
    for chord in [
        "ctrl+up", "alt+up", "ctrl+shift+up", "alt+ctrl+left", "shift+f5", "ctrl+f12", "alt+f1",
        "shift+pageup", "ctrl+delete", "shift+insert", "alt+backspace", "ctrl+backspace", "alt+enter",
        "ctrl+enter", "alt+a", "alt+shift+a", "alt+한", "ctrl+/", "alt+.", "alt+ctrl+a", "alt+b",
    ] {
        let row = rows.iter().find(|r| r["chord"] == chord).unwrap_or_else(|| panic!("{chord} 칸이 없다"));
        assert!(
            !row["bytes"].as_array().unwrap().is_empty(),
            "{chord}: 정본이 아무것도 안 보낸다 — 공식이 빠졌다"
        );
    }
    let lost = rows.iter().filter(|r| r["legacy_lost"].as_bool() == Some(true)).count();
    assert!(lost >= 20, "레거시 단말이 못 주는 칸(ⓐ)이 {lost}개뿐이다 — csiu 길이 빠졌다");
}

// ── kitty 키보드 규약 · 구별 플래그 1(pytmux-785) ─────────────────────────────────────────
//
// 같은 격자의 `kitty` 칸 = 패널이 `CSI > 1 u` 를 켰을 때(layout 칸 `kbd`) 정본 `key_to_bytes(ev, 1)` 이
// 보내는 바이트. GUI 의 `encode_kbd(.., 1)` 이 그것과 같아야 하고, `encode_kbd(.., 0)` 은 `encode` 와
// **바이트 동일**이어야 한다(키 표 전수 회귀 0 — 플래그를 안 켠 패널은 한 바이트도 안 바뀐다).

/// GUI 의 [`Mods`] 에 Shift 가 없어(대문자·`Shift*` 키로 접는다) **Shift 비트를 잃는** 칸.
/// 정본은 호스트가 준 Shift 를 싣는다. (칸 이름, 왜). 걸린 칸이 더는 안 갈리면 그것도 실패다.
const KITTY_SHIFT_LOST: &[(&str, &str)] = &[
    ("shift+backspace", "Key::Backspace 에 Shift 변형이 없다"),
    ("ctrl+shift+backspace", "Key::Backspace 에 Shift 변형이 없다"),
    ("alt+shift+backspace", "Key::Backspace 에 Shift 변형이 없다"),
    ("ctrl+shift+space", "Key::Char(' ') 는 Shift 를 못 싣는다(대문자가 없다)"),
    ("alt+shift+space", "Key::Char(' ') 는 Shift 를 못 싣는다(대문자가 없다)"),
    ("ctrl+shift+한", "대소문자가 없는 글자는 Shift 를 못 싣는다"),
    ("alt+shift+한", "대소문자가 없는 글자는 Shift 를 못 싣는다"),
];

#[test]
fn kitty_flag_off_is_byte_identical_to_legacy_everywhere() {
    // 대조군: 격자 전 칸 + 정본 이름 표 전부에서 kbd=0 은 종전 `encode` 와 같다.
    for row in &grid() {
        let (key, mods) = grid_key(row);
        assert_eq!(base::keys::encode_kbd(key, mods, 0), encode(key, mods), "{}", row["chord"]);
    }
    for name in fixture().keys() {
        let (key, mods) = bridge(name).unwrap();
        assert_eq!(base::keys::encode_kbd(key, mods, 0), encode(key, mods), "{name}");
    }
}

#[test]
fn every_grid_chord_sends_the_canonical_kitty_bytes() {
    let rows = grid();
    let mut wrong = Vec::new();
    let mut stale: Vec<&str> = KITTY_SHIFT_LOST.iter().map(|c| c.0).collect();
    let mut measured = 0;
    for row in &rows {
        if row["chrome"].as_bool() == Some(true) || canon_cannot(row).is_some() {
            continue;
        }
        let chord = row["chord"].as_str().unwrap();
        let want: Vec<u8> = serde_json::from_value(row["kitty"].clone())
            .unwrap_or_else(|_| panic!("{chord}: kitty 칸이 없다 — python3 scripts/gen_key_grid.py"));
        let (key, mods) = grid_key(row);
        let got = base::keys::encode_kbd(key, mods, 1).unwrap_or_default();
        measured += 1;
        let lost = KITTY_SHIFT_LOST.iter().any(|c| c.0 == chord);
        match (got == want, lost) {
            (true, _) => {}
            (false, true) => stale.retain(|s| *s != chord),
            (false, false) => wrong.push(format!(
                "{chord}: 정본 {:?} · 우리 {:?}",
                String::from_utf8_lossy(&want),
                String::from_utf8_lossy(&got)
            )),
        }
    }
    assert!(measured >= 200, "kitty 칸을 {measured}개만 쟀다");
    assert!(
        wrong.is_empty(),
        "kitty 구별 모드에서 정본과 다른 바이트({}칸):\n  {}",
        wrong.len(),
        wrong.join("\n  ")
    );
    assert!(stale.is_empty(), "KITTY_SHIFT_LOST 줄이 더는 안 갈린다 — 지울 것: {stale:?}");
}

// ── pytmux-893 · kitty 대체 키(5 = 1|4) · xterm modifyOtherKeys 2 ─────────────────────────────
//
// 같은 격자의 `kitty5` 칸 = 패널이 `CSI > 5 u`(Claude Code 가 실제로 청한다)를 켰을 때, `mok2` 칸 = kitty
// 플래그 0 에 `CSI > 4 ; 2 m` 일 때 정본 `key_to_bytes` 가 보내는 바이트. GUI `encode_input` 이 같아야 한다.
// 갈림은 GUI [`Mods`] 에 Shift 가 없어 생기는 칸뿐이어야 한다(아래 표 — 걸린 칸이 더는 안 갈리면 실패).

/// modifyOtherKeys 2 에서 GUI 가 **Shift 를 잃는** 칸(`KITTY_SHIFT_LOST` 와 같은 부류).
const MOK_SHIFT_LOST: &[(&str, &str)] = &[
    ("shift+backspace", "Key::Backspace 에 Shift 변형이 없다"),
    ("ctrl+shift+backspace", "Key::Backspace 에 Shift 변형이 없다"),
    ("alt+shift+backspace", "Key::Backspace 에 Shift 변형이 없다"),
    ("shift+space", "Key::Char(' ') 는 Shift 를 못 싣는다(대문자가 없다)"),
    ("ctrl+shift+space", "Key::Char(' ') 는 Shift 를 못 싣는다(대문자가 없다)"),
    ("alt+shift+space", "Key::Char(' ') 는 Shift 를 못 싣는다(대문자가 없다)"),
    ("ctrl+shift+한", "대소문자가 없는 글자는 Shift 를 못 싣는다"),
    ("alt+shift+한", "대소문자가 없는 글자는 Shift 를 못 싣는다"),
];

fn grid_column_matches(column: &str, kbd: u8, mok: u8, lost: &[(&str, &str)]) {
    let rows = grid();
    let mut wrong = Vec::new();
    let mut stale: Vec<&str> = lost.iter().map(|c| c.0).collect();
    let (mut measured, mut differs_from_legacy) = (0, 0);
    for row in &rows {
        if row["chrome"].as_bool() == Some(true) || canon_cannot(row).is_some() {
            continue;
        }
        let chord = row["chord"].as_str().unwrap();
        let want: Vec<u8> = serde_json::from_value(row[column].clone())
            .unwrap_or_else(|_| panic!("{chord}: {column} 칸이 없다 — python3 scripts/gen_key_grid.py"));
        let base_col = if kbd != 0 { "kitty" } else { "bytes" };
        let base: Vec<u8> = serde_json::from_value(row[base_col].clone()).unwrap();
        differs_from_legacy += usize::from(want != base);
        let (key, mods) = grid_key(row);
        let got = base::keys::encode_input(key, mods, kbd, mok).unwrap_or_default();
        measured += 1;
        match (got == want, lost.iter().any(|c| c.0 == chord)) {
            (true, _) => {}
            (false, true) => stale.retain(|s| *s != chord),
            (false, false) => wrong.push(format!(
                "{chord}: 정본 {:?} · 우리 {:?}",
                String::from_utf8_lossy(&want),
                String::from_utf8_lossy(&got)
            )),
        }
    }
    assert!(measured >= 200, "{column} 칸을 {measured}개만 쟀다");
    // 공허 방지 — 그 모드가 실제로 바이트를 바꾸는 칸이 있다(생성기가 kbd/mok 를 안 넘기면 0 이다).
    assert!(differs_from_legacy >= 8, "{column}: 종전과 다른 칸이 {differs_from_legacy}개뿐이다");
    assert!(
        wrong.is_empty(),
        "{column} 에서 정본과 다른 바이트({}칸):\n  {}",
        wrong.len(),
        wrong.join("\n  ")
    );
    assert!(stale.is_empty(), "{column}: 갈림 표의 줄이 더는 안 갈린다 — 지울 것: {stale:?}");
}

#[test]
fn every_grid_chord_sends_the_canonical_kitty_alternate_bytes() {
    grid_column_matches("kitty5", base::keys::KBD_DISAMBIGUATE | base::keys::KBD_ALTERNATE, 0, KITTY_SHIFT_LOST);
}

#[test]
fn every_grid_chord_sends_the_canonical_modify_other_keys_bytes() {
    grid_column_matches("mok2", 0, base::keys::MOK_LEVEL_2, MOK_SHIFT_LOST);
}

/// 관문의 칸 — Shift+Enter 가 Enter 와 갈린다(구별 모드에서만) · Ctrl+I 가 Tab 과 갈린다.
#[test]
fn shift_enter_and_ctrl_i_are_disambiguated_only_when_the_pane_asks() {
    use base::keys::encode_kbd;
    assert_eq!(encode_kbd(Key::ShiftEnter, Mods::NONE, 1).as_deref(), Some(&b"\x1b[13;2u"[..]));
    assert_eq!(encode_kbd(Key::Enter, Mods::NONE, 1).as_deref(), Some(&b"\r"[..]));
    assert_eq!(encode_kbd(Key::ShiftEnter, Mods::NONE, 0).as_deref(), Some(&b"\n"[..]));
    assert_eq!(encode_kbd(Key::Char('i'), Mods::CTRL, 1).as_deref(), Some(&b"\x1b[105;5u"[..]));
    assert_eq!(encode_kbd(Key::Tab, Mods::NONE, 1).as_deref(), Some(&b"\t"[..]));
    assert_eq!(encode_kbd(Key::ShiftEscape, Mods::NONE, 1).as_deref(), Some(&b"\x1b[27u"[..]));
    // Associated text without report-all has no effect.
    assert_eq!(encode_kbd(Key::ShiftEnter, Mods::NONE, 0b10100).as_deref(), Some(&b"\n"[..]));
}

/// 제보의 칸 — Ctrl+/ 는 두 쪽 다 0x1f(종전 GUI 는 버렸다).
#[test]
fn ctrl_slash_sends_0x1f_on_both_sides() {
    let rows = grid();
    let row = rows.iter().find(|r| r["chord"] == "ctrl+/").unwrap();
    assert_eq!(row["bytes"], serde_json::json!([0x1f]));
    assert_eq!(encode(Key::Char('/'), Mods::CTRL), Some(vec![0x1f]));
}

// ── Claude 프롬프트 편집 키 번역(pytmux-851) ─────────────────────────────────────────────
//
// 격자의 `claude_edit` 칸 = (패널 종류 × 프롬프트 상태 × kitty 플래그 × 설정 × 키) 마다 정본 `on_key` 의
// 두 줄(`clientfeatures.claude_edit_key` → `key_to_bytes`)이 패널로 보낸 바이트. GUI 는 같은 화면을
// `claude_edit::prompt_ready` 로 판정하고 `translate` 한 키를 `encode_kbd` 에 태운다 — 뷰의 그 자리
// (`SessionView::claude_edit_key`)와 같은 세 단계다. 뷰 배선 자체는 gui 시험이 잰다.

fn claude_edit() -> serde_json::Value {
    let v: serde_json::Value = serde_json::from_str(include_str!("fixtures/key_grid.json")).unwrap();
    v["claude_edit"].clone()
}

#[test]
fn claude_edit_keys_send_the_canonical_bytes_in_every_pane_state() {
    let ce = claude_edit();
    let scenarios: std::collections::HashMap<String, serde_json::Value> = ce["scenarios"]
        .as_array()
        .expect("claude_edit.scenarios 가 없다 — python3 scripts/gen_key_grid.py")
        .iter()
        .map(|s| (s["name"].as_str().unwrap().to_owned(), s.clone()))
        .collect();
    let rows = ce["rows"].as_array().unwrap();
    let (mut wrong, mut translated, mut control, mut caret_h) = (Vec::new(), 0, 0, 0);
    for row in rows {
        let sc = &scenarios[row["scenario"].as_str().unwrap()];
        let lines: Vec<String> =
            sc["lines"].as_array().unwrap().iter().map(|l| l.as_str().unwrap().to_owned()).collect();
        let cursor_y = sc["cursor_y"].as_u64().map(|y| y as usize);
        let ready = proto::claude_edit::prompt_ready(!sc["claude"].is_null(), &lines, &[], cursor_y);
        assert_eq!(
            ready,
            sc["prompt"].as_bool().unwrap(),
            "{}: 프롬프트 상태 판정이 정본과 다르다",
            sc["name"]
        );
        let (key, mods) = grid_key(row);
        let kbd = row["kbd"].as_u64().unwrap() as u8;
        let edit_on = row["edit"].as_bool().unwrap();
        let undo = row["undo"].as_str().unwrap();
        let to = if ready { proto::claude_edit::translate(key, mods, edit_on, undo) } else { None };
        let (k2, m2) = to.unwrap_or((key, mods));
        let got = base::keys::encode_kbd(k2, m2, kbd).unwrap_or_default();
        let want: Vec<u8> = serde_json::from_value(row["bytes"].clone()).unwrap();
        if row["to"].is_null() {
            control += 1;
            // 대조군 — 번역이 없으면 정본도 «종전 바이트» 를 보냈다(생성기가 둘 다 적는다).
            assert_eq!(row["bytes"], row["before"], "정본 대조군이 종전과 다르다: {row}");
        } else {
            translated += 1;
        }
        // ⓐ 단말이 못 주는 키 — 레거시 호스트의 ^H(0x08)는 정본에 `backspace`+`\x08` 로 와 수식이 없다.
        //   그래서 kitty 패널에도 정본은 0x08 을 보내고, Ctrl+H 를 아는 GUI 는 `CSI 104;5 u` 를 보낸다.
        //   번역이 **안 걸린** 칸에서만 갈린다(번역되면 두 쪽 다 목적지 키의 바이트다). 이 갈림은 번역
        //   이전부터 있던 것이다 — 걸린 칸이 더는 안 갈리면 낡은 예외로 운다.
        let legacy_h = row["event"] == serde_json::json!(["backspace", "\u{8}"]) && kbd == 1 && to.is_none();
        if legacy_h {
            caret_h += 1;
            assert_ne!(got, want, "레거시 ^H 예외가 낡았다 — 더는 안 갈린다: {row}");
            continue;
        }
        if got != want || to.is_some() == row["to"].is_null() {
            wrong.push(format!(
                "{} {} kbd={kbd} edit={edit_on} undo={undo}: 정본 {:?}({}) · 우리 {:?}({:?})",
                row["scenario"],
                row["event"],
                String::from_utf8_lossy(&want),
                row["to"],
                String::from_utf8_lossy(&got),
                to
            ));
        }
    }
    assert!(
        wrong.is_empty(),
        "Claude 편집 키 바이트가 정본과 다르다({}칸):\n  {}",
        wrong.len(),
        wrong.join("\n  ")
    );
    // 공허 방지 — 양성 칸과 대조군 칸이 둘 다 실제로 있다.
    assert!(translated >= 60 && control >= 400, "번역 {translated}칸 · 대조군 {control}칸뿐이다");
    // 예외는 (장면 × 설정) 하나당 많아야 한 칸(^H · kitty · 번역 안 걸림)이다.
    let cap = scenarios.len() * 3;
    assert!(caret_h <= cap, "레거시 ^H 예외가 {caret_h}칸(상한 {cap}) — 번역 안 걸린 kitty 칸만이어야 한다");
}


#[test]
fn keyboard_extensions_match_the_tui_grid() {
    use base::keys::{encode_input_event, KeyEvent};
    let mut wrong = Vec::new();
    for row in grid() {
        if row["chrome"] == true || canon_cannot(&row).is_some() {
            continue;
        }
        let (key, mods) = grid_key(&row);
        let shift = row["shift"] == true;
        let event = KeyEvent {
            modifiers: Some(u8::from(shift) | (u8::from(mods.alt) << 1) | (u8::from(mods.ctrl) << 2)),
            ..KeyEvent::default()
        };
        for (column, flags, mok) in [
            ("kitty2", 2, 0), ("kitty8", 8, 0), ("kitty24", 24, 0), ("kitty31", 31, 0),
            ("mok1", 0, 1),
        ] {
            let want: Vec<u8> = serde_json::from_value(row[column].clone()).unwrap();
            let got = encode_input_event(key, mods, flags, mok, event).unwrap_or_default();
            if got != want {
                wrong.push(format!("{} {column}: {want:?} != {got:?}", row["chord"]));
            }
        }
    }
    assert!(wrong.is_empty(), "{}", wrong.join("\n"));
}

#[test]
fn event_types_and_modifier_keys_are_native_only() {
    use base::keys::{encode_input_event, encode_kitty_modifier, KeyEvent, KeyEventKind};
    let fixture: serde_json::Value = serde_json::from_str(include_str!("fixtures/key_grid.json")).unwrap();
    let cases = fixture["event_cases"].as_array().unwrap();
    assert_eq!(cases.len(), 6);
    for row in cases {
        assert_eq!(row["tui"], "단말이 못 주는 키");
        let (kind, want): (KeyEventKind, &[u8]) = match (row["chord"].as_str(), row["event"].as_str()) {
            (Some("a"), Some("repeat")) => (KeyEventKind::Repeat, b"\x1b[97;1:2;97u"),
            (Some("a"), Some("release")) => (KeyEventKind::Release, b"\x1b[97;1:3u"),
            (Some("left_shift"), Some("press")) => (KeyEventKind::Press, b"\x1b[57441;2u"),
            (Some("left_shift"), Some("release")) => (KeyEventKind::Release, b"\x1b[57441;1:3u"),
            (Some("keypad_enter"), Some("press")) => (KeyEventKind::Press, b"\x1b[57414u"),
            (Some("keypad_enter"), Some("release")) => (KeyEventKind::Release, b"\x1b[57414;1:3u"),
            _ => panic!("{row}"),
        };
        let got = if row["chord"] == "left_shift" {
            encode_kitty_modifier(57441, u8::from(kind == KeyEventKind::Press), kind, 26)
        } else {
            let keypad = row["chord"] == "keypad_enter";
            let key = if keypad { Key::Enter } else { Key::Char('a') };
            encode_input_event(key, Mods::NONE, 26, 0, KeyEvent { kind, keypad, ..KeyEvent::default() })
        };
        assert_eq!(got.as_deref(), Some(want), "{row}");
    }
}

#[test]
fn event_reporting_without_all_keys_keeps_text_and_reset_keys() {
    use base::keys::{encode_input_event, KeyEvent, KeyEventKind};
    let repeat = KeyEvent { kind: KeyEventKind::Repeat, ..KeyEvent::default() };
    let release = KeyEvent { kind: KeyEventKind::Release, ..KeyEvent::default() };
    let event = |key, flags, event| encode_input_event(key, Mods::NONE, flags, 0, event);
    assert_eq!(event(Key::Up, 2, repeat).as_deref(), Some(&b"\x1b[1;1:2A"[..]));
    assert_eq!(event(Key::Up, 2, release).as_deref(), Some(&b"\x1b[1;1:3A"[..]));
    assert_eq!(event(Key::Char('a'), 2, repeat).as_deref(), Some(&b"a"[..]));
    for key in [Key::Enter, Key::Tab, Key::Backspace] {
        assert_eq!(event(key, 2, repeat), encode(key, Mods::NONE));
        assert_eq!(event(key, 2, release), None);
    }
    let keypad = KeyEvent { keypad: true, ..KeyEvent::default() };
    assert_eq!(event(Key::Enter, 8, keypad).as_deref(), Some(&b"\x1b[57414u"[..]));
    assert_eq!(event(Key::Char('2'), 24, keypad).as_deref(), Some(&b"\x1b[57401;;50u"[..]));
    assert_eq!(event(Key::Enter, 1, keypad).as_deref(), Some(&b"\r"[..]));
    assert_eq!(event(Key::Up, 8, release), None);
    assert_eq!(event(Key::Up, 0, release), None);
}
