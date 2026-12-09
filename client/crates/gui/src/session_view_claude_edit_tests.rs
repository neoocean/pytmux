//! Claude 프롬프트 편집 키 번역 — **뷰의 호출부**(pytmux-851).
//!
//! `proto/tests/key_bytes_conformance.rs` 는 판정·번역·인코딩 세 단계가 정본 바이트와 같은지 잰다.
//! 이 자는 그 앞 — 세션 뷰가 패널로 보내기 직전에 **실제로 그 세 단계를 부르는지**를 잰다(헬퍼만
//! 재면 호출을 지워도 통과한다). 양성(번역) 단언은 호출 제거를, 대조군 단언은 Claude 판정 제거를 문다.

use super::*;

const RULE: &str = "────────────────────────────────────────";

fn rows_json(lines: &[&str]) -> serde_json::Value {
    serde_json::Value::Array(lines.iter().map(|l| serde_json::json!([[l, {}]])).collect())
}

fn screen(lines: &[&str], cursor_y: usize) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": rows_json(lines),
        "cursor": [2, cursor_y], "wrap": [], "top": 0
    }))
    .unwrap()
}

fn prompt() -> ServerMessage {
    screen(
        &["● 이전 대답", "", RULE, "❯ fix teh bug in parser", RULE, "  ⏵⏵ auto mode on (shift+tab to cycle)"],
        3,
    )
}

fn not_claude_status() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "sh", "active": true}],
        "active_pane": 1,
        "panes_claude": [],
    }))
    .unwrap()
}

/// 메시지를 먹인 뒤 키 하나 — 패널로 간 바이트(입력만).
fn input_after(messages: Vec<ServerMessage>, setup: impl FnOnce(&mut SessionView), key: Key, mods: Mods)
    -> Vec<Vec<u8>>
{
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
    out.into_iter()
        .filter_map(|o| match o {
            Outgoing::Input(b) => Some(b),
            _ => None,
        })
        .collect()
}

fn claude_prompt(key: Key, mods: Mods) -> Vec<Vec<u8>> {
    input_after(vec![layout_one_pane(), claude_status(), prompt()], |_| {}, key, mods)
}

#[test]
fn edit_keys_reach_a_claude_prompt_as_the_documented_keys() {
    assert_eq!(claude_prompt(Key::Left, Mods::CTRL), vec![b"\x1bb".to_vec()]);
    assert_eq!(claude_prompt(Key::Right, Mods::CTRL), vec![b"\x1bf".to_vec()]);
    assert_eq!(claude_prompt(Key::Home, Mods::NONE), vec![vec![0x01]]);
    assert_eq!(claude_prompt(Key::End, Mods::NONE), vec![vec![0x05]]);
    assert_eq!(claude_prompt(Key::Backspace, Mods::CTRL), vec![b"\x1b\x7f".to_vec()]);
    assert_eq!(claude_prompt(Key::Delete, Mods::CTRL), vec![b"\x1bd".to_vec()]);
    // Ctrl+Z 는 옵트인 — 기본은 종전 바이트(^Z)
    assert_eq!(claude_prompt(Key::Char('z'), Mods::CTRL), vec![vec![0x1a]]);
    let undo = input_after(
        vec![layout_one_pane(), claude_status(), prompt()],
        |v| v.config.claude_edit_undo_key = "ctrl+z".into(),
        Key::Char('z'),
        Mods::CTRL,
    );
    assert_eq!(undo, vec![vec![0x1f]]);
    // 이력 멀리 위의 `❯ 1. …`(번호로 시작한 지난 프롬프트의 반향)는 메뉴 창 밖 — 번역한다.
    let history = screen(
        &["❯ 1. parser 고쳐 줘", "", "● 고쳤습니다.", "  - 첫 단계", "  - 둘째 단계", "  - 셋째 단계",
          "  - 넷째 단계", "", RULE, "❯ 다음 할 일", RULE, "  ⏵⏵ auto mode on (shift+tab to cycle)"],
        9,
    );
    let got = input_after(vec![layout_one_pane(), claude_status(), history], |_| {}, Key::Home, Mods::NONE);
    assert_eq!(got, vec![vec![0x01]], "이력의 ❯ 1. 이 번역을 껐다");
}

#[test]
fn the_control_group_sends_the_bytes_it_always_sent() {
    let before = |key, mods| base::keys::encode_kbd(key, mods, 0).unwrap();
    // Claude 가 아닌 패널 — 같은 박스 화면이라도
    let shell = |key, mods| input_after(vec![layout_one_pane(), not_claude_status(), prompt()], |_| {}, key, mods);
    for (key, mods) in [(Key::Left, Mods::CTRL), (Key::Home, Mods::NONE), (Key::End, Mods::NONE),
                        (Key::Backspace, Mods::CTRL), (Key::Delete, Mods::CTRL)] {
        assert_eq!(shell(key, mods), vec![before(key, mods)], "비-Claude {key:?}");
    }
    // Claude 패널의 선택 메뉴(footer 가 남아 서버는 여전히 Claude 상태)
    let menu = screen(
        &[RULE, " Select model", " ❯ 1. Default (recommended)", "   2. Opus", RULE,
          "  ⏵⏵ auto mode on (shift+tab to cycle)"],
        2,
    );
    let got = input_after(vec![layout_one_pane(), claude_status(), menu], |_| {}, Key::Home, Mods::NONE);
    assert_eq!(got, vec![before(Key::Home, Mods::NONE)], "메뉴에서 Home");
    // 입력 구획 바로 위에 붙은 선택 판(서버는 여전히 Claude 상태 · 창 안)
    let above = screen(
        &["● 어느 쪽으로 할까요?", "", " 어떤 방식으로 고칠까요?", " ❯ 1. 파서를 고친다", "   2. 테스트를 고친다",
          "   3. 둘 다", "", RULE, "❯ ", RULE, "  ⏵⏵ auto mode on (shift+tab to cycle)"],
        8,
    );
    let got = input_after(vec![layout_one_pane(), claude_status(), above], |_| {}, Key::Home, Mods::NONE);
    assert_eq!(got, vec![before(Key::Home, Mods::NONE)], "구획 곁의 선택 판에서 Home");
    // 설정 끔
    let off = input_after(
        vec![layout_one_pane(), claude_status(), prompt()],
        |v| v.config.claude_edit_keys = false,
        Key::Left,
        Mods::CTRL,
    );
    assert_eq!(off, vec![before(Key::Left, Mods::CTRL)], "설정 끔");
    // 표 밖 키
    assert_eq!(claude_prompt(Key::Left, Mods::NONE), vec![before(Key::Left, Mods::NONE)]);
    assert_eq!(claude_prompt(Key::Char('a'), Mods::CTRL), vec![vec![0x01]]);
}
