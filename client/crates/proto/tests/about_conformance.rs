//! about 문서 지음새 적합성(pytmux-746 · 마크다운 pytmux-844) — 정본 `pytmuxlib/about.py::doc` 의 답지와 맞댄다.
//!
//! 답지 = `tests/fixtures/about.json`, 생성기 = `client/scripts/gen_about.py`(정본을 직접 import).
//! 입력(`data`·`client_info`)도 그 파일에서 읽으므로 손으로 쓴 기대값이 없다.
//!
//! 맞대는 것 둘: ⑴ 지은 **마크다운 글**이 정본과 같은가 ⑵ 그 글을 폭 다섯에서 **접은 줄**이 정본
//! `mdtext.fold` 와 같은가(ko/en 둘 다). **뺀 것(클라 고유)**: GUI 의 «이 클라이언트» 크레이트 표와
//! 「전문은 이진 옆」 줄 — 픽스처의 `client_info` 에 `deps` 가 없어 정본도 그 절을 안 짓는다.
//! 그 클라 고유 절은 마지막 시험이 따로(공통 절 뒤에 붙고 앞은 안 바뀌는지) 잰다.

#[path = "common/markdown.rs"]
mod markdown;

use markdown::{assert_folds, roles_in};
use proto::content::{ClientInfo, doc, fold_md};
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

fn built(f: &Value, loc: &str, ci: &ClientInfo) -> String {
    base::i18n::with_locale(loc, || doc(&f["data"], ci))
}

#[test]
fn doc_matches_the_canon_fixture_in_both_locales() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let want = f["docs"][loc].as_str().expect("docs");
        assert!(want.lines().count() > 40, "{loc}: 답지가 비었다");
        assert_eq!(built(&f, loc, &client_info(&f)), want, "{loc}: 정본 doc() 과 다르다");
    }
}

#[test]
fn folds_match_the_canon_at_every_width_in_both_locales() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let md = built(&f, loc, &client_info(&f));
        assert_folds(&md, &f["folds"][loc], &format!("about/{loc}"));
    }
}

#[test]
fn the_folded_doc_uses_the_roles_the_view_draws() {
    // 공허 통과 방지: 답지가 실제로 표 이름 칸·링크·코드 블록·머리 있는 표를 싣는지.
    let f = fixture();
    let roles = roles_in(&f["folds"]["ko"]["80"]);
    for want in ["heading", "key", "value", "link", "pre", "th", "td", "dim"] {
        assert!(roles.contains(want), "답지에 {want} 역할이 없다: {roles:?}");
    }
    // 링크는 주소를 지닌다(GUI 의 누르기가 이것을 쓴다).
    let lines = fold_md(&built(&f, "ko", &client_info(&f)), 80);
    let links: Vec<&str> =
        lines.iter().flatten().filter_map(|s| s.url.as_deref()).collect();
    assert!(links.contains(&"https://pytmux.woojinkim.org/") && links.contains(&"mailto:me@woojinkim.org"));
}

#[test]
fn section_headings_keep_the_canon_order() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let heads = |md: &str| -> Vec<String> {
            md.lines().filter(|l| l.starts_with("# ")).map(str::to_owned).collect()
        };
        let want = heads(f["docs"][loc].as_str().unwrap());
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
    assert!(with.starts_with(&plain), "공통 절이 바뀌었다");
    let tail: Vec<&str> = with[plain.len()..].lines().collect();
    assert!(tail.len() > 3);
    assert_eq!(tail[..2], ["", "이 클라이언트"]);
    assert!(tail[2].starts_with("| 이름 |") && tail[3] == "|---|---|---|");
    assert_eq!(*tail.last().unwrap(), "note");
}
