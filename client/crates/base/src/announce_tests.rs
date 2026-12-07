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
        ..Default::default()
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

/// 포커스 라벨(pytmux-795) — 표 한 벌로 조각마다 빠지고 들어가는 것을 잰다.
#[test]
fn focus_label_table() {
    let full = UiSnapshot {
        session: "main".into(),
        pane_pos: Some((1, 3)),
        ..snap(1, "vim", 3, 7)
    };
    let mut no_session = full.clone();
    no_session.session.clear();
    let mut no_layout = full.clone();
    no_layout.pane_pos = None;
    let mut in_mode = full.clone();
    in_mode.mode = Some("설정".into());
    let empty = UiSnapshot::default();
    let rows: [(&str, &UiSnapshot, &str, &str); 5] = [
        ("전부", &full, "세션 main · 탭 2/3: vim · 패널 1/3", "Session main · Tab 2 of 3: vim · Pane 1 of 3"),
        ("세션 모름", &no_session, "탭 2/3: vim · 패널 1/3", "Tab 2 of 3: vim · Pane 1 of 3"),
        ("배치 전", &no_layout, "세션 main · 탭 2/3: vim", "Session main · Tab 2 of 3: vim"),
        ("판 열림", &in_mode, "세션 main · 탭 2/3: vim · 패널 1/3 · 설정 열림", "Session main · Tab 2 of 3: vim · Pane 1 of 3 · 설정 opened"),
        ("연결 전", &empty, "pytmux", "pytmux"),
    ];
    for (what, s, ko, en) in rows {
        with_locale("ko", || assert_eq!(focus_label(s), ko, "{what}"));
        with_locale("en", || assert_eq!(focus_label(s), en, "{what}"));
    }
}

/// 라벨은 방송과 **같은 탭 문구**를 쓴다 — 귀에 들리는 이름이 둘이면 안 된다.
#[test]
fn focus_label_shares_the_tab_phrase_with_announcements() {
    let prev = snap(0, "a", 3, 1);
    let now = snap(1, "vim", 3, 7);
    with_locale("ko", || {
        let spoken = announcements(Some(&prev), &now);
        assert_eq!(spoken.len(), 1);
        assert!(focus_label(&now).contains(&spoken[0]), "{:?} vs {}", spoken, focus_label(&now));
    });
}
