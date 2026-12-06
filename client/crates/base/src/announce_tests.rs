use super::*;
use crate::i18n::with_locale;

fn snap(idx: usize, name: &str, count: usize, pane: i64) -> UiSnapshot {
    UiSnapshot {
        tab_count: count,
        tab_index: Some(idx),
        tab_name: name.into(),
        pane: Some(pane),
        mode: None,
        notice: None,
    }
}

#[test]
fn first_snapshot_is_silent() {
    assert!(announcements(None, &snap(0, "a", 1, 1)).is_empty());
}

#[test]
fn unchanged_is_silent() {
    let s = snap(0, "a", 2, 1);
    assert!(announcements(Some(&s), &s.clone()).is_empty());
}

#[test]
fn tab_switch_reads_position_and_name_once() {
    with_locale("ko", || {
        let out = announcements(Some(&snap(0, "하나", 3, 1)), &snap(1, "둘", 3, 7));
        assert_eq!(out, ["탭 2/3: 둘"], "탭 전환에 패널 문장이 겹쳤다");
    });
    with_locale("en", || {
        let out = announcements(Some(&snap(0, "one", 3, 1)), &snap(1, "two", 3, 7));
        assert_eq!(out, ["Tab 2 of 3: two"]);
    });
}

#[test]
fn tab_created_and_closed() {
    with_locale("ko", || {
        assert_eq!(announcements(Some(&snap(0, "a", 1, 1)), &snap(1, "b", 2, 2)), ["새 탭: b"]);
        assert_eq!(
            announcements(Some(&snap(1, "b", 2, 2)), &snap(0, "a", 1, 1)),
            ["탭을 닫았습니다. 지금 탭: a"]
        );
    });
    with_locale("en", || {
        assert_eq!(announcements(Some(&snap(0, "a", 1, 1)), &snap(1, "b", 2, 2)), ["New tab: b"]);
    });
}

#[test]
fn pane_focus_within_a_tab() {
    with_locale("ko", || {
        assert_eq!(announcements(Some(&snap(0, "a", 1, 1)), &snap(0, "a", 1, 2)), ["패널 2"]);
    });
    with_locale("en", || {
        assert_eq!(announcements(Some(&snap(0, "a", 1, 1)), &snap(0, "a", 1, 2)), ["Pane 2"]);
    });
}

#[test]
fn mode_entered_and_left() {
    let base = snap(0, "a", 1, 1);
    let mut open = base.clone();
    open.mode = Some("설정".into());
    with_locale("ko", || {
        assert_eq!(announcements(Some(&base), &open), ["설정 열림"]);
        assert_eq!(announcements(Some(&open), &base), ["일반 모드"]);
    });
    with_locale("en", || {
        assert_eq!(announcements(Some(&open), &base), ["Normal mode"]);
    });
}

#[test]
fn new_notice_is_read_and_errors_are_marked() {
    let base = snap(0, "a", 1, 1);
    let mut info = base.clone();
    info.notice = Some(("10:00:00".into(), "저장했습니다".into(), false));
    let mut err = base.clone();
    err.notice = Some(("10:00:01".into(), "연결 끊김".into(), true));
    with_locale("ko", || {
        assert_eq!(announcements(Some(&base), &info), ["저장했습니다"]);
        assert_eq!(announcements(Some(&info), &err), ["오류: 연결 끊김"]);
        assert!(announcements(Some(&err), &err).is_empty(), "같은 알림을 또 읽었다");
    });
    with_locale("en", || {
        assert_eq!(announcements(Some(&info), &err), ["Error: 연결 끊김"]);
    });
}
