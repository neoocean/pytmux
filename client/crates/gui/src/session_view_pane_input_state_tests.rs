//! 상호작용 계약 «패널 입력 상태» 축 — **GUI 의 절반**(pytmux-858).
//!
//! 정본 절반은 답지(`proto/tests/fixtures/pane_input_state.json`)다: `scripts/gen_pane_input_state.py`
//! 가 정본 앱 객체를 만들어 `on_key` 를 **실제로** 불러 «상태 × 키 → 무엇이 나갔나» 를 적었다. 이 자는
//! 같은 화면·같은 `psel`·같은 서버 광고를 세션 뷰에 먹이고 같은 키를 **창 이벤트 길 그대로**
//! (`keydown_action` → `handle_action` 과 같은 갈래) 눌러, 나간 것이 답지와 한 낱말씩 같은지 잰다.
//!
//! - 「선택 해제 + 평소 길」 = `clear` 가 **먼저** 나가고 그 키의 평소 결과가 뒤따른다.
//! - 「선택 연산」 = `sel:<걸음>` 하나(패널로는 아무것도 안 간다).
//! - 「못 쟀다」는 없다 — 답지의 줄은 전부 이 자가 누른다(줄 수·상태×키 완전성은
//!   `proto/tests/interaction.rs` §패널 입력 상태가 잰다).
//!
//! 표·판정·근거는 `interaction.rs` 의 `PANE_INPUT_CONTRACTS` 가 쥐고, 계약 전문은 트래커 문서
//! `pytmux/gui_interaction_contract` §8 이다. 합본 게이트에서는 「상호작용 계약(패널 입력)」 스텝이
//! 이 모듈을 돈다(`cargo test -p gui --bin pytmux-gui pane_input_state`).

use super::*;
use serde_json::Value;

fn sheet() -> Value {
    serde_json::from_str(include_str!("../../proto/tests/fixtures/pane_input_state.json"))
        .expect("pane_input_state.json 을 못 읽는다 — python3 scripts/gen_pane_input_state.py")
}

fn msg(v: Value) -> ServerMessage {
    serde_json::from_value(v).expect("서버 메시지 모양")
}

/// 답지의 상태 하나를 세션 뷰에 먹일 서버 프레임 — 정본 생성기가 앱에 채운 것과 같은 재료다.
fn scene(sheet: &Value, state: &str) -> Vec<ServerMessage> {
    let st = &sheet["states"][state];
    let pane_id = sheet["pane"].as_i64().unwrap();
    let (w, h) = (sheet["size"][0].as_i64().unwrap(), sheet["size"][1].as_i64().unwrap());
    let mut pane = serde_json::json!({
        "id": pane_id, "x": 0, "y": 0, "w": w, "h": h, "title": "claude", "active": true
    });
    if !st["psel"].is_null() {
        pane["psel"] = st["psel"].clone();
    }
    if st["pundo"].as_bool() == Some(true) {
        pane["pundo"] = serde_json::json!(true);
    }
    let rows: Vec<Value> = st["lines"]
        .as_array()
        .unwrap()
        .iter()
        .map(|l| serde_json::json!([[l, {}]]))
        .collect();
    let mut caps = sheet["server_caps"].clone();
    caps["t"] = serde_json::json!("server_caps");
    vec![
        msg(caps),
        msg(serde_json::json!({"t": "layout", "cols": w, "rows": h, "active": pane_id, "panes": [pane]})),
        msg(serde_json::json!({
            "t": "status",
            "windows": [{"index": 0, "name": "claude", "active": true}],
            "active_pane": pane_id,
            "panes_claude": [{"id": pane_id, "claude": "idle"}],
        })),
        msg(serde_json::json!({
            "t": "screen", "pane": pane_id, "rows": rows, "cursor": st["cursor"], "wrap": [], "top": 0
        })),
    ]
}

fn keystroke(k: &Value) -> (warpui::keymap::Keystroke, String) {
    let ks = &k["keystroke"];
    let flag = |n: &str| ks[n].as_bool().unwrap_or(false);
    let shift = flag("shift");
    let key = ks["key"].as_str().unwrap();
    let key = if shift && key.chars().count() == 1 { key.to_uppercase() } else { key.to_owned() };
    (
        warpui::keymap::Keystroke { ctrl: flag("ctrl"), alt: flag("alt"), shift, cmd: false, meta: false, key },
        k["chars"].as_str().unwrap_or("").to_owned(),
    )
}

/// 창 이벤트 하나를 **창 없이** 보낸다 — `handle_action` 의 같은 팔이 부르는 함수를 그대로 부른다.
fn dispatch(view: &mut SessionView, action: ViewAction) {
    match action {
        ViewAction::RawKey(key, mods) => {
            view.handle_key(key, mods);
        }
        ViewAction::PasteRequest(entry) => {
            view.paste_request(entry, || clipboard("붙인 글", vec![]));
        }
        ViewAction::Typed(text) => {
            view.handle_typed(&text);
        }
        ViewAction::Act(action) => {
            view.apply_action(action);
        }
        other => panic!("이 축의 키가 예상 밖의 창 동작으로 갔다: {other:?}"),
    }
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn b64(s: &str) -> Vec<u8> {
    const A: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = Vec::new();
    let (mut buf, mut bits) = (0u32, 0u32);
    for c in s.bytes().filter(|&c| c != b'=') {
        let v = A.iter().position(|&a| a == c).expect("base64") as u32;
        buf = (buf << 6) | v;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buf >> bits) as u8);
        }
    }
    out
}

/// 답지가 잰 설정(`settings`)을 세운 하네스 — 정본 생성기는 `claude-edit-select` 를 기본(지금은 on · pytmux-861)에
/// 기대지 않고 `on` 으로 박아 잰다. 기본에 기대면 두 쪽이 다른 설정으로 같은 키를 누르게 된다.
fn harness_for(sheet: &Value) -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (mut view, tx, sent) = harness();
    view.config.claude_edit_select = sheet["settings"]["select"].as_str().unwrap().to_owned();
    view.config.claude_edit_ctrl_a = sheet["settings"]["ctrl_a"].as_str().unwrap().to_owned();
    (view, tx, sent)
}

/// 상태 하나에서 키 하나 — 정본 생성기와 **같은 낱말**로 무엇이 나갔나.
fn observe(sheet: &Value, state: &str, key: &Value) -> Vec<String> {
    let (mut view, tx, sent) = harness_for(sheet);
    for m in scene(sheet, state) {
        tx.send(LinkEvent::Message(Box::new(m))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    let (ks, chars) = keystroke(key);
    if let Some(action) = SessionView::keydown_action(&ks, &chars) {
        dispatch(&mut view, action);
    }
    view.pump_headless();
    let mut out = Vec::new();
    for o in sent.lock().unwrap().iter() {
        out.push(match o {
            Outgoing::Command(Command::PromptSel { motion, fallback, .. }) => match (motion.as_str(), fallback) {
                ("clear", _) => "clear".to_owned(),
                (m, None) => format!("sel:{m}"),
                (m, Some(fb)) => format!("sel:{m}/{}", hex(&b64(fb))),
            },
            Outgoing::Command(Command::PromptEditOp { op, fallback, .. }) => match fallback {
                None => format!("edit:{op}"),
                Some(fb) => format!("edit:{op}/{}", hex(&b64(fb))),
            },
            Outgoing::Input(b) => format!("pane:{}", hex(b)),
            Outgoing::Command(c) => {
                let frame = Outgoing::Command(c.clone()).to_frame();
                format!("cmd:{}", frame["action"].as_str().unwrap_or("?"))
            }
            other => format!("other:{other:?}"),
        });
    }
    match view.screens.top() {
        Some(Screen::Menu) => out.push("screen:menu".into()),
        Some(Screen::Commands) => out.push("screen:command".into()),
        Some(other) => out.push(format!("screen:{other:?}")),
        None => {}
    }
    if view.tab_blink.is_some() {
        out.push("blink".into());
    }
    match view.mode.mode() {
        InputMode::Command => out.push("mode:esc".into()),
        InputMode::Prefix => out.push("mode:prefix".into()),
        _ => {}
    }
    out
}

/// ★ 이 축의 알맹이 — 답지의 줄 전부를 GUI 에 눌러 정본과 같은지 잰다.
#[test]
fn pane_input_state_every_row_matches_the_canonical_answer_sheet() {
    let sheet = sheet();
    let keys: Vec<Value> = sheet["keys"].as_array().unwrap().clone();
    let rows = sheet["rows"].as_array().unwrap();
    assert!(!rows.is_empty(), "답지가 비었다 — 아무것도 안 쟀다");
    let mut wrong = Vec::new();
    for row in rows {
        let (state, name) = (row["state"].as_str().unwrap(), row["key"].as_str().unwrap());
        let key = keys
            .iter()
            .find(|k| k["key"] == name)
            .unwrap_or_else(|| panic!("답지 줄의 키 {name} 가 키 목록에 없다"));
        let want: Vec<String> = serde_json::from_value(row["effects"].clone()).unwrap();
        let got = observe(&sheet, state, key);
        if got != want {
            wrong.push(format!("{state:<9} {name:<17} 정본 {want:?} · GUI {got:?}"));
        }
    }
    assert!(
        wrong.is_empty(),
        "패널 입력 상태에서 GUI 가 정본과 다르게 군다(pytmux-858 · 갈림은 결함이다 — pytmux-185):\n  {}",
        wrong.join("\n  ")
    );
}

/// 첫 측정이 잡은 갈림의 **증상** 그대로 — 선택이 선 채 빈 클립보드로 `Ctrl+V` 를 누르면 종전에는
/// 아무것도 안 나가 선택이 남았다(정본은 `clear` 를 먼저 보낸다). 단말 붙여넣기 입구(`Ctrl+Shift+V`
/// · 정본 `on_paste`)는 키가 아니라 정본도 `clear` 를 안 보낸다 — 대조군.
#[test]
fn pane_input_state_ctrl_v_with_an_empty_clipboard_still_clears_the_selection() {
    let sheet = sheet();
    let run = |entry: PasteEntry| {
        let (mut view, tx, sent) = harness();
        for m in scene(&sheet, "selecting") {
            tx.send(LinkEvent::Message(Box::new(m))).unwrap();
        }
        view.pump_headless();
        sent.lock().unwrap().clear();
        view.paste_request(entry, || clipboard("", vec![]));
        view.pump_headless();
        let clears = sent
            .lock()
            .unwrap()
            .iter()
            .filter(|o| matches!(o, Outgoing::Command(Command::PromptSel { motion, .. }) if motion == "clear"))
            .count();
        clears
    };
    assert_eq!(run(PasteEntry::Clipboard), 1, "빈 클립보드의 Ctrl+V 가 선택을 안 풀었다");
    assert_eq!(run(PasteEntry::Terminal), 0, "단말 붙여넣기 입구가 clear 를 보냈다(정본 on_paste 는 안 보낸다)");
}

/// 공허 통과를 막는 대조군 — 선택이 선 상태의 «제 것 아닌 키» 는 실제로 `clear` 를 내야 하고(측정이
/// 뭔가를 본다), 선택 문법의 키는 `clear` 없이 걸음 하나여야 한다. 답지가 통째로 비거나 관측이
/// 아무것도 못 보면 위 자는 «둘 다 빈 목록» 으로 초록이 될 수 있다.
#[test]
fn pane_input_state_the_measurement_sees_clears_and_steps() {
    let sheet = sheet();
    let keys = sheet["keys"].as_array().unwrap();
    let key = |n: &str| keys.iter().find(|k| k["key"] == n).unwrap().clone();
    let e = observe(&sheet, "selecting", &key("enter"));
    assert_eq!(e.first().map(String::as_str), Some("clear"), "선택 중 Enter 가 선택을 안 지웠다: {e:?}");
    assert!(e.iter().any(|x| x == "pane:0d"), "선택을 지운 뒤 Enter 가 패널로 안 갔다: {e:?}");
    // 직접 편집(pytmux-855) — 선택 중 글자는 대체 연산 하나(패널로는 안 간다 · 거절되면 서버가 fallback).
    let x = observe(&sheet, "selecting", &key("x"));
    assert_eq!(x, vec!["edit:replace/78".to_owned()], "선택 중 글자가 대체 연산이 아니다");
    let b = observe(&sheet, "selecting", &key("backspace"));
    assert_eq!(b, vec!["edit:delete/7f".to_owned()], "선택 중 Backspace 가 삭제 연산이 아니다");
    let cx = observe(&sheet, "idle", &key("ctrl+x"));
    assert_eq!(cx, vec!["pane:18".to_owned()], "선택 없는 Ctrl+X 가 종전 바이트가 아니다");
    let z = observe(&sheet, "edited", &key("ctrl+z"));
    assert!(z.len() == 1 && z[0].starts_with("edit:undo"), "pundo 가 선 Ctrl+Z 가 되돌리기가 아니다: {z:?}");
    let s = observe(&sheet, "selecting", &key("shift+left"));
    assert!(!s.iter().any(|e| e == "clear"), "선택 걸음이 선택을 지웠다: {s:?}");
    assert!(s.iter().all(|e| e.starts_with("sel:")), "선택 걸음이 걸음 말고 다른 것을 냈다: {s:?}");
    let i = observe(&sheet, "idle", &key("x"));
    assert_eq!(i, vec!["pane:78".to_owned()], "선택이 없는데 clear 가 나갔다");
}

// ── 입력박스 안 마우스(pytmux-859 · M3) ─────────────────────────────────────────────────────────
//
// 답지의 `mouse` 절은 정본 `promptsel.client_mouse_{down,move,up}` 을 실제로 불러 «상태 × 몸짓 → 선택 엔진으로
// 간 것» 을 적었다. 여기서는 같은 화면에 같은 캔버스 사건을 `handle_mouse_down_button`·`handle_mouse_drag`·
// `handle_mouse_up` 으로 눌러 **선택 엔진으로 간 것만**(`clear` · `sel:…`) 한 낱말씩 대조한다 — 박스 밖
// 누름의 평소 갈래(끌기 복사 · 앱 넘김 · 포커스)는 이 축이 아니다(마우스 자들이 잰다).

/// 몸짓 하나를 GUI 에 누른다 — 뗌의 시각은 키 시계로 세운다(더블클릭 창).
fn observe_mouse(sheet: &Value, state: &str, gesture: &Value) -> Vec<String> {
    let (mut view, tx, sent) = harness_for(sheet);
    for m in scene(sheet, state) {
        tx.send(LinkEvent::Message(Box::new(m))).unwrap();
    }
    view.pump_headless();
    view.config.mouse_drag_threshold = sheet["mouse"]["threshold"].as_u64().unwrap() as u16;
    sent.lock().unwrap().clear();
    let base = Instant::now();
    let at = |e: &Value| (e[1].as_u64().unwrap() as u16, e[2].as_u64().unwrap() as u16);
    for e in gesture["events"].as_array().unwrap() {
        match e[0].as_str().unwrap() {
            "down" => {
                let m = &e[4];
                let flag = |n: &str| m[n].as_bool().unwrap_or(false);
                let mods = MouseMods { shift: flag("shift"), ctrl: flag("ctrl"), alt: flag("alt") };
                view.handle_mouse_down_button(at(e), mods, e[3].as_u64().unwrap() as u8);
            }
            "move" => {
                view.handle_mouse_drag(Some(at(e)));
            }
            _ => {
                view.key_clock_for_test = Some(base + std::time::Duration::from_secs_f64(e[3].as_f64().unwrap()));
                view.handle_mouse_up(Some(at(e)));
            }
        }
        view.pump_headless();
    }
    let mut out = Vec::new();
    for o in sent.lock().unwrap().iter() {
        if let Outgoing::Command(Command::PromptSel { motion, at, .. }) = o {
            out.push(match at {
                None if motion == "clear" => "clear".to_owned(),
                None => format!("sel:{motion}"),
                Some(a) => match a.from {
                    None => format!("sel:{motion}@{},{}", a.cell.0, a.cell.1),
                    Some(f) => format!("sel:{motion}@{},{}<{},{}", a.cell.0, a.cell.1, f.0, f.1),
                },
            });
        }
    }
    out
}

/// ★ 마우스 줄 전부를 GUI 에 눌러 정본과 같은지 잰다(키 줄의 자와 같은 축 · 같은 답지).
#[test]
fn pane_input_state_every_mouse_row_matches_the_canonical_answer_sheet() {
    let sheet = sheet();
    let gestures = sheet["mouse"]["gestures"].as_array().unwrap().clone();
    let rows = sheet["mouse"]["rows"].as_array().unwrap();
    assert!(rows.len() >= gestures.len() * 5, "마우스 답지가 비었다 — 아무것도 안 쟀다");
    let mut wrong = Vec::new();
    for row in rows {
        let (state, name) = (row["state"].as_str().unwrap(), row["gesture"].as_str().unwrap());
        let g = gestures.iter().find(|g| g["gesture"] == name).expect("답지 줄의 몸짓이 목록에 없다");
        let want: Vec<String> = serde_json::from_value(row["effects"].clone()).unwrap();
        let got = observe_mouse(&sheet, state, g);
        if got != want {
            wrong.push(format!("{state:<9} {name:<22} 정본 {want:?} · GUI {got:?}"));
        }
    }
    assert!(
        wrong.is_empty(),
        "입력박스 마우스에서 GUI 가 정본과 다르게 군다(pytmux-859 · 갈림은 결함이다 — pytmux-185):\n  {}",
        wrong.join("\n  ")
    );
}
