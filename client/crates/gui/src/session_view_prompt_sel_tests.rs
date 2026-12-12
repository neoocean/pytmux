//! Claude 프롬프트 직접 선택 — **뷰의 호출부**(pytmux-853). 엔진은 서버에 한 벌이고
//! (`pytmuxlib/claude/promptsel.py`), GUI 가 정본과 같게 굴어야 하는 것은 셋이다:
//!
//! 1. 키 반응 — Shift+이동키·전체 선택·(선택이 있을 때) Ctrl+C 는 `prompt_sel` 걸음으로 가고 **패널로
//!    안 간다**(특히 Shift+↑/↓ — Claude 에서 effort 를 바꾼다). `fallback` 은 종전 바이트다.
//! 2. 취소 조건 — 선택이 서 있는데 문법 밖의 키가 오면 `clear` 를 먼저 보내고 키는 평소 길로.
//!    옛 서버(광고 없음)·설정 off·Claude 아님 → 종전 바이트 그대로.
//! 3. 칠하기 — layout `psel` 칸 구간을 그대로(정본 `test_composite_paints_psel_reversed` 와 같은 구간).

use super::*;

const RULE: &str = "────────────────────────────────────────";

fn caps(with_cap: bool) -> ServerMessage {
    let caps: Vec<&str> = if with_cap { vec![proto::prompt_sel::CAP] } else { vec![] };
    serde_json::from_value(serde_json::json!({
        "t": "server_caps", "actions": ["prompt_sel", "split"], "caps": caps
    }))
    .unwrap()
}

fn layout(psel: Option<serde_json::Value>) -> ServerMessage {
    let mut pane = serde_json::json!({"id": 1, "x": 0, "y": 0, "w": 80, "h": 8, "title": "claude", "active": true});
    if let Some(p) = psel {
        pane["psel"] = p;
    }
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 8, "active": 1, "panes": [pane]
    }))
    .unwrap()
}

fn prompt() -> ServerMessage {
    let lines = ["● 이전 대답", "", RULE, "❯ fix teh bug", RULE, "  ⏵⏵ auto mode on (shift+tab to cycle)"];
    let rows: Vec<serde_json::Value> = lines.iter().map(|l| serde_json::json!([[l, {}]])).collect();
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": rows, "cursor": [13, 3], "wrap": [], "top": 0
    }))
    .unwrap()
}

/// 서버 프레임을 먹이고 키 하나 — (패널로 간 바이트, 나간 `prompt_sel` 의 (걸음, fallback 바이트)).
#[allow(clippy::type_complexity)]
fn press(
    messages: Vec<ServerMessage>,
    setup: impl FnOnce(&mut SessionView),
    key: Key,
    mods: Mods,
) -> (Vec<Vec<u8>>, Vec<(String, Option<Vec<u8>>)>) {
    let (mut view, tx, sent) = harness();
    setup(&mut view);
    for msg in messages {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    view.handle_key(key, mods);
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    let mut input = Vec::new();
    let mut sel = Vec::new();
    for o in out {
        match o {
            Outgoing::Input(b) => input.push(b),
            Outgoing::Command(Command::PromptSel { motion, fallback, .. }) => {
                sel.push((motion, fallback.map(|f| b64_decode(&f))));
            }
            _ => {}
        }
    }
    (input, sel)
}

fn b64_decode(s: &str) -> Vec<u8> {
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

fn scene(with_cap: bool, psel: Option<serde_json::Value>) -> Vec<ServerMessage> {
    vec![caps(with_cap), layout(psel), claude_status(), prompt()]
}

fn sel(motion: &str, fallback: &[u8]) -> (String, Option<Vec<u8>>) {
    (motion.to_owned(), Some(fallback.to_vec()))
}

#[test]
fn selection_keys_go_to_the_engine_not_the_pane() {
    let p = |k, m| press(scene(true, None), |_| {}, k, m);
    assert_eq!(p(Key::ShiftLeft, Mods::NONE), (vec![], vec![sel("left", b"\x1b[1;2D")]));
    // ☠ Shift+↑ 는 Claude 에서 effort 를 바꾼다 — 패널로 안 간다(종전 바이트는 fallback 에만).
    assert_eq!(p(Key::ShiftUp, Mods::NONE), (vec![], vec![sel("up", b"\x1b[1;2A")]));
    assert_eq!(p(Key::ShiftDown, Mods::NONE).0, Vec::<Vec<u8>>::new());
    assert_eq!(p(Key::ShiftRight, Mods::CTRL).1[0].0, "word_right");
    assert_eq!(p(Key::ShiftHome, Mods::NONE).1[0].0, "line_start");
    assert_eq!(p(Key::ShiftEnd, Mods::CTRL).1[0].0, "end");
    // ★ 기본 Ctrl+A(select-all · 사용자 결정 2026-12-09) — 한 번에 전체 선택이고 패널로 안 간다.
    //   기본을 smart 로 되돌리면 이 줄이 운다.
    assert_eq!(p(Key::Char('a'), Mods::CTRL), (vec![], vec![sel("select_all", &[0x01])]));
    // smart — 서버가 첫 번째는 통과시키고 두 번째를 전체 선택으로 한다.
    let smart = |v: &mut SessionView| v.config.claude_edit_ctrl_a = "smart".into();
    assert_eq!(
        press(scene(true, None), smart, Key::Char('a'), Mods::CTRL),
        (vec![], vec![sel("ctrl_a", &[0x01])])
    );
    // 선택이 없으면 Ctrl+C 는 종전 뜻
    assert_eq!(p(Key::Char('c'), Mods::CTRL), (vec![vec![0x03]], vec![]));
}

/// GUI 의 기본값이 정본 스펙(사본 픽스처)의 기본과 같다 — copy(사용자 결정 2026-12-12 · pytmux-861) ·
/// select-all(2026-12-09).
#[test]
fn defaults_match_the_canonical_spec() {
    let c = base::Config::default();
    assert_eq!(c.claude_edit_select, proto::prompt_sel::spec_default("select").unwrap());
    assert_eq!(c.claude_edit_ctrl_a, proto::prompt_sel::spec_default("ctrl_a").unwrap());
    assert_eq!((c.claude_edit_select.as_str(), c.claude_edit_ctrl_a.as_str()), ("copy", "select-all"));
}

#[test]
fn with_a_selection_ctrl_c_copies_and_other_keys_clear_first() {
    let lit = Some(serde_json::json!([[3, 2, 5]]));
    let (input, s) = press(scene(true, lit.clone()), |_| {}, Key::Char('c'), Mods::CTRL);
    assert_eq!((input, s), (vec![], vec![("copy".to_owned(), None)]));
    // 글자 — 먼저 clear, 그리고 패널로(정본 `client_release` 와 같은 차례)
    let (input, s) = press(scene(true, lit.clone()), |_| {}, Key::Char('x'), Mods::NONE);
    assert_eq!(input, vec![b"x".to_vec()]);
    assert_eq!(s, vec![("clear".to_owned(), None)]);
    // 선택 문법 안의 키는 clear 를 안 보낸다
    let (_, s) = press(scene(true, lit), |_| {}, Key::ShiftLeft, Mods::NONE);
    assert_eq!(s.iter().map(|x| x.0.as_str()).collect::<Vec<_>>(), vec!["left"]);
}

/// 맥 `Cmd+C`(pytmux-918) — 프롬프트 선택이 서 있으면 그 자리의 `Ctrl+C` 처럼 `copy` 걸음이고 패널로는
/// 아무것도 안 간다. 선택이 없으면 종전 그대로 Alt+C(`ESC c`)가 패널로(복사 걸음 없음).
#[test]
fn mac_cmd_c_copies_the_prompt_selection_like_ctrl_c() {
    let cmd_c = |view: &mut SessionView| {
        let Some(ViewAction::CmdCopy(key, mods)) =
            SessionView::keydown_action_on(&ks_cmd("c", true, false, false), "c", true)
        else {
            panic!("맥 Cmd+C 가 복사 갈래로 안 갔다");
        };
        view.cmd_copy(key, mods);
    };
    let run = |psel: Option<serde_json::Value>| {
        let (mut view, tx, sent) = harness();
        for msg in scene(true, psel) {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        sent.lock().unwrap().clear();
        cmd_c(&mut view);
        view.pump_headless();
        let out = sent.lock().unwrap().clone();
        let input: Vec<Vec<u8>> = out
            .iter()
            .filter_map(|o| match o {
                Outgoing::Input(b) => Some(b.clone()),
                _ => None,
            })
            .collect();
        let motions: Vec<String> = out
            .iter()
            .filter_map(|o| match o {
                Outgoing::Command(Command::PromptSel { motion, .. }) => Some(motion.clone()),
                _ => None,
            })
            .collect();
        (input, motions)
    };
    let (input, motions) = run(Some(serde_json::json!([[3, 2, 5]])));
    assert_eq!(motions, vec!["copy".to_owned()], "선택이 있는데 copy 걸음이 안 나갔다");
    assert!(input.is_empty(), "복사했는데 패널로도 샜다: {input:?}");
    let (input, motions) = run(None);
    assert!(!motions.contains(&"copy".to_owned()), "선택이 없는데 copy 걸음: {motions:?}");
    assert!(input.iter().any(|b| b == b"\x1bc"), "선택이 없는데 Alt+C 가 패널로 안 갔다: {input:?}");
}

#[test]
fn old_server_off_setting_and_non_claude_send_the_old_bytes() {
    // 옛 서버(광고에 prompt_edit 없음)
    assert_eq!(press(scene(false, None), |_| {}, Key::ShiftLeft, Mods::NONE), (vec![b"\x1b[1;2D".to_vec()], vec![]));
    assert_eq!(press(scene(false, None), |_| {}, Key::ShiftUp, Mods::NONE), (vec![b"\x1b[1;2A".to_vec()], vec![]));
    // 설정 off
    let off = |v: &mut SessionView| v.config.claude_edit_select = "off".into();
    assert_eq!(press(scene(true, None), off, Key::ShiftLeft, Mods::NONE), (vec![b"\x1b[1;2D".to_vec()], vec![]));
    // Ctrl+A line = 종전 뜻
    let line = |v: &mut SessionView| v.config.claude_edit_ctrl_a = "line".into();
    assert_eq!(press(scene(true, None), line, Key::Char('a'), Mods::CTRL), (vec![vec![0x01]], vec![]));
    // Claude 패널이 아님
    let not_claude: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status", "windows": [{"index": 0, "name": "sh", "active": true}],
        "active_pane": 1, "panes_claude": [],
    }))
    .unwrap();
    let msgs = vec![caps(true), layout(None), not_claude, prompt()];
    assert_eq!(press(msgs, |_| {}, Key::ShiftLeft, Mods::NONE), (vec![b"\x1b[1;2D".to_vec()], vec![]));
}

/// 칠하기 — 정본 `test_composite_paints_psel_reversed` 와 같은 구간 `[[1, 2, 5]]` 이 (행 1, 열 2·3·4) 를
/// 바꾼다. 호출(`overlay_prompt_selection`)을 지우면 운다.
#[test]
fn psel_paints_the_same_cells_as_the_canonical_client() {
    let (mut view, tx, _sent) = harness();
    for msg in [caps(true), layout(None), claude_status(), prompt()] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    let before = view.composite_for_paint().expect("캔버스");
    tx.send(LinkEvent::Message(Box::new(layout(Some(serde_json::json!([[1, 2, 5]])))))).unwrap();
    view.pump_headless();
    let after = view.composite_for_paint().expect("캔버스");
    let (cols, rows) = after.size();
    let mut changed = Vec::new();
    for y in 0..rows {
        for x in 0..cols {
            if before.cell(x, y).map(|c| c.style.clone()) != after.cell(x, y).map(|c| c.style.clone()) {
                changed.push((y, x));
            }
        }
    }
    assert_eq!(changed, vec![(1, 2), (1, 3), (1, 4)]);
    // 모양이 틀린 칸은 레이아웃을 깨뜨리지 않는다(관대한 해석)
    tx.send(LinkEvent::Message(Box::new(layout(Some(serde_json::json!([["x"], [1, 9, 2]])))))).unwrap();
    view.pump_headless();
    assert!(view.state.layout().is_some_and(|l| l.panes[0].psel.is_empty()));
}

// ── 직접 편집 M3(pytmux-859) — 맥 Cmd 조합 · 입력박스 안/밖 마우스 ─────────────────────────────

/// 키 하나(창 이벤트)를 `keydown_action_on` 으로 가르고 `handle_action` 의 같은 팔을 부른다 — (패널 바이트, 걸음).
fn cmd_arrow_run(messages: Vec<ServerMessage>, key: &str, shift: bool, mac: bool) -> (Vec<Vec<u8>>, Vec<String>) {
    let (mut view, tx, sent) = harness();
    for msg in messages {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    match SessionView::keydown_action_on(&ks_cmd(key, true, false, shift), "", mac) {
        Some(ViewAction::CmdArrow { key, mods, end, shift }) => {
            view.cmd_arrow(key, mods, end, shift);
        }
        Some(ViewAction::RawKey(key, mods)) => {
            view.handle_key(key, mods);
        }
        other => panic!("Cmd+{key} 가 예상 밖의 창 동작으로 갔다: {other:?}"),
    }
    view.pump_headless();
    let out = sent.lock().unwrap().clone();
    let input = out
        .iter()
        .filter_map(|o| match o {
            Outgoing::Input(b) => Some(b.clone()),
            _ => None,
        })
        .collect();
    let motions = out
        .iter()
        .filter_map(|o| match o {
            Outgoing::Command(Command::PromptSel { motion, .. }) => Some(motion.clone()),
            _ => None,
        })
        .collect();
    (input, motions)
}

/// 맥 `Cmd+←/→` 은 Claude 프롬프트에서 줄 처음/끝(편집 키 번역 → `^A`/`^E`), `Cmd+Shift+←/→` 은 줄 처음/끝까지
/// 선택 걸음(`line_start`/`line_end`). Claude 가 아니면 · 맥 밖이면 종전 그대로 Alt+←/→(`cmd-as-alt`).
/// 뮤테이션: `mac_cmd_chord` 의 줄 처음/끝 갈래를 지우면 첫 넷이 떨어진다.
#[test]
fn mac_cmd_arrows_are_line_edges_in_a_claude_prompt() {
    let run = |key, shift| cmd_arrow_run(scene(true, None), key, shift, true);
    assert_eq!(run("left", false), (vec![vec![0x01]], vec![]), "Cmd+← = 줄 처음");
    assert_eq!(run("right", false), (vec![vec![0x05]], vec![]), "Cmd+→ = 줄 끝");
    assert_eq!(run("left", true), (vec![], vec!["line_start".to_owned()]), "Cmd+Shift+← = 줄 처음까지 선택");
    assert_eq!(run("right", true), (vec![], vec!["line_end".to_owned()]), "Cmd+Shift+→ = 줄 끝까지 선택");
    // 대조군 — Claude 가 아니면 종전 바이트(Alt+←/→), 맥 밖이면 애초에 이 갈래가 아니다.
    let not_claude = || -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "status", "windows": [{"index": 0, "name": "sh", "active": true}],
            "active_pane": 1, "panes_claude": [],
        }))
        .unwrap()
    };
    let msgs = || vec![caps(true), layout(None), not_claude(), prompt()];
    assert_eq!(cmd_arrow_run(msgs(), "left", false, true), (vec![b"\x1b[1;3D".to_vec()], vec![]));
    assert_eq!(cmd_arrow_run(msgs(), "right", true, true), (vec![b"\x1b[1;4C".to_vec()], vec![]));
    assert_eq!(cmd_arrow_run(scene(true, None), "left", false, false), (vec![b"\x1b[1;3D".to_vec()], vec![]));
}

/// 입력박스 안 끌기는 엔진의 몸짓 하나(drag)이고 GUI 의 끌기 선택은 안 선다 · 박스 밖(대화 줄) 끌기는 종전
/// 그대로 GUI 의 끌기 선택이 서고 엔진으로는 아무것도 안 간다(대조군 — 박스 밖 정책 불변).
/// 뮤테이션: `handle_mouse_down_button` 의 `prompt_mouse_down` 호출을 지우면 첫 단언이 떨어진다.
#[test]
fn a_drag_inside_the_box_is_a_gesture_and_outside_it_stays_a_drag_copy() {
    let run = |from: (u16, u16), to: (u16, u16)| {
        let (mut view, tx, sent) = harness();
        for msg in scene(true, None) {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        sent.lock().unwrap().clear();
        view.handle_mouse_down(from, false);
        view.handle_mouse_drag(Some(to));
        let selecting = view.selection.is_some();
        view.handle_mouse_up(Some(to));
        view.pump_headless();
        let frames: Vec<serde_json::Value> = sent
            .lock()
            .unwrap()
            .iter()
            .filter_map(|o| match o {
                Outgoing::Command(c @ Command::PromptSel { .. }) => Some(Outgoing::Command(c.clone()).to_frame()),
                _ => None,
            })
            .collect();
        (selecting, frames)
    };
    let (selecting, frames) = run((4, 3), (9, 3));
    assert!(!selecting, "박스 안 끌기에 GUI 끌기 선택이 섰다");
    assert_eq!(frames.len(), 1, "몸짓이 하나가 아니다: {frames:?}");
    assert_eq!(frames[0]["motion"], "drag");
    assert_eq!(frames[0]["cell"], serde_json::json!([3, 9]));
    assert_eq!(frames[0]["from"], serde_json::json!([3, 4]));
    let (selecting, frames) = run((2, 0), (9, 0));
    assert!(selecting, "박스 밖 끌기가 종전 끌기 선택이 아니다");
    assert!(frames.is_empty(), "박스 밖 끌기가 엔진으로 갔다: {frames:?}");
}
