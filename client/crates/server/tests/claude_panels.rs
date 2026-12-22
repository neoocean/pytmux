//! 누르는 자리 · 배지 · 판 · 패널 상태를 정본과 대조한다. 기대값은 `scripts/gen_srv_claude_fixture.py` 가 쓴다.

use std::path::Path;

use base::i18n::with_locale;
use serde_json::{Value, json};
use server::features::claude::footerzones::{ZoneEffect, ZoneKind, scan_pane};
use server::features::claude::panestate::ClaudePane;
use server::features::claude::screenspec::{self, Action};
use server::features::claude::state::State;
use server::features::claude::statusbadges;

fn fixture() -> Value {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/claude/panels.json");
    serde_json::from_str(&std::fs::read_to_string(path).expect(path)).expect("json")
}

fn arr(v: &Value) -> &[Value] {
    v.as_array().expect("배열")
}

fn strings(v: &Value) -> Vec<String> {
    arr(v).iter().map(|s| s.as_str().unwrap().to_owned()).collect()
}

fn text(v: &Value) -> &str {
    v.as_str().unwrap()
}

#[test]
fn footer_zones_land_on_the_same_cells() {
    let fx = &fixture()["zones"];
    let mut found = [0; 3];
    for c in arr(&fx["cases"]) {
        let b: Vec<i64> = arr(&c["box"]).iter().map(|n| n.as_i64().unwrap()).collect();
        let got = scan_pane(&strings(&c["lines"]), (b[0], b[1], b[2], b[3]));
        for z in &got {
            found[ZoneKind::PRIORITY.iter().position(|k| *k == z.kind).unwrap()] += 1;
        }
        let got: Vec<Value> = got.iter().map(|z| json!([z.kind.as_str(), z.x0, z.x1, z.y])).collect();
        assert_eq!(json!(got), c["want"], "{c}");
    }
    assert!(found.iter().all(|n| *n > 10), "{found:?}");
    for kind in ZoneKind::PRIORITY {
        let (table, value) = match kind.effect() {
            ZoneEffect::Open(name) => ("opens", name),
            ZoneEffect::Send(keys) => ("sends", keys),
        };
        assert_eq!(fx[table][kind.as_str()], value);
    }
}

#[test]
fn badges_match_in_both_languages() {
    for c in arr(&fixture()["badges"]) {
        let got = with_locale(text(&c["locale"]), || statusbadges::badges(&c["fields"]));
        assert_eq!(json!(got), c["want"], "{} {}", c["locale"], c["fields"]);
    }
}

#[test]
fn panels_carry_the_same_spec() {
    let fx = &fixture()["specs"];
    let crates = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let log = std::fs::read_to_string(crates.join("claude/tests/fixtures/session.jsonl")).unwrap();
    let lines: Vec<&str> = log.split_inclusive('\n').collect();
    for c in arr(&fx["queue"]) {
        let selected = usize::try_from(c[2].as_i64().unwrap()).unwrap_or(0);
        assert_eq!(with_locale(text(&c[0]), || screenspec::clear_queue(&strings(&c[1]), selected)), c[3]);
    }
    for c in arr(&fx["perm"]) {
        let got = with_locale(text(&c[0]), || screenspec::perm_mode(c[1].as_str(), c[2].as_bool().unwrap()));
        assert_eq!(got, c[3], "{} {}", c[1], c[2]);
    }
    for c in arr(&fx["rc"]) {
        assert_eq!(with_locale(text(&c[0]), screenspec::remote_control), c[1]);
    }
    let mut longest = 0;
    for c in arr(&fx["detail"]) {
        let part = lines[..c[1].as_u64().unwrap() as usize].concat();
        let got = with_locale(text(&c[0]), || screenspec::detail_lines(&part));
        longest = longest.max(got.len());
        assert_eq!(json!(got), c[2], "{} 줄까지 · {}", c[1], c[0]);
        let spec = with_locale(text(&c[0]), || screenspec::detail(&part));
        assert_eq!(spec["text"], got.join("\n"));
        assert_eq!(spec["note"] == "", !got.is_empty());
    }
    assert!(longest >= 8);
}

#[test]
fn panel_actions_do_the_same_thing() {
    let mut acted = 0;
    for c in arr(&fixture()["specs"]["action"]) {
        let (req, want) = (&c[0], &c[1]);
        let got = screenspec::action(req, req["state"].as_object().unwrap());
        let (calls, selected, t) = match got {
            None => {
                assert!(want.is_null(), "{req}");
                continue;
            }
            Some(Action::Close(_)) => (json!([]), Value::Null, "plugin_screen_close"),
            Some(Action::ClearQueue { row }) => (json!([["clear"]]), json!(row), "plugin_screen"),
            Some(Action::SetPermMode { target: None, .. }) => (json!([]), Value::Null, "plugin_screen_close"),
            Some(Action::SetPermMode { pane, target }) => {
                (json!([["perm", target, pane]]), Value::Null, "plugin_screen_close")
            }
            Some(Action::ToggleRemote { pane }) => (json!([["rc", pane]]), Value::Null, "plugin_screen_close"),
        };
        acted += 1;
        assert_eq!(json!({"calls": calls, "t": t, "selected": selected}), *want, "{req}");
    }
    assert!(acted > 20);
}

#[test]
fn pane_state_survives_a_restart_and_a_new_shell() {
    let fx = &fixture()["pane"];
    let mut pane = ClaudePane::default();
    assert_eq!(pane.to_saved(), fx["fresh"]);
    let mut saved = fx["saved"].clone();
    saved["_tok_state"] = json!(3);
    pane.restore(&saved);
    assert_eq!(pane.claude, Some(State::Busy));
    assert_eq!(pane.to_saved(), fx["restored"]);
    pane.turn_open = true;
    pane.hdr_claude_miss = 2;
    pane.bypass_seen = true;
    pane.reset();
    assert_eq!(pane.to_saved(), fx["after_reset"]);
    assert!(!pane.turn_open && pane.hdr_claude_miss == 0 && pane.bypass_seen);
    let before = pane.clone();
    pane.restore(&Value::Null);
    pane.restore(&json!({"last_prompt": 3, "pending_prompts": "x"}));
    assert_eq!(pane, before);
}
