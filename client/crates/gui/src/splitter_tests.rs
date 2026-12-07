//! `splitter.rs` 의 순수 산수 — 경계 칸 하나가 **어디에** 선을 긋나.
//!
//! ⚠ 그림 자체(스크린샷)는 여기서 못 잰다. 헤드리스 하네스의 시험 글꼴은 칸 폭이 0이라
//! 오버레이의 `paint` 가 `cw <= 0.5` 가드에서 돌아간다(`session_view_tests.rs` 의 그
//! 머리말과 같은 자리). 그래서 픽셀로 옮기는 **산수**를 함수로 떼어 여기서 못박고,
//! 라이브 그림은 `client/CLAUDE.md` 가 적은 대로 스크린샷이 잡는다.

use super::*;

/// 칸 하나: 왼쪽 위 (0, 0) · 폭 10 · 높이 20.
const CW: f32 = 10.;
const CH: f32 = 20.;

/// 그 선분이 덮는 세로 구간(위, 아래).
fn span_y(r: &RectF) -> (f32, f32) {
    (r.origin_y(), r.origin_y() + r.height())
}

/// 가로로 긴 것이 가로선, 세로로 긴 것이 세로선이다.
fn horizontal(rects: &[RectF]) -> Vec<&RectF> {
    rects.iter().filter(|r| r.width() > r.height()).collect()
}

fn vertical(rects: &[RectF]) -> Vec<&RectF> {
    rects.iter().filter(|r| r.height() > r.width()).collect()
}

#[test]
fn without_slack_the_line_sits_in_the_middle_of_its_cell() {
    // 오라클이 먼저다 — 안 내렸을 때의 자리를 못박아야 "내려갔다"가 뜻을 가진다.
    // `┴`(위·왼·오른)의 가로선은 칸의 세로 가운데다.
    let bits = Seg::UP | Seg::LEFT | Seg::RIGHT;
    let rects = seg_rects(bits, 0., 100., CW, CH, 0.);
    let h = horizontal(&rects);
    assert_eq!(h.len(), 2, "가로 성분이 둘(왼·오른)이라야 한다: {rects:?}");
    for r in h {
        let (top, bottom) = span_y(r);
        assert!(
            (top + bottom) / 2. - (100. + CH / 2.) < 0.01,
            "가로선이 칸 가운데(110)가 아니다: {top}~{bottom}"
        );
    }
}

#[test]
fn the_bottom_edge_drops_by_the_slack() {
    // ★ `pytmux-162` 의 본체. 캔버스가 못 채운 빈 높이만큼 아랫변이 내려가야 한다.
    const DROP: f32 = 37.;
    let bits = Seg::UP | Seg::LEFT | Seg::RIGHT;
    let flat = seg_rects(bits, 0., 100., CW, CH, 0.);
    let dropped = seg_rects(bits, 0., 100., CW, CH, DROP);
    let y_of = |rects: &[RectF]| {
        let h = horizontal(rects);
        span_y(h[0]).0
    };
    let moved = y_of(&dropped) - y_of(&flat);
    assert!(
        (moved - DROP).abs() < 0.01,
        "아랫변이 빈 높이만큼 안 내려갔다: {moved} ≠ {DROP}"
    );
}

#[test]
fn the_side_wall_grows_to_meet_the_dropped_edge() {
    // ⛔ 가로선만 내리면 상자가 끊긴다 — 세로 성분이 **같이** 길어져야 한다.
    const DROP: f32 = 37.;
    let bits = Seg::UP | Seg::LEFT | Seg::RIGHT; // `┴`
    let flat = seg_rects(bits, 0., 100., CW, CH, 0.);
    let dropped = seg_rects(bits, 0., 100., CW, CH, DROP);
    let (flat_v, dropped_v) = (vertical(&flat), vertical(&dropped));
    assert_eq!(flat_v.len(), 1, "세로 성분이 하나여야 한다: {flat:?}");
    let grew = dropped_v[0].height() - flat_v[0].height();
    assert!(
        (grew - DROP).abs() < 0.01,
        "세로변이 안 길어졌다 — 아랫변이 옆벽에서 떨어진다: {grew} ≠ {DROP}"
    );
    // 위쪽 끝은 그대로다(칸 꼭대기) — 아래로만 자란다.
    assert!(
        (span_y(dropped_v[0]).0 - span_y(flat_v[0]).0).abs() < 0.01,
        "세로변이 위로도 움직였다: {:?} vs {:?}",
        span_y(dropped_v[0]),
        span_y(flat_v[0])
    );
    // 그 끝이 내려간 가로선에 닿는다.
    let edge = span_y(horizontal(&dropped)[0]).0;
    assert!(
        span_y(dropped_v[0]).1 >= edge,
        "세로변이 아랫변까지 못 닿는다: {:?} < {edge}",
        span_y(dropped_v[0]).1
    );
}

#[test]
fn only_the_last_row_drops() {
    // 기준은 **격자의 행 수**다 — "가장 아래에 있는 선분"으로 고르면 패널 안의 선까지
    // 끌어내린다(배치를 아직 못 받은 프레임에서 실제로 그렇게 된다).
    let mut overlay = probe_overlay(24);
    overlay.slack = 37.;
    assert_eq!(overlay.seg_drop(23), 37., "맨 아랫줄이 안 내려간다");
    assert_eq!(overlay.seg_drop(22), 0., "맨 아랫줄이 아닌데 내려갔다");
    assert_eq!(overlay.seg_drop(0), 0., "윗변이 내려갔다");
}

#[test]
fn a_grid_of_no_rows_never_drops() {
    // 행 수를 모르는 프레임(캔버스가 없다)에서는 내릴 자리가 없다.
    let mut overlay = probe_overlay(0);
    overlay.slack = 37.;
    assert_eq!(overlay.seg_drop(0), 0.);
}

// ── 커서 잉크(`cursor_ink` · pytmux-375) ─────────────────────────────────────
//
// 커서를 그리는 자리가 둘이 됐다: 캔버스 위의 진짜 커서(`paint_cursor`)와 커서 판의
// **견본 한 칸**(`session_view::cursor_sample`). 「어느 변을 긋나」를 두 곳에 적으면
// 판이 보여 주는 그림과 실제 커서가 갈리고, 그 판의 존재 이유가 「바꾸는 즉시 **맞게**
// 보이는 것」이라 그 갈라짐은 이 기능을 통째로 무의미하게 만든다. 그래서 표는 하나이고
// 여기서 그 표를 못박는다.

#[test]
fn the_cursor_ink_table_is_what_both_drawings_read() {
    use CursorInk::{Edges, Fill};
    let want = [
        // 외곽선 네모 — 네 변 다.
        (CursorStyle::Hollow, Edges { top: true, left: true, bottom: true, right: true }),
        // 밑줄 — 아랫변 하나.
        (CursorStyle::Underline, Edges { top: false, left: false, bottom: true, right: false }),
        // 세로선 — **왼쪽** 하나(글자 앞에 선다).
        (CursorStyle::Bar, Edges { top: false, left: true, bottom: false, right: false }),
        // 채운 네모는 변이 아니다 — 캔버스가 그 칸을 **반전**해 낸다.
        (CursorStyle::Block, Fill),
    ];
    for (style, ink) in want {
        assert_eq!(cursor_ink(style), ink, "{style:?} 의 잉크가 표와 다르다");
    }
    // 기본값이 종전 모양이라는 사실도 함께 못박는다 — 이 표가 뒤집히면 「고를 수 있게」가
    // 아니라 「기본이 바뀌었다」가 된다.
    assert_eq!(CursorStyle::default(), CursorStyle::Hollow);
}

/// 산수만 재는 자리라 자식은 아무것도 안 그리는 빈 위젯이면 된다.
fn probe_overlay(rows: u16) -> SplitterOverlay {
    SplitterOverlay::new(
        warpui::elements::Empty::new().finish(),
        Vec::new(),
        Vec::new(),
        Vec::new(),
        None,
        None,
        Vec::new(),
        Vec::new(),
        Vec::new(),
        "test-probe",
        rows,
    )
}

// ── kitty 그림(pytmux-793 S2) ─────────────────────────────────────────────────

fn one_image(x: i32, y: i32, off: (u32, u32), clip: [u16; 4]) -> crate::images::ImageDraw {
    crate::images::ImageDraw {
        server_cell: crate::images::SERVER_DEFAULT_CELL_PX,
        z: 0,
        x,
        y,
        cols: 4,
        rows: 2,
        off,
        clip,
        asset: std::sync::Arc::new(warpui_core::image_cache::StaticImage::from_rgba(
            image::RgbaImage::new(2, 2),
        )),
    }
}

#[test]
fn an_image_is_drawn_on_its_own_click_through_layer_clipped_to_the_pane() {
    let overlay = probe_overlay(24).with_images(vec![one_image(3, -1, (5, 10), [2, 1, 30, 10])]);
    let mut scene = warpui_core::Scene::new(1., warpui_core::rendering::Config::default());
    overlay.paint_images(&mut scene, vec2f(100., 50.), CW, CH, false);
    let drawn: Vec<_> = scene
        .layers()
        .filter(|l| !l.images.is_empty())
        .collect();
    assert_eq!(drawn.len(), 1, "그림이 한 층에 한 장 그려지지 않았다");
    let layer = drawn[0];
    // ⛔ 통과가 아니면 그 아래 패널의 마우스가 전부 죽는다(`Scene::is_covered`).
    assert!(layer.click_through, "그림 층이 클릭을 막는다");
    let b = layer.images[0].bounds;
    // 칸 (3, -1) + 셀 안 오프셋 (5, 10)px 를 서버 칸(10×20) 비로 → 우리 칸(10×20) 그대로.
    assert_eq!((b.origin_x(), b.origin_y()), (100. + 3. * CW + 5., 50. - CH + 10.));
    assert_eq!((b.width(), b.height()), (4. * CW, 2. * CH), "cols×rows 칸으로 펴지 않았다");
    let clip = layer.clip_bounds.expect("잘림이 없다 — 그림이 이웃 패널로 샌다");
    assert_eq!(
        (clip.origin_x(), clip.origin_y(), clip.width(), clip.height()),
        (100. + 2. * CW, 50. + CH, 30. * CW, 10. * CH)
    );
}

#[test]
fn no_images_means_no_layers() {
    let overlay = probe_overlay(24);
    let mut scene = warpui_core::Scene::new(1., warpui_core::rendering::Config::default());
    overlay.paint_images(&mut scene, vec2f(0., 0.), CW, CH, false);
    overlay.paint_images(&mut scene, vec2f(0., 0.), CW, CH, true);
    assert!(!overlay.paint_underlay_with(&mut scene, vec2f(0., 0.), CW, CH), "그림 없이 층을 세웠다");
    assert!(scene.layers().all(|l| l.images.is_empty()));
}

#[test]
fn paint_calls_the_image_painter() {
    // 헤드리스 하네스는 칸 폭이 0이라 `paint` 가 가드에서 돌아간다(머리말) — 호출을 지우면
    // 위 산수 시험은 초록으로 남는다. 그래서 `paint` 본문에 그 호출이 있는지를 잰다.
    let src = include_str!("splitter.rs");
    let body = src
        .split("fn paint(&mut self, origin: Vector2F, ctx: &mut PaintContext, app: &AppContext)")
        .nth(1)
        .and_then(|b| b.split("fn dispatch_event(").next())
        .expect("`paint` 를 못 찾았다");
    let calls = body
        .lines()
        .filter(|l| !l.trim_start().starts_with("//"))
        .filter(|l| l.contains("self.paint_images(ctx.scene"))
        .count();
    assert_eq!(calls, 1, "`paint` 가 글자 위 그림(z>=0)을 안 그린다");
    assert!(body.contains("&& self.images.is_empty()"), "그림만 있는 프레임이 일찍 돌아간다");
    // z<0(글자 아래) — 캔버스보다 **먼저** 깔고, 그때 세운 층을 끝에 닫는다.
    let under = body.find("self.paint_underlay(origin, ctx)").expect("`paint` 가 글자 아래 그림을 안 깐다");
    let canvas = body.find("self.child.paint(").expect("캔버스 그리기를 못 찾았다");
    assert!(under < canvas, "글자 아래 그림이 캔버스 뒤에 그려진다 — 글자를 덮는다");
    assert!(body.contains("if lifted {") && body.contains("ctx.scene.stop_layer()"), "세운 층을 안 닫는다");
}

fn z_image(z: i64) -> crate::images::ImageDraw {
    crate::images::ImageDraw { z, ..one_image(0, 0, (0, 0), [0, 0, 40, 10]) }
}

#[test]
fn negative_z_goes_under_the_text_layer_and_the_rest_over_it() {
    // x 로 그림을 가른다: z -5 → x 1칸 · z -1 → 2칸 · z 0 → 3칸 · z 7 → 4칸.
    let mut imgs = vec![z_image(7), z_image(-1), z_image(0), z_image(-5)];
    for (img, x) in imgs.iter_mut().zip([4, 2, 3, 1]) {
        img.x = x;
    }
    let overlay = probe_overlay(24).with_images(imgs);
    let mut scene = warpui_core::Scene::new(1., warpui_core::rendering::Config::default());
    assert!(overlay.paint_underlay_with(&mut scene, vec2f(0., 0.), CW, CH), "아래 그림이 있는데 층을 안 세웠다");
    // 캔버스가 그 위에 글자를 얹는다 — 지금 열린 층이 그 «글자 층»이다.
    scene.draw_rect_with_hit_recording(RectF::new(vec2f(0., 0.), vec2f(1., 1.)));
    overlay.paint_images(&mut scene, vec2f(0., 0.), CW, CH, false);
    scene.stop_layer();
    let layers: Vec<_> = scene.layers().collect();
    let text = layers.iter().position(|l| !l.rects.is_empty()).expect("글자 층이 없다");
    let xs: Vec<(usize, f32)> = layers
        .iter()
        .enumerate()
        .filter(|(_, l)| !l.images.is_empty())
        .map(|(i, l)| (i, l.images[0].bounds.origin_x()))
        .collect();
    let below: Vec<f32> = xs.iter().filter(|(i, _)| *i < text).map(|(_, x)| *x).collect();
    let above: Vec<f32> = xs.iter().filter(|(i, _)| *i > text).map(|(_, x)| *x).collect();
    assert_eq!(below, vec![1. * CW, 2. * CW], "z<0 가 글자 층 아래에 z 차례로 깔리지 않았다");
    assert_eq!(above, vec![3. * CW, 4. * CW], "z>=0 가 글자 층 위에 z 차례로 얹히지 않았다");
}

#[test]
fn only_nonnegative_z_means_no_underlay_layer() {
    let overlay = probe_overlay(24).with_images(vec![z_image(0), z_image(3)]);
    let mut scene = warpui_core::Scene::new(1., warpui_core::rendering::Config::default());
    let before = scene.layers().count();
    assert!(!overlay.paint_underlay_with(&mut scene, vec2f(0., 0.), CW, CH));
    assert_eq!(scene.layers().count(), before, "깔 것이 없는데 층이 생겼다");
}

#[test]
fn the_in_cell_offset_scales_by_the_servers_cell_size() {
    // 서버가 20×40 칸으로 셈한 오프셋 (10, 20)px = 반 칸 → 우리 칸(CW×CH)의 반 칸.
    let img = crate::images::ImageDraw {
        server_cell: (20., 40.),
        ..one_image(1, 1, (10, 20), [0, 0, 40, 10])
    };
    let overlay = probe_overlay(24).with_images(vec![img]);
    let mut scene = warpui_core::Scene::new(1., warpui_core::rendering::Config::default());
    overlay.paint_images(&mut scene, vec2f(0., 0.), CW, CH, false);
    let b = scene.layers().find(|l| !l.images.is_empty()).unwrap().images[0].bounds;
    assert_eq!((b.origin_x(), b.origin_y()), (CW + CW / 2., CH + CH / 2.));
}

// ── 레터박스는 «맨 위»다 (pytmux-381)─────────────────────────────────────────────

#[test]
fn the_matte_is_painted_last_so_no_chrome_survives_on_the_dead_area() {
    // ☠ **실측이 이 차례를 뒤집었다**(2026-09-04 · 작은 코-뷰어 40×12 + 실 GUI 창):
    //
    //     라이브 격자는 x ≤ 320 · y < 226 인데
    //     두 패널 사이 스플리터 선이 **y 77 → 764**(창 바닥)로 한 줄기였다.
    //
    // 종전 주석은 무광을 *"남는 자리의 **바탕**"* 이라 불렀고 그래서 맨 먼저 칠했다.
    // 그 자리는 **살아 있지 않은 영역**이라 거기 얹히는 것은 전부 거짓말이다 — 테두리가
    // 「이 패널은 여기까지다」라고 말하는데 그 안의 대부분이 죽은 영역이었다.
    //
    // ⛔ 화소로 재려면 실 창이 있어야 한다(그건 qa T3 의 일이다). 여기서는 **차례**를
    //    잰다 — 차례가 곧 층이고, 조용히 되돌아오는 것이 이 부류다.
    let src = include_str!("splitter.rs");
    let body = src
        .split("fn paint(&mut self, origin: Vector2F, ctx: &mut PaintContext, app: &AppContext)")
        .nth(1)
        .expect("`paint` 를 못 찾았다 — 이 오라클의 전제가 깨졌다");
    let mut calls: Vec<&str> = Vec::new();
    for line in body.lines() {
        let line = line.trim();
        if line.starts_with("//") {
            continue;                      // 주석 속 이름은 차례가 아니다
        }
        if let Some(rest) = line.strip_prefix("self.paint_") {
            if let Some(name) = rest.split('(').next() {
                calls.push(name);
            }
        }
        if line.starts_with("fn dispatch_event(") {
            break;                          // 다음 형제 함수 — 여기까지가 `paint` 다
        }
    }
    assert!(calls.len() > 5, "`paint` 에서 그리기 호출을 거의 못 찾았다: {calls:?}");
    assert_eq!(
        calls.last(),
        Some(&"matte"),
        "무광이 마지막이 아니다 — 그 뒤에 그리는 것은 **죽은 영역 위에 남는다**: {calls:?}"
    );
}
