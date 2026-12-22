//! 화면 판독을 정본과 대조한다. 기대값은 `scripts/gen_srv_claude_fixture.py` 가 정본을 불러 쓴 것이다.

use std::collections::BTreeMap;

use chrono::NaiveDateTime;
use serde_json::{Map, Value, json};
use server::features::claude::{marks, pytext, rx::Rx, state, usage};

fn fixture(name: &str) -> Value {
    let path = format!("{}/tests/fixtures/claude/{name}", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(&path).expect(&path)).expect("json")
}

fn list<'a>(v: &'a Value, key: &str) -> &'a [Value] {
    v[key].as_array().map(Vec::as_slice).expect(key)
}

fn read(text: &str) -> Map<String, Value> {
    let acct = usage::account(text);
    let v = json!({
        "limit": state::limit(text), "busy": state::busy_signal(text),
        "state": state::state(text).map(state::State::as_str), "interrupted": state::interrupted(text),
        "hardstop": state::context_hardstop(text), "usage": usage::usage(text),
        "running": usage::running_tokens(text), "model": usage::model(text),
        "badge": usage::model_badge(text), "ctx": usage::context_pct(text),
        "feedback": state::feedback_prompt(text), "welcome": state::has_welcome(text),
        "managed": state::managed_settings_yes(text), "auto_yes": state::auto_yes_ready(text),
        "account": acct.map(|a| json!([a.full, a.alias])), "prompt": marks::prompt(text),
        "marks": marks::prompt_marks(&pytext::splitlines(text)), "panel": marks::select_panel(text),
        "awaiting": state::awaiting_answer(text), "perm": state::perm_mode(text, false),
        "perm_tail": state::perm_mode(text, true),
    });
    let Value::Object(all) = v else { unreachable!() };
    let mut loud: Map<String, Value> =
        all.into_iter().filter(|(_, v)| !v.is_null() && *v != json!(false) && *v != json!([])).collect();
    loud.insert("tail".into(), json!(state::footer_tail(text, 2)));
    loud
}

#[test]
fn every_screen_reads_like_the_canonical_parser() {
    let fx = fixture("screens.json");
    let mut seen: BTreeMap<String, usize> = BTreeMap::new();
    let mut bad = Vec::new();
    for c in list(&fx, "cases") {
        let text = c["text"].as_str().unwrap();
        let got = read(text);
        for k in got.keys() {
            *seen.entry(k.clone()).or_default() += 1;
        }
        if Value::Object(got.clone()) != c["want"] {
            bad.push(format!("[{}] {text:?}\n  got  {}\n  want {}", c["src"], json!(got), c["want"]));
        }
    }
    assert!(bad.is_empty(), "{} 건이 정본과 다르다\n{}", bad.len(), bad[..bad.len().min(12)].join("\n"));
    // 말뭉치가 비면 위 단언은 저절로 참이다 — 판독마다 실제로 걸린 화면이 있어야 한다.
    assert_eq!(seen.len(), 22, "한 번도 안 걸린 판독이 있다: {seen:?}");
    let real = list(&fx, "cases").iter().filter(|c| c["src"].as_str().unwrap().starts_with("real:")).count();
    assert!(real >= 11, "실제 화면 표본이 줄었다: {real}");
}

#[test]
fn reset_times_and_unknown_format_match() {
    let fx = fixture("misc.json");
    let parse = |s: &str| s.parse::<NaiveDateTime>().unwrap();
    for r in list(&fx, "resets") {
        let got = usage::parse_reset(r[1].as_str().unwrap(), parse(r[0].as_str().unwrap()));
        assert_eq!(got, r[2].as_str().map(parse), "{r}");
    }
    for c in list(&fx, "fmt_unknown") {
        let a = &c[0];
        let f = |i: usize| a[i].as_f64().unwrap();
        let got = state::fmt_unknown_update(a[0].as_f64(), a[1] == true, a[2] == true, f(3), f(4));
        assert_eq!(json!([got.0, got.1]), c[1], "{a}");
    }
}

#[test]
fn reset_timestamp_is_local_time() {
    let now: NaiveDateTime = "2026-12-23T10:00:00".parse().unwrap();
    let ts = usage::parse_reset_ts("3pm", now).unwrap();
    let back = chrono::DateTime::from_timestamp(ts as i64, 0).unwrap().with_timezone(&chrono::Local);
    assert_eq!(back.naive_local(), "2026-12-23T15:00:00".parse::<NaiveDateTime>().unwrap());
}

#[test]
fn extra_model_families_are_literal_names() {
    let rx = usage::build_model_rx(" Muse , a.b ,");
    assert_eq!(usage::model_in(&rx, "Muse 7.1 (1M context)", true).as_deref(), Some("muse-7.1"));
    assert_eq!(usage::model_in(&rx, "a.b 2", false).as_deref(), Some("a.b-2"));
    assert_eq!(usage::model_in(&rx, "axb 2", false), None);
}

#[test]
fn hostile_screens_stay_linear() {
    // 되짚기가 폭주하면 여기서 분 단위로 선다(정본 §5.9 의 부류).
    for unit in ["9", "a", " ", "…", "❯", "a@", "Do you want to ", "1 ", "limit "] {
        let text = unit.repeat(20_000 / unit.chars().count());
        let _ = read(&text);
    }
}

#[test]
fn regex_engine_follows_python_rules() {
    let find = |p: &str, f: &str, s: &str| {
        let src: Vec<char> = s.chars().collect();
        Rx::parse(p, f).unwrap().search(&src).map(|m| (m.start(), m.end(), m.text(1, &src)))
    };
    assert_eq!(find("(a+?)b", "", "xaab"), Some((1, 4, Some("aa".into()))));
    assert_eq!(find("(a|ab)(?:c|bcd)", "", "abcd"), Some((0, 4, Some("a".into()))));
    assert_eq!(find("(?<!x)a(?!b)", "", "xaabac"), Some((4, 5, None)));
    assert_eq!(find("a$", "", "a\n"), Some((0, 1, None)));
    assert_eq!(find("a$", "", "a\nb"), None);
    assert_eq!(find("(?:x{2,3}){2}", "", "xxxxxxx"), Some((0, 6, None)));
    assert_eq!(find("^b", "", "ab"), None);
    assert_eq!(find(".", "", "\n"), None);
    assert_eq!(find(".", "s", "\n"), Some((0, 1, None)));
    assert_eq!(find("(?:a*)*b", "", "aaaa"), None);
    for bad in ["(", "a)", "[a", r"\q", "(?!ab)", "a{2"] {
        assert!(Rx::parse(bad, "").is_err(), "{bad}");
    }
}