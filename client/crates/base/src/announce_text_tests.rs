use super::*;
use crate::i18n::with_locale;

fn rows(v: &[&str]) -> Vec<String> {
    v.iter().map(|s| s.to_string()).collect()
}

/// 기본 박자(250ms 디바운스 · 1500ms 최대 대기 · 5줄 · 300자).
fn reader() -> PaneTextReader {
    PaneTextReader::new(TextLimits::default())
}

// ── 첫 회·패널 전환은 무음 ──

#[test]
fn first_snapshot_is_silent() {
    let mut r = reader();
    r.observe(1, &rows(&["$ ls", "a b c", "$"]), 0);
    assert_eq!(r.poll(10_000), None, "이미 있던 화면을 새 일처럼 읽었다");
    assert_eq!(r.next_deadline(), None);
}

#[test]
fn switching_pane_is_silent_and_rebases() {
    let mut r = reader();
    r.observe(1, &rows(&["$"]), 0);
    // 다른 패널로 — 그 패널의 기존 글은 읽지 않는다(패널 이동은 S1 이 말했다).
    r.observe(2, &rows(&["other", "stuff", "%"]), 100);
    assert_eq!(r.poll(10_000), None);
    // 그 패널에서 새로 생긴 것만 읽는다.
    r.observe(2, &rows(&["other", "stuff", "% make", "done"]), 20_000);
    assert_eq!(r.poll(20_300).as_deref(), Some("make\ndone"));
}

#[test]
fn reset_makes_the_next_snapshot_silent() {
    let mut r = reader();
    r.observe(1, &rows(&["$"]), 0);
    r.observe(1, &rows(&["$ x"]), 10);
    r.reset();
    // 재접속 뒤 전체 재동기 — 통째로 새 화면이 와도 무음.
    r.observe(1, &rows(&["x", "y", "z"]), 20);
    assert_eq!(r.poll(10_000), None, "재동기 화면을 읽었거나 리셋 전 것이 남았다");
}

// ── 증분 ──

#[test]
fn reads_only_newly_appeared_lines_after_scroll() {
    let mut r = reader();
    r.observe(1, &rows(&["a", "b", "c", "$"]), 0);
    // 두 줄 스크롤: 화면 머리 `a`,`b` 가 밀려 나가고 `d`,`$` 가 들어왔다.
    r.observe(1, &rows(&["c", "$ echo d", "d", "$"]), 100);
    assert_eq!(r.poll(400).as_deref(), Some("echo d\nd\n$"));
}

#[test]
fn growing_cursor_line_reads_only_the_tail() {
    let mut r = reader();
    r.observe(1, &rows(&["hello", "$ "]), 0);
    r.observe(1, &rows(&["hello", "$ ls"]), 100);
    assert_eq!(r.poll(400).as_deref(), Some("ls"), "프롬프트까지 다시 읽었다");
}

#[test]
fn in_place_update_reads_only_the_changed_row() {
    // 전체 화면 앱 — 가운데 줄만 바뀌었다. 스크롤로 읽으면 화면 전체가 새것이 된다.
    let mut r = reader();
    r.observe(1, &rows(&["top", "cpu 10%", "bottom"]), 0);
    r.observe(1, &rows(&["top", "cpu 93%", "bottom"]), 100);
    assert_eq!(r.poll(400).as_deref(), Some("cpu 93%"));
}

#[test]
fn trailing_blank_padding_is_not_a_change() {
    let mut r = reader();
    r.observe(1, &rows(&["$", "", ""]), 0);
    r.observe(1, &rows(&["$   ", "", "", ""]), 100);
    assert_eq!(r.poll(10_000), None);
    assert_eq!(r.next_deadline(), None);
}

#[test]
fn already_read_lines_are_not_read_again() {
    let mut r = reader();
    r.observe(1, &rows(&["$"]), 0);
    r.observe(1, &rows(&["$ a", "1"]), 100);
    assert_eq!(r.poll(400).as_deref(), Some("a\n1"));
    r.observe(1, &rows(&["$ a", "1", "$ b"]), 500);
    assert_eq!(r.poll(800).as_deref(), Some("$ b"), "읽은 줄을 또 읽었다");
    assert_eq!(r.poll(5_000), None);
}

#[test]
fn new_lines_prefers_the_cheaper_reading() {
    let o = rows(&["a", "b"]);
    assert_eq!(new_lines(&o, &rows(&["a", "b", "c"])), ["c"]);
    assert_eq!(new_lines(&o, &rows(&["b", "c"])), ["c"]);
    assert_eq!(new_lines(&o, &rows(&["x", "y"])), ["x", "y"]);
    assert_eq!(new_lines(&[], &rows(&["", "x"])), ["x"]);
    assert!(new_lines(&o, &o).is_empty());
}

// ── 디바운스 ──

#[test]
fn debounce_waits_for_quiet_and_coalesces_echo() {
    let mut r = reader();
    r.observe(1, &rows(&["$"]), 0);
    // 글자 단위 에코가 100ms 간격으로 온다.
    r.observe(1, &rows(&["$ l"]), 1_000);
    assert_eq!(r.poll(1_100), None, "디바운스 창 안에서 읽었다");
    r.observe(1, &rows(&["$ ls"]), 1_100);
    assert_eq!(r.poll(1_200), None, "디바운스 창 안에서 읽었다");
    assert_eq!(r.next_deadline(), Some(1_350));
    assert_eq!(r.poll(1_349), None);
    assert_eq!(r.poll(1_350).as_deref(), Some("ls"), "에코가 한 번으로 안 뭉쳤다");
}

#[test]
fn a_continuous_stream_is_still_read_at_max_wait() {
    let mut r = reader();
    r.observe(1, &rows(&["0"]), 0);
    let mut spoken = Vec::new();
    // 100ms 마다 한 줄 — 250ms 의 고요가 영영 안 온다.
    for i in 1..=20u64 {
        let now = i * 100;
        let screen: Vec<String> = (0..=i).map(|k| k.to_string()).collect();
        r.observe(1, &screen, now);
        if let Some(s) = r.poll(now) {
            spoken.push((now, s));
        }
    }
    assert_eq!(spoken.len(), 1, "쉬지 않는 출력이 최대 대기마다 읽히지 않았다: {spoken:?}");
    assert_eq!(spoken[0].0, 1_600, "첫 변화(100) + 1500ms 에 읽어야 한다");
}

// ── 상한·요약 ──

#[test]
fn too_many_lines_become_one_summary_sentence() {
    let mut r = reader();
    r.observe(1, &rows(&["$"]), 0);
    let mut screen = vec!["$ seq 8".to_string()];
    screen.extend((1..=8).map(|k| k.to_string()));
    screen.push("$".into());
    r.observe(1, &screen, 100);
    with_locale("ko", || {
        let mut r = r.clone();
        assert_eq!(r.poll(400).as_deref(), Some("출력 10줄 — 마지막 줄: $"));
    });
    with_locale("en", || {
        assert_eq!(r.poll(400).as_deref(), Some("10 lines of output — last line: $"));
    });
}

#[test]
fn up_to_the_line_cap_is_read_verbatim() {
    let l = TextLimits::default();
    let five = rows(&["1", "2", "3", "4", "5"]);
    assert_eq!(compose(&five, &l).as_deref(), Some("1\n2\n3\n4\n5"));
    assert_eq!(compose(&[], &l), None);
}

#[test]
fn too_many_chars_are_clipped() {
    let l = TextLimits {
        max_chars: 10,
        ..TextLimits::default()
    };
    assert_eq!(
        compose(&rows(&["가나다라마바사아자차카타"]), &l).as_deref(),
        Some("가나다라마바사아자차…"),
        "글자 상한이 안 걸렸다(스칼라 단위로 세야 한다)"
    );
    // 요약의 마지막 줄도 같은 상한을 받는다.
    let l = TextLimits {
        max_chars: 3,
        max_lines: 1,
        ..TextLimits::default()
    };
    with_locale("ko", || {
        assert_eq!(
            compose(&rows(&["x", "abcdef"]), &l).as_deref(),
            Some("출력 2줄 — 마지막 줄: abc…")
        );
    });
}

#[test]
fn summary_does_not_reexpand_braces_in_pane_text() {
    let l = TextLimits {
        max_lines: 1,
        ..TextLimits::default()
    };
    with_locale("ko", || {
        assert_eq!(
            compose(&rows(&["a", "echo {n} {last}"]), &l).as_deref(),
            Some("출력 2줄 — 마지막 줄: echo {n} {last}")
        );
    });
}

// ── 일시중지 ──

#[test]
fn pause_silences_and_resume_does_not_read_the_backlog() {
    let mut r = reader();
    r.observe(1, &rows(&["$"]), 0);
    with_locale("ko", || {
        assert_eq!(r.set_paused(true).as_deref(), Some("패널 낭독 일시중지"));
    });
    assert_eq!(r.set_paused(true), None, "같은 상태로 또 알렸다");
    assert!(r.is_paused());
    r.observe(1, &rows(&["$ yes", "y", "y", "y"]), 100);
    assert_eq!(r.next_deadline(), None);
    assert_eq!(r.poll(10_000), None, "멈춘 동안 읽었다");
    with_locale("en", || {
        assert_eq!(r.set_paused(false).as_deref(), Some("Pane reading resumed"));
    });
    assert_eq!(r.poll(20_000), None, "재개 때 밀린 것을 읽었다");
    // 재개 뒤의 새 글은 읽는다.
    r.observe(1, &rows(&["$ yes", "y", "y", "y", "done"]), 30_000);
    assert_eq!(r.poll(30_300).as_deref(), Some("done"));
}

#[test]
fn pausing_drops_what_was_pending() {
    let mut r = reader();
    r.observe(1, &rows(&["$"]), 0);
    r.observe(1, &rows(&["$ x"]), 100);
    r.set_paused(true);
    r.set_paused(false);
    assert_eq!(r.poll(10_000), None);
}
