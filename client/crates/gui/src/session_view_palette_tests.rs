//! 캔버스 팔레트 색별 덮어쓰기(pytmux-786 3조각)가 **그리는 색까지** 닿나.
//!
//! 설정 줄(`palette` · `foreground-color` · `background-color` · `selection-color`)을 사용자가 치는
//! 길(`apply_set_line` — 명령 줄·훅) 그대로 먹이고, 서버 화면을 받아 **합성한 캔버스의 칸**을
//! 그리는 함수(`colors` — `render_row` 가 칸마다 부르는 그것)에 넣어 나온 색을 잰다. 값을 만드는
//! 헬퍼만 재면 그 값을 거는 호출을 지워도 통과한다(루트 CLAUDE.md «표시 기능은 호출부까지 단언»).
//!
//! 전역(스레드별) 팔레트를 흔들므로 시험마다 드롭 가드로 되돌린다.

use super::*;
use proto::link::LinkEvent;

fn view_with_screen(rows: serde_json::Value) -> SessionView {
    // 설정 쓰기를 사물함으로 돌린다 — 설정 판 길(`set_config`)이 진짜 config 를 고치지 않게
    // (`session_view_tests::harness` 와 같은 처방 · 런마다 제 몫).
    base::config::redirect_writes(
        std::env::temp_dir().join(format!("pytmux-gui-test-config-{}", std::process::id())),
    );
    let (link, tx, _sent) = ServerLink::detached("/tmp/test.sock");
    std::mem::forget(tx.clone());
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true}]
    }))
    .unwrap();
    let screen: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": 1, "rows": rows, "cursor": null, "wrap": [], "top": 0
    }))
    .unwrap();
    for msg in [layout, screen] {
        tx.send(LinkEvent::Message(Box::new(msg))).unwrap();
    }
    view.pump_headless();
    view
}

/// 시험이 바꾼 테마·덮어쓰기를 끝에서 되돌린다.
struct Restore;
impl Drop for Restore {
    fn drop(&mut self) {
        set_canvas_colors(&base::Config::default());
    }
}

fn hex(c: ColorU) -> String {
    format!("#{:02x}{:02x}{:02x}", c.r, c.g, c.b)
}

#[test]
fn palette_and_default_colors_set_by_the_user_reach_the_painted_cells() {
    let _restore = Restore;
    // 빨강 글(SGR 31 = `red`) 셋 + 기본색 글 둘.
    let mut view = view_with_screen(serde_json::json!([[["RED", {"f": "red"}], ["xy", {}]]]));
    let canvas = view.composite_for_paint().expect("합성이 없다");
    let before = colors(&canvas.cell(0, 0).unwrap().style).0;
    assert_eq!(before, rgb(base::color_theme::COLOR_THEMES[0].ansi[1]), "기본 테마의 빨강");

    view.apply_set_line("palette 1=#123456");
    view.apply_set_line("foreground-color #0a0b0c");
    view.apply_set_line("background-color #010203");
    let canvas = view.composite_for_paint().expect("합성이 없다");
    assert_eq!(hex(colors(&canvas.cell(0, 0).unwrap().style).0), "#123456", "16색 칸 덮어쓰기");
    let (fg, bg) = colors(&canvas.cell(3, 0).unwrap().style);
    assert_eq!(hex(fg), "#0a0b0c", "기본 전경");
    assert_eq!(bg, None, "기본 배경 칸은 칠하지 않는다(창 바탕이 그 색이다)");
    assert_eq!(hex(canvas_bg()), "#010203", "기본 배경 = 창 바탕");

    // 이름 색은 **덮은 뒤의** 칸을 가리킨다.
    view.apply_set_line("background-color red");
    assert_eq!(hex(canvas_bg()), "#123456");

    // 비우면 테마로 돌아간다(빈 값은 설정 판의 길 — 명령 줄은 값이 없으면 형식 오류다).
    view.set_config("palette", "");
    view.set_config("foreground-color", "");
    let canvas = view.composite_for_paint().expect("합성이 없다");
    assert_eq!(colors(&canvas.cell(0, 0).unwrap().style).0, before);
}

#[test]
fn the_settings_screen_path_applies_the_palette_too() {
    let _restore = Restore;
    let mut view = view_with_screen(serde_json::json!([[["RED", {"f": "red"}]]]));
    // 설정 판 길(파일에 쓰고 이번 판에 건다) — 명령 줄과 **같은 결과**여야 한다.
    view.set_config("palette", "1=#abcdef");
    let canvas = view.composite_for_paint().expect("합성이 없다");
    assert_eq!(hex(colors(&canvas.cell(0, 0).unwrap().style).0), "#abcdef");
    assert_eq!(view.setting_values().palette, "1=#abcdef", "설정 판의 값 칸");
}

#[test]
fn selection_color_paints_the_selected_cells_and_empty_keeps_the_reverse() {
    let _restore = Restore;
    let mut view = view_with_screen(serde_json::json!([[["abcdef", {}]]]));
    let anchor = view.drag_point(1, 0, 0).expect("앵커");
    let focus = view.drag_point(1, 2, 0).expect("끝");
    view.selection = Some(DragSelection { pane: 1, anchor, focus });

    // 기본(빈 값) = 종전처럼 반전.
    let canvas = view.composite_for_paint().expect("합성이 없다");
    assert!(canvas.cell(1, 0).unwrap().style.reverse, "빈 selection-color 는 반전");
    assert!(!canvas.cell(5, 0).unwrap().style.reverse, "고르지 않은 칸");

    view.apply_set_line("selection-color #445566");
    let canvas = view.composite_for_paint().expect("합성이 없다");
    let (fg, bg) = colors(&canvas.cell(1, 0).unwrap().style);
    assert_eq!(bg.map(hex).as_deref(), Some("#445566"), "선택 배경");
    assert_eq!(fg, canvas_fg(), "글자는 제 색 그대로");
    assert_eq!(colors(&canvas.cell(5, 0).unwrap().style).1, None, "고르지 않은 칸은 안 칠한다");
}
