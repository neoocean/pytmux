//! 릴리스 노트 문서 지음새 적합성(pytmux-843) — 정본 `pytmuxlib/releasenotes.py::doc` 의 답지와 맞댄다.
//!
//! 답지 = `tests/fixtures/release_notes.json`, 생성기 = `client/scripts/gen_about.py`(정본을 직접
//! import). 입력(`data`·`empty_data`)도 그 파일에서 읽으므로 손으로 쓴 기대값이 없다. 입력에는 불신 모양
//! (불·상한 넘는·음수 depth · 비문자열 글 · 제어문자 · 상한 넘는 길이 · dict 아닌 판)이 일부러 실려 있다.

use proto::content::{ClientInfo, DocBlock, KIND_RELEASE_NOTE, doc_for, known_kind, release_notes_doc};
use serde_json::Value;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/release_notes.json")).expect("release_notes.json")
}

fn built(data: &Value, loc: &str) -> Vec<Value> {
    base::i18n::with_locale(loc, || release_notes_doc(data).iter().map(DocBlock::to_json).collect())
}

#[test]
fn doc_matches_the_canon_fixture_in_both_locales() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let want = f["docs"][loc].as_array().expect("docs");
        assert!(want.len() > 15, "{loc}: 답지가 비었다");
        assert_eq!(&built(&f["data"], loc), want, "{loc}: 정본 doc() 과 다르다");
    }
}

#[test]
fn empty_versions_match_the_canon_message_and_site_link() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let want = f["empty_docs"][loc].as_array().expect("empty_docs");
        assert_eq!(want.len(), 2);
        assert_eq!(&built(&f["empty_data"], loc), want, "{loc}");
    }
}

#[test]
fn headings_keep_the_data_order_newest_first() {
    let f = fixture();
    let heads: Vec<String> = release_notes_doc(&f["data"])
        .into_iter()
        .filter_map(|b| if let DocBlock::Heading(h) = b { Some(h) } else { None })
        .collect();
    assert_eq!(heads[0], "2026-12-07  월요일");
    assert_eq!(heads[1], "2026-06-03");
    assert!(heads[2].starts_with("2026-06-02  "));
    let dates: Vec<&str> = heads.iter().filter(|h| !h.is_empty()).map(|h| &h[..10]).collect();
    let mut sorted = dates.clone();
    sorted.sort_by(|a, b| b.cmp(a));
    assert_eq!(dates, sorted, "제목이 최신이 위 차례가 아니다");
}

#[test]
fn the_view_dispatches_by_kind() {
    let f = fixture();
    assert!(known_kind(KIND_RELEASE_NOTE) && known_kind("about") && !known_kind("release-notes"));
    let ci = ClientInfo::default();
    assert_eq!(doc_for(KIND_RELEASE_NOTE, &f["data"], &ci), release_notes_doc(&f["data"]));
    assert_eq!(doc_for("about", &f["data"], &ci), proto::content::doc(&f["data"], &ci));
    assert!(doc_for("nope", &f["data"], &ci).is_empty());
}
