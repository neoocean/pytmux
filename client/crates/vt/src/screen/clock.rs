//! 단조 시계. 정본은 `time.monotonic()` 을 바로 부른다 — 여기서는 시험이 시각을 쥘 수 있게
//! 값으로 넘긴다(폭 축소 뒤 0.4초 줄바꿈 가드 · 동기화 출력의 보류 시한이 시각에 기댄다).

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Instant;

#[derive(Clone)]
pub struct Clock(Source);

#[derive(Clone)]
enum Source {
    Real(Instant),
    Manual(Arc<AtomicU64>),
}

/// 손으로 돌리는 시계의 손잡이.
#[derive(Clone)]
pub struct ManualClock(Arc<AtomicU64>);

impl ManualClock {
    pub fn set(&self, secs: f64) {
        self.0.store(secs.to_bits(), Ordering::Relaxed);
    }

    pub fn advance(&self, secs: f64) {
        self.set(f64::from_bits(self.0.load(Ordering::Relaxed)) + secs);
    }
}

impl Default for Clock {
    fn default() -> Self {
        Clock(Source::Real(Instant::now()))
    }
}

impl Clock {
    /// 1.0 초에서 시작하는 손 시계.
    pub fn manual() -> (Clock, ManualClock) {
        let cell = Arc::new(AtomicU64::new(1.0f64.to_bits()));
        (Clock(Source::Manual(cell.clone())), ManualClock(cell))
    }

    /// 이 시계의 원점부터 지난 초.
    pub fn now(&self) -> f64 {
        match &self.0 {
            Source::Real(base) => base.elapsed().as_secs_f64(),
            Source::Manual(cell) => f64::from_bits(cell.load(Ordering::Relaxed)),
        }
    }
}
