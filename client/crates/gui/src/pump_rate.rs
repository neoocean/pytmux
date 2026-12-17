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

pub(crate) async fn wait_for_message_or_tick<Settle: Future<Output = ()>>(
    wake: &async_channel::Receiver<()>,
    tick: impl Future<Output = ()>,
    settle: impl FnOnce() -> Settle,
) {
    futures_lite::future::or(tick, async {
        if wake.recv().await.is_ok() {
            settle().await;
        } else {
            std::future::pending::<()>().await;
        }
    })
    .await;
}

#[cfg(test)]
#[path = "pump_rate_tests.rs"]
mod tests;
