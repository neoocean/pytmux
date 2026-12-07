//! 교차구현 적합성 — OSC 8 하이퍼링크(pytmux-783)를 두 클라가 **같은 칸에 같은 주소로** 짚고,
//! **같은 허용 목록**으로 여나.
//!
//! 픽스처는 정본을 직접 불러 뽑는다(`scripts/gen_links_fixture.py`):
//! - `wire` — 정본 서버(`model.Pane.render`)가 OSC 8 바이트를 먹고 낸 **와이어 행 그대로**.
//!   관문의 printf(`\e]8;;https://example.com\e\\x\e]8;;\e\\`)가 첫 표본이다. 정본이 와이어
//!   모양(키 `ln`)을 바꾸면 여기가 먼저 운다.
//! - `openable` — 정본 TUI 의 `links.is_openable` 이 주소마다 낸 답. 허용 목록이 두 벌로
//!   갈리면 한 클라에서만 열리는 주소가 생긴다 — 허용 목록에서 그 갈림은 곧 통로다.

use proto::{CellStyle, Row, SessionState};
use serde::Deserialize;

#[derive(Deserialize)]
struct Fx {
    wire: Vec<WireCase>,
    openable: Vec<Openable>,
}

#[derive(Deserialize)]
struct WireCase {
    name: String,
    cols: u16,
    /// 와이어 그대로(`[[글, 스타일], …]`) — 서버가 보낸 모양을 그대로 `screen` 에 싣는다.
    row: serde_json::Value,
}

impl WireCase {
    fn runs(&self) -> Row {
        serde_json::from_value(self.row.clone()).expect("와이어 행")
    }
}

#[derive(Deserialize)]
struct Openable {
    url: String,
    ok: bool,
}

fn fixture() -> Fx {
    serde_json::from_str(include_str!("fixtures/links.json"))
        .expect("픽스처를 못 읽었다 — scripts/gen_links_fixture.py 로 다시 뽑을 것")
}

fn state_for(case: &WireCase) -> SessionState {
    let mut state = SessionState::new();
    let w = case.cols;
    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": w, "rows": 2, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": w, "h": 2, "active": true}]
        }))
        .unwrap(),
    );
    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1, "rows": [case.row], "cursor": [0, 0], "wrap": [], "top": 0
        }))
        .unwrap(),
    );
    state
}

fn case<'a>(fx: &'a Fx, name: &str) -> &'a WireCase {
    fx.wire.iter().find(|c| c.name == name).unwrap_or_else(|| panic!("표본 {name} 이 없다"))
}

/// (칸, 링크 범위 · 주소) — 칸마다 `span_at` 이 짚는 것.
fn link_at(state: &SessionState, x: u16) -> Option<(u16, u16, String)> {
    state
        .span_at(x, 0)
        .filter(|h| h.kind == base::spans::SpanKind::Url)
        .map(|h| (h.x0, h.x1, h.text))
}

#[test]
fn the_fixture_actually_measured_something() {
    let fx = fixture();
    let with_link = fx
        .wire
        .iter()
        .filter(|c| c.runs().iter().any(|r| r.style.contains_key("ln")))
        .count();
    assert!(with_link >= 3, "링크를 실은 표본이 너무 적다 — 아무것도 안 재는 표가 된다");
    assert!(fx.openable.iter().any(|o| o.ok) && fx.openable.iter().any(|o| !o.ok));
}

/// ★ 관문 — 정본 서버가 실은 행에서 `x` 한 칸이 `https://example.com` 링크다.
#[test]
fn the_gate_printf_is_a_link_on_the_x_cell() {
    let fx = fixture();
    let state = state_for(case(&fx, "gate_printf"));
    assert_eq!(link_at(&state, 0), None, "`a` 는 링크가 아니다");
    assert_eq!(link_at(&state, 1), Some((1, 2, "https://example.com".into())));
    assert_eq!(link_at(&state, 2), None, "`b` 는 링크가 아니다");
}

/// SGR 0 이 링크를 안 끊는다(정본 화면 모델) → 범위는 색이 바뀌어도 한 덩어리다.
#[test]
fn a_link_survives_sgr_reset_on_the_wire() {
    let fx = fixture();
    let state = state_for(case(&fx, "sgr_reset_inside"));
    assert_eq!(link_at(&state, 0), Some((0, 2, "https://x.dev/a".into())));
    assert_eq!(link_at(&state, 3), None);
}

#[test]
fn wide_characters_and_neighbouring_links_keep_their_cells() {
    let fx = fixture();
    let state = state_for(case(&fx, "wide_and_neighbour"));
    assert_eq!(link_at(&state, 1), Some((0, 3, "https://x.dev/k".into())), "넓은 글자 뒤 칸");
    assert_eq!(link_at(&state, 3), Some((3, 4, "https://x.dev/o".into())));
}

/// ★ 허용 목록 밖 — 서버는 실어 보내지만(서버는 스킴을 좁히지 않는다) 클라는 **존을 안 만든다**.
/// 보이는 글이 `https://…` 여도 그리로 내려가지 않는다.
#[test]
fn a_refused_scheme_is_carried_but_never_becomes_a_span() {
    let fx = fixture();
    let c = case(&fx, "refused_scheme");
    assert!(c.runs().iter().any(|r| r.style.get("ln").and_then(|v| v.as_str()) == Some("file:///etc/passwd")));
    let state = state_for(c);
    for x in 0..15 {
        assert!(state.span_at(x, 0).is_none(), "칸 {x} 에 존이 섰다");
    }
}

/// 옛 클라 호환의 거울 — `ln` 은 그림이 아니다. 스타일 해석은 그 키를 모르는 것처럼 군다.
#[test]
fn ln_does_not_change_how_a_cell_is_painted() {
    let fx = fixture();
    for c in &fx.wire {
        for run in &c.runs() {
            let mut bare = run.style.clone();
            bare.remove("ln");
            assert_eq!(CellStyle::from_map(&run.style), CellStyle::from_map(&bare), "{}", c.name);
        }
    }
}

#[test]
fn both_clients_open_the_same_addresses() {
    for o in fixture().openable {
        assert_eq!(base::spans::is_openable(&o.url), o.ok, "허용 목록이 갈렸다: {:?}", o.url);
    }
}
