use std::{future::Future, time::Duration};

pub(crate) const PUMP: Duration = Duration::from_millis(33);
const MINIMIZED_PUMP: Duration = Duration::from_millis(250);

pub(crate) fn is_minimized(reported: Option<bool>) -> bool {
    reported == Some(true)
}

pub(crate) fn interval(minimized: bool, needs_fast_tick: bool) -> Duration {
    if minimized && !needs_fast_tick { MINIMIZED_PUMP } else { PUMP }
}

pub(crate) async fn wait_for_window_pump(
    window_wake: &async_channel::Receiver<()>,
    wait_for_pump: impl Future<Output = ()>,
) -> bool {
    futures_lite::future::or(
        async {
            if window_wake.recv().await.is_err() {
                std::future::pending::<()>().await;
            }
            true
        },
        async {
            wait_for_pump.await;
            false
        },
    )
    .await
}

/// 깨움을 받으면 곧장 끝난다 — 정착 대기는 없다(pytmux-1025 · 읽기 스레드가 묶음 끝에서만 깨운다).
pub(crate) async fn wait_for_message_or_tick(
    wake: &async_channel::Receiver<()>,
    tick: impl Future<Output = ()>,
) {
    futures_lite::future::or(tick, async {
        if wake.recv().await.is_err() {
            std::future::pending::<()>().await;
        }
    })
    .await;
}

#[cfg(test)]
#[path = "pump_rate_tests.rs"]
mod tests;
