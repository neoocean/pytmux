//! 설정 판의 **서버 표면 줄**(Claude 셋 — `claude-auto-yes` · `claude-auto-redraw` · `prompt-clear`)이
//! 정본처럼 바뀌나(pytmux-926).
//!
//! 그 셋은 코어 표(`base::config::SETTINGS`)가 아니라 서버가 `plugin_surface.settings` 로 부는 줄이라,
//! 코어 줄을 재는 `session_view_setting_effect_tests` 의 서버 프레임 시험(`server_frames`)이 안 닿는다.
//! 종전 GUI 는 그 줄을 **값만 보이고 안 바꿨다**(`setting_pick_dir` 이 표 밖 줄에 `None` 을 준다).
//!
//! 여기서 재는 것 — 답지는 정본이다(`setting_effects.json` 의 `feature_server_frames` · 생성기
//! `client/scripts/gen_setting_effects.py` 가 정본 `apply_setting(desc, v)` 를 부르고 나간 dict 를 적는다):
//!
//! - **키 반응** — `→`/`Enter`(앞) · `←`(뒤) · 값 낱말 클릭이 정본 `_cycle` 과 같은 다음 값을 고르고,
//!   서버로 나간 프레임이 정본의 그 프레임과 **JSON 그대로** 같다.
//! - **취소·포커스** — 값을 바꿔도 판은 그대로이고 커서는 그 줄에 남는다(정본 `_cycle` 은 `dismiss` 를
//!   안 한다). `Esc` 는 판을 닫고 아무것도 안 보낸다.
//! - **줄 값** — 고른 값이 그 자리에서 줄에 서고(정본 `_vals[key] = val`), 서버 회신(status 칸)이 덮는다.
//! - **그림** — 지금 값을 알면 `(미상)` 이 안 그려진다(호출부 `render_settings` 까지).
//!
//! ⚠ 이 모듈은 `session_view_tests.rs` 의 하네스를 못 쓴다(그 모듈의 사사로운 함수다) — 그래서 소켓
//! 없는 뷰를 짓는 몇 줄을 여기 따로 둔다. 짓는 법은 그 하네스와 같다(`ServerLink::detached` +
//! 설정 쓰기를 사물함으로).

use super::*;
use proto::link::{LinkEvent, Sent};
use serde_json::Value;

fn fixture() -> Value {
    let all: Value =
        serde_json::from_str(include_str!("../../proto/tests/fixtures/setting_effects.json"))
            .expect("setting_effects.json 을 못 읽는다 — python3 scripts/gen_setting_effects.py");
    all["feature_server_frames"].clone()
}

/// 소켓 없는 뷰 · 받을 것을 밀어 넣는 쪽 · 보낸 것이 쌓이는 자리(`session_view_tests::harness` 와 같다).
fn harness() -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent) {
    base::config::redirect_writes(
        std::env::temp_dir().join(format!("pytmux-gui-test-config-{}", std::process::id())),
    );
    let (link, tx, sent) = ServerLink::detached("/tmp/test.sock");
    std::mem::forget(tx.clone());
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    // 값 낱말 클릭을 재려면 마우스가 켜져 있어야 한다(이 상자의 설정 파일과 무관하게).
    view.config.mouse = true;
    (view, tx, sent)
}

fn layout_one_pane() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true}]
    }))
    .unwrap()
}

/// 서버가 내는 status — 표면(설정 줄 + 선택지 명령의 `state` 칸)과 지금 값들.
///
/// `values` 는 (줄 키, 값) — 값을 그 줄의 status 칸 모양으로 싣는다(`bool` 줄은 참거짓 · `enum` 줄은
/// 글자 그대로 · 서버 `_status_msg` 가 싣는 모양). 값을 안 준 줄은 칸을 안 싣는다(= 아직 모른다).
fn status(values: &[(&str, &str)]) -> ServerMessage {
    let fx = fixture();
    let rows: Vec<Value> = fx.as_object().unwrap().values().map(|f| f["row"].clone()).collect();
    let options: Vec<Value> = fx
        .as_object()
        .unwrap()
        .iter()
        .map(|(key, f)| {
            serde_json::json!({
                "name": key,
                "choices": f["choices"].as_array().unwrap().iter()
                    .map(|c| serde_json::json!([c, c])).collect::<Vec<_>>(),
                "state": f["state"],
            })
        })
        .collect();
    let mut msg = serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "하나", "active": true}],
        "plugin_surface": {
            "commands": [], "noarg": [], "menu_items": [],
            "settings": rows, "setting_cats": ["Claude"], "command_options": options,
        },
    });
    for (key, value) in values {
        let f = &fx[*key];
        let state = f["state"].as_str().unwrap();
        msg[state] = if f["type"] == "bool" {
            Value::Bool(*value == "on")
        } else {
            Value::String((*value).to_owned())
        };
    }
    serde_json::from_value(msg).unwrap()
}

/// 설정 판에서 그 키의 줄 번호 — 줄 번호가 아니라 **키로** 찾는다(client/CLAUDE.md §슬라이스).
fn row_of(view: &SessionView, key: &str) -> usize {
    (0..view.screens.surface().settings_len())
        .find(|row| {
            matches!(view.screens.surface().setting_at(*row),
                Some(base::SettingRef::Feature(s)) if s.key == key)
        })
        .unwrap_or_else(|| panic!("설정 판에 서버 표면 줄 `{key}` 가 없다"))
}

/// 값 `cur` 를 아는 뷰에 설정 판을 열고 그 줄에 커서를 둔다. 보낸 것은 비워 둔다.
fn settings_on(key: &str, cur: Option<&str>) -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Sent, usize) {
    let (mut view, tx, sent) = harness();
    let values: Vec<(&str, &str)> = cur.map(|c| vec![(key, c)]).unwrap_or_default();
    for msg in [layout_one_pane(), status(&values)] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view.open_settings();
    let row = row_of(&view, key);
    view.screens.select_row(row);
    view.pump_headless();
    sent.lock().unwrap().clear();
    (view, tx, sent, row)
}

fn sent_frames(sent: &Sent) -> Vec<Value> {
    sent.lock()
        .unwrap()
        .iter()
        .map(|o| {
            let mut frame = o.to_frame();
            frame.as_object_mut().unwrap().remove("t");
            frame
        })
        .collect()
}

fn choices_of(f: &Value) -> Vec<String> {
    f["choices"].as_array().unwrap().iter().map(|c| c.as_str().unwrap().to_owned()).collect()
}

/// 그 줄의 지금 값(판이 그리는 값 — `render_settings` 가 같은 함수를 부른다).
fn row_value(view: &SessionView, key: &str) -> Option<String> {
    let row = row_of(view, key);
    match view.screens.surface().setting_at(row) {
        Some(base::SettingRef::Feature(s)) => view.feature_setting_current(s),
        _ => None,
    }
}

/// ★ 본 오라클 — 세 줄 × 값마다 × 네 길(`→` · `Enter` · `←` · 값 낱말 클릭)이 정본의 프레임을 낸다.
#[test]
fn every_feature_setting_sends_the_canon_frame_from_the_settings_screen() {
    let fx = fixture();
    let rows = fx.as_object().expect("feature_server_frames");
    assert!(rows.len() >= 3, "기능 줄이 {} 개뿐이다 — 픽스처를 다시 뽑을 것", rows.len());
    let mut wrong = Vec::new();
    let mut measured = 0;
    for (key, f) in rows {
        let choices = choices_of(f);
        let len = choices.len();
        for (i, value) in choices.iter().enumerate() {
            let want = f["frames"][value].clone();
            let prev = &choices[(i + len - 1) % len];
            let next = &choices[(i + 1) % len];
            // (길 이름, 시작 값, 누를 것)
            let paths: [(&str, &str, Option<Key>); 4] = [
                ("→", prev, Some(Key::Right)),
                ("Enter", prev, Some(Key::Enter)),
                ("←", next, Some(Key::Left)),
                ("클릭", if prev == value { next } else { prev }, None),
            ];
            for (path, start, key_press) in paths {
                let (mut view, _tx, sent, row) = settings_on(key, Some(start));
                assert_eq!(row_value(&view, key).as_deref(), Some(start), "{key}: 시작 값이 안 섰다");
                match key_press {
                    Some(k) => {
                        view.handle_key(k, Mods::NONE);
                    }
                    None => {
                        view.panel_click(base::PanelTarget::SettingChoice { row, index: i });
                    }
                }
                view.pump_headless();
                measured += 1;
                let got = sent_frames(&sent);
                if got != vec![want.clone()] {
                    wrong.push(format!("{key}={value} ({path}, {start}에서): 정본 {want} · 우리 {got:?}"));
                }
                // 줄 값이 그 자리에서 바뀐다(정본 `_cycle` 의 `_vals[key] = val`).
                if row_value(&view, key).as_deref() != Some(value.as_str()) {
                    wrong.push(format!(
                        "{key}={value} ({path}): 줄 값이 {:?} 로 남았다",
                        row_value(&view, key)
                    ));
                }
                // 취소·포커스: 판은 그대로, 커서는 그 줄(정본 `_cycle` 은 `dismiss` 를 안 한다).
                if view.screens.top() != Some(Screen::Settings) || view.screens.selected() != row {
                    wrong.push(format!(
                        "{key}={value} ({path}): 판·커서가 움직였다 — {:?} · {}",
                        view.screens.top(),
                        view.screens.selected()
                    ));
                }
            }
        }
    }
    assert!(measured >= 28, "잰 경우가 {measured} 개뿐이다");
    assert!(wrong.is_empty(), "설정 판의 Claude 줄이 정본과 다르게 군다:\n  {}", wrong.join("\n  "));
}

/// 지금 값을 모르면(그 status 칸이 아직 안 왔다) 정본 `_cycle` 처럼 앞으로는 첫 값, 뒤로는 끝 값.
#[test]
fn an_unknown_value_steps_like_the_canon_cycle() {
    for (key, f) in fixture().as_object().unwrap() {
        let choices = choices_of(f);
        for (k, want) in [(Key::Right, &choices[0]), (Key::Left, &choices[choices.len() - 1])] {
            let (mut view, _tx, sent, _row) = settings_on(key, None);
            assert_eq!(row_value(&view, key), None, "{key}: 모르는 값인데 값이 섰다");
            view.handle_key(k, Mods::NONE);
            view.pump_headless();
            assert_eq!(sent_frames(&sent), vec![f["frames"][want].clone()], "{key} {k:?}");
        }
    }
}

/// 지금 값을 다시 찍으면 아무것도 안 나간다(코어 `setting_pick_at` 과 같은 규칙).
#[test]
fn clicking_the_current_value_sends_nothing() {
    for (key, f) in fixture().as_object().unwrap() {
        let choices = choices_of(f);
        let (mut view, _tx, sent, row) = settings_on(key, Some(&choices[0]));
        view.panel_click(base::PanelTarget::SettingChoice { row, index: 0 });
        view.pump_headless();
        assert!(sent_frames(&sent).is_empty(), "{key}: 지금 값을 찍었는데 {:?}", sent_frames(&sent));
    }
}

/// 서버 회신이 줄 값을 덮는다 — 값의 권위는 서버다(낙관적으로 세운 값은 그때까지만이다).
#[test]
fn the_server_echo_overrides_the_optimistic_value() {
    let (mut view, tx, _sent, _row) = settings_on("claude-auto-redraw", Some("off"));
    view.handle_key(Key::Right, Mods::NONE);
    view.pump_headless();
    assert_eq!(row_value(&view, "claude-auto-redraw").as_deref(), Some("idle"));
    tx.send(LinkEvent::Message(Box::new(status(&[("claude-auto-redraw", "corruption")])))).unwrap();
    view.pump_headless();
    assert_eq!(row_value(&view, "claude-auto-redraw").as_deref(), Some("corruption"));
}

/// `Esc` 는 판을 닫고 아무것도 안 보낸다(정본 `on_key` 의 `escape` → `dismiss(None)`).
#[test]
fn escape_closes_without_sending() {
    let (mut view, _tx, sent, _row) = settings_on("prompt-clear", Some("off"));
    view.handle_key(Key::Escape, Mods::NONE);
    view.pump_headless();
    assert_ne!(view.screens.top(), Some(Screen::Settings));
    assert!(sent_frames(&sent).iter().all(|f| f["action"] != "set_prompt_clear"));
}

/// 설정 판을 한 프레임 그려 그려진 글자를 돌려준다(헤드리스 — `session_view_tests::painted_scene_with_link`
/// 와 같은 절차).
fn painted_settings(values: Vec<(&'static str, &'static str)>) -> Vec<String> {
    use warpui::platform::WindowStyle;
    use warpui::{EntityIdSet, Presenter, WindowInvalidation};
    warpui::App::test((), |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        for msg in [layout_one_pane(), status(&values)] {
            tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
        }
        view.pump_headless();
        view.open_settings();
        // Claude 분류의 첫 줄로 — 사람의 손(`Tab` = 다음 분류, 그 분류를 창 맨 위로 굴린다)으로 간다.
        // 그 분류가 창 안에 서야 그려진다.
        let row = ["claude-auto-yes", "claude-auto-redraw", "prompt-clear"]
            .iter()
            .map(|k| row_of(&view, k))
            .min()
            .unwrap();
        for _ in 0..12 {
            if view.screens.selected() == row {
                break;
            }
            view.handle_key(Key::Tab, Mods::NONE);
            view.pump_headless();
        }
        assert_eq!(view.screens.selected(), row, "Tab 으로 Claude 분류에 못 갔다");
        let (window_id, _handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let mut presenter = Presenter::new(window_id);
        let mut updated = EntityIdSet::default();
        updated.insert(app.root_view_id(window_id).unwrap());
        let invalidation = WindowInvalidation { updated, ..Default::default() };
        app.update(move |ctx| {
            presenter.invalidate(invalidation, ctx);
            let scene = presenter.build_scene(vec2f(800., 600.), 1., None, ctx);
            scene.painted_texts().map(|t| t.text.clone()).collect()
        })
    })
}

/// 그림까지 — 지금 값을 알면 세 줄 어디에도 `(미상)` 이 안 그려진다(호출부 `render_settings` 가
/// 값을 실제로 넘기나 · 헬퍼만 재면 호출을 지워도 통과한다 — 루트 CLAUDE.md «표시 기능은 호출부까지»).
#[test]
fn the_settings_screen_draws_the_known_value() {
    let unknown = format!("({})", base::i18n::tc("setting", "미상(서버)"));
    let before = painted_settings(vec![]);
    assert!(
        before.iter().any(|t| t.contains("auto 모드에서 yes/no 자동")),
        "Claude 줄이 창 안에 안 그려졌다 — 오라클이 아무것도 안 잰다: {before:?}"
    );
    let n_before = before.iter().filter(|t| **t == unknown).count();
    assert!(n_before >= 3, "모를 때는 세 줄이 `(미상)` 이어야 한다 — {n_before}: {before:?}");
    let after = painted_settings(vec![
        ("claude-auto-yes", "on"),
        ("claude-auto-redraw", "idle"),
        ("prompt-clear", "off"),
    ]);
    let n_after = after.iter().filter(|t| **t == unknown).count();
    assert_eq!(
        n_after,
        n_before - 3,
        "값을 아는데도 `(미상)` 이 남았다 — 판이 status 칸을 안 읽는다: {after:?}"
    );
}
