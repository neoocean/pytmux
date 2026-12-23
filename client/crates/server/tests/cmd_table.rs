//! 명령 표·옵션·이름 표를 정본과 **전수** 대조한다. 픽스처는 `client/scripts/gen_srv_cmd_fixture.py`.

use std::collections::BTreeSet;

use serde_json::{Value, json};
use server::cmd::control::words;
use server::cmd::options::{Kind, SPECS, WINDOW_SIZES};
use server::cmd::{CORE_ACTIONS, Options, UNIMPLEMENTED, names, table};
use server::tree::WindowSize;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/cmd/cmd.json")).expect("픽스처를 못 읽는다")
}

fn arr<'a>(v: &'a Value, key: &str) -> &'a Vec<Value> {
    v[key].as_array().unwrap_or_else(|| panic!("{key} 가 배열이 아니다"))
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array().unwrap().iter().map(|s| s.as_str().unwrap().to_string()).collect()
}

#[test]
fn every_action_has_the_same_disposition() {
    let f = fixture();
    let mine: serde_json::Map<String, Value> =
        table::TABLE.iter().map(|r| (r.action.into(), r.disposition.as_str().into())).collect();
    assert_eq!(mine.len(), table::TABLE.len(), "이름이 겹친다");
    assert_eq!(Value::Object(mine), f["table"]);
}

/// 칸 목록은 클라가 쓰는 픽스처(정본 핸들러의 소스를 긁은 것)와 같아야 한다.
#[test]
fn every_action_reads_the_same_keys() {
    let text = include_str!("../../proto/tests/fixtures/commands.json");
    let f: Value = serde_json::from_str(text).unwrap();
    for r in table::TABLE {
        assert_eq!(json!(r.keys), f["payload_keys"][r.action], "{}", r.action);
    }
}

/// 안 옮긴 것은 여기 적힌 것뿐이다. 줄이려면 `UNIMPLEMENTED` 와 이 목록을 함께 고친다.
#[test]
fn the_unimplemented_list_is_pinned() {
    let pinned = "request_mdir_list request_mdir_op request_mdir_view request_mdir_arc \
                  request_nc_list request_nc_find request_p4_changes request_p4_describe";
    assert_eq!(UNIMPLEMENTED, pinned.split_whitespace().collect::<Vec<_>>());
    // 화면이 있어야 해서 실제 서버로 잰다(`cmd_rest.rs`).
    let core = "search search_all search_goto claude_exact fold prompt_sel prompt_edit_op \
                set_claude_perm_mode refresh_usage jump_prompt pc_queue_add pc_queue_clear \
                ph_scroll_to namesync_get claude_list_sessions claude_resume_session";
    assert_eq!(CORE_ACTIONS.to_vec(), core.split_whitespace().collect::<Vec<_>>());
    // `ime-fix` 는 코어가 표보다 먼저 받는다(`feat_ime.rs`).
    let skipped = |a: &str| a == "ime-fix" || UNIMPLEMENTED.contains(&a) || CORE_ACTIONS.contains(&a);
    for a in UNIMPLEMENTED.iter().chain(&CORE_ACTIONS) {
        assert!(table::find(a).is_some(), "표에 없는 이름 {a}");
    }
    // 나머지는 전부 정본과 견준 사례가 있다.
    let f = fixture();
    let seen: BTreeSet<String> = strings(&f["exercised"]).into_iter().collect();
    let want: BTreeSet<String> = table::TABLE
        .iter()
        .map(|r| r.action.to_string())
        .filter(|a| !skipped(a))
        .collect();
    assert_eq!(seen, want);
}

#[test]
fn option_specs_cover_everything_the_original_saves() {
    let f = fixture();
    let empty = arr(&f, "loads").iter().find(|c| c["in"] == json!({})).unwrap();
    assert_eq!(Options::default().to_json(), empty["out"], "기본값");

    let nested = |want: bool| SPECS.iter().filter(move |s| s.nested == want).map(|s| s.key);
    let mut top: Vec<String> = strings(&f["persisted"]);
    top.push("remote_allowed_hosts".into());
    assert_eq!(nested(false).collect::<Vec<_>>(), top);
    let po = empty["out"]["plugin_opts"].as_object().unwrap();
    assert_eq!(nested(true).collect::<BTreeSet<_>>(), po.keys().map(String::as_str).collect());

    let known = strings(&f["controls"]);
    for s in SPECS {
        let v = Options::default().get(s.key).expect("값이 없다");
        let ok = match s.kind {
            Kind::Bool => v.is_boolean(),
            Kind::Choice(list) => list.contains(&v.as_str().unwrap()),
            Kind::Int(lo, hi) => (lo..=hi).contains(&v.as_i64().unwrap()),
            Kind::Text => v.is_string(),
            Kind::Hosts | Kind::Rules => v.is_array(),
        };
        assert!(ok, "{}: {v}", s.key);
        assert!(s.action.is_none_or(|a| table::find(a).is_some()), "{}", s.key);
        assert!(s.controls.iter().all(|c| known.iter().any(|k| k == c)), "{}", s.key);
    }
    let modes: Vec<&str> = WindowSize::MODES.iter().map(|m| m.as_str()).collect();
    assert_eq!(modes, WINDOW_SIZES);
}

#[test]
fn option_files_load_and_save_like_the_original() {
    let f = fixture();
    for case in arr(&f, "loads") {
        let got = Options::load(&case["in"]);
        assert_eq!(got.options.to_json(), case["out"], "{}", case["in"]);
        assert_eq!(got.save, case["save"] == true, "저장 {}", case["in"]);
        let rules = got.retired_rules.map(|t| t + "\n");
        assert_eq!(json!(rules), case["retired"], "은퇴한 규칙 {}", case["in"]);
        // 저장한 것을 다시 읽으면 그대로다.
        let again = Options::load(&case["out"]);
        assert_eq!((again.options.to_json(), again.save), (case["out"].clone(), false));
    }
}

#[test]
fn broken_option_files_do_not_stop_the_server() {
    // 정본은 이 둘에서 기동하다 죽는다.
    let base = Options::default();
    assert_eq!(Options::load(&json!({"plugin_opts": "x"})).options, base);
    assert_eq!(Options::load(&json!({"remote_allowed_hosts": 5})).options, base);
}

#[test]
fn plugin_names_map_to_the_same_action() {
    let f = fixture();
    for row in arr(&f, "names") {
        let (name, args) = (row[0].as_str().unwrap(), strings(&row[1]));
        let got = names::to_action(name, &args).map(|(a, kw)| json!([a, kw]));
        assert_eq!(json!(got), row[2], "{name} {args:?}");
    }
    assert!(names::to_action("ncd", &[]).is_none());
    for name in strings(&f["retired_names"]) {
        assert!(names::is_retired(&name) && names::is_retired(&format!(" {} ", name.to_uppercase())));
    }
}

#[test]
fn control_lines_split_like_shlex() {
    let f = fixture();
    for row in arr(&f, "shlex") {
        assert_eq!(json!(words(row[0].as_str().unwrap())), row[1], "{}", row[0]);
    }
}
