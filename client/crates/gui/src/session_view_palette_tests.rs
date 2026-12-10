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
    view_with_screen_and_cursor(rows, serde_json::Value::Null)
}

fn view_with_screen_and_cursor(rows: serde_json::Value, cursor: serde_json::Value) -> SessionView {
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
        "t": "screen", "pane": 1, "rows": rows, "cursor": cursor, "wrap": [], "top": 0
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

// ── Ghostty 테마 파일(pytmux-889) ───────────────────────────────────────────────
//
// 픽스처는 `base` 의 것(이 저장소가 지은 테마 셋 · `crates/base/testdata/ghostty_themes/`)을 **절대 경로**로
// 건다 — 이름으로 걸면 이 상자의 진짜 테마 디렉터리(`~/.config/ghostty/themes` 등)를 뒤지게 된다.

fn ghostty_fixture(name: &str) -> String {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("base")
        .join("testdata")
        .join("ghostty_themes")
        .join(name)
        .display()
        .to_string()
}

fn notice_texts(view: &SessionView) -> Vec<String> {
    view.state.notices().map(|n| n.text.clone()).collect()
}

#[test]
fn a_ghostty_theme_file_reaches_the_painted_cells_and_user_lines_sit_on_top() {
    let _restore = Restore;
    let mut view = view_with_screen(serde_json::json!([[["RED", {"f": "red"}], ["xy", {}]]]));
    view.apply_set_line(&format!("theme {}", ghostty_fixture("pytmux-test-dusk")));
    let canvas = view.composite_for_paint().expect("합성이 없다");
    assert_eq!(hex(colors(&canvas.cell(0, 0).unwrap().style).0), "#e06c75", "파일의 palette 1");
    assert_eq!(hex(colors(&canvas.cell(3, 0).unwrap().style).0), "#d0d6de", "파일의 foreground");
    assert_eq!(hex(canvas_bg()), "#14181d", "파일의 background = 창 바탕");
    assert_eq!(view.state.last_error(), None, "읽은 파일에 오류는 없다");

    // 사용자 줄이 파일 위에 얹힌다(결정 D3).
    view.apply_set_line("palette 1=#010101");
    view.apply_set_line("background-color #020202");
    let canvas = view.composite_for_paint().expect("합성이 없다");
    assert_eq!(hex(colors(&canvas.cell(0, 0).unwrap().style).0), "#010101");
    assert_eq!(hex(canvas_bg()), "#020202");
    assert_eq!(hex(colors(&canvas.cell(3, 0).unwrap().style).0), "#d0d6de", "안 덮은 전경은 파일 값");
}

#[test]
fn a_missing_theme_file_draws_the_default_theme_and_says_so() {
    let _restore = Restore;
    let mut view = view_with_screen(serde_json::json!([[["RED", {"f": "red"}]]]));
    view.apply_set_line("theme dracula");
    let gone = ghostty_fixture("pytmux-test-no-such-file");
    view.apply_set_line(&format!("theme {gone}"));
    let canvas = view.composite_for_paint().expect("합성이 없다");
    let default = base::color_theme::COLOR_THEMES[0];
    assert_eq!(colors(&canvas.cell(0, 0).unwrap().style).0, rgb(default.ansi[1]), "기본 테마로 떨어진다");
    assert_eq!(canvas_bg(), rgb(default.bg));
    let err = view.state.last_error().expect("못 찾았다고 알려야 한다").to_owned();
    assert!(err.contains("테마를 못 찾았습니다") && err.contains("pytmux-test-no-such-file"), "{err}");
}

#[test]
fn skipped_theme_lines_are_told_once_not_on_every_setting_change() {
    let _restore = Restore;
    let mut view = view_with_screen(serde_json::json!([[["x", {}]]]));
    view.apply_set_line(&format!("theme {}", ghostty_fixture("pytmux-test-dusk")));
    let told = |view: &SessionView| {
        notice_texts(view).iter().filter(|t| t.contains("cursor-text") && t.contains("selection-foreground")).count()
    };
    assert_eq!(told(&view), 1, "짝 없는 줄을 알린다: {:?}", notice_texts(&view));
    assert_eq!(view.state.last_error(), None, "짝 없는 줄은 오류(상태줄)가 아니라 소식이다");
    // 다른 설정을 바꿔도 같은 알림이 다시 쌓이지 않는다.
    view.apply_set_line("palette 2=#020202");
    view.set_config("foreground-color", "#030303");
    assert_eq!(told(&view), 1, "{:?}", notice_texts(&view));
    // 다른 테마로 갔다 돌아오면 다시 알린다(결과가 바뀌었다).
    view.apply_set_line("theme default");
    view.apply_set_line(&format!("theme {}", ghostty_fixture("pytmux-test-dusk")));
    assert_eq!(told(&view), 2);
}

#[test]
fn the_theme_cursor_color_is_used_until_the_user_sets_one() {
    let _restore = Restore;
    let mut view = view_with_screen_and_cursor(serde_json::json!([[["x", {}]]]), serde_json::json!([0, 0]));
    assert_eq!(view.cursor_color(), None, "기본 = 포커스색(부르는 쪽)");
    view.apply_set_line(&format!("theme {}", ghostty_fixture("pytmux-test-dusk")));
    assert_eq!(view.cursor_color().map(hex).as_deref(), Some("#f0c674"), "파일의 cursor-color");
    // 그리는 쪽(`cursor_cell` — 오버레이 커서)까지 그 색이 간다 — 도우미만 재면 호출을 지워도 통과한다.
    let drawn = view.cursor_cell().expect("커서가 그려져야 한다").color;
    assert_eq!(drawn.map(hex).as_deref(), Some("#f0c674"), "오버레이 커서의 색");
    view.apply_set_line("cursor-color #0b0b0b");
    assert_eq!(view.cursor_color().map(hex).as_deref(), Some("#0b0b0b"), "사용자 cursor-color 가 위");
    // 줄이 빠진 테마는 커서 색을 안 정한다.
    view.set_config("cursor-color", "");
    view.apply_set_line(&format!("theme {}", ghostty_fixture("pytmux-test-partial")));
    assert_eq!(view.cursor_color(), None);
}

#[test]
fn a_light_dark_pair_of_theme_files_follows_the_os_appearance() {
    struct Os;
    impl Drop for Os {
        fn drop(&mut self) {
            set_os_dark(true);
        }
    }
    let _restore = Restore;
    let _os = Os;
    let mut view = view_with_screen(serde_json::json!([[["x", {}]]]));
    view.apply_set_line(&format!(
        "theme light:{},dark:{}",
        ghostty_fixture("pytmux-test-paper"),
        ghostty_fixture("pytmux-test-dusk")
    ));
    set_os_dark(true);
    assert_eq!(hex(canvas_bg()), "#14181d", "어두운 OS = dark 쪽 파일");
    set_os_dark(false);
    assert_eq!(hex(canvas_bg()), "#fbfaf6", "밝은 OS = light 쪽 파일");
    assert_eq!(view.state.last_error(), None);
}
