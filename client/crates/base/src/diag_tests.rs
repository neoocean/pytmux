//! `debug-stats` 판이 **값을 실제로 낸다**를 재는 자리(pytmux-457 관문).
//!
//! ⛔ 「판이 뜬다」로 초록을 만들지 않는다 — 이 이슈가 못박은 관문은 *"판의 값이
//! 실제로 움직인다는 오라클(프레임을 두 번 돌리면 프레임 수가 는다) — 값 없는 판을
//! 초록으로 접지 않는다"* 다.

use super::{FRAME_WINDOW, KEY_STALE, KEY_WINDOW, KeyEcho, RuntimeStats};
use std::time::{Duration, Instant};

fn some() -> RuntimeStats {
    RuntimeStats {
        pid: 4242,
        frames: 7,
        frame_ms: vec![12.0, 4.0, 8.0],
        key_ms: vec![3.0, 9.0, 5.0],
        glyph_cache: Some(311),
        scene_nodes: Some(1902),
        painted_cells: Some(4800),
        queue_depth: 2,
        rtt_ms: Some(11.5),
        rss: Some(64 * 1_048_576),
        grid: (120, 40),
        tabs: 3,
        panes: 5,
        screen_depth: 1,
    }
}

#[test]
fn the_panel_says_what_it_measured() {
    let lines = some().lines();
    let all = lines.join("\n");
    for needle in ["pid 4242", "120×40", "64.0 MB", "311", "1902", "4800", "11.5 ms"] {
        assert!(all.contains(needle), "{needle:?} 가 판에 없다:\n{all}");
    }
    assert!(lines.len() > 10, "줄이 {} 뿐이다 — 표가 안 만들어졌다", lines.len());
}

#[test]
fn a_frame_that_was_drawn_twice_shows_up_as_two() {
    // 이 이슈의 관문 그 줄이다.
    let mut stats = RuntimeStats { frames: 1, ..RuntimeStats::default() };
    let before = stats.lines().join("\n");
    stats.frames += 1;
    let after = stats.lines().join("\n");
    assert_ne!(before, after, "프레임을 한 번 더 그렸는데 표가 그대로다");
    assert!(after.contains(" 2"), "늘어난 프레임 수가 표에 없다:\n{after}");
}

#[test]
fn what_we_could_not_measure_says_so_instead_of_zero() {
    // ⛔ 「못 쟀다」와 「쟀는데 0」은 다른 사실이다. 0 으로 적으면 다음 사람이
    //    「글리프 캐시가 비었다」로 읽는다.
    let blank = RuntimeStats::default();
    let all = blank.lines().join("\n");
    assert!(!all.contains("글리프 캐시 0"), "못 잰 값을 0 으로 적었다:\n{all}");
    assert!(all.contains("못 쟀습니다"), "못 잰 것을 그렇게 안 적었다:\n{all}");
    assert!(
        all.contains("프레임 시간 표본이 아직 없습니다"),
        "표본이 없는데 0ms 로 적었다:\n{all}"
    );
}

#[test]
fn the_middle_frame_is_the_median_not_the_mean() {
    // 프레임 하나가 튀어도 나머지가 멀쩡하면 그것은 「느려졌다」가 아니다 —
    // 평균은 그 둘을 섞어 버린다.
    let stats = RuntimeStats {
        frame_ms: vec![8.0, 8.0, 8.0, 8.0, 400.0],
        ..RuntimeStats::default()
    };
    let (mid, max) = stats.frame_median_max().expect("표본이 있는데 없다고 한다");
    assert_eq!(mid, 8.0, "중앙값이 평균으로 흘렀다");
    assert_eq!(max, 400.0, "튄 값이 사라졌다 — 그것도 사실이다");
}

#[test]
fn no_line_is_too_long_for_the_panel_that_never_wraps() {
    // ⛔ 이 판은 읽는 판이라 **줄을 안 접는다** — 긴 한 줄은 판 밖에서 잘리고, 잘린
    //    문장은 없느니만 못하다(실기 컷 2026-09-03 에서 꼬리말 두 줄이 실제로 잘렸다).
    //    판 폭은 그리는 쪽이 정하지만 그 값은 **80 칸 언저리**이고, 여기서 재는 것은
    //    「그 폭을 넘길 만한 줄을 짓지 않았나」다.
    const WIDTH: usize = 76;
    for line in some().lines() {
        let cells: usize = line.chars().map(|c| if c.is_ascii() { 1 } else { 2 }).sum();
        assert!(
            cells <= WIDTH,
            "판 폭({WIDTH})을 넘는 줄이 있다({cells}칸): {line:?}"
        );
    }
}

#[test]
fn the_frame_window_is_small_enough_to_stay_recent() {
    // 창이 지나치게 길면 「방금 무거워졌다」를 못 본다(이 상수의 존재 이유).
    assert!((10..=240).contains(&FRAME_WINDOW), "창 {FRAME_WINDOW} 는 값이 없다");
}

// ── 키→화면(E2 · pytmux-782) ──

fn ms(n: u64) -> Duration {
    Duration::from_millis(n)
}

#[test]
fn a_key_then_a_screen_then_a_render_is_one_sample() {
    let t0 = Instant::now();
    let mut e = KeyEcho::default();
    e.key(t0);
    assert_eq!(e.rendered(t0 + ms(5)), None, "화면이 오기 전 그림을 표본으로 셌다");
    e.screen(t0 + ms(8));
    let got = e.rendered(t0 + ms(12)).expect("키·화면·그림이 다 있었는데 표본이 없다");
    assert!((got - 12.0).abs() < 0.5, "키 시각부터 재야 한다: {got}");
    assert_eq!(e.samples().len(), 1);
    // 한 표본은 한 번만 닫힌다 — 다음 그림은 새 키 없이 표본이 아니다.
    e.screen(t0 + ms(20));
    assert_eq!(e.rendered(t0 + ms(21)), None, "키 없이 온 화면을 셌다");
}

#[test]
fn keys_typed_before_the_answer_do_not_restart_the_clock() {
    // 연타는 «첫 키 → 첫 화면» 하나다 — 뒤 키가 시계를 다시 세우면 지연이 짧게 보인다.
    let t0 = Instant::now();
    let mut e = KeyEcho::default();
    e.key(t0);
    e.key(t0 + ms(10));
    e.screen(t0 + ms(30));
    let got = e.rendered(t0 + ms(31)).expect("표본이 없다");
    assert!(got >= 30.0, "두 번째 키에서 재기 시작했다: {got}");
}

#[test]
fn a_key_that_never_echoed_goes_stale() {
    // 에코 없는 키 뒤 한참 지나 온 무관한 화면을 그 키의 지연으로 세면 표가 거짓말을 한다.
    let t0 = Instant::now();
    let mut e = KeyEcho::default();
    e.key(t0);
    e.screen(t0 + KEY_STALE + ms(1));
    assert_eq!(e.rendered(t0 + KEY_STALE + ms(2)), None, "낡은 키를 셌다");
    // 낡은 뒤의 새 키는 새 시계다.
    let t1 = t0 + KEY_STALE * 2;
    e.key(t1);
    e.screen(t1 + ms(4));
    let got = e.rendered(t1 + ms(6)).expect("새 키의 표본이 없다");
    assert!(got < 10.0, "낡은 키의 시각에서 쟀다: {got}");
}

#[test]
fn the_key_window_keeps_only_the_recent_samples() {
    let t0 = Instant::now();
    let mut e = KeyEcho::default();
    for i in 0..(KEY_WINDOW as u64 + 5) {
        let t = t0 + ms(i * 2);
        e.key(t);
        e.screen(t);
        e.rendered(t + ms(1));
    }
    assert_eq!(e.samples().len(), KEY_WINDOW);
}

#[test]
fn the_panel_shows_the_key_latency_median_and_p95() {
    let stats = RuntimeStats {
        key_ms: (1..=100).map(|v| v as f64).collect(),
        ..RuntimeStats::default()
    };
    let (mid, p95) = stats.key_median_p95().expect("표본이 있는데 없다고 한다");
    assert_eq!((mid, p95), (50.0, 95.0));
    let all = stats.lines().join("\n");
    assert!(all.contains("키→화면 중앙값 50.0 ms · p95 95.0 ms"), "판에 키 지연 줄이 없다:\n{all}");
    let blank = RuntimeStats::default().lines().join("\n");
    assert!(blank.contains("키→화면 표본이 아직 없습니다"), "표본 없는 것을 그렇게 안 적었다:\n{blank}");
}
