//! 처리량 재기 — 평소에는 건너뛴다.
//!
//!     python3 scripts/gen_vt_fixture.py --workloads <폴더>
//!     VT_BENCH_DIR=<폴더> cargo test --release -p vt --test pane_bench -- --ignored --nocapture

use std::time::{Duration, Instant};

use vt::pane::{Pane, PaneOptions};
use vt::wire::{FrameMeta, SentRows};

const COLS: usize = 200;
const ROWS: usize = 50;
/// 프레임 하나 사이에 들어오는 양.
const FRAME_BYTES: usize = 16 << 10;

fn feed_only(data: &[u8]) -> Duration {
    let mut p = Pane::new(COLS, ROWS, PaneOptions::default());
    let t = Instant::now();
    data.chunks(64 << 10).for_each(|c| {
        p.feed(c);
        p.take_events();
    });
    t.elapsed()
}

#[test]
#[ignore = "벤치 — VT_BENCH_DIR 가 있어야 돈다"]
fn throughput() {
    let dir = std::env::var("VT_BENCH_DIR").expect("VT_BENCH_DIR");
    println!("{:<18}{:>12}{:>16}{:>16}{:>16}", "부하", "feed MB/s", "render ms", "프레임 글 ms", "온 화면 ms");
    let mut files: Vec<_> = std::fs::read_dir(dir).unwrap().map(|e| e.unwrap().path()).collect();
    files.sort();
    for path in files {
        let data = std::fs::read(&path).unwrap();
        let best = (0..5).map(|_| feed_only(&data)).min().unwrap();
        let mbs = data.len() as f64 / 1e6 / best.as_secs_f64();

        let mut p = Pane::new(COLS, ROWS, PaneOptions::default());
        let mut sent = SentRows::default();
        let (mut render, mut json, mut frames, mut bytes) = (Duration::ZERO, Duration::ZERO, 0, 0);
        for c in data.chunks(FRAME_BYTES) {
            p.feed(c);
            let t = Instant::now();
            let f = p.render(true);
            render += t.elapsed();
            let t = Instant::now();
            let meta = FrameMeta { cursor: f.cursor, wrap: &f.wrap, top: f.top, ..Default::default() };
            bytes += sent.next_frame(&f.rows, &meta).len();
            json += t.elapsed();
            frames += 1;
        }
        // 행 캐시를 못 쓰는 그리기(스크롤해 올린 뷰).
        p.scroll_by(1);
        let t = Instant::now();
        (0..50).for_each(|_| drop(p.render(true)));
        let full = t.elapsed() / 50;
        let ms = |d: Duration, n: u32| d.as_secs_f64() * 1e3 / n as f64;
        println!(
            "{:<18}{mbs:>12.0}{:>16.4}{:>16.4}{:>16.4}   ({frames} 프레임 · {} KB/프레임 · 스크롤백 {} B/행)",
            path.file_stem().unwrap().to_string_lossy(),
            ms(render, frames), ms(json, frames), ms(full, 1), bytes / frames as usize / 1024,
            p.main_screen().history().map_or(0, |h| h.nbytes() / h.len().max(1)),
        );
    }
}
