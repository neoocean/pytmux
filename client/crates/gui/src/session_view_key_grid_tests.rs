//! 수식 키 격자 — **창 이벤트에서 패널 바이트까지**(pytmux-608).
//!
//! `proto/tests/key_bytes_conformance.rs` 는 `base::keys::encode` 가 정본 격자(`key_grid.json`)와
//! 같은지 잰다. 이 자는 그 앞 — 상류 `Keystroke` 가 `keydown_action` 을 지나 **원시 키로 가는지,
//! 아니면 GUI 가 가로채는지** — 를 잰다. 가로채는 칸은 갈림 대장에 이름과 사유로 선언한다.
//!
//! # 선언된 가로채기만 허용한다
//!
//! 전부 허용 갈림 ⓒ(OS 창 통합)다: 정본은 호스트 단말 안에 살아 그 조합을 **단말이** 처리한다
//! (붙여넣기 · 글자 크기 · 탭 · 전체 화면). GUI 에는 바깥 단말이 없어 우리가 받는다.
//! 그 칸들의 정본은 **갈림 대장**(`proto/tests/common/divergence.rs` · `CanonDiffers` · 축 `WindowChord`)이다
//! (pytmux-598·628). 여기는 대장을 그대로 읽어 격자와 맞댄다 — 대장에 없는 가로채기는 울고, 대장
//! 줄이 더는 안 가로채지면 그것도 실패다(낡은 예외).

use super::*;
use serde_json::Value;

#[path = "../../proto/tests/common/divergence.rs"]
mod divergence;

/// 대장의 창 조합키 줄 — (칸 이름, 왜).
fn intercepts() -> Vec<(&'static str, &'static str)> {
    let rows = divergence::canon_differs(divergence::Axis::WindowChord);
    assert!(!rows.is_empty(), "대장에 창 조합키 줄이 없다 — 대장을 못 읽었다");
    rows.into_iter().map(|row| (row.name, row.why)).collect()
}

fn grid() -> Vec<Value> {
    let v: Value = serde_json::from_str(include_str!("../../proto/tests/fixtures/key_grid.json"))
        .expect("key_grid.json 을 못 읽는다 — python3 scripts/gen_key_grid.py");
    v["rows"].as_array().expect("rows").clone()
}

/// 칸 → 상류가 줄 `Keystroke`(Shift 는 글자에 접혀 대문자로 온다) + 그 키가 낸 글자.
/// Ctrl·Alt 가 섞인 칸은 배열이 글자를 안 낸다고 본다(AltGr 갈래는 아래 따로 잰다).
fn keystroke(row: &Value) -> (warpui::keymap::Keystroke, String) {
    let key = row["key"].as_str().unwrap();
    let shift = row["shift"].as_bool().unwrap();
    let ctrl = row["ctrl"].as_bool().unwrap();
    let alt = row["alt"].as_bool().unwrap();
    let name = if shift && key.len() == 1 && key.chars().all(|c| c.is_ascii_alphabetic()) {
        key.to_ascii_uppercase()
    } else {
        key.to_owned()
    };
    let chars = if ctrl || alt || name.chars().count() != 1 { String::new() } else { name.clone() };
    (warpui::keymap::Keystroke { ctrl, alt, shift, cmd: false, meta: false, key: name }, chars)
}

#[test]
fn every_grid_chord_reaches_the_pane_with_the_canonical_bytes_or_is_a_declared_intercept() {
    let rows = grid();
    let mut wrong = Vec::new();
    let intercepts = intercepts();
    let mut stale: Vec<&str> = intercepts.iter().map(|i| i.0).collect();
    for row in &rows {
        if row["chrome"].as_bool() == Some(true) {
            continue; // 정본이 패널로 보내기 전에 먹는 키 — 모드 전이 자들이 잰다
        }
        let chord = row["chord"].as_str().unwrap();
        let (ks, chars) = keystroke(row);
        let action = SessionView::keydown_action(&ks, &chars);
        let declared = intercepts.iter().any(|i| i.0 == chord);
        match action {
            Some(ViewAction::RawKey(key, mods)) => {
                if declared {
                    continue; // 아래 stale 판정 — 안 가로챘다
                }
                let want: Vec<u8> = serde_json::from_value(row["bytes"].clone()).unwrap();
                let got = base::keys::encode(key, mods).unwrap_or_default();
                // 정본이 못 받는 칸(수식 F3 · ⓐ)은 proto 자의 CANON_CANNOT 이 쥔다.
                let f3 = row["key"] == "f3";
                if got != want && !f3 {
                    wrong.push(format!("{chord}: 정본 {want:?} · 우리 {got:?}"));
                }
            }
            _ if declared => stale.retain(|s| *s != chord),
            other => wrong.push(format!("{chord}: 대장(WindowChord)에 없는 가로채기 {other:?}")),
        }
    }
    assert!(wrong.is_empty(), "격자 칸이 정본과 갈린다:\n  {}", wrong.join("\n  "));
    assert!(stale.is_empty(), "대장의 창 조합키 줄이 더는 안 가로채진다 — 대장에서 지울 것: {stale:?}");
}

/// Cmd(맥)·Super 는 Alt 로 친다 — 정본은 호스트 단말에서 Cmd 를 받을 수 없다(ⓒ · DIVERGE(cmd-as-alt)).
/// 지금 동작을 못 박는다(사람 결정 2026-11-13): Cmd+← 는 Alt+← 와 같은 바이트다.
#[test]
fn cmd_is_sent_as_alt_a_declared_divergence() {
    let cmd_left = warpui::keymap::Keystroke {
        ctrl: false,
        alt: false,
        shift: false,
        cmd: true,
        meta: false,
        key: "left".to_owned(),
    };
    // 맥 밖의 판이다 — 맥의 Cmd+←/→ 는 `mac_cmd_chord` 의 줄 처음/끝 갈래로 먼저 간다(pytmux-859 · 그 갈래도
    // Claude 프롬프트가 아니면 이 바이트 그대로다 — `session_view_prompt_sel_tests` 가 잰다).
    let Some(ViewAction::RawKey(key, mods)) = SessionView::keydown_action_on(&cmd_left, "", false) else {
        panic!("Cmd+← 가 원시 키로 안 갔다");
    };
    assert_eq!(base::keys::encode(key, mods).as_deref(), Some(&b"\x1b[1;3D"[..]));
}

/// AltGr(Windows 의 Ctrl+Alt)가 **글자를 낸 칸**은 그 글자다(ⓒ · pytmux-34 #4) — 격자 칸
/// `alt+ctrl+…`(글자 없음)은 ESC+제어 코드로 가므로 두 갈래를 여기서 가른다.
#[test]
fn altgr_with_a_printed_char_sends_the_char_not_the_chord() {
    let ks = warpui::keymap::Keystroke {
        ctrl: true,
        alt: true,
        shift: false,
        cmd: false,
        meta: false,
        key: "q".to_owned(),
    };
    let Some(ViewAction::RawKey(key, mods)) = SessionView::keydown_action(&ks, "@") else {
        panic!("AltGr 글자가 원시 키로 안 갔다");
    };
    assert_eq!(base::keys::encode(key, mods).as_deref(), Some(&b"@"[..]));
    let Some(ViewAction::RawKey(key, mods)) = SessionView::keydown_action(&ks, "") else {
        panic!("Ctrl+Alt+Q 가 원시 키로 안 갔다");
    };
    assert_eq!(base::keys::encode(key, mods).as_deref(), Some(&b"\x1b\x11"[..]));
}

// ── kitty 키보드 규약 · 구별 플래그 1(pytmux-785) — 창 이벤트에서 패널 바이트까지 ───────────────
//
// 서버가 layout 패널 칸 `kbd` 로 «이 패널의 앱이 `CSI > 1 u` 를 켰다» 고 알리면, 평소 모드에서 패널로
// 가는 키는 `base::keys::encode_kbd` 를 지난다. 정본 바이트(격자 `kitty` 칸)와의 칸별 대조는
// `proto/tests/key_bytes_conformance.rs` 가 쥐고, 여기는 **뷰가 그 칸을 실제로 읽는지**를 잰다.

fn layout_kbd(kbd: Option<u8>) -> ServerMessage {
    let mut pane = serde_json::json!({"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true});
    if let Some(k) = kbd {
        pane["kbd"] = serde_json::json!(k);
    }
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1, "panes": [pane]
    }))
    .unwrap()
}

fn inputs(out: &[Outgoing]) -> Vec<Vec<u8>> {
    out.iter()
        .filter_map(|o| match o {
            Outgoing::Input(b) => Some(b.clone()),
            Outgoing::InputToPane { data, .. } => Some(data.clone()),
            _ => None,
        })
        .collect()
}

#[test]
fn shift_enter_reaches_a_kitty_pane_as_csi_u_and_a_legacy_pane_as_lf() {
    // ★ 관문 — 같은 키가 패널의 플래그에 따라 갈린다. 대조군(칸 없음)은 종전 LF 그대로다.
    let on = sent_after(vec![layout_kbd(Some(1))], &[(Key::ShiftEnter, Mods::NONE)]);
    assert_eq!(inputs(&on), vec![b"\x1b[13;2u".to_vec()]);
    let off = sent_after(vec![layout_kbd(None)], &[(Key::ShiftEnter, Mods::NONE)]);
    assert_eq!(inputs(&off), vec![b"\n".to_vec()]);
    let ctrl_i = sent_after(vec![layout_kbd(Some(1))], &[(Key::Char('i'), Mods::CTRL)]);
    assert_eq!(inputs(&ctrl_i), vec![b"\x1b[105;5u".to_vec()], "Ctrl+I 가 Tab 과 안 갈렸다");
    let enter = sent_after(vec![layout_kbd(Some(1))], &[(Key::Enter, Mods::NONE)]);
    assert_eq!(inputs(&enter), vec![b"\r".to_vec()], "수식 없는 Enter 는 레거시(스펙)");
}

#[test]
fn kitty_mode_does_not_change_what_the_chrome_keys_do() {
    // 모드 전이는 그대로다 — ESC 는 여전히 esc 모드로 들어가고 패널로 안 간다 · prefix 두 번은
    // 정본처럼 prefix 바이트(레거시)를 보낸다(정본 `send_input(self.prefix_bytes)`).
    let esc = sent_after(vec![layout_kbd(Some(1))], &[(Key::Escape, Mods::NONE)]);
    assert!(inputs(&esc).is_empty(), "ESC 가 패널로 샜다: {esc:?}");
    let prefix = sent_after(
        vec![layout_kbd(Some(1))],
        &[(Key::Char('b'), Mods::CTRL), (Key::Char('b'), Mods::CTRL)],
    );
    assert_eq!(inputs(&prefix), vec![vec![0x02]]);
}

#[test]
fn a_popup_uses_its_own_kitty_flag() {
    let with_popup = |popup_kbd: u8| -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 80, "rows": 10, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 10, "active": true, "kbd": 0}],
            "popup": {"id": 9, "x": 5, "y": 2, "w": 20, "h": 5, "kbd": popup_kbd}
        }))
        .unwrap()
    };
    let on = sent_after(vec![with_popup(1)], &[(Key::ShiftEnter, Mods::NONE)]);
    assert_eq!(
        on.iter()
            .filter_map(|o| match o {
                Outgoing::InputToPane { pane: 9, data } => Some(data.clone()),
                _ => None,
            })
            .collect::<Vec<_>>(),
        vec![b"\x1b[13;2u".to_vec()]
    );
    let off = sent_after(vec![with_popup(0)], &[(Key::ShiftEnter, Mods::NONE)]);
    assert_eq!(inputs(&off), vec![b"\n".to_vec()]);
}

/// 격자 전 칸 — 창 이벤트(`keydown_action`) → 뷰(`handle_key`) → 패널 바이트가 kitty 패널에서 정본의
/// `kitty` 칸과 같다. 가로채는 칸(대장)·정본이 못 받는 칸(수식 F3)·Shift 를 잃는 칸은 proto 자가 쥔다.
#[test]
fn every_grid_chord_reaches_a_kitty_pane_with_the_canonical_kitty_bytes() {
    const SHIFT_LOST: &[&str] = &[
        "shift+backspace", "ctrl+shift+backspace", "alt+shift+backspace",
        "ctrl+shift+space", "alt+shift+space", "ctrl+shift+한", "alt+shift+한",
    ];
    let intercepts = intercepts();
    let mut wrong = Vec::new();
    let mut measured = 0;
    for row in &grid() {
        let chord = row["chord"].as_str().unwrap();
        if row["chrome"].as_bool() == Some(true)
            || row["key"] == "f3"
            || SHIFT_LOST.contains(&chord)
            || intercepts.iter().any(|i| i.0 == chord)
        {
            continue;
        }
        let (ks, chars) = keystroke(row);
        let Some(ViewAction::RawKey(key, mods)) = SessionView::keydown_action(&ks, &chars) else {
            continue;
        };
        let want: Vec<u8> = serde_json::from_value(row["kitty"].clone()).unwrap();
        let got: Vec<u8> = inputs(&sent_after(vec![layout_kbd(Some(1))], &[(key, mods)])).concat();
        measured += 1;
        if got != want {
            wrong.push(format!(
                "{chord}: 정본 {:?} · 우리 {:?}",
                String::from_utf8_lossy(&want),
                String::from_utf8_lossy(&got)
            ));
        }
    }
    assert!(measured >= 150, "{measured}칸만 쟀다");
    assert!(wrong.is_empty(), "kitty 패널에 정본과 다른 바이트:\n  {}", wrong.join("\n  "));
}

// ── kitty 대체 키(4) · xterm modifyOtherKeys 2(pytmux-893) — 뷰가 layout `kbd`·`mok` 칸을 읽는가 ────────
//
// 정본 바이트와의 칸별 대조는 `proto/tests/key_bytes_conformance.rs`(격자 `kitty5`·`mok2` 칸)가 쥔다.
// 여기는 세 호출 자리(평소 패널 · 레거시에 없는 조합 · 팝업)가 **그 칸을 실제로 인코더에 넘기는지**를 잰다.

fn layout_kbd_mok(kbd: u8, mok: u8) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true,
                   "kbd": kbd, "mok": mok}]
    }))
    .unwrap()
}

#[test]
fn a_mok2_pane_gets_csi_27_and_a_kbd5_pane_gets_the_shifted_alternate() {
    let ctrl_p = |kbd, mok| sent_after(vec![layout_kbd_mok(kbd, mok)], &[(Key::Char('p'), Mods::CTRL)]);
    assert_eq!(inputs(&ctrl_p(0, 2)), vec![b"\x1b[27;5;112~".to_vec()]);
    assert_eq!(inputs(&ctrl_p(0, 0)), vec![b"\x10".to_vec()], "대조군 — 칸 없음은 종전 바이트");
    assert_eq!(inputs(&ctrl_p(1, 2)), vec![b"\x1b[112;5u".to_vec()], "kitty 가 켜져 있으면 mok 는 안 본다");
    let ctrl_shift_a = sent_after(vec![layout_kbd_mok(5, 0)], &[(Key::Char('A'), Mods::CTRL)]);
    assert_eq!(inputs(&ctrl_shift_a), vec![b"\x1b[97:65;6u".to_vec()]);
    // 레거시에 바이트가 없는 조합(`Ignored` 팔)도 mok2 패널에선 `CSI 27` 로 간다 — 종전에는 kbd 1 만 봤다.
    let ctrl_dot = |mok| sent_after(vec![layout_kbd_mok(0, mok)], &[(Key::Char('.'), Mods::CTRL)]);
    assert_eq!(inputs(&ctrl_dot(2)), vec![b"\x1b[27;5;46~".to_vec()]);
    assert!(inputs(&ctrl_dot(0)).is_empty(), "대조군 — 레거시 패널은 종전처럼 안 보낸다");
}

#[test]
fn a_popup_uses_its_own_modify_other_keys_level() {
    let with_popup = |popup_mok: u8| -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 80, "rows": 10, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 10, "active": true, "mok": 2}],
            "popup": {"id": 9, "x": 5, "y": 2, "w": 20, "h": 5, "mok": popup_mok}
        }))
        .unwrap()
    };
    let to_popup = |out: &[Outgoing]| -> Vec<Vec<u8>> {
        out.iter()
            .filter_map(|o| match o {
                Outgoing::InputToPane { pane: 9, data } => Some(data.clone()),
                _ => None,
            })
            .collect()
    };
    let on = sent_after(vec![with_popup(2)], &[(Key::Char('p'), Mods::CTRL)]);
    assert_eq!(to_popup(&on), vec![b"\x1b[27;5;112~".to_vec()]);
    let off = sent_after(vec![with_popup(0)], &[(Key::Char('p'), Mods::CTRL)]);
    assert_eq!(to_popup(&off), vec![b"\x10".to_vec()], "패널의 mok 가 팝업으로 새면 안 된다");
}
