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
