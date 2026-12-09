//! 한정 마크다운 적합성(pytmux-844) — 정본 `pytmuxlib/mdtext.py` 의 답지와 맞댄다.
//!
//! 답지 = `tests/fixtures/markdown.json`, 생성기 = `client/scripts/gen_about.py`(정본 `mdtext` 를 직접 import).
//! 사례(굵게·코드·링크·escape·제목·구분선·목록 깊이·표·코드 블록·불신 모양)마다 폭 다섯에서 접은 줄을
//! 맞대고, 짓는 쪽(`escape` · `code_line`)도 맞댄다. 손으로 쓴 기대값은 없다.

#[path = "common/markdown.rs"]
mod markdown;

use markdown::{assert_folds, roles_in};
use proto::content::{code_line, escape};
use serde_json::Value;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/markdown.json")).expect("markdown.json")
}

#[test]
fn every_case_folds_like_the_canon_at_every_width() {
    let f = fixture();
    let cases = f["cases"].as_array().expect("cases");
    assert!(cases.len() >= 20, "사례가 모자란다");
    for (i, c) in cases.iter().enumerate() {
        let md = c["md"].as_str().expect("md");
        assert_folds(md, &c["folds"], &format!("사례 {i} {:?}", md.chars().take(40).collect::<String>()));
    }
}

#[test]
fn the_cases_cover_every_role() {
    // 공허 통과 방지: 답지가 역할 전부를 싣고 있어야 위 시험이 그 해석을 잰다.
    let f = fixture();
    let mut roles = std::collections::BTreeSet::new();
    for c in f["cases"].as_array().unwrap() {
        roles.extend(roles_in(&c["folds"]["80"]));
    }
    for want in ["heading", "text", "bold", "code", "pre", "link", "key", "value", "th", "td", "dim"] {
        assert!(roles.contains(want), "답지에 {want} 역할이 없다: {roles:?}");
    }
}

#[test]
fn escape_matches_the_canon() {
    let f = fixture();
    let rows = f["escape"].as_array().expect("escape");
    assert!(rows.len() >= 10);
    for r in rows {
        assert_eq!(escape(r["in"].as_str().unwrap()), r["out"].as_str().unwrap(), "{}", r["in"]);
    }
}

#[test]
fn code_line_matches_the_canon() {
    let f = fixture();
    for r in f["code_line"].as_array().expect("code_line") {
        assert_eq!(code_line(r["in"].as_str().unwrap()), r["out"].as_str().unwrap(), "{}", r["in"]);
    }
}
