//! 한/영 자동 전환의 **상호작용 계약** — GUI 가 정본과 같게 구나(pytmux-872 · 시나리오 §11.6).
//!
//! 답지는 `proto/tests/fixtures/ime_autoswitch_contract.json` 이고 정본 클라의 `clientio.on_key` 를 키마다
//! 그대로 불러 뽑았다(`scripts/gen_ime_autoswitch.py`). 답지의 **주장**(그 시나리오가 계약의 어느
//! 줄을 재나)이 정본 출력과 맞는지는 `proto/tests/interaction.rs` 가 잰다. 여기서 재는 것은 그 다음이다 —
//! **같은 키 열을 진짜 `SessionView` 에 눌러**(링크는 `ServerLink::detached` · 퍼올리기는 `pump_headless`)
//! 단계마다 서버로 나간 것이 정본과 **같은가**:
//!
//! ① 되돌리기 창의 제 것 아닌 키(격자 전수) · ② 꺼짐 = 무변화 · ③ 모드별 무반응(프리픽스 대기 · 복사 모드 ·
//! esc 모드 · 명령줄 · 메뉴 판) · ④ 포커스 이동이 버퍼를 비운다.
//!
//! ⛔ 「못 쟀다」로 지나가는 길이 없다 — 답지의 시나리오를 **하나라도** 못 누르면(모르는 키 이름 · 닫혀야 할
//! 판이 안 닫힘) 운다. 비교는 `on`·`off` 두 벌 다다.
//!
//! 되돌리면 실패해야 하는 오라클(변이 — 이 파일 머리말이 약속하는 것):
//!   · 되돌리기 창의 닫힘 조건 하나를 빼면(`Tracker::other` 가 창을 안 닫는다 · 키 번호 끊김을 안 본다)
//!     → `undo-stray:*` · `mode:prefix-in-undo-window` · `focus:in-undo-window` 가 운다
//!   · 활성 패널 대조를 빼면 → `focus:server-moves` 가 운다

use super::*;
use proto::link::{LinkEvent, Sent};
use proto::message::ServerMessage;
use serde_json::{Value, json};

fn answer_sheet() -> Value {
    serde_json::from_str(include_str!("../../proto/tests/fixtures/ime_autoswitch_contract.json"))
        .expect("ime_autoswitch_contract.json 을 못 읽는다 — python3 scripts/gen_ime_autoswitch.py")
}

/// 답지의 GUI 키 → `(Key, Mods)`. 모르는 이름이면 **실패**다(못 누른 키를 건너뛰면 그 줄은 안 잰 것이다).
fn gui_key(spec: &Value) -> (Key, Mods) {
    let flag = |k: &str| spec[k].as_bool().unwrap_or(false);
    let mods = Mods { ctrl: flag("ctrl"), alt: flag("alt") };
    let key = match spec["key"].as_str().expect("key") {
        "char" => {
            let s = spec["ch"].as_str().expect("ch");
            let mut it = s.chars();
            let c = it.next().expect("빈 글자");
            assert!(it.next().is_none(), "글자 키가 한 글자가 아니다: {s:?}");
            Key::Char(c)
        }
        "backspace" => Key::Backspace,
        "left" => Key::Left,
        "up" => Key::Up,
        "home" => Key::Home,
        "enter" => Key::Enter,
        "tab" => Key::Tab,
        "escape" => Key::Escape,
        "delete" => Key::Delete,
        f if f.starts_with('f') && f[1..].parse::<u8>().is_ok() => Key::Function(f[1..].parse().unwrap()),
        other => panic!("답지의 키 {other:?} 를 GUI 키로 못 편다 — 이 표에 줄을 더할 것(건너뛰면 안 잰 것이다)"),
    };
    (key, mods)
}

fn layout(active: i64) -> ServerMessage {
    serde_json::from_value(json!({
        "t": "layout", "cols": 80, "rows": 24, "active": active,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 24, "title": "sh", "active": active == 1},
            {"id": 2, "x": 41, "y": 0, "w": 39, "h": 24, "title": "sh", "active": active == 2}
        ]
    }))
    .unwrap()
}

/// 정본 답지와 같은 출발점 — 패널 둘(활성 1) · 서버가 `ime-fix` 를 안다 · 값은 `mode`.
fn view(mode: &str, keep: std::path::PathBuf) -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    let (link, tx, sent) = ServerLink::detached("/tmp/test.sock");
    std::mem::forget(tx.clone()); // 채널을 살려 둔다(pytmux-798 — `session_view_tests::harness` 와 같은 까닭)
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    view.autoswitch = base::ime_autoswitch::Tracker::with_keep_path(
        base::ime_autoswitch::Mode::Off, true, &[], Some(keep),
    );
    let caps: ServerMessage =
        serde_json::from_value(json!({"t": "server_caps", "actions": ["input", "ime-fix"], "caps": ["ime-fix-check-left"]})).unwrap();
    let status: ServerMessage = serde_json::from_value(json!({
        "t": "status", "windows": [{"index": 0, "name": "a", "active": true}], "ime_autoswitch": mode,
    }))
    .unwrap();
    for msg in [caps, layout(1), status] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    sent.lock().unwrap().clear();
    (view, tx, sent)
}

/// 한 단계에 나간 것 — 답지와 같은 모양(이어진 패널 입력은 한 덩어리 · 교정 · 그 밖의 명령은 action 이름).
fn drained(view: &mut SessionView, sent: &Sent) -> Value {
    view.pump_headless();
    let mut out: Vec<Value> = Vec::new();
    for o in sent.lock().unwrap().drain(..) {
        let item = match o {
            Outgoing::Input(b) => json!({"input": b}),
            Outgoing::Command(Command::ImeFix { pane, expect, replace, then, fallback, check_left, .. }) => {
                let mut item = json!({
                    "fix": {"pane": pane, "expect": expect, "replace": replace, "then": then, "fallback": fallback}
                });
                if check_left {
                    item["fix"]["check_left"] = true.into();
                }
                item
            }
            Outgoing::Command(c) => json!({"cmd": c.action()}),
            // 크기·핑·창 포커스·마우스 보고는 키의 길이 아니다(정본 쪽은 앱을 안 띄워 그것들이 없다).
            _ => continue,
        };
        if let (Some(prev), Some(more)) = (out.last_mut().and_then(|p| p.get_mut("input")), item.get("input")) {
            let prev = prev.as_array_mut().unwrap();
            prev.extend(more.as_array().unwrap().iter().cloned());
            continue;
        }
        out.push(item);
    }
    Value::Array(out)
}

/// 시나리오 하나를 GUI 에 누른다 — 단계마다 나간 것.
fn play(sheet: &Value, scenario: &Value, mode: &str) -> Vec<Value> {
    let keep = base::atomicfile::temp_path(&std::env::temp_dir().join(format!("pytmux-gui-ime-keep-{}.txt", std::process::id())));
    std::fs::File::create_new(&keep).unwrap();
    let (mut view, tx, sent) = view(mode, keep.clone());
    let keys = &sheet["keys"];
    let mut rows = Vec::new();
    for step in scenario["steps"].as_array().unwrap() {
        match step["kind"].as_str().unwrap() {
            "focus" => {
                tx.send(LinkEvent::Message(Box::new(layout(step["pane"].as_i64().unwrap())))).unwrap();
            }
            kind @ ("key" | "key_closes") => {
                let name = step["key"].as_str().unwrap();
                let spec = &keys[name]["gui"];
                assert!(!spec.is_null(), "답지에 키 {name:?} 의 GUI 모양이 없다");
                if kind == "key_closes" {
                    assert!(view.screens.top().is_some(), "{}: 닫을 판이 GUI 에 안 떠 있다", scenario["name"]);
                }
                let (key, mods) = gui_key(spec);
                view.handle_key(key, mods);
                if kind == "key_closes" {
                    assert!(
                        view.screens.top().is_none(),
                        "{}: {name} 이 판을 안 닫았다(정본은 닫는다)",
                        scenario["name"]
                    );
                }
            }
            other => panic!("모르는 단계 {other:?}"),
        }
        rows.push(drained(&mut view, &sent));
    }
    std::fs::remove_file(keep).unwrap();
    rows
}

#[test]
fn autoswitch_contract_gui_sends_what_the_canon_sends_in_every_scenario() {
    let sheet = answer_sheet();
    let scenarios = sheet["scenarios"].as_array().expect("scenarios");
    assert!(scenarios.len() >= 20, "답지가 너무 작다({}) — 생성기를 헛돌렸다", scenarios.len());
    let mut wrong = Vec::new();
    let mut played = 0;
    for sc in scenarios {
        for mode in ["on", "off"] {
            let got = play(&sheet, sc, mode);
            let want = sc[mode].as_array().expect("출력 열");
            assert_eq!(got.len(), want.len(), "{} {mode}: 단계 수가 다르다", sc["name"]);
            for (i, (g, w)) in got.iter().zip(want).enumerate() {
                if g != w {
                    wrong.push(format!(
                        "{} [{mode}] 단계 {i} ({}): GUI {g} · 정본 {w}",
                        sc["name"].as_str().unwrap(),
                        sc["steps"][i]
                    ));
                }
            }
            played += 1;
        }
    }
    assert_eq!(played, scenarios.len() * 2, "누르지 못한 시나리오가 있다");
    assert!(
        wrong.is_empty(),
        "한/영 자동 전환 계약 — GUI 가 정본과 다르게 갔다({}건):\n{}",
        wrong.len(),
        wrong.join("\n")
    );
}
