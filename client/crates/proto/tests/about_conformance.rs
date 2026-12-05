//! about 문서 지음새 적합성(pytmux-746) — 정본 `pytmuxlib/about.py::doc` 의 답지와 맞댄다.
//!
//! 답지 = `tests/fixtures/about.json`, 생성기 = `client/scripts/gen_about.py`(정본을 직접 import).
//! 입력(`data`·`client_info`)도 그 파일에서 읽으므로 손으로 쓴 기대값이 없다.
//!
//! 맞대는 범위: 절 차례 · 이름 · 공통 절의 문구 · ko/en 둘. **뺀 것(클라 고유)**: GUI 의 «이 클라이언트»
//! 크레이트 표와 「전문은 이진 옆」 줄 — 픽스처의 `client_info` 에 `deps` 가 없어 정본도 그 절을 안 짓는다.
//! 그 클라 고유 절은 마지막 시험이 따로(공통 절 뒤에 붙고 앞은 안 바뀌는지) 잰다.

use proto::content::{ClientInfo, DocBlock, doc};
use serde_json::Value;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/about.json")).expect("about.json")
}

fn client_info(f: &Value) -> ClientInfo {
    let c = &f["client_info"];
    ClientInfo {
        version: c["version"].as_str().unwrap().to_owned(),
        build: c["build"].as_str().unwrap().to_owned(),
        uptime: c["uptime"].as_f64(),
        ..Default::default()
    }
}

fn built(f: &Value, loc: &str, ci: &ClientInfo) -> Vec<Value> {
    base::i18n::with_locale(loc, || doc(&f["data"], ci).iter().map(DocBlock::to_json).collect())
}

#[test]
fn doc_matches_the_canon_fixture_in_both_locales() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let want = f["docs"][loc].as_array().expect("docs");
        assert!(want.len() > 20, "{loc}: 답지가 비었다");
        assert_eq!(&built(&f, loc, &client_info(&f)), want, "{loc}: 정본 doc() 과 다르다");
    }
}

#[test]
fn section_headings_keep_the_canon_order() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let heads = |v: &[Value]| -> Vec<String> {
            v.iter()
                .filter(|b| b["type"] == "heading")
                .map(|b| b["text"].as_str().unwrap().to_owned())
                .collect()
        };
        let want = heads(f["docs"][loc].as_array().unwrap());
        assert_eq!(want.len(), 5, "절은 다섯이다");
        assert_eq!(heads(&built(&f, loc, &client_info(&f))), want);
    }
}

#[test]
fn client_only_sections_follow_the_canon_ones_without_changing_them() {
    let f = fixture();
    let plain = built(&f, "ko", &client_info(&f));
    let mut ci = client_info(&f).with_embedded_crates();
    assert!(!ci.deps.is_empty(), "크레이트 표가 비었다");
    ci.deps_note = Some("note".into());
    let with = built(&f, "ko", &ci);
    assert_eq!(&with[..plain.len()], &plain[..], "공통 절이 바뀌었다");
    assert!(with.len() > plain.len() + 3);
    assert_eq!(with[plain.len() + 1]["text"], "이 클라이언트");
    assert_eq!(with.last().unwrap()["text"], "note");
}
