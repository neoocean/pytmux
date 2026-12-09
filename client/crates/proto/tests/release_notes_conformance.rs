//! 릴리스 노트 문서 지음새 적합성(pytmux-843 · 마크다운 pytmux-844) — 정본 `pytmuxlib/releasenotes.py::doc`
//! 의 답지와 맞댄다.
//!
//! 답지 = `tests/fixtures/release_notes.json`, 생성기 = `client/scripts/gen_about.py`(정본을 직접
//! import). 입력(`data`·`empty_data`)도 그 파일에서 읽으므로 손으로 쓴 기대값이 없다. 입력에는 불신 모양
//! (불·상한 넘는·음수 depth · 비문자열 글 · 제어문자 · 상한 넘는 길이 · dict 아닌 판 · 줄바꿈 든 `md` ·
//! 문자열 아닌 `notes_md`)이 일부러 실려 있다. 맞대는 것은 지은 마크다운 글과, 그 글을 폭 다섯에서 접은 줄이다.

#[path = "common/markdown.rs"]
mod markdown;

use markdown::{assert_folds, roles_in};
use proto::content::{ClientInfo, KIND_RELEASE_NOTE, doc_for, known_kind, release_notes_doc};
use serde_json::Value;

fn fixture() -> Value {
    serde_json::from_str(include_str!("fixtures/release_notes.json")).expect("release_notes.json")
}

fn built(data: &Value, loc: &str) -> String {
    base::i18n::with_locale(loc, || release_notes_doc(data))
}

#[test]
fn doc_matches_the_canon_fixture_in_both_locales() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let want = f["docs"][loc].as_str().expect("docs");
        assert!(want.lines().count() > 15, "{loc}: 답지가 비었다");
        assert_eq!(built(&f["data"], loc), want, "{loc}: 정본 doc() 과 다르다");
    }
}

#[test]
fn folds_match_the_canon_at_every_width_in_both_locales() {
    let f = fixture();
    for loc in ["ko", "en"] {
        assert_folds(&built(&f["data"], loc), &f["folds"][loc], &format!("release-note/{loc}"));
    }
    // 공허 통과 방지: 서버가 준 마크다운(굵게·코드·링크)이 답지에 실제로 실려 있다.
    let roles = roles_in(&f["folds"]["ko"]["80"]);
    for want in ["heading", "text", "bold", "code", "link"] {
        assert!(roles.contains(want), "답지에 {want} 역할이 없다: {roles:?}");
    }
}

#[test]
fn empty_versions_match_the_canon_message_and_site_link() {
    let f = fixture();
    for loc in ["ko", "en"] {
        let want = f["empty_docs"][loc].as_str().expect("empty_docs");
        assert_eq!(want.lines().count(), 2);
        assert_eq!(built(&f["empty_data"], loc), want, "{loc}");
    }
}

#[test]
fn headings_keep_the_data_order_newest_first() {
    let f = fixture();
    let md = release_notes_doc(&f["data"]);
    let heads: Vec<&str> = md.lines().filter_map(|l| l.strip_prefix("# ")).collect();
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
