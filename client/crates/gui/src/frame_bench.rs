//! 사용법과 조건 목록은 client/scripts/frame_bench.py 머리말.
//! 시험 창과 FontDB로 레이아웃과 Scene까지 만든다. 실 글꼴 셰이핑과 GPU는 이 경로에 없다.

use crate::session_view::SessionView;
use proto::{LinkEvent, ServerLink};
use std::hint::black_box;
use std::io::Cursor;
use std::path::{Path, PathBuf};
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant};
use warpui::geometry::vector::vec2f;
use warpui::platform::WindowStyle;
use warpui::{EntityIdSet, Presenter, WindowInvalidation};

fn deliver(bytes: &[u8], tx: &Sender<LinkEvent>) {
    let mut input = Cursor::new(bytes);
    while input.position() < bytes.len() as u64 {
        let value = proto::framing::read_frame(&mut input, proto::message::MAX_FRAME).unwrap();
        tx.send(LinkEvent::Message(Box::new(serde_json::from_value(value).unwrap())))
            .unwrap();
    }
}

#[cfg(windows)]
fn thread_cycles() -> Option<u64> {
    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetCurrentThread() -> *mut std::ffi::c_void;
        fn QueryThreadCycleTime(thread: *mut std::ffi::c_void, cycles: *mut u64) -> i32;
    }
    let mut cycles = 0;
    // 현재 스레드의 의사 핸들은 닫지 않는다.
    let ok = unsafe { QueryThreadCycleTime(GetCurrentThread(), &mut cycles) };
    (ok != 0).then_some(cycles)
}

#[cfg(not(windows))]
fn thread_cycles() -> Option<u64> {
    None
}

fn sample(dir: &Path, frames: usize) -> serde_json::Value {
    let init = std::fs::read(dir.join("init")).unwrap();
    let updates = ["a", "b"].map(|name| std::fs::read(dir.join(name)).unwrap());
    let marker = std::fs::read_to_string(dir.join("marker")).unwrap();
    let endpoint = dir.join("unused.sock").to_string_lossy().into_owned();
    warpui::App::test((), |mut app| async move {
        let (link, tx, _sent) = ServerLink::detached(&endpoint);
        let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
        deliver(&init, &tx);
        view.pump_headless();
        let (window, handle) = app.add_window(WindowStyle::NotStealFocus, move |_| view);
        let root = app.root_view_id(window).unwrap();
        let mut presenter = Presenter::new(window);
        let mut sums = [Duration::ZERO; 4];
        let mut cycles = 0;
        let mut cycles_measured = true;
        for i in 0..frames + 4 {
            let measured = i >= 4;
            let start_cycles = measured.then(thread_cycles).flatten();
            let start = Instant::now();
            deliver(&updates[i % 2], &tx);
            let decoded = Instant::now();
            let (applied, rendered, painted, scene) = app.update(|ctx| {
                handle.update(ctx, |view, _| {
                    assert!(view.pump_headless(), "화면 갱신을 받지 못했다");
                });
                let applied = Instant::now();
                let mut updated = EntityIdSet::default();
                updated.insert(root);
                presenter.invalidate(WindowInvalidation { updated, ..Default::default() }, ctx);
                let rendered = Instant::now();
                let scene = presenter.build_scene(vec2f(200. * 7.6171875 + 50., 1200.), 1.5, None, ctx);
                (applied, rendered, Instant::now(), scene)
            });
            if let Some(first) = start_cycles {
                if let Some(last) = thread_cycles() {
                    cycles += last - first;
                } else {
                    cycles_measured = false;
                }
            } else if measured {
                cycles_measured = false;
            }
            if measured {
                sums[0] += decoded - start;
                sums[1] += applied - decoded;
                sums[2] += rendered - applied;
                sums[3] += painted - rendered;
            }
            if i == 1 {
                assert!(scene.painted_texts().any(|t| t.text.contains(&marker)),
                        "갱신한 화면 글자를 Scene에서 찾지 못했다: {marker}");
            }
            black_box(&scene);
        }
        let ms = |duration: Duration| duration.as_secs_f64() * 1000. / frames as f64;
        serde_json::json!({
            "decode_ms": ms(sums[0]),
            "apply_ms": ms(sums[1]),
            "render_ms": ms(sums[2]),
            "scene_ms": ms(sums[3]),
            "frame_ms": ms(sums.into_iter().sum()),
            "thread_cycles": cycles_measured.then_some(cycles as f64 / frames as f64),
        })
    })
}

#[test]
#[ignore = "release 전용 · client/scripts/frame_bench.py에서 조건을 지정한다"]
fn frame_bench() {
    assert!(!cfg!(debug_assertions), "release에서 실행한다");
    let dir = PathBuf::from(std::env::var_os("PYTMUX_FRAME_BENCH_INPUT").unwrap());
    let names = std::env::var("PYTMUX_FRAME_BENCH_CASES").unwrap();
    let frames: usize = std::env::var("PYTMUX_FRAME_BENCH_FRAMES").unwrap().parse().unwrap();
    let reps: usize = std::env::var("PYTMUX_FRAME_BENCH_REPS").unwrap().parse().unwrap();
    assert!(frames > 0 && reps > 0);
    let mut names: Vec<_> = names.split(',').collect();
    for _ in 0..reps {
        for name in &names {
            println!("FRAME_BENCH {name} {}", sample(&dir.join(name), frames));
        }
        names.reverse();
    }
}
