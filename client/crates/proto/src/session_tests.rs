//! 서버 상태 누적 오라클.

use super::*;
use crate::message::{Run, ServerMessage};

fn layout_msg(panes: &[(i64, u16)]) -> ServerMessage {
    let panes: Vec<serde_json::Value> = panes
        .iter()
        .map(|(id, w)| serde_json::json!({"id": id, "x": 0, "y": 0, "w": w, "h": 3}))
        .collect();
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "panes": panes, "active": panes.len()
    }))
    .unwrap()
}

fn screen_msg(pane: i64, text: &str) -> ServerMessage {
    ServerMessage::Screen(Screen {
        pane,
        rows: vec![vec![Run::plain(text)]],
        ..Default::default()
    })
}

fn status_msg(tab_names: &[&str]) -> ServerMessage {
    let windows: Vec<serde_json::Value> = tab_names
        .iter()
        .enumerate()
        .map(|(i, n)| serde_json::json!({"index": i, "name": n, "active": i == 0}))
        .collect();
    serde_json::from_value(serde_json::json!({"t": "status", "windows": windows})).unwrap()
}

#[test]
fn accumulates_layout_then_screens() {
    let mut state = SessionState::new();
    assert!(!state.is_complete(), "빈 상태는 완성이 아니다");

    assert!(state.apply(layout_msg(&[(1, 6), (2, 6)])));
    assert_eq!(state.panes().len(), 2);
    assert!(!state.is_complete(), "화면이 아직 안 왔다");

    assert!(state.apply(screen_msg(1, "hi")));
    assert!(!state.is_complete(), "패널 하나가 남았다");
    assert!(state.apply(screen_msg(2, "yo")));
    assert!(state.is_complete());

    assert_eq!(state.compose_pane(1), Some(vec!["hi    ".to_owned()]));
    assert_eq!(state.compose_pane(2), Some(vec!["yo    ".to_owned()]));
}

#[test]
fn new_layout_drops_screens_of_panes_that_are_gone() {
    // 죽은 패널의 스냅샷이 남으면 메모리와 혼란이 함께 쌓인다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 4), (2, 4)]));
    state.apply(screen_msg(1, "a"));
    state.apply(screen_msg(2, "b"));

    // 패널 2가 닫힌 새 배치.
    state.apply(layout_msg(&[(1, 4)]));
    assert!(state.compose_pane(1).is_some(), "남은 패널은 유지");
    assert_eq!(state.compose_pane(2), None, "사라진 패널의 화면은 버린다");
}

#[test]
fn screen_for_an_unknown_pane_is_kept_but_not_composable() {
    // 서버가 layout 보다 screen 을 먼저 보내는 순간이 있을 수 있다. 그때 버리면
    // 화면이 한 프레임 비므로 보관은 하되, 폭을 모르니 합성은 못 한다.
    let mut state = SessionState::new();
    assert!(state.apply(screen_msg(9, "early")));
    assert_eq!(state.compose_pane(9), None);
    // 배치가 오면 그때부터 합성된다.
    state.apply(layout_msg(&[(9, 8)]));
    assert_eq!(state.compose_pane(9), Some(vec!["early   ".to_owned()]));
}

#[test]
fn status_updates_tabs_and_reports_change_only_when_it_differs() {
    let mut state = SessionState::new();
    assert!(state.apply(status_msg(&["편집", "빌드"])));
    assert_eq!(state.tabs().tabs.len(), 2);

    // 같은 status 가 또 오면 다시 그릴 이유가 없다 — 서버는 30Hz 로 status 를 보낸다.
    assert!(
        !state.apply(status_msg(&["편집", "빌드"])),
        "같은 내용이면 repaint 를 요구하지 않는다"
    );
    assert!(state.apply(status_msg(&["편집", "빌드", "새 탭"])));
}

fn tab_preview_msg(wid: i64, cols: u16, rows: u16, text: &str) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "tab_preview", "wid": wid, "cols": cols, "rows": rows,
        "panes": [
            {"id": 1, "x": 2, "y": 1, "w": 2, "h": 1, "rows": [[[text, {}]]]},
            {"id": 2, "x": 0, "y": 2, "w": 1, "h": 1, "rows": [[["Z", {}]]]}
        ]
    }))
    .unwrap()
}

#[test]
fn tab_previews_are_replaced_and_cleared_by_wid() {
    let mut state = SessionState::new();
    assert!(state.apply(tab_preview_msg(10, 6, 3, "AB")));
    assert!(state.apply(tab_preview_msg(20, 7, 3, "CD")));
    assert!(state.apply(tab_preview_msg(10, 8, 3, "EF")));

    let preview = state.tab_preview(10).unwrap();
    assert_eq!(preview.cols, 8);
    assert_eq!(preview.panes[0].rows[0][0].text, "EF");
    let other = state.tab_preview(20).unwrap();
    assert_eq!(other.cols, 7);
    assert_eq!(other.panes[0].rows[0][0].text, "CD");

    state.clear_tab_preview(10);
    assert!(state.tab_preview(10).is_none());
    assert!(state.tab_preview(20).is_some());
}

#[test]
fn status_drops_previews_of_closed_tabs() {
    let status = |windows| {
        serde_json::from_value(serde_json::json!({"t": "status", "windows": windows})).unwrap()
    };
    let mut state = SessionState::new();
    state.apply(status(serde_json::json!([
        {"index": 0, "wid": 10, "name": "편집"},
        {"index": 1, "wid": 20, "name": "빌드"}
    ])));
    state.apply(tab_preview_msg(10, 6, 3, "AB"));
    state.apply(tab_preview_msg(20, 6, 3, "CD"));

    assert!(state.apply(status(serde_json::json!([
        {"index": 0, "wid": 20, "name": "빌드"}
    ]))));
    assert!(state.tab_preview(10).is_none());
    assert!(state.tab_preview(20).is_some());

    assert!(state.apply(status(serde_json::json!([]))));
    assert!(state.tab_preview(20).is_none());
}

#[test]
fn invalid_preview_sizes_leave_the_last_snapshot_in_place() {
    let mut state = SessionState::new();
    assert!(state.apply(tab_preview_msg(10, 6, 3, "AB")));
    for (cols, rows) in [(0, 3), (6, 0), (MAX_GRID + 1, 3), (6, MAX_GRID + 1)] {
        assert!(!state.apply(tab_preview_msg(10, cols, rows, "CD")));
    }
    let preview = state.tab_preview(10).unwrap();
    assert_eq!((preview.cols, preview.rows), (6, 3));
    assert_eq!(preview.panes[0].rows[0][0].text, "AB");
}

#[test]
fn tab_preview_canvas_blits_each_pane_at_its_offset() {
    let mut state = SessionState::new();
    assert!(state.tab_preview_canvas(10).is_none());
    state.apply(tab_preview_msg(10, 6, 3, "ABC"));

    let canvas = state.tab_preview_canvas(10).unwrap();
    assert_eq!(canvas.size(), (6, 3));
    assert_eq!(canvas.row_text(0), "      ");
    assert_eq!(canvas.row_text(1), "  AB  ");
    assert_eq!(canvas.row_text(2), "Z     ");
}

#[test]
fn tab_previews_arrive_during_a_tab_switch_hold() {
    let mut state = SessionState::new();
    state.hold_switches();
    assert!(state.apply(layout_msg(&[(1, 6)])));
    assert!(!state.apply(layout_msg(&[(2, 6)])));
    assert_eq!(state.held_count(), Some(1));

    assert!(state.apply(tab_preview_msg(10, 6, 3, "AB")));
    assert!(state.tab_preview(10).is_some());
    assert_eq!(state.held_count(), Some(1));
}

// ── 화면 델타(`screen-delta`) ────────────────────────────────────────────────
//
// ★ 이 메시지를 모르던 동안 델타는 `Unknown` 으로 떨어져 **조용히 버려졌다**(실측
// 2026-07-28). 증상이 고약하다: 낱글자 타이핑처럼 몇 줄만 바뀌는 것은 화면에 아예 안
// 나타나고, 화면을 크게 갈아엎는 출력은(서버가 70% 넘으면 full 로 보낸다) 멀쩡해 보인다.
// 그래서 "가끔 화면이 멎는다"로만 보였다.

/// 와이어 모양 그대로 만든 델타 — 필드 이름이 어긋나는 것까지 잡으려고 JSON 으로 짓는다.
fn delta_msg(pane: i64, rows: serde_json::Value, top: usize) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen-delta", "pane": pane, "rows": rows,
        "cursor": [1, 0], "wrap": [], "top": top
    }))
    .unwrap()
}

fn three_row_screen(pane: i64) -> ServerMessage {
    ServerMessage::Screen(Screen {
        pane,
        rows: vec![
            vec![Run::plain("첫줄")],
            vec![Run::plain("둘째줄")],
            vec![Run::plain("셋째줄")],
        ],
        ..Default::default()
    })
}

#[test]
fn folded_rows_round_trip_and_a_delta_clears_the_pane_view() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10), (2, 10)]));
    for pane in [1, 2] {
        state.apply(serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": pane, "top": 40,
            "view": {"map": [[40, 40], [41, 48], [49, 49]], "folded": [41]}
        })).unwrap());
    }

    for (y, first, last) in [(0, 40, 40), (1, 41, 48), (2, 49, 49)] {
        assert_eq!(state.raw_rows_at(1, y), Some((first, last)));
        assert_eq!(state.pane_abs(1, 3, y as u16), Some(crate::Point::new(first, 3)));
        for raw in first..=last {
            assert_eq!(state.display_row(1, raw), Some(y));
        }
    }
    assert_eq!(state.display_row(1, 39), None);
    assert_eq!(state.display_row(1, 50), None);
    assert_eq!(state.raw_rows_at(1, 3), None);
    assert_eq!(state.pane_live_bottom(1), Some(49));

    state.apply(serde_json::from_value(serde_json::json!({
        "t": "screen-delta", "pane": 1, "top": 47
    })).unwrap());
    assert!(state.pane_fold_view(1).is_none());
    assert_eq!(state.raw_rows_at(1, 1), Some((48, 48)));
    assert_eq!(state.display_row(1, 49), Some(2));
    assert_eq!(state.pane_abs(1, 3, 1), Some(crate::Point::new(48, 3)));
    assert_eq!(state.raw_rows_at(2, 1), Some((41, 48)));
}

#[test]
fn pane_alt_tracks_full_screens_and_preserves_missing_deltas() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    let full = |alt| {
        let mut wire = serde_json::json!({"t": "screen", "pane": 1});
        if let Some(alt) = alt {
            wire["alt"] = serde_json::Value::Bool(alt);
        }
        serde_json::from_value(wire).unwrap()
    };
    let delta = |alt| {
        serde_json::from_value(serde_json::json!({
            "t": "screen-delta", "pane": 1, "alt": alt
        })).unwrap()
    };

    state.apply(full(None));
    assert_eq!(state.pane_alt(1), None);
    state.apply(full(Some(false)));
    assert_eq!(state.pane_alt(1), Some(false));
    assert_eq!(state.pane_alt(99), None);
    state.apply(delta_msg(1, serde_json::json!([]), 0));
    assert_eq!(state.pane_alt(1), Some(false));

    state.apply(delta(true));
    assert_eq!(state.pane_alt(1), Some(true));
    state.apply(delta_msg(1, serde_json::json!([]), 0));
    assert_eq!(state.pane_alt(1), Some(true));
    state.apply(delta(false));
    assert_eq!(state.pane_alt(1), Some(false));

    state.apply(full(None));
    assert_eq!(state.pane_alt(1), None);
}

#[test]
fn a_delta_replaces_only_the_rows_it_carries() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    state.apply(three_row_screen(1));
    assert!(state.apply(delta_msg(1, serde_json::json!([[1, [["바뀐줄", {}]]]]), 0)));
    let rows = state.compose_pane(1).unwrap();
    assert_eq!(rows[0].trim_end(), "첫줄", "안 온 행이 지워졌다");
    assert_eq!(rows[1].trim_end(), "바뀐줄");
    assert_eq!(rows[2].trim_end(), "셋째줄");
}

#[test]
fn a_delta_can_append_exactly_one_row_at_the_end() {
    // 서버가 행을 하나 늘린 프레임. 그 너머 번호는 **버린다** — 사이가 빈 채로 늘리면
    // 없는 줄이 빈 줄로 그려져 화면이 조용히 어긋난다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    state.apply(three_row_screen(1));
    state.apply(delta_msg(1, serde_json::json!([[3, [["넷째줄", {}]]]]), 0));
    assert_eq!(state.compose_pane(1).unwrap().len(), 4);
    state.apply(delta_msg(1, serde_json::json!([[9, [["멀리", {}]]]]), 0));
    assert_eq!(state.compose_pane(1).unwrap().len(), 4, "구멍을 만들며 늘렸다");
}

#[test]
fn a_delta_carries_the_whole_cursor_and_top_not_a_diff() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    state.apply(three_row_screen(1));
    state.apply(delta_msg(1, serde_json::json!([]), 42));
    assert_eq!(state.pane_cursor(1), Some((1, 0)));
    // top 이 안 따라오면 마우스 선택이 **다른 줄**을 가리킨다(절대 행 기준점이다).
    assert_eq!(state.pane_abs(1, 0, 0).map(|p| p.line), Some(42));
}

#[test]
fn a_delta_without_a_baseline_asks_for_a_redraw_once() {
    // 바탕이 없으면 바뀐 행을 얹을 데가 없다 — 그 패널은 빈 채로 굳는다. 조용히 버리는
    // 대신 다시 그려 달라고 **한 번** 청한다(파이썬 클라와 같은 처방).
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    assert!(!state.apply(delta_msg(1, serde_json::json!([[0, [["x", {}]]]]), 0)));
    assert!(state.take_redraw_request(), "다시 그려 달라고 안 했다");
    assert!(!state.take_redraw_request(), "가져간 요청이 안 내려갔다");
    // 같은 패널에서 또 와도 다시 청하지 않는다 — full 이 오기 전까지 매 프레임 요청하면
    // 서버가 화면을 통째로 다시 보내는 일이 초당 수십 번 일어난다.
    state.apply(delta_msg(1, serde_json::json!([[0, [["x", {}]]]]), 0));
    assert!(!state.take_redraw_request(), "디바운스가 안 걸렸다");
}

/// pytmux-674: 활성 탭이 바뀌면 다시 그리기를 청한다(정본 `_on_active_tab_switched` 와 같은 규칙).
/// 첫 status · 같은 탭의 status 는 안 센다(redraw 응답이 다시 redraw 를 부르면 루프다).
/// 원격 탭은 wid 가 로컬과 겹쳐도 `remote` 로 갈린다.
#[test]
fn switching_the_active_tab_asks_for_a_redraw_once() {
    fn st(active: usize) -> ServerMessage {
        let wins = serde_json::json!([
            {"index": 0, "wid": 1, "name": "a", "active": active == 0},
            {"index": 1, "wid": 2, "name": "b", "active": active == 1},
            // 원격 탭의 wid 를 **직전 활성 로컬 탭(wid 2)과 같게** 둔다 — 열쇠에서 `remote`
            // 를 빼면 이 전환을 놓친다(그 결함을 무는 자리).
            {"index": 2, "wid": 2, "name": "⇄h:x", "remote": true, "active": active == 2},
        ]);
        serde_json::from_value(serde_json::json!({"t": "status", "windows": wins})).unwrap()
    }
    let mut state = SessionState::new();
    state.apply(st(0));
    assert!(!state.take_redraw_request(), "첫 status 가 전환으로 세어졌다");
    state.apply(st(0));
    assert!(!state.take_redraw_request(), "같은 탭의 status 가 다시 그리기를 청했다(루프)");
    state.apply(st(1));
    // pytmux-710: 전환만이 세운 요청은 **새 탭만** 흔들어 달라는 판이다.
    assert_eq!(
        state.take_redraw_command(),
        Some(crate::command::Command::RequestRedrawWindow),
        "탭을 바꿨는데 새 탭만 다시 그려 달라고 안 청했다"
    );
    state.apply(st(1));
    assert!(!state.take_redraw_request());
    state.apply(st(2));
    assert!(state.take_redraw_request(), "원격 탭(로컬과 같은 wid)으로 바꾼 것을 놓쳤다");
}

/// pytmux-710: 기준 없는 델타가 세운 요청은 전환이 겹쳐도 **전체**로 남는다 — 그 패널은
/// 새 탭 밖에 있을 수 있고, 좁히면 빈 채로 굳는다. 순서를 바꿔도 같다.
#[test]
fn a_marked_tab_switch_skips_window_redraw_only_for_the_active_local_wid() {
    use crate::command::Command;
    for (marker_wid, remote, expected) in [
        (Some(42), false, None),
        (None, false, Some(Command::RequestRedrawWindow)),
        (Some(41), false, Some(Command::RequestRedrawWindow)),
        (Some(42), true, Some(Command::RequestRedrawWindow)),
    ] {
        let mut state = SessionState::new();
        state.apply(serde_json::from_value(serde_json::json!({
            "t": "status",
            "windows": [{"index": 0, "wid": 41, "name": "a", "active": true}],
        })).unwrap());
        let mut status = serde_json::json!({
            "t": "status",
            "windows": [{"index": 1, "wid": 42, "name": "b", "active": true, "remote": remote}],
        });
        if let Some(wid) = marker_wid {
            status["switch_redraw"] = serde_json::json!({"id": 1, "wid": wid, "nudged": [7]});
        }
        state.apply(serde_json::from_value(status).unwrap());
        assert_eq!(state.take_redraw_command(), expected, "marker={marker_wid:?}, remote={remote}");
    }
}

#[test]
fn tab_switch_commands_request_server_redraw_in_the_frame() {
    use crate::command::Command;
    for command in [
        Command::SelectWindow { index: 1, wid: Some(42) },
        Command::SelectWindow { index: 1, wid: None },
        Command::NextWindow,
        Command::PrevWindow,
        Command::LastWindow,
    ] {
        assert_eq!(command.to_frame()["redraw"], true, "{command:?}");
    }
}

#[test]
fn a_baseline_gap_keeps_the_redraw_full_even_with_a_tab_switch() {
    fn st(active: usize, marked: bool) -> ServerMessage {
        let wins = serde_json::json!([
            {"index": 0, "wid": 1, "name": "a", "active": active == 0},
            {"index": 1, "wid": 2, "name": "b", "active": active == 1},
        ]);
        let mut status = serde_json::json!({"t": "status", "windows": wins});
        if marked {
            status["switch_redraw"] = serde_json::json!({"id": 1, "wid": 2, "nudged": [1]});
        }
        serde_json::from_value(status).unwrap()
    }
    use crate::command::Command;
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    state.apply(st(0, false));
    state.apply(delta_msg(1, serde_json::json!([]), 0));
    state.apply(st(1, true));
    assert_eq!(state.take_redraw_command(), Some(Command::RequestRedraw), "델타 뒤 전환");
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    state.apply(st(0, false));
    state.apply(st(1, false));
    state.apply(delta_msg(1, serde_json::json!([]), 0));
    assert_eq!(state.take_redraw_command(), Some(Command::RequestRedraw), "전환 뒤 델타");
    assert_eq!(state.take_redraw_command(), None);
}

#[test]
fn a_full_screen_restores_the_baseline_so_the_next_gap_asks_again() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    state.apply(delta_msg(1, serde_json::json!([]), 0));
    assert!(state.take_redraw_request());
    state.apply(three_row_screen(1)); // full 도착 = 기준 회복
    state.apply(ServerMessage::Layout(
        match layout_msg(&[(2, 10)]) {
            ServerMessage::Layout(l) => l,
            _ => unreachable!(),
        },
    )); // 1번 패널이 사라지며 화면도 버려진다
    state.apply(delta_msg(1, serde_json::json!([]), 0));
    assert!(
        state.take_redraw_request(),
        "기준을 잃은 뒤에는 다시 청해야 한다"
    );
}

#[test]
fn quiet_messages_do_not_trigger_repaint() {
    let mut state = SessionState::new();
    assert!(!state.apply(ServerMessage::Pong { ts: None }));
    assert!(!state.apply(ServerMessage::Ok(serde_json::Value::Null)));
    assert!(!state.apply(ServerMessage::Unknown));
}

#[test]
fn bye_marks_the_session_closed() {
    let mut state = SessionState::new();
    assert!(!state.is_closed());
    assert!(state.apply(ServerMessage::Bye));
    assert!(state.is_closed());
}

#[test]
fn error_is_remembered_so_the_view_can_show_it() {
    let mut state = SessionState::new();
    assert!(state.apply(ServerMessage::Error {
        msg: "그런 탭 없음".into(),
        error: None,
        server_proto: None,
    }));
    assert_eq!(state.last_error(), Some("그런 탭 없음"));
}

#[test]
fn cursor_comes_from_the_screen_message() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10)]));
    state.apply(ServerMessage::Screen(Screen {
        pane: 1,
        rows: vec![vec![Run::plain("x")]],
        cursor: Some((3, 2)),
        ..Default::default()
    }));
    assert_eq!(state.pane_cursor(1), Some((3, 2)));
    assert_eq!(state.pane_cursor(99), None);
}

#[test]
fn composed_pane_width_follows_the_layout_not_the_content() {
    // 서버가 준 폭이 권위다. 내용 길이로 폭을 추정하면 분할 화면이 어긋난다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 3)]));
    state.apply(screen_msg(1, "긴 내용이 들어온다"));
    let lines = state.compose_pane(1).unwrap();
    assert_eq!(
        crate::compose::display_width(&lines[0]),
        3,
        "폭은 배치가 정한다"
    );
}

// ---- 블록(§10-13) ----------------------------------------------------------

fn blocks_msg(pane: i64, entries: serde_json::Value) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "blocks", "pane": pane, "blocks": entries
    }))
    .unwrap()
}

#[test]
fn blocks_are_stored_per_pane() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10), (2, 10)]));
    assert!(!state.has_blocks(), "셸 통합이 없으면 블록이 없다");

    assert!(state.apply(blocks_msg(
        1,
        serde_json::json!([{"cmd": "ls", "state": "done", "exit": 0}])
    )));
    assert_eq!(state.blocks(1).len(), 1);
    assert!(state.blocks(2).is_empty(), "다른 패널에 새면 안 된다");
    assert!(state.has_blocks());
}

#[test]
fn identical_block_list_does_not_request_a_repaint() {
    let mut state = SessionState::new();
    let msg = || blocks_msg(1, serde_json::json!([{"cmd": "ls", "state": "done"}]));
    assert!(state.apply(msg()));
    assert!(!state.apply(msg()), "안 바뀌었으면 다시 그릴 이유가 없다");
}

#[test]
fn blocks_of_a_closed_pane_are_dropped_with_its_screen() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10), (2, 10)]));
    state.apply(blocks_msg(2, serde_json::json!([{"cmd": "x", "state": "done"}])));
    assert_eq!(state.blocks(2).len(), 1);

    state.apply(layout_msg(&[(1, 10)]));   // 패널 2가 닫혔다
    assert!(state.blocks(2).is_empty(), "사라진 패널의 블록은 버린다");
}

#[test]
fn active_blocks_follow_the_active_pane() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10), (2, 10)]));
    state.apply(blocks_msg(2, serde_json::json!([{"cmd": "여기", "state": "done"}])));
    // layout_msg 는 active 를 패널 수로 준다(= 2).
    assert_eq!(state.active_blocks().len(), 1);
    assert_eq!(state.active_blocks()[0].command, "여기");
}

#[test]
fn blocks_without_a_layout_are_still_kept() {
    // 서버가 layout 보다 blocks 를 먼저 보내는 순간이 있을 수 있다.
    let mut state = SessionState::new();
    state.apply(blocks_msg(7, serde_json::json!([{"cmd": "a", "state": "done"}])));
    assert_eq!(state.blocks(7).len(), 1);
    assert!(state.active_blocks().is_empty(), "활성 패널을 아직 모른다");
}

// ---- 패널 경계선(P3 잔여) ----------------------------------------------------

/// 테두리가 있는 배치. `box` 는 내용보다 한 칸씩 큰 바깥 사각형이다(서버 규약).
fn bordered_layout(panes: &[(i64, [u16; 4])], active: i64) -> ServerMessage {
    let panes: Vec<serde_json::Value> = panes
        .iter()
        .map(|(id, [bx, by, bw, bh])| {
            serde_json::json!({
                "id": id, "x": bx + 1, "y": by + 1, "w": bw - 2, "h": bh - 2,
                "box": [bx, by, bw, bh], "title": "shell",
                "active": *id == active,
            })
        })
        .collect();
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 20, "rows": 8, "panes": panes,
        "active": active, "bordered": true
    }))
    .unwrap()
}

// ── P3 — 플러그인이 얹는 글자(셀 기여) ──────────────────────────────────────────

#[test]
fn plugin_cell_runs_are_painted_where_the_server_said() {
    // 시계가 이 길로 온다. 우리는 어느 폰트를 고르고 어디에 중앙 정렬하는지 **모른다** —
    // 그건 플러그인 한 벌의 일이고, 그 사실이 이 슬라이스의 요점이다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(screen_msg(1, "hi"));
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [],
        "runs": [{"x": 2, "y": 1, "text": "██", "style": {"bo": 1},
                  "theme": {"f": "success"}}]
    }))
    .unwrap();
    assert!(state.apply(cells), "화면이 바뀌었는데 안 바뀌었다고 했다");
    let canvas = state.composite().unwrap();
    assert!(
        canvas.row_text(1).contains("██"),
        "서버가 준 글자가 화면에 없다: {:?}",
        canvas.row_text(1)
    );
}

#[test]
fn a_zero_width_char_does_not_take_a_cell_of_its_own() {
    // 제보(pytmux-389 · 맥 `--frame-dump` 실측 2026-08-24): 변이 선택자(U+FE0F)가 든
    // 줄만 **한 칸씩 오른쪽으로 밀렸다**.
    //
    //   |A|   ← `|` 가 3번째 칸 (옳다)
    //   |⚠ |  ← `|` 가 4번째 칸 (밀렸다)
    //
    // 뿌리는 「칸을 나눌 때 폭을 묻는다」였다 — 변이 선택자·ZWJ·결합 표시는 **앞 글자에
    // 얹히는** 것이라 아무도 밀지 않는데, `char_cells` 는 계약상 폭 0 도 1 로 준다
    // (파이썬 `cellwidth.char_cells` 와 글자 하나까지 같아야 하는 계약이다).
    //
    // ⛔ 재는 것은 대조군과 **같은 자리**다: 선택자가 없는 줄과 있는 줄에서 닫는 `|` 가
    //    같은 칸에 서는가. 값 하나를 못박으면 다음 사람이 값만 고치고 지나간다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(screen_msg(1, "hi"));
    let marked = format!("|{}{}|", '\u{26a0}', '\u{fe0f}');
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [],
        "runs": [
            {"x": 0, "y": 0, "text": "|A|", "style": {}, "theme": {}},
            {"x": 0, "y": 1, "text": marked, "style": {}, "theme": {}}
        ]
    }))
    .unwrap();
    assert!(state.apply(cells), "화면이 바뀌었는데 안 바뀌었다고 했다");
    let canvas = state.composite().unwrap();
    let closing = |y: usize| canvas.row_text(y).chars().position(|c| c == '|' ).map(|first| {
        first + 1 + canvas.row_text(y).chars().skip(first + 1).position(|c| c == '|').unwrap_or(0)
    });
    assert_eq!(
        closing(0),
        closing(1),
        "폭 0 글자가 칸을 먹어 그 줄이 밀렸다 — 대조군 {:?} vs {:?}",
        canvas.row_text(0),
        canvas.row_text(1)
    );
    assert!(closing(0).is_some(), "대조군에 닫는 `|` 가 없다 — 오라클이 공허하다");
}

#[test]
fn the_semantic_colour_is_resolved_by_us_not_the_server() {
    // 색의 권위는 **이 클라의 테마**다(설계 §10 위험표). 서버는 이름만 싣는다 —
    // 달력의 '오늘'처럼 **배경**에 강조색을 까는 자리도 있어서 전경만으로는 못 나른다.
    use crate::style::{Color, NamedColor};
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(screen_msg(1, "hi"));
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [],
        "runs": [{"x": 0, "y": 0, "text": "6", "style": {"f": "black", "bo": 1},
                  "theme": {"b": "success"}}]
    }))
    .unwrap();
    state.apply(cells);
    let canvas = state.composite().unwrap();
    let cell = canvas.cell(0, 0).expect("칸이 없다");
    assert_eq!(
        cell.style.bg,
        Some(Color::Named(NamedColor::BrightGreen)),
        "의미 이름이 우리 테마 색으로 안 풀렸다"
    );
    assert_eq!(
        cell.style.fg,
        Some(Color::Named(NamedColor::Black)),
        "런에 실린 리터럴 글자색이 사라졌다"
    );
}

#[test]
fn a_zone_hit_carries_back_the_name_we_cannot_read() {
    // 우리는 `‹` 가 지난달인지 지난해인지 **모른다**. 아는 것은 "그 자리를 눌렀다" 뿐이고
    // 뜻은 플러그인이 정한다(설계 §4.4).
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [], "runs": [],
        "zones": [{"x": 4, "y": 2, "w": 2, "h": 1, "pane": 1,
                   "name": "calendar", "do": "prev"}],
        "keys": [{"key": "left", "pane": 1, "name": "calendar", "do": "prev"}]
    }))
    .unwrap();
    state.apply(cells);
    assert_eq!(
        state.overlay_zone_at(5, 2),
        Some(("calendar".to_owned(), 1, "prev".to_owned()))
    );
    assert_eq!(state.overlay_zone_at(6, 2), None, "자리 밖을 눌렀는데 맞았다고 한다");
    assert_eq!(
        state.overlay_key("left"),
        Some(("calendar".to_owned(), 1, "prev".to_owned()))
    );
    assert_eq!(state.overlay_key("right"), None, "표에 없는 키를 가져갔다");
}

#[test]
fn one_pane_holds_one_overlay() {
    // 정본 규칙이다 — 시계를 켜면 그 패널의 달력이 닫힌다. 밀려난 쪽을 **서버에도**
    // 알려야 두 그림이 겹쳐 오지 않는다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    let first = state.toggle_overlay("calendar").expect("패널이 있는데 못 켰다");
    assert!(first.on && first.closed.is_none());
    let second = state.toggle_overlay("clock").expect("못 켰다");
    assert!(second.on);
    assert_eq!(second.closed.as_deref(), Some("calendar"), "밀려난 것을 안 알린다");
    // 같은 것을 다시 누르면 끈다(그때는 밀려난 것이 없다).
    let third = state.toggle_overlay("clock").expect("못 껐다");
    assert!(!third.on && third.closed.is_none());
}

#[test]
fn opening_an_overlay_twice_is_idempotent() {
    // ★ §10-21ⓡ. 정본 계약이다(`plugins/calendar/__init__.py`: "멱등 — open 시 같은
    //   패널의 시계는 닫는다"). 토글로 흉내 내면 두 번째 `open-clock` 이 **꺼 버린다** —
    //   그것이 이 함수가 토글과 따로 있는 이유다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    let first = state.set_overlay("clock", true).expect("패널이 있는데 못 켰다");
    assert!(first.on);
    let again = state.set_overlay("clock", true).expect("못 켰다");
    assert!(again.on, "두 번째 open 이 꺼졌다고 답했다");
    // ★ **반환값만 보면 공허하다** — 변이(두 번째 open 을 토글로 바꾸기)가 살아남아
    //   그것을 알려 줬다. 실제 상태를 캐물어야 한다: 지금 켜져 있다면 **토글은 끈다**.
    assert!(
        !state.toggle_overlay("clock").unwrap().on,
        "두 번째 open 이 실제로는 꺼 버렸다 — 멱등이 아니다"
    );
}

#[test]
fn closing_an_overlay_that_is_not_open_still_says_closed() {
    // 끄기도 멱등이다. 여기서 `None` 을 돌려주면 서버에 알림이 안 가고, 서버가 그리던
    // 셀이 남을 수 있다(끄기는 반복해도 안전해야 한다).
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    let off = state.set_overlay("clock", false).expect("패널이 있는데 못 껐다");
    assert!(!off.on && off.closed.is_none());
}

#[test]
fn an_explicit_open_still_pushes_the_other_overlay_out() {
    // 상호 배타는 토글이 아니라 **켜기**의 성질이다 — 명시적 open 에도 걸려야 한다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    state.set_overlay("calendar", true).unwrap();
    let clock = state.set_overlay("clock", true).unwrap();
    assert_eq!(clock.closed.as_deref(), Some("calendar"), "밀려난 것을 안 알린다");
}

#[test]
fn the_toggle_still_toggles_after_being_rebuilt_on_set() {
    // `toggle_overlay` 를 `set_overlay` 위에 다시 세웠다 — 그 뜻이 안 바뀌었는지 본다
    // (여기가 어긋나면 `prefix t` 가 조용히 달라진다).
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    assert!(state.toggle_overlay("clock").unwrap().on, "첫 토글은 켠다");
    assert!(!state.toggle_overlay("clock").unwrap().on, "두 번째 토글은 끈다");
}

#[test]
fn a_click_can_close_the_overlay_of_the_pane_it_landed_on() {
    // pytmux-156 · 정본 `clientwidgets.py:544`. 판을 누르면 닫는 길에는 **누른 패널**을
    // 지목해 끄는 판정이 있어야 한다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    state.set_overlay("clock", true).expect("패널이 있는데 못 켰다");
    assert_eq!(state.overlay_on_pane(1), Some("clock"));
    let (name, t) = state.close_overlay_on_pane(1).expect("켜져 있는데 못 껐다");
    assert_eq!(name, "clock");
    assert_eq!((t.pane, t.on, t.closed), (1, false, None));
    // 실제로 꺼졌나 — 반환값만 보면 공허하다(`opening_an_overlay_twice` 가 가르친 것).
    assert_eq!(state.overlay_on_pane(1), None, "껐다고 답하고 안 껐다");
    assert!(state.toggle_overlay("clock").unwrap().on, "꺼져 있으니 토글은 켜야 한다");
}

#[test]
fn a_pane_with_no_overlay_is_not_a_close() {
    // ⛔ 끄기의 멱등(`set_overlay`)을 여기서 흉내 내면 **오버레이가 없는 패널을 누른
    //   것까지** "닫았다"가 되어, 뷰가 그 클릭을 삼킨다(선택·포커스가 통째로 죽는다).
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    assert_eq!(state.overlay_on_pane(1), None);
    assert!(state.close_overlay_on_pane(1).is_none(), "안 켜진 패널을 껐다고 답했다");
    // 남의 패널 것도 안 집는다.
    state.set_overlay("clock", true).unwrap();
    assert!(state.close_overlay_on_pane(99).is_none(), "없는 패널의 것을 껐다");
    assert_eq!(state.overlay_on_pane(1), Some("clock"), "남의 클릭이 이걸 껐다");
}

#[test]
fn closing_by_pane_reaches_the_pane_that_is_not_active() {
    // ☠ 여기가 `set_overlay` 로 못 가는 이유다 — 저것은 **활성 패널** 전용이라,
    //   비활성 패널에 뜬 시계를 누르면 **엉뚱한 패널의 오버레이**가 사라진다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)])); // active = 1
    state.set_overlay("clock", true).unwrap();
    state.apply(layout_msg(&[(1, 6), (2, 6)])); // active = 2 로 옮겨 간다
    state.set_overlay("calendar", true).unwrap(); // 활성(2)에 달력
    let (name, t) = state.close_overlay_on_pane(1).expect("비활성 패널 것을 못 껐다");
    assert_eq!((name.as_str(), t.pane), ("clock", 1));
    assert_eq!(state.overlay_on_pane(2), Some("calendar"), "활성 패널 것이 대신 꺼졌다");
}

#[test]
fn a_dimmed_pane_keeps_its_text_but_loses_its_brightness() {
    // 시계는 패널을 **덮되 뒤가 비쳐 보인다**. 딤은 새 글자가 아니라 있는 셀을 바꾸는
    // 일이라 런으로 못 나른다 — 서버는 "어느 패널"만 말하고 계산은 우리가 한다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(screen_msg(1, "hi"));
    let before = state.composite().unwrap();
    let bright = before.cell(0, 0).cloned();
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [1], "runs": []
    }))
    .unwrap();
    state.apply(cells);
    let after = state.composite().unwrap();
    assert!(after.text().contains("hi"), "딤이 글자를 지웠다:\n{}", after.text());
    assert_ne!(
        after.cell(0, 0).cloned(),
        bright,
        "덮으라고 했는데 뒤가 그대로 밝다"
    );
}

#[test]
fn a_bordered_pane_is_framed() {
    let mut state = SessionState::new();
    state.apply(bordered_layout(&[(1, [0, 0, 10, 4])], 1));
    state.apply(screen_msg(1, "hi"));
    let canvas = state.composite().unwrap();
    let head = |y: usize| canvas.row_text(y).chars().take(10).collect::<String>();
    assert_eq!(head(0), "┌────────┐");
    assert!(canvas.row_text(1).starts_with("│hi"), "{}", canvas.row_text(1));
    assert_eq!(head(3), "└────────┘");
}

#[test]
fn no_box_means_no_frame() {
    // 패널 하나 + single-border off — 내용이 화면을 꽉 쓴다. 없는 테두리를 그리면
    // 서버가 준 내용 한 줄이 가려진다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(screen_msg(1, "hi"));
    let canvas = state.composite().unwrap();
    assert!(
        !canvas.text().contains('┌'),
        "box 가 없는데 테두리를 그렸다:\n{}",
        canvas.text()
    );
}

#[test]
fn touching_panes_merge_their_shared_edge() {
    // 좌우로 붙은 두 패널의 맞닿는 변은 ┬·┴ 로 이어져야 한 장의 격자처럼 보인다.
    let mut state = SessionState::new();
    state.apply(bordered_layout(&[(1, [0, 0, 10, 4]), (2, [9, 0, 10, 4])], 1));
    let canvas = state.composite().unwrap();
    let top = canvas.row_text(0);
    assert_eq!(
        top.chars().nth(9),
        Some('┬'),
        "맞닿은 상단 모서리가 안 합쳐졌다: {top}"
    );
    assert_eq!(canvas.row_text(3).chars().nth(9), Some('┴'));
}

/// 2×2 격자(20×8) — 분할선은 세로 x=9 · 가로 y=4 이고 한가운데 (9,4) 가 네 패널의 교차다.
/// `popup` 을 주면 그 위에 팝업 상자를 띄운다.
fn grid_with_popup(popup: Option<serde_json::Value>) -> ServerMessage {
    let panes: Vec<serde_json::Value> =
        [(1, [0u16, 0, 10, 5]), (2, [9, 0, 11, 5]), (3, [0, 4, 10, 4]), (4, [9, 4, 11, 4])]
            .iter()
            .map(|(id, [bx, by, bw, bh])| {
                serde_json::json!({
                    "id": id, "x": bx + 1, "y": by + 1, "w": bw - 2, "h": bh - 2,
                    "box": [bx, by, bw, bh], "title": "shell", "active": *id == 1,
                })
            })
            .collect();
    let mut msg = serde_json::json!({
        "t": "layout", "cols": 20, "rows": 8, "panes": panes, "active": 1, "bordered": true
    });
    if let Some(p) = popup {
        msg["popup"] = p;
    }
    serde_json::from_value(msg).unwrap()
}

#[test]
fn panes_meeting_at_a_cross_still_merge_into_a_plus() {
    // 대조군(pytmux-664): 팝업 테두리를 덮어쓰게 바꿔도 **패널 경계끼리**의 합성은 그대로다.
    let mut state = SessionState::new();
    state.apply(grid_with_popup(None));
    let canvas = state.composite().unwrap();
    assert_eq!(canvas.cell(9, 4).map(|c| c.ch), Some('┼'), "\n{}", canvas.text());
    assert_eq!(canvas.cell(9, 2).map(|c| c.ch), Some('│'));
    assert_eq!(canvas.cell(0, 4).map(|c| c.ch), Some('├'));
}

#[test]
fn a_popup_border_overwrites_the_split_lines_it_crosses() {
    // pytmux-664(맥 실측): 팝업 테두리가 뒤 분할선과 만나는 칸이 `┼` 로 그려졌다 — 상자
    // 글자를 경계 비트로 합성했기 때문이다. 팝업은 격자 위에 **뜬** 상자라 정본
    // (`clientrender.put_cell`)처럼 덮어써야 한다: 위·아래 변은 `─`, 왼·오른 변은 `│`.
    let mut state = SessionState::new();
    state.apply(grid_with_popup(Some(serde_json::json!({
        "id": 99, "x": 4, "y": 1, "w": 12, "h": 6,
        "cx": 5, "cy": 2, "cw": 10, "ch": 4, "title": ""
    }))));
    let canvas = state.composite().unwrap();
    let at = |x: usize, y: usize| canvas.cell(x, y).map(|c| c.ch);
    // 위·아래 변이 세로 분할선(x=9)을 지나는 칸.
    assert_eq!(at(9, 1), Some('─'), "위 변이 분할선과 합성됐다:\n{}", canvas.text());
    assert_eq!(at(9, 6), Some('─'), "아래 변이 분할선과 합성됐다:\n{}", canvas.text());
    // 왼·오른 변이 가로 분할선(y=4)을 지나는 칸.
    assert_eq!(at(4, 4), Some('│'), "왼 변이 분할선과 합성됐다:\n{}", canvas.text());
    assert_eq!(at(15, 4), Some('│'), "오른 변이 분할선과 합성됐다:\n{}", canvas.text());
    // 모서리도 덮어쓴다 — 패널 테두리(y=0 은 위 테두리 · x=4 아래) 위에 서도 모양 그대로.
    assert_eq!(at(4, 1), Some('┌'));
    assert_eq!(at(15, 6), Some('┘'));
    // 팝업 밖의 격자 교차는 그대로 합성된다.
    assert_eq!(at(9, 0), Some('┬'), "팝업 밖 합성까지 깨졌다:\n{}", canvas.text());
}

/// 팝업 상단 테두리 줄의 글자들(`x..x+w`) — 제목 자리를 재는 데 쓴다.
fn popup_top_row(popup: serde_json::Value) -> String {
    let y = popup["y"].as_u64().unwrap() as usize;
    let x0 = popup["x"].as_u64().unwrap() as usize;
    let x1 = x0 + popup["w"].as_u64().unwrap() as usize;
    let mut state = SessionState::new();
    state.apply(grid_with_popup(Some(popup)));
    let canvas = state.composite().unwrap();
    (x0..x1).map(|x| canvas.cell(x, y).map_or('?', |c| c.ch)).collect()
}

#[test]
fn a_popup_title_is_centred_on_the_top_border_like_the_canon() {
    // pytmux-938(맥 실측 · 664 코멘트 251169): 정본 `clientio._composite` ③ 은 제목을 상단
    // 테두리 **가운데**에 놓는다 — `label = " 제목 "[:pw-2]` · `start = px + max(1, (pw-len)//2)`.
    // GUI 는 `x+1` 부터 왼쪽 정렬이었다. 기대값은 그 식을 손으로 푼 것이다.
    // ① 짧은 제목: px=2 · pw=16 · label=" htop "(6) → start = 2 + 5 = 7.
    let row = popup_top_row(serde_json::json!({
        "id": 99, "x": 2, "y": 1, "w": 16, "h": 5, "cx": 3, "cy": 2, "cw": 14, "ch": 3,
        "title": "htop"
    }));
    assert_eq!(row, "┌──── htop ────┐", "가운데가 아니다: {row:?}");
    // ② 홀수 남는 칸은 왼쪽이 작다(`//`): pw=15 · label=" ab "(4) → start = 2 + 5 = 7.
    let row = popup_top_row(serde_json::json!({
        "id": 99, "x": 2, "y": 1, "w": 15, "h": 5, "cx": 3, "cy": 2, "cw": 13, "ch": 3,
        "title": "ab"
    }));
    assert_eq!(row, "┌──── ab ─────┐", "남는 칸 나눔이 정본과 다르다: {row:?}");
}

#[test]
fn an_overlong_popup_title_is_cut_between_the_corners() {
    // 넘치면 `" 제목 "` 을 `pw-2` 글자로 자르고 `start = px + max(1, 0) = px+1` — 두 모서리는
    // 그대로 남는다(정본 `px < gx < x2` · 모서리 침범 방지). pw=8 → label 6 글자 " abcde".
    let row = popup_top_row(serde_json::json!({
        "id": 99, "x": 4, "y": 1, "w": 8, "h": 4, "cx": 5, "cy": 2, "cw": 6, "ch": 2,
        "title": "abcdefghij"
    }));
    assert_eq!(row, "┌ abcde┐", "넘친 제목이 정본처럼 잘리지 않았다: {row:?}");
}

#[test]
fn a_blank_popup_title_draws_no_label() {
    // 정본은 제목을 `strip()` 한 뒤 비면 안 그린다 — 공백 제목이 테두리에 빈 틈을 내면 안 된다.
    let row = popup_top_row(serde_json::json!({
        "id": 99, "x": 2, "y": 1, "w": 10, "h": 4, "cx": 3, "cy": 2, "cw": 8, "ch": 2,
        "title": "   "
    }));
    assert_eq!(row, "┌────────┐", "공백 제목이 테두리를 끊었다: {row:?}");
    // 정본은 폭 4 부터 제목을 그린다(`pw >= 4`) — 종전 GUI 는 `w > 4` 라 폭 4 에서 안 그렸다.
    let row = popup_top_row(serde_json::json!({
        "id": 99, "x": 2, "y": 1, "w": 4, "h": 3, "cx": 3, "cy": 2, "cw": 2, "ch": 1,
        "title": "x"
    }));
    assert_eq!(row, "┌ x┐", "폭 4 팝업의 제목이 정본과 다르다: {row:?}");
}

#[test]
fn the_active_pane_owns_the_shared_edge_colour() {
    // 나중에 그린 쪽 색이 남는다 = 활성 패널의 테두리가 이웃 위로 온다.
    // **활성 패널을 목록 앞에 둔다** — 선언 순서대로 그리면 뒤의 비활성 패널이 공유
    // 변을 덮어써서 이 단언이 깨진다(순서가 실제로 계약임을 이 배치가 증명한다).
    let mut state = SessionState::new();
    state.apply(bordered_layout(&[(1, [0, 0, 10, 4]), (2, [9, 0, 10, 4])], 1));
    let canvas = state.composite().unwrap();
    // 맞닿는 변은 x=9 다 — 왼쪽 패널(비활성)도 같은 자리에 그린다.
    let shared = canvas.cell(9, 1).expect("맞닿는 변이 없다");
    assert_eq!(shared.ch, '│');
    assert!(
        shared.style.bold,
        "활성 패널이 공유 변을 가져가야 한다(파이썬 클라와 같은 순서)"
    );
    assert!(
        !canvas.cell(18, 1).unwrap().style.bold,
        "비활성 패널의 바깥 변까지 활성색이 되면 안 된다"
    );
}

#[test]
fn default_title_is_not_drawn_but_a_renamed_one_is() {
    // 서버는 모든 패널의 title 을 보낸다 — 기본값 'shell' 까지 그리면 잡음이다.
    let mut state = SessionState::new();
    state.apply(bordered_layout(&[(1, [0, 0, 12, 4])], 1));
    assert!(!state.composite().unwrap().text().contains("shell"));

    let renamed: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 20, "rows": 8, "active": 1, "bordered": true,
        "panes": [{"id": 1, "x": 1, "y": 1, "w": 10, "h": 2,
                   "box": [0, 0, 12, 4], "title": "빌드", "active": true}]
    }))
    .unwrap();
    state.apply(renamed);
    let top = state.composite().unwrap().row_text(0);
    assert!(top.contains("빌드"), "이름을 바꾸면 테두리에 보인다: {top}");
    // 모서리는 **셀 좌표**로 본다 — 이름이 넓은 글자라 글자 수와 칸 수가 다르다.
    let canvas = state.composite().unwrap();
    assert_eq!(canvas.cell(0, 0).unwrap().ch, '┌', "{top}");
    assert_eq!(canvas.cell(11, 0).unwrap().ch, '┐', "이름이 모서리를 밀어냈다: {top}");
}

#[test]
fn titlebars_are_drawn_with_a_fill_to_the_right() {
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 20, "rows": 8, "active": 1, "border_status": true,
        "panes": [{"id": 1, "x": 0, "y": 1, "w": 20, "h": 6, "active": true}],
        "titlebars": [{"x": 0, "y": 0, "w": 20, "title": "빌드", "active": true}]
    }))
    .unwrap();
    let mut state = SessionState::new();
    state.apply(msg);
    let bar = state.composite().unwrap().row_text(0);
    assert!(bar.starts_with(" 빌드 "), "제목줄: {bar}");
    assert!(bar.ends_with('─'), "라벨 뒤는 채움선: {bar}");
}

// ── 트리·버퍼 목록(패리티 G3b) ───────────────────────────────────────────────
//
// 펴는 규칙이 proto 에 있는 이유: 목록 화면은 **줄 번호로 고른다**. 두 뷰가 각자 펴면
// GUI 에서 고른 줄과 TUI 에서 고른 줄이 다른 것을 가리킨다 — 조용한 어긋남이다.

fn tree_msg(json: serde_json::Value) -> ServerMessage {
    serde_json::from_value(json).unwrap()
}

#[test]
fn a_single_session_tree_starts_at_the_tabs() {
    // 세션이 하나뿐일 때 세션 줄은 **고를 수도 없는 줄**을 목록 맨 위에 얹을 뿐이다.
    let mut state = SessionState::new();
    state.apply(tree_msg(serde_json::json!({
        "t": "tree",
        "sessions": [{"name": "0", "windows": [
            {"index": 0, "name": "쉘", "active": true, "panes": [{"id": 1, "cmd": "bash"}]}
        ]}]
    })));
    let rows = state.tree_rows();
    // 정본 `ChooseTreeScreen` 은 패널이 **하나여도** 패널 줄을 싣는다(pytmux-593).
    assert_eq!(rows.len(), 2, "{rows:?}");
    assert_eq!(rows[0].depth, 0);
    assert_eq!(rows[0].window, Some(0));
    assert_eq!(rows[0].label, "0:쉘  (1 panes)");
    assert!(rows[0].active);
    assert_eq!((rows[1].depth, rows[1].pane), (1, Some(1)));
    assert_eq!(rows[1].label, "└ [local] bash");
}

#[test]
fn every_pane_gets_its_own_row_like_canon() {
    // 정본 트리는 탭마다 패널 줄을 **전부** 싣는다(pytmux-593 — 종전엔 둘 이상만).
    let mut state = SessionState::new();
    state.apply(tree_msg(serde_json::json!({
        "t": "tree",
        "sessions": [{"name": "0", "windows": [
            {"index": 0, "name": "쉘", "panes": [{"id": 1, "cmd": "bash"}]},
            {"index": 1, "name": "일", "panes": [
                {"id": 2, "cmd": "vim", "title": "메모"},
                {"id": 3, "cmd": "ssh", "remote": true}
            ]}
        ]}]
    })));
    let rows = state.tree_rows();
    assert_eq!(rows.len(), 5, "{rows:?}");
    assert_eq!(rows[2].window, Some(1));
    assert_eq!(rows[3].pane, Some(2));
    assert_eq!(rows[3].label, "└ [local] vim · 메모");
    // 원격 여부는 **서버 판정**을 그대로 쓴다 — 클라가 이름으로 짐작하지 않는다.
    assert_eq!(rows[4].label, "└ [ssh] ssh");
}

#[test]
fn several_sessions_are_flattened_without_header_rows_like_canon() {
    let mut state = SessionState::new();
    state.apply(tree_msg(serde_json::json!({
        "t": "tree",
        "sessions": [
            {"name": "일", "windows": [{"index": 0, "name": "a", "panes": [{"id": 1}]}]},
            {"name": "놀이", "windows": [{"index": 1, "name": "b", "panes": [{"id": 2}]}]}
        ]
    })));
    let rows = state.tree_rows();
    // 정본은 세션 머리줄 없이 창을 평평하게 잇는다(pytmux-593 · 사람 결정 2026-11-13).
    assert_eq!(rows.len(), 4, "{rows:?}");
    assert!(rows.iter().all(|r| r.window.is_some()), "고를 수 없는 줄이 섞였다");
    assert_eq!(rows[0].depth, 0);
    assert_eq!(rows[2].label, "1:b  (1 panes)");
    // cmd 가 비면 정본처럼 `shell` 이다(종전 `?`).
    assert_eq!(rows[1].label, "└ [local] shell");
}

#[test]
fn a_pinned_tab_is_marked_in_the_tree() {
    let mut state = SessionState::new();
    state.apply(tree_msg(serde_json::json!({
        "t": "tree",
        "sessions": [{"name": "0", "windows": [
            {"index": 0, "name": "고정", "pinned": true, "panes": [{"id": 1}]}
        ]}]
    })));
    assert!(state.tree_rows()[0].label.contains('*'), "핀 표식이 없다");
}

#[test]
fn no_tree_means_no_rows_not_a_panic() {
    // 화면은 **요청을 보낸 직후** 열린다 — 회신이 오기 전 한 프레임은 목록이 비어 있다.
    assert!(SessionState::new().tree_rows().is_empty());
}

#[test]
fn buffers_are_kept_as_the_server_numbered_them() {
    // 붙여넣기 명령이 그 번호를 그대로 쓴다 — 클라가 다시 매기면 엉뚱한 버퍼가 붙는다.
    let mut state = SessionState::new();
    state.apply(tree_msg(serde_json::json!({
        "t": "buffers",
        "items": [{"i": 0, "preview": "첫 줄"}, {"i": 1, "preview": "둘째"}]
    })));
    assert_eq!(state.buffers().len(), 2);
    assert_eq!(state.buffers()[1].index, 1);
    assert_eq!(state.buffers()[0].preview, "첫 줄");
}

// ── 상태줄 표식(패리티 G6) ───────────────────────────────────────────────────
//
// 서버는 이 값들을 `status` 에 매번 실어 보냈고, 클라는 **탭 목록만 꺼내 쓰고 나머지를
// 버리고 있었다**. 그래서 줌·동기화 안에 있는지 화면에서 알 수 없었다.

fn status_with(extra: serde_json::Value) -> ServerMessage {
    let mut obj = serde_json::json!({"t": "status", "windows": []});
    for (k, v) in extra.as_object().unwrap() {
        obj[k] = v.clone();
    }
    serde_json::from_value(obj).unwrap()
}

#[test]
fn status_repaints_when_only_plugin_badges_change() {
    let mut state = SessionState::new();
    let status = |text| status_with(serde_json::json!({
        "plugin_badges": [{"name": "claude-code", "text": text}]
    }));
    assert!(state.apply(status("12%")));
    assert!(state.apply(status("13%")));
    assert_eq!(state.plugin_badges()[0].text, "13%");
    assert!(state.apply(status_with(serde_json::json!({}))));
    assert!(state.plugin_badges().is_empty());
}

#[test]
fn status_does_not_repaint_for_identical_plugin_badges() {
    let mut state = SessionState::new();
    let status = status_with(serde_json::json!({
        "plugin_badges": [{"name": "claude-code", "text": "12%"}]
    }));
    state.apply(status.clone());
    assert!(!state.apply(status));
    assert!(!state.apply(status_with(serde_json::json!({
        "plugin_badges": [{"name": "claude-code", "text": "12%"}, {"name": "rec", "text": "REC"}]
    }))));
}

#[test]
fn status_repaints_when_only_content_tab_markers_change() {
    let mut state = SessionState::new();
    let status = |kind, content| status_with(serde_json::json!({
        "windows": [{"index": 0, "name": "docs", "kind": kind, "content": content}]
    }));
    state.apply(status("pane", ""));
    assert!(state.apply(status("content", "first")));
    assert!(!state.apply(status("content", "second")));
    assert_eq!(state.content_tab_kind(0), Some("second"));
    assert!(state.apply(status("pane", "")));
}

#[test]
fn status_repaints_when_only_a_plugin_setting_text_changes() {
    let mut state = SessionState::new();
    let command = "claude-auto-redraw";
    let status = |text| status_with(serde_json::json!({"claude_auto_redraw": text}));
    state.apply(status_with(serde_json::json!({
        "plugin_surface": {"command_options": [{
            "name": command, "state": "claude_auto_redraw",
            "choices": [["idle", "Idle"], ["corruption", "Corruption"]]
        }]},
        "claude_auto_redraw": "idle"
    })));
    assert!(state.apply(status("corruption")));
    assert_eq!(state.plugin_option_text(command), Some("corruption"));
    assert_eq!(state.plugin_option_value(command), Some("on"));
    assert!(!state.apply(status("corruption")));
    assert!(!state.apply(status_with(serde_json::json!({}))));
}

#[test]
fn the_flags_come_from_the_status_message() {
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({
        "zoomed": true, "sync": true, "pane_title": "빌드",
        "monitor_activity": true, "monitor_bell": false, "auto_rename": true
    })));
    let flags = state.flags();
    assert!(flags.zoomed && flags.sync && flags.monitor_activity);
    assert!(!flags.monitor_bell);
    assert_eq!(flags.pane_title, "빌드");
}

#[test]
fn exit_empty_is_unknown_until_the_server_says_it() {
    // ★ G9s — 이 칸은 2026-07-30 에야 서버 status 에 실렸다. 안 온 것을 기본
    //   `false` 로 읽으면 서버 기본(on)과 **반대인 거짓말**이 된다 — 모르면 None.
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({})));
    assert_eq!(state.flags().exit_empty, None, "안 왔는데 안다고 했다");
    state.apply(status_with(serde_json::json!({"exit_empty": true})));
    assert_eq!(state.flags().exit_empty, Some(true));
    state.apply(status_with(serde_json::json!({"exit_empty": false})));
    assert_eq!(state.flags().exit_empty, Some(false));
}

#[test]
fn only_the_flags_that_are_on_get_a_badge() {
    // 꺼진 것까지 적으면 줄이 길어져 정작 켜진 것이 눈에 안 띈다.
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({"zoomed": true})));
    assert_eq!(state.flags().badges(), vec!["[줌]"]);
}

#[test]
fn the_sync_badge_is_always_there_when_sync_is_on() {
    // ★ 동기화는 **입력이 복제되는 상태**다. 모르고 치면 모든 패널에서 같은 명령이 돈다 —
    // 표식 중 가장 위험한 것이라 빠지면 안 된다.
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({"sync": true})));
    assert!(state.flags().badges().contains(&"[동기화]"), "{:?}", state.flags());
}

#[test]
fn a_status_that_only_changes_a_flag_still_repaints() {
    // 탭 목록은 그대로인데 줌만 바뀌는 경우가 있다 — 그때 다시 안 그리면 표식이 안 뜬다.
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({})));
    assert!(
        state.apply(status_with(serde_json::json!({"zoomed": true}))),
        "표식만 바뀌었을 때 repaint 를 안 걸었다"
    );
}

#[test]
fn an_old_server_without_the_fields_is_fine() {
    // 구버전 서버는 이 키들을 안 보낸다 — 없으면 전부 꺼진 것으로 본다.
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({})));
    assert!(state.flags().badges().is_empty());
}

// ── 비활성 패널 딤(패리티 G6b) ────────────────────────────────────────────────

#[test]
fn only_the_inactive_panes_are_dimmed() {
    // ★ 활성 패널까지 흐려지면 이 기능의 뜻이 정확히 뒤집힌다.
    let mut state = SessionState::new();
    state.apply(layout_two_panes());
    state.apply(dim_screen(1, "AAAA"));
    state.apply(dim_screen(2, "BBBB"));
    state.set_inactive_dim(true, 0.5);
    let canvas = state.composite().expect("합성");
    let style_at = |x: usize| canvas.cell(x, 0).map(|c| c.style);
    // 패널 1 이 활성이다(layout_two_panes 의 active).
    assert_ne!(style_at(0), style_at(40), "두 패널의 스타일이 같다 — 딤이 안 걸렸다");
}

#[test]
fn turning_the_dim_off_leaves_both_panes_alone() {
    let mut state = SessionState::new();
    state.apply(layout_two_panes());
    state.apply(dim_screen(1, "AAAA"));
    state.apply(dim_screen(2, "AAAA"));
    state.set_inactive_dim(false, 0.5);
    let canvas = state.composite().expect("합성");
    assert_eq!(
        canvas.cell(0, 0).map(|c| c.style),
        canvas.cell(40, 0).map(|c| c.style),
        "꺼 뒀는데 흐려졌다"
    );
}

fn layout_two_panes() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [
            {"id": 1, "x": 0, "y": 0, "w": 40, "h": 4, "title": "a"},
            {"id": 2, "x": 40, "y": 0, "w": 40, "h": 4, "title": "b"},
        ]
    }))
    .unwrap()
}


/// 딤 오라클이 쓰는 화면 한 장(글자 하나로 채운다).
fn dim_screen(pane: i64, text: &str) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "screen", "pane": pane,
        "rows": [[[text, {"fg": "white"}]]],
    }))
    .unwrap()
}

// ── 알림 이력(패리티 G6c) ─────────────────────────────────────────────────────

#[test]
fn a_notice_is_not_dropped_on_the_floor() {
    // ★ 이 변형이 없던 동안 `remote-attach` 실패는 조용히 버려졌다 — 사용자에게는
    // "명령을 쳤는데 아무 일도 안 남"으로만 보였다.
    let mut state = SessionState::new();
    assert!(state.apply(notice("붙였다", Some("ok"))));
    assert_eq!(state.notices().len(), 1);
    assert_eq!(state.notices().next().map(|n| n.severity), Some(Severity::Ok));
}

#[test]
fn a_notice_with_ingredients_is_rebuilt_in_our_own_locale() {
    // 서버가 미는 알림도 **자리가 있으면** 원문이 키가 못 된다(`remote-attach {target} 실패 —
    // {why}`). 서버가 같이 싣는 `key`+`kw` 는 정본 클라의 도메인 키라 우리 표(한국어 원문이
    // 키)로는 아무것도 못 찾는다 — `i18n` 재료를 읽어야 한다. (종전 예시였던 자동재개 알림은
    // pytmux-526 에서, 그 다음 예시였던 전송 에러 자동 재시도 알림은 pytmux-882 에서 기능째
    // 걷었다.)
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "notice", "sev": "info",
        "text": "remote-attach box2 실패 — 거부됨",
        "key": "msg.remote_attach_fail",
        "kw": {"target": "box2", "why": "거부됨"},
        "i18n": {"text": {"fmt": "remote-attach {target} 실패 — {why}",
                          "args": {"target": "box2", "why": "refused"}}}
    }))
    .unwrap();
    // ★ 로케일을 **받는 순간**에 건다 — 알림은 도착할 때 글이 되고 그 뒤로는 String 이다
    //   (모듈 문서: *"이미 만들어 둔 String(지난 알림 등)은 옛 언어로 남는다"* — 정본과
    //   같은 규약이라, 나중에 `lang` 을 바꿔도 지난 알림은 그대로다).
    let mut state = SessionState::new();
    base::i18n::with_locale("en", || state.apply(msg));
    let shown = state.notices().next().expect("알림이 안 쌓였다").text.clone();
    assert_eq!(
        shown, "remote-attach box2 failed — refused",
        "서버가 지은 한국어가 그대로 샜다 — notice 의 i18n 재료를 안 읽는 것이다"
    );
}

#[test]
fn a_rows_columns_are_read_in_our_own_locale_but_its_name_is_not() {
    // 줄의 **칸**은 플러그인이 적은 말이고(`<상위>`·실패 사유) **이름**은 자료다
    // (파일 이름). 종전에는 칸도 자료로 취급해 그대로 그렸고, 그래서 `mdir` 을
    // 카탈로그로 옮긴 뒤에도 영어 클라에는 `<상위>` 가 한국어로 떴다.
    let row = PluginRow {
        key: "/tmp".to_owned(),
        // 이름이 하필 카탈로그에 있는 말과 같아도 **번역되면 안 된다** — 그런 이름의
        // 파일이 실제로 있을 수 있고, 번역된 이름으로는 그 파일을 못 찾는다.
        label: "빈 디렉터리입니다".to_owned(),
        cols: vec!["<상위>".to_owned(), "<DIR>".to_owned()],
        tag: String::new(),
        depth: 0,
        expand: String::new(),
        i18n: Default::default(),
        // 찾기 이름·이어지는 줄도 없다(pytmux-611·616) — 이 시험의 축이 아니다.
        find: String::new(),
        more: Vec::new(),
    };
    // 그리는 자리가 부르는 것과 **같은 함수**로 잰다 — `label` 을 직접 읽으면 뷰가
    // 그 자리에서 무엇을 하는지는 안 재는 오라클이 된다.
    let (cols, label) = base::i18n::with_locale("en", || (row.say_cols(), row.say_label()));
    assert_eq!(
        cols,
        vec!["<UP>".to_owned(), "<DIR>".to_owned()],
        "줄의 칸이 서버 로케일 그대로 샜다(`say_cols` 를 안 거치는 것이다)"
    );
    assert_eq!(label, "빈 디렉터리입니다", "이름을 번역했다 — 그건 자료다");
}

#[test]
fn a_row_whose_name_is_words_says_it_and_then_we_translate_it() {
    // pytmux-2: 권한모드 줄의 그 자리는 이름이 아니라 **말**이다. 판정은 우리가 하지
    // 않는다 — 플러그인이 재료를 실어 보내면 말이고, 안 보내면 위 테스트대로 자료다.
    // 이 갈림이 없으면 둘 중 하나는 반드시 틀린다(이름이 번역되거나 말이 한국어로 남거나).
    let row: PluginRow = serde_json::from_value(serde_json::json!({
        "key": "auto",
        "label": "auto — 모든 동작 자동 수락, 안전검사 (⏵⏵ auto mode)",
        "cols": [],
        "i18n": {"label": {
            "fmt": "auto — 모든 동작 자동 수락, 안전검사 (⏵⏵ auto mode)", "args": {}}}
    }))
    .unwrap();
    assert_eq!(
        base::i18n::with_locale("en", || row.say_label()),
        "auto — auto-accept all, safety checks (⏵⏵ auto mode)",
        "말인데 서버 로케일 그대로 샜다"
    );
    assert_eq!(
        base::i18n::with_locale("ko", || row.say_label()),
        "auto — 모든 동작 자동 수락, 안전검사 (⏵⏵ auto mode)"
    );
}

/// 재료가 없는 알림은 서버가 지은 글 그대로다(구버전 서버 호환).
#[test]
fn a_notice_without_ingredients_still_shows_what_the_server_wrote() {
    let mut state = SessionState::new();
    state.apply(notice("서버가 지은 글", None));
    assert_eq!(state.notices().next().unwrap().text, "서버가 지은 글");
}

#[test]
fn the_newest_notice_is_first() {
    let mut state = SessionState::new();
    state.apply(notice("하나", None));
    state.apply(notice("둘", None));
    assert_eq!(
        state.notices().map(|n| n.text.as_str()).collect::<Vec<_>>(),
        vec!["둘", "하나"]
    );
}

#[test]
fn only_errors_take_the_status_line() {
    // 모든 알림이 상태줄을 차지하면 정작 오류가 묻힌다.
    let mut state = SessionState::new();
    state.apply(notice("그냥 알림", Some("info")));
    assert_eq!(state.last_error(), None);
    state.apply(notice("실패했다", Some("error")));
    assert_eq!(state.last_error(), Some("실패했다"));
}

#[test]
fn an_unknown_severity_is_info() {
    // 서버가 등급을 늘려도 클라가 안 깨져야 한다.
    let mut state = SessionState::new();
    state.apply(notice("새 등급", Some("catastrophe")));
    assert_eq!(state.notices().next().map(|n| n.severity), Some(Severity::Info));
}

#[test]
fn the_history_does_not_grow_forever() {
    // 오래 붙어 있는 클라에서 이 목록만 끝없이 자란다.
    let mut state = SessionState::new();
    for i in 0..(NOTICE_LIMIT + 50) {
        state.apply(notice(&format!("{i}"), None));
    }
    assert_eq!(state.notices().len(), NOTICE_LIMIT);
    // 남은 것은 **새것**이다.
    assert_eq!(
        state.notices().next().map(|n| n.text.clone()),
        Some(format!("{}", NOTICE_LIMIT + 49))
    );
}

#[test]
fn client_side_errors_land_in_the_same_history() {
    // 사용자에게는 "방금 한 것이 안 됐다" 한 가지다 — 자리가 둘이면 한쪽은 아무도 안 본다.
    let mut state = SessionState::new();
    state.note_error("설정을 저장하지 못했다");
    assert_eq!(state.notices().len(), 1);
    assert_eq!(state.notices().next().map(|n| n.severity), Some(Severity::Error));
}

fn notice(text: &str, sev: Option<&str>) -> ServerMessage {
    let mut msg = serde_json::json!({"t": "notice", "text": text});
    if let Some(sev) = sev {
        msg["sev"] = serde_json::json!(sev);
    }
    serde_json::from_value(msg).unwrap()
}

#[test]
fn pasting_drops_the_pane_borders() {
    // ★ OS 네이티브 선택으로 긁으면 테두리(`│`)가 딸려 온다 — 그대로 붙이면 명령줄이
    // 망가진다. 지우는 것은 박스드로잉 블록뿐이고 나머지 글자는 손대지 않는다.
    assert_eq!(crate::strip_box_drawing("ls │ grep x"), "ls  grep x");
    assert_eq!(crate::strip_box_drawing("┌─┐└┘"), "");
    assert_eq!(crate::strip_box_drawing("한글 | pipe"), "한글 | pipe");
}

#[test]
fn the_restart_check_reply_becomes_sorted_lines() {
    // ★ 이름순으로 못박는다 — 서버가 필드를 늘려도 줄 자리가 안 흔들린다.
    let mut state = SessionState::new();
    assert!(state.restart_check().is_empty(), "묻기 전에는 비어 있다");
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "restart_check",
        "serialize_ok": true,
        "has_sessions": true,
        "panes": 3
    }))
    .unwrap();
    state.apply(msg);
    let rows = state.restart_check();
    assert_eq!(rows.len(), 3);
    assert!(rows[0].starts_with("has_sessions"), "{rows:?}");
    assert!(rows[1].starts_with("panes"), "{rows:?}");
    assert!(rows[2].starts_with("serialize_ok"), "{rows:?}");
}

#[test]
fn an_unknown_restart_check_field_is_kept() {
    // 모르는 필드를 버리면 서버가 늘렸을 때 그 줄이 안 보인다.
    let mut state = SessionState::new();
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "restart_check", "새필드": "값"
    }))
    .unwrap();
    state.apply(msg);
    assert_eq!(state.restart_check().len(), 1);
}

// ── 원격 탭 머지 후보(패리티 G8n) ─────────────────────────────────────────────

/// 병합 탭바 한 판 — 로컬 하나 + `boxA` 둘 + `boxB` 하나, 활성은 `boxA` 의 첫 탭.
fn federated_tabs() -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "status",
        "active_pane": 7,
        "windows": [
            {"index": 0, "name": "local", "active": false},
            {"index": 1, "name": "⇄boxA:build", "active": true, "remote": true},
            {"index": 2, "name": "⇄boxA:logs", "active": false, "remote": true},
            {"index": 3, "name": "⇄boxB:other", "active": false, "remote": true},
        ]
    }))
    .unwrap()
}

#[test]
fn tab_drop_target_uses_pane_content_and_normalized_offsets() {
    let mut state = SessionState::new();
    assert_eq!(state.tab_drop_target(3, 5), None);
    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 24, "rows": 14, "active": 7,
            "panes": [
                {"id": 7, "x": 2, "y": 2, "w": 10, "h": 6, "box": [1, 1, 12, 8]},
                {"id": 9, "x": 13, "y": 2, "w": 8, "h": 10}
            ]
        }))
        .unwrap(),
    );

    assert_eq!(state.tab_drop_target(2, 5), Some((7, "lr")));
    assert_eq!(state.tab_drop_target(11, 5), Some((7, "lr")));
    assert_eq!(state.tab_drop_target(7, 2), Some((7, "tb")));
    assert_eq!(state.tab_drop_target(7, 7), Some((7, "tb")));
    assert_eq!(state.tab_drop_target(4, 3), Some((7, "tb")));
    assert_eq!(state.tab_drop_target(2, 2), Some((7, "lr")));
    assert_eq!(state.tab_drop_target(13, 7), Some((9, "lr")));
    assert_eq!(state.tab_drop_target(17, 11), Some((9, "tb")));
    assert_eq!(state.tab_drop_target(1, 5), None);
    assert_eq!(state.tab_drop_target(12, 5), None);
    assert_eq!(state.tab_drop_target(7, 8), None);
    assert_eq!(state.tab_drop_target(21, 7), None);
}

#[test]
fn tab_drop_target_skips_one_cell_panes() {
    let mut state = SessionState::new();
    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 24, "rows": 14, "active": 7,
            "panes": [
                {"id": 7, "x": 2, "y": 2, "w": 1, "h": 6},
                {"id": 9, "x": 5, "y": 2, "w": 8, "h": 1}
            ]
        }))
        .unwrap(),
    );

    assert_eq!(state.tab_drop_target(2, 5), None);
    assert_eq!(state.tab_drop_target(8, 2), None);
}

#[test]
fn tab_merge_ok_checks_the_active_tab_and_remote_host() {
    let mut state = SessionState::new();
    state.apply(federated_tabs());
    assert!(!state.tab_merge_ok(0));
    assert!(!state.tab_merge_ok(1));
    assert!(state.tab_merge_ok(2));
    assert!(!state.tab_merge_ok(3));

    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "status",
            "windows": [
                {"index": 4, "name": "local", "active": true},
                {"index": 7, "name": "other"},
                {"index": 8, "name": "⇄boxA:build", "remote": true}
            ]
        }))
        .unwrap(),
    );
    assert!(!state.tab_merge_ok(4));
    assert!(state.tab_merge_ok(7));
    assert!(!state.tab_merge_ok(8));
    assert!(!state.tab_merge_ok(1));
}

#[test]
fn the_candidates_are_the_same_host_only() {
    // ★ 다른 호스트의 탭을 실으면 고른 순간 서버가 못 붙인다(원격끼리라야 한다).
    let mut state = SessionState::new();
    state.apply(federated_tabs());
    assert_eq!(state.active_remote_host(), Some("boxA"));
    let picks: Vec<usize> = state.merge_candidates().iter().map(|(i, _)| *i).collect();
    assert_eq!(picks, vec![2], "boxA 의 다른 탭 하나뿐이어야 한다");
}

#[test]
fn the_active_tab_is_not_a_candidate() {
    // 자기 자신에 붙일 수는 없다.
    let mut state = SessionState::new();
    state.apply(federated_tabs());
    assert!(state.merge_candidates().iter().all(|(i, _)| *i != 1));
}

#[test]
fn a_local_tab_has_no_candidates() {
    // 지금 탭이 원격이 아니면 합칠 것이 없다 — 빈 목록을 띄우는 대신 화면을 안 연다.
    let mut state = SessionState::new();
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "status",
        "windows": [{"index": 0, "name": "local", "active": true}]
    }))
    .unwrap();
    state.apply(msg);
    assert_eq!(state.active_remote_host(), None);
    assert!(state.merge_candidates().is_empty());
}

#[test]
fn the_candidate_line_shows_the_one_based_number() {
    // 파이썬과 같은 표기(`{i+1}: {name}`) — 탭바에 보이는 번호와 맞아야 한다.
    let mut state = SessionState::new();
    state.apply(federated_tabs());
    assert_eq!(state.merge_candidates()[0].1, "3: ⇄boxA:logs");
}

// ── 팝업 안 앱 마우스 패스스루(popup.mouse) — mouse_pane_at 의 팝업 우선 판정 ─────

/// 뒤 패널(1)이 추적을 켠 채 팝업이 떠 있는 판. `popup_mouse` 로 팝업의 광고를 정한다.
fn popup_mouse_layout(popup_mouse: u8, sgr: bool) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24,
                   "mouse": 1, "mouse_sgr": true}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                  "cx": 11, "cy": 6, "cw": 38, "ch": 8,
                  "mouse": popup_mouse, "mouse_sgr": sgr}
    }))
    .unwrap()
}

#[test]
fn the_popup_app_that_asked_gets_the_mouse_target() {
    let mut state = SessionState::new();
    state.apply(popup_mouse_layout(2, true));
    let target = state.mouse_pane_at(12, 7).expect("팝업이 대상이어야 한다");
    assert_eq!(target.id, 99);
    // rect 는 **내용** 사각형이다 — 상자(x/y/w/h)로 인코딩하면 좌표가 한 칸씩 민다.
    assert_eq!(target.rect, (11, 6, 38, 8));
    assert!(target.mode.wants_drag(), "track=2 가 광고대로 안 왔다");
    assert!(target.mode.sgr);
}

#[test]
fn the_popup_border_and_outside_are_not_the_apps() {
    let mut state = SessionState::new();
    state.apply(popup_mouse_layout(2, true));
    // 테두리(상자 시작)와 팝업 밖 — 밖은 **뒤 패널이 추적 중이어도** 막힌다(모달).
    assert!(state.mouse_pane_at(10, 5).is_none(), "테두리가 앱의 것이 됐다");
    assert!(state.mouse_pane_at(60, 20).is_none(), "가려진 앱이 마우스를 받는다");
}

#[test]
fn a_popup_that_never_asked_blocks_passthrough_entirely() {
    // 팝업 앱이 추적을 안 켰다: 팝업 안도 None(안 켠 앱에 보내면 글자로 박힌다),
    // 뒤 패널도 None(가려져 있다) — 곧 popup.mouse 이전의 종전 동작이다.
    let mut state = SessionState::new();
    state.apply(popup_mouse_layout(0, false));
    assert!(state.mouse_pane_at(12, 7).is_none());
    assert!(state.mouse_pane_at(60, 20).is_none());
}

#[test]
fn an_old_server_without_the_popup_fields_means_no_passthrough() {
    // 구버전 서버는 popup 에 mouse 칸이 없다 — serde 기본(0/false)이 "패스스루 없음"
    // 이라 종전 동작 그대로다(기본값이 거짓말이 되는 exit-empty 류가 아니다).
    let mut state = SessionState::new();
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 24,
                   "mouse": 1, "mouse_sgr": true}],
        "popup": {"id": 99, "x": 10, "y": 5, "w": 40, "h": 10,
                  "cx": 11, "cy": 6, "cw": 38, "ch": 8}
    }))
    .unwrap();
    state.apply(msg);
    assert!(state.mouse_pane_at(12, 7).is_none());
}

#[test]
fn without_a_popup_the_pane_target_carries_rect_and_mode() {
    // 일반 패널 경로가 MouseTarget 으로 바뀌어도 값이 그대로임을 못박는다(뷰가 이
    // 값으로 인코딩한다 — rect·mode 가 어긋나면 리포트 좌표가 조용히 민다).
    let mut state = SessionState::new();
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 24, "active": 1,
        "panes": [{"id": 7, "x": 3, "y": 2, "w": 30, "h": 10,
                   "mouse": 1, "mouse_sgr": false}]
    }))
    .unwrap();
    state.apply(msg);
    let target = state.mouse_pane_at(5, 4).expect("추적 중인 패널");
    assert_eq!(target.id, 7);
    assert_eq!(target.rect, (3, 2, 30, 10));
    assert!(target.mode.wants_mouse() && !target.mode.sgr);
}

#[test]
fn a_notice_line_says_when_and_who_not_just_what() {
    // ★ 정본 알림 이력과 같은 열 구성이다(대조 문서 §8): 기호 · 시각 · 출처 · 글.
    //   기호와 글만 있으면 "언제 무엇이 있었나"를 이력에서 못 읽는다 — 그게 이력의
    //   존재 이유다.
    let mut state = SessionState::new();
    state.note_notice("설정을 다시 읽었다");
    state.apply(ServerMessage::Error { msg: "그런 탭 없음".into(), error: None, server_proto: None });

    let lines: Vec<String> = state.notices().map(|n| n.line()).collect();
    let server = lines.iter().find(|l| l.contains("그런 탭 없음")).expect("서버 알림이 없다");
    let local = lines.iter().find(|l| l.contains("설정을 다시 읽었다")).expect("클라 알림이 없다");

    // 출처가 갈린다 — 서버가 낸 것과 클라가 낸 것을 눈으로 가를 수 있어야 한다.
    assert!(server.contains("server"), "서버 출처가 없다: {server}");
    assert!(local.contains("local"), "클라 출처가 없다: {local}");
    // 시각(HH:MM:SS)이 있다.
    let has_clock = |s: &str| {
        s.split_whitespace()
            .any(|w| w.len() == 8 && w.chars().filter(|&c| c == ':').count() == 2)
    };
    assert!(has_clock(server), "시각이 없다: {server}");
    assert!(has_clock(local), "시각이 없다: {local}");
    // 등급 기호는 그대로 맨 앞이다.
    assert!(server.starts_with('✕'), "오류 기호가 앞에 없다: {server}");
}

#[test]
fn the_claude_badge_now_comes_from_the_plugin_not_from_us() {
    // ★ 이 오라클은 **옮겨진 것**이다(M4 P6 후반). 종전에는 우리가 날 필드로
    //   `opus-5 · 12%/5h` 를 조립했고 그 문자열을 여기서 쟀다 — 그 조립이 정본과
    //   두 벌이었다는 것이 이 슬라이스가 고친 것이다. 지우기만 하면 "상태줄에 Claude
    //   표식이 뜬다"를 아무도 안 재게 되므로, 같은 축을 **새 경로**에서 잰다.
    let mut state = SessionState::default();
    assert!(state.plugin_badges().is_empty(), "재료가 없는데 배지가 떴다");
    state.apply(status_with(serde_json::json!({
        "plugin_badges": [
            {"name": "claude-code", "text": "opus-5", "theme": {"b": "secondary"}},
            {"name": "claude-code", "text": "12%/5h 사용", "theme": {"b": "secondary"},
             "i18n": {"text": {"fmt": "{pct}%/5h 사용", "args": {"pct": "12"}}}}
        ]
    })));
    let badges = state.plugin_badges();
    assert_eq!(badges.len(), 2, "{badges:?}");
    assert_eq!(badges[0].say(), "opus-5");
    // 재료가 왔으니 **우리 로케일**로 지어진다(서버가 지은 글이 아니라).
    // ⚠ 종전에는 여기서 전역을 뒤집고 **함수 안의 `Mutex`** 로 감쌌는데, 그 잠금은
    // 자기 자신만 직렬화한다 — 읽는 쪽(같은 이진의 다른 테스트 수백)이 같은 잠금을
    // 들 리가 없다. 실제로 그 창에 걸린 `the_sync_badge_is_always_there_when_sync_is_on`
    // 이 `[동기화]` 대신 영어를 보고 떨어졌다(2026-08-02). 이제 덮어쓰기는 이 스레드
    // 밖으로 안 나간다(`base::i18n::with_locale`).
    let english = base::i18n::with_locale("en", || badges[1].say());
    assert_eq!(english, "12%/5h used", "서버가 지은 한국어가 그대로 샜다");
}

#[test]
fn a_plugin_badge_arrives_as_data_and_keeps_its_semantic_colour() {
    // 종전에는 이 자리가 통째로 비어 있었다 — 기능 표식(그때는 REC)은 파이썬 훅으로만 그려져
    // 우리에겐 없었다(`base::chrome` 의 "플러그인이 채우는 칸이라 우리에게는 없다"). 이제 서버가
    // 자료로 준다. 색은 **이름**으로 오고(hex 아님) 푸는 것은 이 클라의 표다.
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({
        "plugin_badges": [{
            "name": "claude-code", "kind": "warn", "text": " ⚠ ",
            "style": {"bo": 1, "f": "white"}, "theme": {"b": "error"}
        }]
    })));
    let badges = state.plugin_badges();
    assert_eq!(badges.len(), 1, "{badges:?}");
    assert_eq!(badges[0].name, "claude-code");
    assert_eq!(badges[0].text, " ⚠ ");
    assert_eq!(badges[0].theme.b.as_deref(), Some("error"));
    // 그 이름이 런과 **같은 표**로 풀려야 한다 — 배지만 다른 표를 두면 같은 이름이
    // 두 자리에서 다른 색이 된다.
    assert_eq!(
        crate::session::theme::color("error"),
        Some(crate::style::Color::Named(crate::style::NamedColor::BrightRed))
    );
}

#[test]
fn a_status_without_plugin_badges_means_there_are_none() {
    // ★ 이웃 필드들과 **반대 규칙**이라 못박는다. 저것들(panes_claude 등)은 델타에 안
    // 실릴 수 있어 "안 왔으면 지킨다"가 맞지만, 배지는 서버가 매 status 마다 다시 만들고
    // **비면 키를 뺀다** — 여기서 지키면 기능을 끈 뒤에도 그 배지가 영영 남는다.
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({
        "plugin_badges": [{"name": "claude-code", "kind": "warn", "text": " ⚠ "}]
    })));
    assert_eq!(state.plugin_badges().len(), 1);
    state.apply(status_with(serde_json::json!({"zoomed": false})));
    assert!(
        state.plugin_badges().is_empty(),
        "배지 키가 안 왔는데 옛 배지가 남았다 — 기능을 꺼도 배지가 사라지지 않는다"
    );
}

#[test]
fn an_old_servers_rec_badge_and_capture_fields_are_dropped() {
    // pytmux-930 — 출력 캡처(REC)는 은퇴했다. 옛 서버가 실제로 내던 모양(`rec` 배지 + `capture*`
    // 칸)이 와도 배지를 받지 않고 이웃 배지는 그대로 받는다. 이름으로도 갈래로도 걸러진다.
    let mut state = SessionState::new();
    state.apply(status_with(serde_json::json!({
        "capture": true, "capture_path": "/tmp/rec/pane-1.log", "capture_size": 2048,
        "plugin_badges": [
            {"name": "rec", "kind": "rec", "text": " REC ", "theme": {"b": "error"},
             "do": "status", "nav": true},
            {"name": "claude-code", "kind": "warn", "text": " ⚠ "},
            {"name": "x", "kind": "rec", "text": " REC "}
        ]
    })));
    let names: Vec<&str> = state.plugin_badges().iter().map(|b| b.text.as_str()).collect();
    assert_eq!(names, vec![" ⚠ "], "옛 서버의 REC 배지를 받았다");
}

#[test]
fn the_model_chip_follows_the_tab_and_is_not_kept_from_another_tab() {
    // pytmux-910: 탭마다 Claude 모델이 다를 수 있다. 서버는 status 마다 **그 탭 활성 패널의**
    // 모델로 칩을 다시 짓고, 모르면(셸 · 근거 없는 Claude) 모델 칩을 안 싣는다. 우리는 그
    // 목록을 그대로 그린다 — 앞 탭의 모델을 들고 있으면 정본(`clientstatus.absorb` 가 서버
    // 값을 그대로 쓴다)과 갈린다(pytmux-185).
    fn tab(active_pane: i64, model: Option<&str>) -> ServerMessage {
        let mut badges = Vec::new();
        if let Some(m) = model {
            badges.push(serde_json::json!({"kind": "model", "text": m}));
        }
        badges.push(serde_json::json!({"kind": "usage", "text": "12%/5h"}));
        status_with(serde_json::json!({
            "active_pane": active_pane,
            "claude_active": true,
            "claude_model": model,
            "plugin_badges": badges,
        }))
    }
    fn model_chip(state: &SessionState) -> Option<String> {
        state
            .plugin_badges()
            .iter()
            .find(|b| b.kind == "model")
            .map(|b| b.say())
    }
    let mut state = SessionState::new();
    state.apply(tab(1, Some("opus-4.8")));
    assert_eq!(model_chip(&state).as_deref(), Some("opus-4.8"));
    state.apply(tab(2, Some("sonnet-5")));
    assert_eq!(model_chip(&state).as_deref(), Some("sonnet-5"));
    // 셸 탭 — Claude 가 아니라 서버가 칩을 하나도 안 싣는다(키 자체가 빠진다).
    state.apply(status_with(serde_json::json!({
        "active_pane": 3, "claude_active": false, "claude_model": null
    })));
    assert_eq!(model_chip(&state), None, "셸 탭에 앞 탭의 모델이 남았다");
    // 모델을 모르는 Claude 탭 — 사용량 칩만 있고 모델 칩은 없다.
    state.apply(tab(4, None));
    assert_eq!(model_chip(&state), None, "모델 모르는 탭에 앞 탭의 모델이 남았다");
    assert_eq!(state.plugin_badges().len(), 1, "사용량 칩은 그대로 있어야 한다");
    state.apply(tab(1, Some("opus-4.8")));
    assert_eq!(model_chip(&state).as_deref(), Some("opus-4.8"));
}

#[test]
fn a_zone_that_opens_a_screen_does_not_go_down_the_overlay_path() {
    // pytmux-2 · 23: 패널 안 Claude footer 자리는 오버레이 **상태**를 바꾸는 것이 아니라
    // **화면**을 연다. 두 길이 갈리는 이유는 되돌려 보내는 명령이 다르기 때문이고,
    // 섞이면 증상이 조용하다 — `plugin_overlay_action` 으로 간 이름은 아무도 안 집어
    // 사라지고, 사용자에게는 "눌렀는데 아무 일도 안 남"으로 보인다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [], "runs": [],
        "zones": [
            {"x": 4, "y": 2, "w": 2, "h": 1, "pane": 1,
             "name": "calendar", "do": "prev"},
            {"x": 10, "y": 3, "w": 15, "h": 1, "pane": 7,
             "name": "claude-code", "do": "perm", "opens": "claude-perm-mode"},
        ],
        "keys": []
    }))
    .unwrap();
    state.apply(cells);
    // 화면을 여는 자리는 여는 길로만 나간다.
    assert_eq!(
        state.open_zone_at(11, 3),
        Some(("claude-perm-mode".to_owned(), 7)),
        "footer 를 눌렀는데 열 화면 이름이 안 나온다"
    );
    assert_eq!(
        state.overlay_zone_at(11, 3),
        None,
        "화면을 여는 자리가 오버레이 길로도 나간다 — 그 이름은 서버에서 사라진다"
    );
    // 오버레이 자리는 종전 그대로다(둘을 가르느라 달력이 죽으면 안 된다).
    assert_eq!(
        state.overlay_zone_at(5, 2),
        Some(("calendar".to_owned(), 1, "prev".to_owned()))
    );
    assert_eq!(state.open_zone_at(5, 2), None, "달력 화살표가 화면을 연다고 한다");
}

#[test]
fn a_zone_that_types_into_a_pane_is_its_own_path() {
    // pytmux-2 잔여: 세 번째 갈래(`send`). 화면도 오버레이 상태도 아니고 *"그 패널에
    // 이것을 친다"* 가 전부인 자리다 — Claude busy footer 의 `esc to interrupt`.
    //
    // ★ 여기서 재는 것은 **갈림**이다. 이 자리가 오버레이 길로도 나가면 그 클릭은
    //   서버에서 조용히 사라진다(Claude footer 는 오버레이가 아니라 그 상태가 없다).
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [], "runs": [],
        "zones": [
            {"x": 10, "y": 3, "w": 16, "h": 1, "pane": 7,
             "name": "claude-code", "do": "interrupt", "opens": "", "send": "\u{1b}"},
        ],
        "keys": []
    }))
    .unwrap();
    state.apply(cells);
    assert_eq!(
        state.send_zone_at(11, 3),
        Some((7, b"\x1b".to_vec())),
        "치는 자리를 눌렀는데 칠 것이 안 나온다"
    );
    // ★ **누른 그 패널**이다 — 활성 패널(1)이 아니라 자리가 실어 온 7 이어야 한다.
    //   여기가 틀리면 비활성 Claude 패널을 멈추려던 클릭이 지금 보는 패널을 멈춘다.
    assert_eq!(state.send_zone_at(11, 3).map(|(p, _)| p), Some(7));
    assert_eq!(
        state.overlay_zone_at(11, 3),
        None,
        "치는 자리가 오버레이 길로도 나간다 — 그 클릭은 서버에서 조용히 사라진다"
    );
    assert_eq!(state.open_zone_at(11, 3), None, "치는 자리가 화면을 연다고 한다");
}

#[test]
fn the_zone_the_server_lists_first_wins_when_they_overlap() {
    // 자리는 겹칠 수 있다 — Claude footer 의 폭이 잘려 권한모드 문구를 못 찾으면 그
    // 자리가 **줄 전체**로 넓어지고, 그러면 같은 줄의 `esc to interrupt` 를 통째로
    // 덮는다. 정본은 그 우선순위를 자기 안에 갖고 있었고(interrupt 먼저), 우리는
    // **서버가 싣는 차례**로 물려받는다(`footerzones.PRIORITY`).
    //
    // 그러니 여기서 못박는 것은 규칙 하나다: **먼저 실린 자리가 이긴다.** 이 줄이
    // 무너지면 좁은 창에서 인터럽트를 영영 못 누르는데, 증상은 "가끔 안 먹는다"라
    // 사람이 못 잡는다.
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 6)]));
    let cells: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "plugin_cells", "layer": "overlay", "dim": [], "runs": [],
        "zones": [
            {"x": 10, "y": 3, "w": 16, "h": 1, "pane": 7,
             "name": "claude-code", "do": "interrupt", "send": "\u{1b}"},
            {"x": 0, "y": 3, "w": 60, "h": 1, "pane": 7,
             "name": "claude-code", "do": "perm", "opens": "claude-perm-mode"},
        ],
        "keys": []
    }))
    .unwrap();
    state.apply(cells);
    assert_eq!(
        state.send_zone_at(11, 3),
        Some((7, b"\x1b".to_vec())),
        "겹친 자리에서 뒤에 실린 것이 이겼다 — 좁은 창에서 인터럽트가 죽는다"
    );
    assert_eq!(state.open_zone_at(11, 3), None);
    // 겹치지 않는 자리는 종전대로 권한모드다.
    assert_eq!(
        state.open_zone_at(2, 3),
        Some(("claude-perm-mode".to_owned(), 7))
    );
}

// ── 스펙이 가져가는 **F-키**(pytmux-125) ──────────────────────────────────────

#[test]
fn a_function_key_the_spec_declares_is_found_in_its_table() {
    // ★ 정본 mdir 을 쓰던 손은 글자가 아니라 `F5`·`F10` 을 먼저 친다. 종전에는 그
    //   키가 **스펙 어휘에 없어** 표에서 영영 안 찾아졌고, 목록 화면에서 표에 없는
    //   키는 판을 닫는 규약이라 증상은 "F10 을 눌렀더니 파일 관리자가 닫힌다"였다.
    //   키 자체(`Key::Function`)와 패널로 보낼 바이트는 이미 있었다 — 없던 것은
    //   **되돌아가는 이름**뿐이다.
    let spec = crate::session::PluginScreen {
        kind: "list".into(),
        keys: [
            ("f5".to_owned(), "copy".to_owned()),
            ("f10".to_owned(), "tree".to_owned()),
        ]
        .into_iter()
        .collect(),
        ..Default::default()
    };
    assert_eq!(spec.key_action(base::Key::Function(5), base::Mods::NONE), Some("copy"));
    assert_eq!(spec.key_action(base::Key::Function(10), base::Mods::NONE), Some("tree"));
    // 표에 없는 F-키는 우리 것이 아니다 — 먹으면 판을 닫을 길이 없어진다.
    assert_eq!(spec.key_action(base::Key::Function(9), base::Mods::NONE), None);
    // 수정키가 붙은 것도 **표에 적힌 대로만** 먹는다(`alt-` 문법은 글자 키와 같다).
    assert_eq!(spec.key_action(base::Key::Function(5), base::Mods::CTRL), None);
    assert_eq!(spec.key_action(base::Key::Function(5), base::Mods::ALT), None);
    let alt = crate::session::PluginScreen {
        keys: [("alt-f5".to_owned(), "x".to_owned())].into_iter().collect(),
        ..Default::default()
    };
    // ★ 이름은 **core 의 표 한 벌**(`binding_name_with`)이 짓는다(pytmux-611) — 그래서
    //   `Alt+F5` 도 표에 `alt-f5` 로 적으면 걸린다(종전에는 `alt-` 가 글자 키만 알아서
    //   안 걸렸다 — 그 좁은 어휘가 Space·Insert·Delete·⇧Enter 를 막은 공통 뿌리였다).
    assert_eq!(alt.key_action(base::Key::Function(5), base::Mods::ALT), Some("x"));
}

#[test]
fn the_spec_key_table_reaches_every_named_key_the_canon_plugins_use() {
    // 정본 mdir·ncd·p4 가 쓰는 손 — 종전 `key_action` 은 이 가운데 Space·Insert·
    // Delete·Backspace·Shift+Enter·Ctrl+O·Ctrl+Enter·Ctrl+S 를 **스펙으로 못 건넸다**
    // (pytmux-611 공통 뿌리). 이름은 정본 Textual 이름의 `+` → `-` 다.
    use base::{Key, Mods};
    let cases: &[(&str, Key, Mods)] = &[
        ("space", Key::Char(' '), Mods::NONE),
        ("insert", Key::Insert, Mods::NONE),
        ("delete", Key::Delete, Mods::NONE),
        ("backspace", Key::Backspace, Mods::NONE),
        ("shift-enter", Key::ShiftEnter, Mods::NONE),
        ("ctrl-o", Key::Char('o'), Mods::CTRL),
        ("ctrl-enter", Key::Enter, Mods::CTRL),
        ("ctrl-s", Key::Char('s'), Mods::CTRL),
        ("alt-c", Key::Char('c'), Mods::ALT),
        ("f4", Key::Function(4), Mods::NONE),
        ("+", Key::Char('+'), Mods::NONE),
        ("\\", Key::Char('\\'), Mods::NONE),
        ("q", Key::Char('q'), Mods::NONE),
    ];
    let spec = crate::session::PluginScreen {
        keys: cases.iter().map(|(n, _, _)| ((*n).to_owned(), format!("do-{n}"))).collect(),
        ..Default::default()
    };
    for (name, key, mods) in cases {
        assert_eq!(
            spec.key_action(*key, *mods),
            Some(format!("do-{name}").as_str()),
            "{name}: 스펙 표에 적힌 키가 배달되지 않는다"
        );
    }
    // ⛔ 목록 판의 뜻이 정해진 키는 표에 적어도 **안 가져간다** — 고르기·닫기가 판마다
    //    갈리면 안 된다.
    let reserved = crate::session::PluginScreen {
        keys: ["up", "down", "escape", "tab", "home", "end", "pageup", "pagedown"]
            .into_iter()
            .map(|n| (n.to_owned(), "x".to_owned()))
            .collect(),
        ..Default::default()
    };
    for key in [Key::Up, Key::Down, Key::Escape, Key::Tab, Key::Home, Key::End, Key::PageUp, Key::PageDown] {
        assert_eq!(reserved.key_action(key, Mods::NONE), None, "{key:?} 를 스펙이 가져갔다");
    }
}

// ── 글 판의 **구역**(§10-21ⓛ2) ────────────────────────────────────────────────

#[test]
fn a_text_screen_without_sections_is_still_one_block() {
    // 구버전 서버는 이 칸을 안 보낸다 — 그때도 뷰는 갈래를 하나만 알면 된다.
    let spec = crate::session::PluginScreen {
        kind: "text".into(),
        text: "한 줄\n두 줄".into(),
        ..Default::default()
    };
    assert_eq!(spec.say_sections(), vec!["한 줄\n두 줄".to_owned()]);
    // 본문이 비면 구역도 없다(빈 구역 하나를 지어내면 선만 덜렁 남는다).
    let empty = crate::session::PluginScreen { kind: "text".into(), ..Default::default() };
    assert!(empty.say_sections().is_empty());
}

#[test]
fn sections_come_through_in_order() {
    let spec = crate::session::PluginScreen {
        kind: "text".into(),
        text: "설명\nAffected files ...\n//depot/x".into(),
        sections: vec!["설명".into(), "Affected files ...\n//depot/x".into()],
        ..Default::default()
    };
    let parts = spec.say_sections();
    assert_eq!(parts.len(), 2);
    assert_eq!(parts[0], "설명");
    assert!(parts[1].starts_with("Affected files"));
}

// (다열 판 `panel` 의 열 수·고르기 비트·꼬리줄 시험 셋은 pytmux-1057 에서 그 모양과 함께 걷었다 —
//  그 모양을 내던 화면이 은퇴한 파일 관리자 하나였다. 머리줄(`head`)은 Claude 판들이 쓴다.)

#[test]
fn the_head_line_goes_through_the_catalog_like_every_other_line() {
    // 머리줄에 실리는 것이 **자료**면 카탈로그에 없다 — 못 찾은 글을 그대로 돌려주는 것이
    // 계약이다(안 그러면 그 줄이 빈칸이 된다).
    let spec = crate::session::PluginScreen {
        kind: "list".into(),
        head: "Free 1.0G/2.0G".into(),
        ..Default::default()
    };
    assert_eq!(spec.say_head(), "Free 1.0G/2.0G");
}

// ── 패널 글의 **뜻이 있는 범위**(§10-21ⓥ2·ⓧ2) ────────────────────────────────

fn state_with_line(line: &str) -> SessionState {
    let mut state = SessionState::new();
    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 60, "rows": 5, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 60, "h": 5, "active": true}]
        }))
        .unwrap(),
    );
    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1, "rows": [[[line, {}]]], "cursor": [0, 0],
            "wrap": [], "top": 0
        }))
        .unwrap(),
    );
    state
}

#[test]
fn a_link_in_a_pane_is_found_with_its_cell_range() {
    let state = state_with_line("보세요 https://x.dev/a 끝");
    // `보세요 ` = 3글자(각 2칸) + 공백 = 7칸. 링크는 거기서 시작한다.
    let hit = state.span_at(8, 0).expect("범위");
    assert_eq!(hit.kind, base::spans::SpanKind::Url);
    assert_eq!(hit.text, "https://x.dev/a");
    assert_eq!(hit.x0, 7, "시작 칸이 글자 수로 세어졌다: {hit:?}");
    assert_eq!(hit.x1, 7 + 15, "끝 칸");
    assert_eq!(hit.pane, 1);
}

/// ★ 넓은 글자가 앞에 있으면 **글자 수와 칸 수가 다르다** — 그 산수를 여기서 잰다.
#[test]
fn the_cell_range_accounts_for_wide_characters() {
    let state = state_with_line("한글한글 https://x.dev/a");
    // 한글 4자 = 8칸 + 공백 1 = 9. 그 자리에서 시작해야 한다.
    let hit = state.span_at(10, 0).expect("범위");
    assert_eq!(hit.x0, 9, "넓은 글자를 한 칸으로 셌다: {hit:?}");
}

/// 넓은 글자의 **뒤 칸**을 짚어도 그 글자로 읽는다(한 글자가 두 칸이다).
#[test]
fn the_trailing_cell_of_a_wide_character_resolves_to_that_character() {
    let state = state_with_line("가나다라마바사아자차카타파하 https://x.dev/a");
    let hit = state.span_at(30, 0).expect("범위");
    assert_eq!(hit.text, "https://x.dev/a");
}

#[test]
fn a_spot_with_no_span_is_none() {
    let state = state_with_line("그냥 글자만 있다");
    assert!(state.span_at(1, 0).is_none());
    // 패널 밖(줄이 없는 행)도 마찬가지다.
    assert!(state.span_at(1, 4).is_none());
}

#[test]
fn a_path_in_a_pane_is_found_too() {
    let state = state_with_line("Update(server/test/x.mjs)");
    let hit = state.span_at(10, 0).expect("범위");
    assert_eq!(hit.kind, base::spans::SpanKind::Path);
    assert_eq!(hit.text, "server/test/x.mjs");
    // 감싼 괄호는 범위에 안 든다 — 복사한 값이 그대로 경로라야 한다.
    assert_eq!(hit.x0, 7);
}

// ---- OSC 8 하이퍼링크(pytmux-783) ------------------------------------------

fn state_with_runs(runs: serde_json::Value) -> SessionState {
    let mut state = SessionState::new();
    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "layout", "cols": 60, "rows": 5, "active": 1,
            "panes": [{"id": 1, "x": 0, "y": 0, "w": 60, "h": 5, "active": true}]
        }))
        .unwrap(),
    );
    state.apply(
        serde_json::from_value(serde_json::json!({
            "t": "screen", "pane": 1, "rows": [runs], "cursor": [0, 0], "wrap": [], "top": 0
        }))
        .unwrap(),
    );
    state
}

/// 관문의 표본 그대로 — `printf '\e]8;;https://example.com\e\\x\e]8;;\e\\'` 를 서버가 실어 보낸
/// 모양(`x` 한 글자에 `ln`). **보이는 글은 주소가 아닌데** 링크다.
#[test]
fn an_osc8_cell_is_a_link_to_its_declared_address() {
    let state = state_with_runs(serde_json::json!([
        ["a ", {}], ["x", {"ln": "https://example.com"}], [" b", {}]
    ]));
    let hit = state.span_at(2, 0).expect("OSC 8 칸이 링크가 아니다");
    assert_eq!(hit.kind, base::spans::SpanKind::Url);
    assert_eq!(hit.text, "https://example.com", "열 주소는 보이는 글이 아니라 선언된 주소다");
    assert_eq!((hit.x0, hit.x1), (2, 3), "범위는 그 링크가 걸린 칸들이다");
    assert!(state.span_at(1, 0).is_none() && state.span_at(3, 0).is_none(), "링크 밖 칸");
}

/// 범위는 **같은 주소가 이어진 칸** 전부다 — 스타일이 바뀌어 런이 갈려도(`ls --hyperlink`
/// 가 링크 안에서 색을 바꾼다) 한 링크다. 넓은 글자도 두 칸을 다 먹는다.
#[test]
fn an_osc8_range_spans_style_changes_and_wide_characters() {
    let state = state_with_runs(serde_json::json!([
        ["한", {"ln": "https://x.dev/a", "f": "red"}],
        ["b", {"ln": "https://x.dev/a", "bo": 1}],
        ["c", {"ln": "https://x.dev/other"}]
    ]));
    let hit = state.span_at(1, 0).expect("넓은 글자의 뒤 칸");
    assert_eq!((hit.x0, hit.x1, hit.text.as_str()), (0, 3, "https://x.dev/a"));
    let other = state.span_at(3, 0).expect("이웃 링크");
    assert_eq!((other.x0, other.x1), (3, 4), "다른 주소는 다른 링크다");
}

/// ★ **허용 목록 밖은 안 연다** — 존 자체를 안 만들고, 보이는 글이 주소처럼 보여도 그리로
/// 내려가지 않는다(앱이 선언한 것과 다른 것을 열게 된다).
#[test]
fn an_osc8_link_outside_the_allowlist_makes_no_span() {
    for bad in ["file:///etc/passwd", "javascript:alert(1)", "vscode://x/y", "https://"] {
        let state = state_with_runs(serde_json::json!([["https://x.dev/a", {"ln": bad}]]));
        assert!(state.span_at(3, 0).is_none(), "{bad} 에 존을 만들었다");
    }
    // 대조군: 같은 줄인데 링크가 없으면 보이는 주소가 링크다(종전 그대로).
    let plain = state_with_runs(serde_json::json!([["https://x.dev/a", {}]]));
    assert_eq!(plain.span_at(3, 0).expect("대조군").text, "https://x.dev/a");
}

/// 옛 서버(키 없음)·모양이 틀린 상류(문자열이 아닌 `ln`)는 링크가 없는 것이다.
#[test]
fn a_malformed_ln_is_ignored() {
    let state = state_with_runs(serde_json::json!([["xyz", {"ln": 7}]]));
    assert!(state.span_at(1, 0).is_none());
}

// ---- 패널 cwd(§10-21ⓧ2 / pytmux-24) ----------------------------------------

fn cwd_msg(pane: i64, cwd: serde_json::Value) -> ServerMessage {
    serde_json::from_value(serde_json::json!({ "t": "cwd", "pane": pane, "cwd": cwd }))
        .unwrap()
}

#[test]
fn cwd_is_stored_per_pane() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10), (2, 10)]));
    assert_eq!(state.pane_cwd(1), None, "셸 통합이 없으면 모른다");

    assert!(state.apply(cwd_msg(1, serde_json::json!("/a/one"))));
    assert_eq!(state.pane_cwd(1), Some("/a/one"));
    assert_eq!(state.pane_cwd(2), None, "다른 패널에 새면 남의 기준으로 푼다");
}

#[test]
fn the_same_cwd_does_not_request_a_repaint() {
    let mut state = SessionState::new();
    let msg = || cwd_msg(1, serde_json::json!("/a/one"));
    assert!(state.apply(msg()));
    assert!(!state.apply(msg()), "안 바뀌었으면 다시 그릴 이유가 없다");
}

/// `null` = **모르게 됐다**. 기준을 버려야 한다 — 옛 기준으로 계속 풀면 밑줄은 멀쩡하고
/// 복사한 값만 틀린다(조용한 오답).
#[test]
fn a_null_cwd_forgets_the_base() {
    let mut state = SessionState::new();
    state.apply(cwd_msg(1, serde_json::json!("/a/one")));
    assert!(state.apply(cwd_msg(1, serde_json::Value::Null)));
    assert_eq!(state.pane_cwd(1), None);
    assert!(
        !state.apply(cwd_msg(1, serde_json::Value::Null)),
        "이미 모르는 것을 또 모른다고 해도 다시 그릴 일은 없다"
    );
}

#[test]
fn cwd_of_a_closed_pane_is_dropped_with_its_screen() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10), (2, 10)]));
    state.apply(cwd_msg(2, serde_json::json!("/b/two")));
    state.apply(layout_msg(&[(1, 10)])); // 패널 2가 닫혔다
    assert_eq!(state.pane_cwd(2), None, "사라진 패널의 기준은 버린다");
}

/// ⛔ `pane_cwd` 와 `active_cwd` 는 **다른 질문**이다. 원격 탭에서 `active_cwd` 는
/// 일부러 `None` 을 내지만(상류 경로로 이 머신의 Claude 폴더를 뒤지면 남의 대화가
/// 뜬다), 경로 **복사**의 답은 그 상류 경로다. 둘을 합치면 한쪽이 반드시 망가진다.
#[test]
fn pane_cwd_is_not_the_active_pane_shortcut() {
    let mut state = SessionState::new();
    state.apply(layout_msg(&[(1, 10), (2, 10)])); // active = 2
    state.apply(cwd_msg(1, serde_json::json!("/a/one")));

    assert_eq!(state.pane_cwd(1), Some("/a/one"), "비활성 패널도 자기 기준을 갖는다");
    assert_eq!(
        state.active_cwd(),
        None,
        "active_cwd 는 블록에서 오고, 비활성 패널의 cwd 로 대신 답하면 안 된다"
    );
}

// ---- 패널 앱의 클립보드 쓰기(OSC 52 · pytmux-420 ①) --------------------------
//
// claude 의 fullscreen 렌더러가 광고하는 «auto-copy on select» 는 ssh 아래에서 이 길
// 하나로만 나간다. 서버가 base64 를 안 풀고 넘기므로 **푸는 자리가 여기**다.
//
// 되돌리면 실패해야 하는 오라클:
//   · 안 풀고 base64 를 그대로 내면      → the_text_is_decoded 실패
//   · 걷어 가지 않으면(프레임마다 재복사) → taking_it_twice_gives_nothing 실패
//   · 못 푸는 값을 억지로 쓰면            → garbage_never_reaches_the_clipboard 실패
//   · 화면을 다시 그리게 하면             → a_clipboard_write_is_not_a_repaint 실패

fn clipboard_msg(pane: i64, data: &str) -> ServerMessage {
    serde_json::from_value(serde_json::json!({
        "t": "clipboard", "pane": pane, "data": data
    }))
    .unwrap()
}

#[test]
fn the_text_is_decoded() {
    let mut state = SessionState::new();
    // "붙일 글" 의 base64. 안 풀면 이 글자열이 그대로 나와 시험이 운다.
    state.apply(clipboard_msg(1, "67aZ7J28IOq4gA=="));
    assert_eq!(state.take_clipboard().as_deref(), Some("붙일 글"));
}

#[test]
fn taking_it_twice_gives_nothing() {
    // 뷰는 프레임마다 걷는다 — 안 걷어 가면 한 번 복사한 것이 매 프레임 다시 나간다.
    let mut state = SessionState::new();
    state.apply(clipboard_msg(1, "67aZ7J28IOq4gA=="));
    assert!(state.take_clipboard().is_some());
    assert_eq!(state.take_clipboard(), None);
}

#[test]
fn the_last_write_wins() {
    let mut state = SessionState::new();
    state.apply(clipboard_msg(1, "7LKr7Ke4")); // "첫째"
    state.apply(clipboard_msg(1, "65GY7Ke4")); // "둘째"
    assert_eq!(state.take_clipboard().as_deref(), Some("둘째"));
}

#[test]
fn garbage_never_reaches_the_clipboard() {
    // 잘린 base64 는 **반쪽 글이 아니라 쓰레기**다. 억지로 풀면 «다른 글»이 사용자의
    // 클립보드에 앉는다 — 조용히 틀린 클립보드는 못 쓰는 것보다 나쁘다.
    let mut state = SessionState::new();
    for bad in ["67aZ7J2", "not base64!!", "", "/w=="] {
        state.apply(clipboard_msg(1, bad));
        assert_eq!(state.take_clipboard(), None, "{bad:?} 가 통과했다");
    }
}

#[test]
fn a_clipboard_write_is_not_a_repaint() {
    // 복사는 화면을 안 바꾼다. `true` 를 내면 앱이 선택할 때마다 전면 재그리기를 한다.
    let mut state = SessionState::new();
    assert!(!state.apply(clipboard_msg(1, "67aZ7J28IOq4gA==")));
}

// ── pytmux-618 — 칸의 재료 ──────────────────────────────────────────────────────

#[test]
fn a_column_with_material_is_said_in_our_locale() {
    // 설정 판 cycle 값(`600초 이상`)은 원문이 키가 못 된다 — 재료로 다시 짓는다(pytmux-618 ⑥).
    let row: PluginRow = serde_json::from_value(serde_json::json!({
        "key": "long_turn", "label": "장기 턴 경고(초)", "cols": ["600초 이상"],
        "i18n": {"col0": {"fmt": "{v}초 이상", "args": {"v": "600"}}}
    }))
    .unwrap();
    let said = row.say_cols();
    assert_eq!(said.len(), 1);
    // 재료가 오면 그 포맷을 지난다 — 포맷만 바꿔 끼우면 결과가 따라 바뀌어야 한다(재료를
    // 안 읽고 원문을 그대로 돌려주는 변이를 잡는다).
    let mut other = row.clone();
    other.i18n.get_mut("col0").unwrap().fmt = "{v}!".to_owned();
    assert_eq!(other.say_cols(), vec!["600!".to_owned()]);
    // 재료가 없는 칸은 종전대로 낱말 번역.
    let plain: PluginRow =
        serde_json::from_value(serde_json::json!({"key": "k", "label": "l", "cols": ["x"]}))
            .unwrap();
    assert_eq!(plain.say_cols(), vec!["x".to_owned()]);
}

/// pytmux-634 — 서버 표면의 선택지 명령과 그 지금 값(status 칸 · 정본 `command_option_current`
/// 의 `"on" if val else "off"`). 낱 문자열 선택지는 서버가 이미 쌍으로 폈다.
#[test]
fn plugin_choice_commands_and_their_current_value_come_from_the_surface() {
    let mut state = SessionState::default();
    state.apply(status_with(serde_json::json!({
        "plugin_surface": {
            "commands": [{"name": "claude-auto-yes", "desc": "d", "cat": "Claude"}],
            "command_options": [
                {"name": "claude-auto-yes", "choices": [["토글", ""], ["켜기", "on"], ["끄기", "off"]],
                 "state": "claude_auto_yes"},
                {"name": "ph-lines", "choices": [["1", "1"], ["2", "2"]], "state": ""},
                {"name": "", "choices": [["x", "x"]]},
                {"name": "empty", "choices": []}
            ]
        },
        "claude_auto_yes": false
    })));
    let opts = &state.plugin_surface().command_options;
    assert_eq!(opts.len(), 2, "이름·선택지 없는 줄은 버린다: {opts:?}");
    assert_eq!(opts[0].choices[1], ("켜기".to_owned(), "on".to_owned()));
    assert_eq!(state.plugin_option_value("claude-auto-yes"), Some("off"));
    assert_eq!(state.plugin_option_value("ph-lines"), None, "칸이 없으면 미상이다");
    // 델타가 그 칸만 실어 와도 값이 바뀐다.
    state.apply(status_with(serde_json::json!({"claude_auto_yes": true})));
    assert_eq!(state.plugin_option_value("claude-auto-yes"), Some("on"));
}

/// pytmux-638 ② — 수동 닫기 메시지가 떠 있으면 하단 동선은 `msg`(+ 알림)뿐이다.
#[test]
fn the_bottom_lane_collapses_to_the_message_while_a_dismissable_one_shows() {
    let mut state = SessionState::default();
    let right = [base::Badge::Host, base::Badge::Clock];
    assert_eq!(state.nav_badges_with(&right, false), vec![base::Badge::Host, base::Badge::Clock]);
    assert_eq!(state.nav_badges_with(&right, true), vec![base::Badge::Message]);
    state.note_notice(String::from("알림"));
    assert_eq!(
        state.nav_badges_with(&right, true),
        vec![base::Badge::Message, base::Badge::Notices]
    );
}

/// pytmux-638 ③ — 띠 없는 판은 **쌓는다**(정본 `push_screen`). 걷히면 아래 판은 제가 적어
/// 둔 커서를 든다. (탭 띠를 든 판끼리 갈아끼우던 갈래는 pytmux-885 · 토큰 은퇴 B6 에서 걷었다 —
/// 옛 서버가 `tabs` 를 실어 와도 그 칸은 버려지고 판은 여느 판처럼 쌓인다.)
#[test]
fn plugin_screens_stack_and_the_one_below_keeps_its_cursor() {
    let spec = |id: &str| -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "plugin_screen", "id": id, "kind": "list", "title": id, "hint": "",
            "rows": [], "text": "", "note": "",
            // 옛 서버(혼합 버전)가 싣던 탭 띠 — 이제는 모르는 칸이다.
            "tabs": [{"key": "goto:period", "label": "기간"}]
        }))
        .unwrap()
    };
    let mut state = SessionState::default();
    state.apply(spec("p4-changes"));
    state.hold_plugin_selection(4);
    state.apply(spec("claude-detail"));
    assert_eq!(state.plugin_screen().map(|s| s.id.as_str()), Some("claude-detail"));
    assert!(state.pop_plugin_screen(), "위 판 아래에 판이 없다 — 옛 `tabs` 칸이 판을 갈아끼웠다");
    let under = state.plugin_screen().expect("아래 판");
    assert_eq!(under.id, "p4-changes");
    assert_eq!(under.selected, 4, "아래 판의 커서가 안 남았다");
    assert!(!state.pop_plugin_screen(), "판이 하나 더 쌓여 있다");
}

/// 탭 전환 깜빡임 — 다른 패널 묶음으로 넘어가는 `layout` 뒤의 화면 메시지는 붙잡혀,
/// **놓기 전까지 옛 탭의 합성 그림이 한 칸도 안 바뀐다**(중간 프레임이 없다). 놓으면 새
/// 탭의 마지막 그림이 한 번에 선다.
#[test]
fn a_tab_switch_shows_no_intermediate_frame_until_released() {
    let mut state = SessionState::new();
    state.hold_switches();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(screen_msg(1, "old"));
    assert_eq!(state.held_count(), None, "첫 배치는 전환이 아니다");

    // 새 탭: 배치 → 낡은 full → 다시 그리기 중의 빈 화면(앱이 지웠다) → 다 그린 화면.
    assert!(!state.apply(layout_msg(&[(7, 6)])), "붙잡은 배치로 다시 그리자고 했다");
    for msg in [screen_msg(7, "stale"), screen_msg(7, ""), screen_msg(7, "new")] {
        assert!(!state.apply(msg));
        assert_eq!(state.panes()[0].id, 1, "새 배치가 중간에 보였다");
        assert_eq!(state.compose_pane(1), Some(vec!["old   ".to_owned()]), "중간 프레임이 보였다");
    }
    assert_eq!(state.held_count(), Some(4));
    assert_eq!(state.compose_pane(1), Some(vec!["old   ".to_owned()]));

    assert!(state.release_hold(), "놓았는데 화면이 안 바뀌었다");
    assert_eq!(state.held_count(), None);
    assert_eq!(state.compose_pane(7), Some(vec!["new   ".to_owned()]));
    assert!(state.compose_pane(1).is_none(), "옛 탭의 패널이 남았다");
}

#[test]
fn switch_redraw_evidence_is_scoped_to_the_current_hold_and_id() {
    let mut state = SessionState::new();
    state.hold_switches();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(layout_msg(&[(7, 6), (8, 6)]));
    let marker = |id: u64, nudged: &[i64]| {
        serde_json::from_value(serde_json::json!({
            "t": "status", "switch_redraw": {"id": id, "wid": 2, "nudged": nudged}
        }))
        .unwrap()
    };
    let evidence = |id: u64, pane: i64| {
        serde_json::from_value(serde_json::json!({"t": "screen", "pane": pane, "switch": id}))
            .unwrap()
    };

    state.apply(marker(1, &[7, 8, 8]));
    assert!(!state.apply(evidence(1, 7)));
    assert!(!state.switch_redraw_settled());
    state.apply(marker(1, &[7, 8, 8]));
    assert!(!state.apply(evidence(1, 8)));
    assert!(state.switch_redraw_settled(), "같은 id의 status가 증거를 지웠다");

    state.apply(marker(2, &[7]));
    assert!(!state.switch_redraw_settled(), "새 id에 이전 전환의 증거가 남았다");
    assert!(!state.apply(evidence(1, 7)));
    assert!(!state.switch_redraw_settled(), "이전 전환의 화면을 셌다");
    assert!(!state.apply(evidence(2, 8)));
    assert!(!state.switch_redraw_settled(), "넛지하지 않은 패널의 화면을 셌다");
    assert!(!state.apply(evidence(2, 7)));
    assert!(state.switch_redraw_settled());

    state.apply(marker(3, &[]));
    assert!(!state.switch_redraw_settled(), "넛지한 패널이 없는 전환을 완료로 셌다");
    state.apply(marker(4, &[7]));
    assert!(!state.apply(evidence(4, 7)));
    assert!(state.switch_redraw_settled());
    assert!(state.release_hold());
    assert!(!state.switch_redraw_settled(), "붙잡기를 놓은 뒤 증거가 남았다");
}

/// pytmux-939: 서버가 `idle` 칸으로 «안 흔든 패널» 을 밝히면, 넛지가 하나도 없는 전환은
/// 기다릴 것이 없다. 칸이 없는 옛 서버의 `nudged: []` 는 뜻을 모르니 종전대로 미정이다.
/// 흔든 패널이 섞이면 그 패널의 증거를 여전히 기다린다(셸 패널이 앱 패널의 깜빡임 붙잡기를
/// 풀지 않는다).
#[test]
fn an_idle_marker_with_nothing_nudged_has_nothing_to_wait_for() {
    let mut state = SessionState::new();
    state.hold_switches();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(layout_msg(&[(7, 6), (8, 6)]));
    let marker = |redraw: serde_json::Value| -> ServerMessage {
        serde_json::from_value(serde_json::json!({"t": "status", "switch_redraw": redraw})).unwrap()
    };

    // 옛 서버 — `idle` 칸 없음 · 넛지 0: 모른다(폴백).
    state.apply(marker(serde_json::json!({"id": 1, "wid": 2, "nudged": []})));
    assert!(!state.switch_redraw_idle(), "칸 없는 빈 nudged 를 «기다릴 것 없음» 으로 읽었다");
    assert!(!state.switch_redraw_settled());

    // 새 서버 — 전부 셸이라 안 흔들었다.
    state.apply(marker(serde_json::json!({"id": 2, "wid": 2, "nudged": [], "idle": [7, 8]})));
    assert!(state.switch_redraw_idle(), "서버가 아무것도 안 흔들었다고 밝혔는데 기다린다");
    assert!(state.switch_redraw_settled());

    // 섞임 — 앱 패널 7 은 흔들었고 셸 패널 8 은 안 흔들었다.
    state.apply(marker(serde_json::json!({"id": 3, "wid": 2, "nudged": [7], "idle": [8]})));
    assert!(!state.switch_redraw_idle(), "흔든 패널이 있는데 «기다릴 것 없음» 이라 했다");
    assert!(!state.switch_redraw_settled(), "셸 패널이 앱 패널의 증거를 대신했다");
    state.apply(
        serde_json::from_value(serde_json::json!({"t": "screen", "pane": 7, "switch": 3})).unwrap(),
    );
    assert!(state.switch_redraw_settled());
    assert!(!state.switch_redraw_idle(), "증거로 채운 전환을 «안 흔든 전환» 과 섞었다");

    assert!(state.release_hold());
    assert!(!state.switch_redraw_idle(), "붙잡기를 놓은 뒤 표식이 남았다");
}

/// pytmux-939: 붙잡는 동안 **다음** 전환의 배치가 오면 앞 전환의 표식(특히 «기다릴 것 없음»)
/// 은 지운다 — 남기면 뒤 탭의 배치만 든 채로 놓아 빈 패널이 한 프레임 보인다. 같은 패널
/// 묶음의 배치(크기만 바뀜)는 다음 전환이 아니다.
#[test]
fn a_further_switch_while_held_drops_the_previous_marker() {
    let mut state = SessionState::new();
    state.hold_switches();
    state.apply(layout_msg(&[(1, 6)]));
    state.apply(layout_msg(&[(7, 6)]));
    let idle = |id: u64, wid: i64, panes: &[i64]| -> ServerMessage {
        serde_json::from_value(serde_json::json!({
            "t": "status", "switch_redraw": {"id": id, "wid": wid, "nudged": [], "idle": panes}
        }))
        .unwrap()
    };
    state.apply(screen_msg(7, "seven"));
    state.apply(idle(1, 2, &[7]));
    assert!(state.switch_redraw_idle());

    state.apply(layout_msg(&[(7, 8)]));
    assert!(state.switch_redraw_idle(), "같은 패널의 크기 변화를 새 전환으로 셌다");

    state.apply(layout_msg(&[(9, 6)]));
    assert!(!state.switch_redraw_idle(), "다음 전환의 배치가 왔는데 앞 표식이 남았다");
    state.apply(screen_msg(9, "nine"));
    state.apply(idle(2, 3, &[9]));
    assert!(state.switch_redraw_idle(), "다음 전환의 표식을 안 받았다");
}

/// 대조군 — 같은 패널의 크기 변화(창 끌기)와 패널 닫기는 **전환이 아니다**. 그것까지 붙잡으면
/// 창을 끄는 동안 화면이 굳는다. 그리고 켜지 않은 상태(시험 뷰)는 종전 그대로다.
#[test]
fn resizes_closes_and_unopted_states_are_not_held() {
    let mut state = SessionState::new();
    state.hold_switches();
    state.apply(layout_msg(&[(1, 6), (2, 6)]));
    assert!(state.apply(layout_msg(&[(1, 8), (2, 8)])));
    assert_eq!(state.held_count(), None, "크기 변화를 붙잡았다");
    assert!(state.apply(layout_msg(&[(1, 8)])));
    assert_eq!(state.held_count(), None, "패널 닫기를 붙잡았다");

    let mut plain = SessionState::new();
    plain.apply(layout_msg(&[(1, 6)]));
    assert!(plain.apply(layout_msg(&[(7, 6)])));
    assert_eq!(plain.held_count(), None, "켜지 않았는데 붙잡았다");
    assert_eq!(plain.panes()[0].id, 7);
}


#[test]
fn prompt_history_block_reply_deserializes_and_is_taken_once() {
    let msg: ServerMessage = serde_json::from_str(
        r#"{"t":"enter_block_mode","pane":2,"start":42,"history_id":7}"#,
    )
    .unwrap();
    assert_eq!(msg.kind(), "enter_block_mode");
    let mut state = SessionState::default();
    assert!(!state.apply(msg));
    assert_eq!(state.take_enter_block_mode(), Some((2, 42, 7)));
    assert_eq!(state.take_enter_block_mode(), None);
}

// ── pytmux-1046: 턴 판과 그 알림을 **영어로** 그린다 ─────────────────────────────────────────
// (같이 재던 namesync 저장 알림 `nsmsg.saved` 는 pytmux-1056 에서 그 기능과 함께 걷었다.)

/// 턴 목록 판 — 서버(정본 `turnspanel._list_spec` · Rust `turnspanel::list`)가 보내는 모양 그대로.
fn turns_list_spec() -> crate::session::PluginScreen {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-turns", "kind": "list",
        "title": "Claude 턴", "hint": "", "scroll_hint": "",
        "head": "s.jsonl · 이 패널의 세션", "tabs": [], "text": "", "note": "", "selected": 1,
        "keys": {"enter": "detail"},
        "rows": [
            {"key": "1:0", "label": "(중단됨)", "more": [], "cols": ["1", "09:00", "답 3자 · 도구 1"],
             "i18n": {"col2": {"fmt": "답 {chars}자 · 도구 {tools}", "args": {"chars": "3", "tools": "1"}}}},
            {"key": "1:1", "label": "둘째  (중단됨)", "more": [], "cols": ["2", "09:01", "답 0자 · 도구 0"],
             "i18n": {"col2": {"fmt": "답 {chars}자 · 도구 {tools}", "args": {"chars": "0", "tools": "0"}},
                      "label": {"fmt": "{label}  (중단됨)", "args": {"label": "둘째"}}}},
        ],
        "i18n": {"head": {"fmt": "{file} · 이 패널의 세션", "args": {"file": "s.jsonl"}}},
    }))
    .unwrap()
}

#[test]
fn the_turns_list_is_drawn_in_english_from_what_the_server_carries() {
    // 서버 로케일은 ko 다. 자리(`{chars}`)가 있는 글은 원문이 키가 못 돼, 재료가 없으면 영어
    // 클라에 서버가 지은 한국어가 그대로 뜬다(pytmux-1046). 뷰가 부르는 `say_*` 로 잰다.
    let spec = turns_list_spec();
    let (head, cols, cut, plain) = base::i18n::with_locale("en", || {
        (spec.say_head(), spec.rows[0].say_cols(), spec.rows[1].say_label(), spec.rows[0].say_label())
    });
    assert_eq!(head, "s.jsonl · this pane's session");
    assert_eq!(cols, ["1", "09:00", "answer 3 chars · tools 1"], "셋째 칸이 서버 말로 샜다");
    assert_eq!(cut, "둘째  (interrupted)", "끊긴 턴의 꼬리가 서버 말로 샜다");
    // 재료가 없는 줄의 글은 **자료**(프롬프트 첫 줄)다 — 카탈로그에 있는 말과 같아도 안 옮긴다.
    assert_eq!(plain, "(중단됨)");
    // ko 클라에는 서버가 지은 글 그대로다.
    let ko = base::i18n::with_locale("ko", || (spec.say_head(), spec.rows[0].say_cols(), spec.rows[1].say_label()));
    assert_eq!(ko, (spec.head.clone(), spec.rows[0].cols.clone(), spec.rows[1].label.clone()));
}

/// 턴 상세 판 — 본문의 **말인 줄**만 줄 번호로 재료가 실린다(`line2`·`line4`·`line7`).
fn turn_detail_spec(carried: serde_json::Value) -> crate::session::PluginScreen {
    serde_json::from_value(serde_json::json!({
        "t": "plugin_screen", "id": "claude-turn-detail", "kind": "text",
        "title": "턴 #2", "hint": "", "rows": [], "note": "", "selected": 0, "keys": {},
        "text": "(중단됨)\n{n} 을 고쳐줘\n(중단됨)\n\n──── 답 ────\n──── 도구 9 ────\n\n──── 도구 1 ────\n[ok] Bash  ls",
        "i18n": carried,
    }))
    .unwrap()
}

#[test]
fn the_turn_detail_translates_only_the_lines_that_are_words() {
    let spec = turn_detail_spec(serde_json::json!({
        "title": {"fmt": "턴 #{n}", "args": {"n": "2"}},
        "line2": {"fmt": "(중단됨)", "args": {}},
        "line4": {"fmt": "──── 답 ────", "args": {}},
        "line7": {"fmt": "──── 도구 {n} ────", "args": {"n": "1"}},
    }));
    let (title, text) = base::i18n::with_locale("en", || (spec.say_title(), spec.say_text()));
    assert_eq!(title, "Turn #2");
    assert_eq!(
        text,
        // 첫 줄(프롬프트가 하필 «(중단됨)»)·둘째 줄(`{n}` 이 든 프롬프트)·여섯째 줄(답이 하필 구분줄
        // 모양)은 **자료**다 — 재료가 없으니 글자 하나 안 바뀐다. 말인 세 줄만 영어가 된다.
        "(중단됨)\n{n} 을 고쳐줘\n(interrupted)\n\n──── answer ────\n──── 도구 9 ────\n\n──── tools 1 ────\n[ok] Bash  ls",
        "본문의 구분줄이 서버 말로 샜거나(재료를 안 읽는다) 자료를 번역했다"
    );
    assert_eq!(base::i18n::with_locale("ko", || spec.say_text()), spec.text);

    // 줄 재료를 안 싣는 **옛 판 서버**의 본문은 종전대로다(통째로 카탈로그에 물어보고, 없으면 그대로).
    let old = turn_detail_spec(serde_json::json!({}));
    assert_eq!(base::i18n::with_locale("en", || old.say_text()), old.text);
    // 본문 통째의 재료가 함께 오면 그것이 이긴다(다른 판들이 쓰는 종전 길 — 줄 재료가 못 덮는다).
    let whole = turn_detail_spec(serde_json::json!({
        "text": {"fmt": "턴 #{n}", "args": {"n": "7"}},
        "line0": {"fmt": "(중단됨)", "args": {}},
    }));
    assert_eq!(base::i18n::with_locale("en", || whole.say_text()), "Turn #7");
    // 본문보다 긴 줄 번호는 조용히 버린다(터지지 않는다).
    let beyond = turn_detail_spec(serde_json::json!({"line99": {"fmt": "(중단됨)", "args": {}}}));
    assert_eq!(base::i18n::with_locale("en", || beyond.say_text()), beyond.text);
}

#[test]
fn the_turn_notices_arrive_in_english() {
    let shown = |msg: serde_json::Value| {
        let msg: ServerMessage = serde_json::from_value(msg).unwrap();
        let mut state = SessionState::new();
        base::i18n::with_locale("en", || state.apply(msg));
        state.notices().next().expect("알림이 안 쌓였다").text.clone()
    };
    // 은퇴 안내(pytmux-1056) — 옛 클라의 action 에 서버가 답하는 글. 자리 없는 글이라 원문이 곧 키다.
    assert_eq!(
        shown(serde_json::json!({
            "t": "notice", "sev": "info", "key": "ccmsg.retired_namesync", "kw": {},
            "text": base::cmdline::RETIRED_NAMESYNC_NOTICE,
        })),
        "Per-directory name sync (namesync) has been retired. Tab, pane and Claude session names are no \
         longer changed automatically (your saved rules were not deleted)."
    );
    // 빈 복사 알림 — 자리 없는 글이라 원문이 곧 키다(재료 없이 온다).
    for (key, ko, en) in [
        ("turns.nothing_answer", "복사할 글이 없다(빈 답)", "Nothing to copy (empty answer)"),
        ("turns.nothing_prompt", "복사할 글이 없다(빈 프롬프트)", "Nothing to copy (empty prompt)"),
    ] {
        assert_eq!(shown(serde_json::json!({"t": "notice", "sev": "warn", "key": key, "kw": {}, "text": ko})), en);
    }
}
