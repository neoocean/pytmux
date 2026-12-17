use super::*;
use futures_lite::future::poll_once;
use std::{future, pin::pin};
use warpui::r#async::block_on;

#[test]
fn only_known_minimized_idle_windows_slow_down() {
    for reported in [None, Some(false), Some(true)] {
        assert_eq!(is_minimized(reported), reported == Some(true));
        assert_eq!(interval(is_minimized(reported), true), PUMP);
    }
    assert_eq!(interval(is_minimized(None), false), PUMP);
    assert_eq!(interval(is_minimized(Some(false)), false), PUMP);
    assert_eq!(interval(is_minimized(Some(true)), false), Duration::from_millis(250));
}

#[test]
fn restoration_interrupts_only_its_own_window_and_resumes_fast_ticks() {
    block_on(async {
        let (restore, own) = async_channel::bounded(1);
        let (_keep, other) = async_channel::bounded(1);
        let mut waiting = pin!(wait_for_window_pump(&own, future::pending()));
        let mut other_waiting = pin!(wait_for_window_pump(&other, future::pending()));
        assert_eq!(poll_once(waiting.as_mut()).await, None);
        restore.try_send(()).unwrap();
        assert_eq!(poll_once(waiting.as_mut()).await, Some(true));
        assert_eq!(poll_once(other_waiting.as_mut()).await, None);
        assert!(own.is_empty());
        assert_eq!(interval(is_minimized(Some(false)), false), PUMP);
    });
}

#[test]
fn reader_wake_beats_a_pending_tick_and_keeps_message_settle() {
    let (link, from_server, _) = proto::ServerLink::detached("/tmp/pump-rate.sock");
    let reader_wake = crate::wake_for(&link);
    let (_keep, restore) = async_channel::bounded(1);
    let (settled, settle) = async_channel::bounded(1);
    let (elapsed, timer) = async_channel::bounded(1);
    block_on(async {
        let mut waiting = pin!(wait_for_window_pump(
            &restore,
            wait_for_message_or_tick(
                &reader_wake,
                async { timer.recv().await.unwrap() },
                || async { settle.recv().await.unwrap() },
            )
        ));
        assert_eq!(poll_once(waiting.as_mut()).await, None);
        from_server.send(proto::link::LinkEvent::Message(Box::new(proto::ServerMessage::Bye))).unwrap();
        link.waker().wake();
        assert_eq!(poll_once(waiting.as_mut()).await, None);
        assert!(reader_wake.is_empty());
        settled.try_send(()).unwrap();
        assert_eq!(poll_once(waiting.as_mut()).await, Some(false));
        assert!(elapsed.is_empty());
        assert!(matches!(
            link.drain().as_slice(),
            [proto::link::LinkEvent::Message(frame)] if matches!(**frame, proto::ServerMessage::Bye)
        ));
    });
}

#[test]
fn each_window_connects_native_restore_and_urgent_state_to_the_live_pump() {
    let main = include_str!("main.rs");
    let pump = main.split("pub(crate) fn start_pump(").nth(1).unwrap();
    for needle in [
        "let (window_tx, window_rx) = async_channel::bounded(1);",
        "pump_rate::wait_for_window_pump(",
        "wait_for_pump(&wake_rx, interval, WAKE_SETTLE)",
        "watch_minimized(&*window, move ||",
        "window_tx.try_send(())",
        "view.pump_needs_fast_tick()",
        "if dirty || (!minimized && (window_changed || was_minimized))",
        "pump_rate::interval(minimized, needs_fast_tick)",
    ] {
        assert!(pump.contains(needle), "배선이 빠졌다: {needle}");
    }
    let event_loop = include_str!("../../warpui/src/windowing/winit/event_loop/mod.rs");
    let window = include_str!("../../warpui/src/windowing/winit/window.rs");
    let (redraw, events) = event_loop.split_once("fn handle_window_event(").unwrap();
    assert!(redraw.split_once("fn redraw_window(").unwrap().1.contains("window.check_minimized(true);"));
    assert!(events.contains("downcast_window(window.as_ref()).check_minimized(false);"));
    assert!(window.contains("(watch.wake)();"));
    assert!(main.contains("start_pump(ctx, wake_rx.clone());"));
    assert!(include_str!("multi_window.rs").contains("crate::start_pump(ctx, wake);"));
    assert!(include_str!("quick_window.rs").contains("crate::start_pump(ctx, wake_rx);"));
}
