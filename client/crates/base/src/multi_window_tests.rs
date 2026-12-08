use super::*;

/// 닫기 판정 표 — (닫히는 창 말고 살아 있는 창 수, 답).
///
/// ★ **대조군이 첫 줄이다**: 창이 하나뿐이면 종전 그대로 앱을 끝낸다(`quit_now`). 이 줄이
///   `CloseWindow` 로 바뀌면 마지막 창을 닫아도 프로세스가 남는다(`pytmux/pytmux-163` 재발).
#[test]
fn close_decision_table() {
    let table: &[(usize, CloseAction)] = &[
        (0, CloseAction::QuitApp),
        (1, CloseAction::CloseWindow),
        (2, CloseAction::CloseWindow),
        (7, CloseAction::CloseWindow),
    ];
    for &(others, want) in table {
        assert_eq!(close_action(others), want, "남은 창 {others}");
    }
}

/// 남은 창은 등록부와 **살아 있는 창 목록의 교차**로 센다 — 닫힘 소식을 놓친 창을 세면
/// 마지막 창을 «창만 닫기» 로 접어 유령이 된다.
#[test]
fn others_alive_counts_only_live_registered_windows_other_than_the_closing_one() {
    // 창 하나 — 그것을 닫는다(대조군): 남은 것 0 → 앱 끝.
    assert_eq!(others_alive(&[1], 1, &[1]), 0);
    assert_eq!(close_action(others_alive(&[1], 1, &[1])), CloseAction::QuitApp);
    // 창 둘 — 하나를 닫는다: 1 남는다 → 창만 닫기.
    assert_eq!(others_alive(&[1, 2], 1, &[1, 2]), 1);
    assert_eq!(close_action(others_alive(&[1, 2], 2, &[1, 2])), CloseAction::CloseWindow);
    // 등록부엔 둘인데 하나는 이미 죽었다(소식을 놓쳤다) → 마지막 창이다 → 앱 끝.
    assert_eq!(others_alive(&[1, 2], 1, &[1]), 0);
    assert_eq!(close_action(others_alive(&[1, 2], 1, &[1])), CloseAction::QuitApp);
    // 등록부에 없는 창(퀵·데모 등)이 살아 있어도 우리 창으로 세지 않는다.
    assert_eq!(others_alive(&[1], 1, &[1, 9]), 0);
    // 닫히는 창이 등록부에 없어도(알 수 없는 창) 남은 우리 창은 그대로 센다.
    assert_eq!(others_alive(&[1, 2], 9, &[1, 2, 9]), 2);
    // 등록부가 비었다 → 남은 것 0 → 앱 끝(모르면 끝낸다 — 유령보다 낫다).
    assert_eq!(others_alive::<u32>(&[], 1, &[1]), 0);
}

#[test]
fn slots_hand_out_the_smallest_free_ordinal_and_take_it_back() {
    let mut s = Slots::new();
    assert!(s.is_empty());
    assert_eq!(s.claim(), 0, "첫 창은 순번 0 — 종전 자리 파일을 그대로 쓴다");
    assert_eq!(s.claim(), 1);
    assert_eq!(s.claim(), 2);
    assert_eq!(s.len(), 3);
    s.release(1);
    assert_eq!(s.claim(), 1, "빈 번호 중 가장 작은 것을 다시 준다");
    s.release(0);
    s.release(0); // 두 번 돌려줘도 아무 일 없다
    assert_eq!(s.len(), 2);
    assert_eq!(s.claim(), 0);
    s.release(42); // 없던 번호
    assert_eq!(s.len(), 3);
}

#[test]
fn place_file_keeps_the_old_name_for_the_first_window() {
    // 창 하나만 쓰던 사용자의 기억(pytmux-690)이 그대로 이어져야 한다.
    assert_eq!(place_file(0), "gui-window.json");
    assert_eq!(place_file(1), "gui-window-1.json");
    assert_eq!(place_file(12), "gui-window-12.json");
}

#[test]
fn place_file_round_trips_through_its_ordinal() {
    for n in [0u32, 1, 2, 9, 10, 99, 1234, u32::MAX] {
        assert_eq!(place_ordinal(&place_file(n)), Some(n), "순번 {n}");
    }
}

#[test]
fn foreign_or_ambiguous_names_are_not_ordinals() {
    for name in [
        "",
        "gui-window",
        "gui-window-.json",
        "gui-window-0.json", // 0 의 이름은 하나뿐이다
        "gui-window-01.json",
        "gui-window--1.json",
        "gui-window-1.json.tmp",
        "gui-window-x.json",
        "gui-window-99999999999.json", // u32 넘침
        "default.port",
    ] {
        assert_eq!(place_ordinal(name), None, "{name:?}");
    }
}

/// 새 창 조합키(pytmux-794 S4) — 맥 `Cmd+N` · 모든 OS `Ctrl+Shift+N`. 대조군이 절반이다: 이웃 조합은
/// **패널로 가야** 한다(넓게 잡으면 패널의 `^N`·`ESC n` 이 조용히 사라진다).
#[test]
fn the_new_window_chord_is_cmd_n_on_mac_and_ctrl_shift_n_everywhere() {
    // (키, ctrl, shift, alt, cmd, mac, 답)
    let table: &[(&str, bool, bool, bool, bool, bool, bool)] = &[
        ("n", false, false, false, true, true, true),   // 맥 Cmd+N
        ("N", true, true, false, false, false, true),   // Ctrl+Shift+N (Shift 가 글자를 접어 대문자로 온다)
        ("n", true, true, false, false, false, true),
        ("N", true, true, false, false, true, true),    // 맥에서도 별칭
        // ── 대조군 — 패널로 간다 ──
        ("n", false, false, false, true, false, false), // 맥 밖의 Super+N(= Alt+N 으로 패널)
        ("n", true, false, false, false, false, false), // Ctrl+N = ^N
        ("n", true, false, false, false, true, false),
        ("n", false, false, true, false, false, false), // Alt+N
        ("N", true, true, true, false, false, false),   // Ctrl+Alt+Shift+N
        ("N", false, true, false, true, true, false),   // 맥 Cmd+Shift+N
        ("n", true, false, false, true, true, false),   // 맥 Ctrl+Cmd+N
        ("m", true, true, false, false, false, false),
        ("n", false, false, false, false, false, false),
    ];
    for &(key, ctrl, shift, alt, cmd, mac, want) in table {
        assert_eq!(
            is_new_window_chord(key, ctrl, shift, alt, cmd, mac),
            want,
            "{key} ctrl={ctrl} shift={shift} alt={alt} cmd={cmd} mac={mac}"
        );
    }
}

/// 새 창의 **입구 줄**(pytmux-794 S4) — 팔레트 `new-os-window` 와 메뉴 «pytmux» 막대 `new_os_window` 가
/// 같은 [`crate::Action::NewOsWindow`] 를 든다. 그리고 `new-window` 는 **여전히 새 탭**이다(정본
/// `clientcmd.py` 의 tmux 별칭 — 그 낱말을 OS 창에 주면 tmux 손버릇이 조용히 다른 일을 한다).
#[test]
fn the_new_window_entries_exist_and_new_window_stays_new_tab() {
    use crate::keymap::{MENU_NATIVE, PALETTE, resolve_command_name};
    let palette = PALETTE.iter().find(|e| e.name == "new-os-window").expect("팔레트에 `new-os-window` 가 없다");
    assert_eq!(palette.action, crate::Action::NewOsWindow);
    let menu = MENU_NATIVE.iter().find(|e| e.key == "new_os_window").expect("메뉴에 `new_os_window` 가 없다");
    assert_eq!(menu.action, crate::Action::NewOsWindow);
    assert_eq!(resolve_command_name("new-window"), "new-tab", "tmux 별칭 `new-window` 가 새 탭이 아니게 됐다");
    assert_eq!(resolve_command_name("new-os-window"), "new-os-window");
    assert_eq!(crate::Action::NewOsWindow.label(), crate::i18n::t("새 창"));
}

/// 새 창의 접속이 끝났을 때(S5) — 붙었으면 청한 창이 닫혔어도 연다(사용자가 청한 창이다),
/// 못 붙었으면 창을 안 세우고 청한 창에, 그 창도 없으면 콘솔에 남긴다.
#[test]
fn arrival_decision_table() {
    let table: &[(bool, bool, Arrival)] = &[
        (true, true, Arrival::OpenWindow),
        (true, false, Arrival::OpenWindow),
        (false, true, Arrival::TellRequester),
        (false, false, Arrival::TellConsole),
    ];
    for &(connected, requester, want) in table {
        assert_eq!(on_arrival(connected, requester), want, "접속 {connected} · 청한 창 {requester}");
    }
}

/// 실패 글은 첫 창(`main` 의 `Plan::AttachTo`)의 글과 같은 모양이다 — 지목한 곳과 사유가 다 들어간다.
#[test]
fn attach_failed_names_the_endpoint_and_the_reason() {
    assert_eq!(
        attach_failed("tcp:127.0.0.1:0", "연결 거부"),
        "pytmux-gui: tcp:127.0.0.1:0 에 붙지 못했습니다: 연결 거부"
    );
}
