//! 맥 버튼 뗌·끌기 변환의 단위 자(pytmux-631).

use pathfinder_geometry::vector::vec2f;
use warpui_core::Event;
use warpui_core::event::ModifiersState;

use super::{ButtonPhase, button_up_or_drag};

#[test]
fn right_and_middle_buttons_have_up_and_drag_and_others_are_dropped() {
    let at = vec2f(1., 2.);
    let ctrl = ModifiersState { ctrl: true, ..ModifiersState::default() };
    assert!(matches!(button_up_or_drag(ButtonPhase::Up, 1, at, ctrl), Some(Event::RightMouseUp { modifiers, .. }) if modifiers.ctrl));
    assert!(matches!(button_up_or_drag(ButtonPhase::Dragged, 1, at, ctrl), Some(Event::RightMouseDragged { .. })));
    assert!(matches!(button_up_or_drag(ButtonPhase::Up, 2, at, ctrl), Some(Event::MiddleMouseUp { .. })));
    assert!(matches!(button_up_or_drag(ButtonPhase::Dragged, 2, at, ctrl), Some(Event::MiddleMouseDragged { .. })));
    for other in [0, 3, 4] {
        assert!(button_up_or_drag(ButtonPhase::Up, other, at, ctrl).is_none(), "버튼 {other}");
    }
}

/// pytmux-907 #29 — 맥 GUI 에서 한글이 자모 하나씩 확정됐다(2026-12-22 실기). 입력기 프로토콜은
/// 시험 앱으로 쟀다(2벌식): 조합을 잇는 키는 `setMarkedText:` 만 · 마지막 자모의 백스페이스는
/// `insertText:"ㅏ"` + `deleteBackward:` · 엔터는 `insertText:"한"` + `insertNewline:`.
/// 그 규칙을 쥐는 자리는 Objective-C 라 소스로 잰다 — 판정이 앱 디스패치와 데드 키 가드보다
/// **앞**에 서고, 명령을 적는 `doCommandBySelector:` 가 빈 몸이 아닌지.
#[test]
fn host_view_leaves_composing_keys_to_the_input_method() {
    let src = include_str!("objc/host_view.m");
    let body = &src[src.find("- (BOOL)keyDownImpl:").expect("keyDownImpl")..];
    let gate = body.find("(wasComposing || [self hasMarkedText])) {").expect("조합 중 갈래가 없다");
    let app_dispatch = body.find("handled = warp_handle_view_event(self, event, wasComposing").expect("앱 디스패치");
    let dead_key_guard = body.find("discardMarkedText").expect("데드 키 가드");
    assert!(gate < app_dispatch && gate < dead_key_guard, "조합 중 갈래는 앱 디스패치·데드 키 가드보다 앞서야 한다");
    let branch = &body[gate..app_dispatch];
    let commit = branch.find("warp_handle_insert_text").expect("확정분을 넘겨야 한다");
    let consumed = branch.find("if (!imeIssuedCommand)").expect("명령 없으면 입력기 몫");
    assert!(commit < consumed, "확정분은 키보다 먼저 넘긴다(백스페이스가 확정된 자모를 지운다)");
    // Option 조합은 상류 길(메타 바인딩 대 데드 키)로 남긴다 — 갈래 조건이 그 수정키를 거른다.
    let mods_at = body[..gate].rfind("NSEventModifierFlags chordMods").expect("수정키 거르기가 없다");
    let line_start = body[..gate].rfind('\n').unwrap_or(0);
    assert!(body[mods_at..gate].contains("NSEventModifierFlagOption")
            && body[line_start..gate].contains("chordMods == 0"),
        "수정키(Control/Option/Command) 없는 키만 입력기 몫이어야 한다");
    // 확정 뒤 새 조합이 없으면 조합 상태를 비운다 — 안 비우면 그 뒤 모든 키가 «조합 중» 갈래를 탄다.
    assert!(branch.contains("if (!imeMarkedAfterInsert) {\n                [self unmarkText];"), "확정 뒤 조합 상태를 비워야 한다");
    let cmd = &src[src.find("- (void)doCommandBySelector:").expect("doCommandBySelector")..];
    assert!(cmd[..200].contains("imeIssuedCommand = YES"), "명령을 적어야 한다");
}

/// pytmux-1013 — 입력 소스를 2벌식으로 바꾼 직후 첫 낱말이 `ㅎㅏㄴ글` 로 들어왔다(2026-12-22 실기).
/// 입력기는 바꾼 직후 첫 자모를 `insertText:` 로 확정하고 다음 키에서 `replacementRange:` 로 그것을
/// 고쳐 쓴다(시험 앱으로 잼). 이 뷰는 문서를 안 쥐어 그 범위를 못 따르므로, 바꾼 뒤 첫 키가 조합 없이
/// 낱자모 하나만 확정하면 그 키를 한 번 더 해석해 조합으로 시작하게 한다. 소스로 잰다 — 알림을 받고,
/// 재해석이 첫 해석 뒤 · 조합 중 갈래와 앱 디스패치 앞에 서고, 확정분을 버리고, 플래그를 끈다.
#[test]
fn host_view_recomposes_the_first_jamo_after_an_input_source_switch() {
    let src = include_str!("objc/host_view.m");
    assert!(src.contains("name:NSTextInputContextKeyboardSelectionDidChangeNotification"), "소스 변경 알림을 받아야 한다");
    assert!(src.contains("inputSourceJustChanged = YES;"), "알림이 플래그를 세워야 한다");
    assert!(src.contains("removeObserver:self"), "dealloc 에서 알림을 풀어야 한다");
    let body = &src[src.find("- (BOOL)keyDownImpl:").expect("keyDownImpl")..];
    let first = body.find("[self interpretKeyEvents:").expect("첫 해석");
    let retry = body.find("if (inputSourceJustChanged &&").expect("재해석 갈래가 없다");
    let gate = body.find("(wasComposing || [self hasMarkedText])) {").expect("조합 중 갈래");
    assert!(first < retry && retry < gate, "재해석은 첫 해석 뒤, 조합 중 갈래 앞이어야 한다");
    let branch = &body[retry..gate];
    assert!(branch.contains("isLoneCompatibilityJamo(textToInsert)"), "낱자모 하나일 때만이어야 한다");
    assert!(branch.contains("![self hasMarkedText]") && branch.contains("!wasComposing") && branch.contains("!imeIssuedCommand"),
        "조합도 명령도 없을 때만이어야 한다");
    let drop = branch.find("[textToInsert setString:@\"\"]").expect("첫 확정분을 버려야 한다");
    let again = branch.find("[self interpretKeyEvents:").expect("다시 해석해야 한다");
    assert!(drop < again, "버린 뒤 다시 해석한다");
    assert!(branch.contains("inputSourceJustChanged = NO;"), "한 번만 — 플래그를 꺼야 한다");
    let jamo = &src[src.find("static BOOL isLoneCompatibilityJamo").expect("판정 함수")..];
    assert!(jamo[..300].contains("c >= 0x3131 && c <= 0x318E"), "호환 자모 범위");
}
