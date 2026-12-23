//! 프레임 파이프라인: 패널 읽기 스레드, 입력 빠른 길, flush 박자, 클라별 기준 화면.
//! 정본 `serverio._flush_ticks`·`serverpty`·`serverflood`.
//!
//! 패널마다 스레드 하나가 PTY 를 읽어 그 자리에서 파서에 먹이고 질의 답을 쓴다. 코어는
//! [`PaneSink`] 로 «볼 것이 생겼다» 만 듣는다. 트리와 클라 표를 아는 조립은 `core` 가 한다.

pub mod cadence;
pub mod flood;
pub mod frames;
pub mod lane;
pub mod pane;

pub use cadence::Cadence;
pub use flood::FloodMeter;
pub use frames::Baseline;
pub use lane::{Lane, Typed};
pub use pane::{PaneIo, PaneSink, Screen, SpawnSpec};

use std::sync::{Mutex, MutexGuard, PoisonError};

/// 잠근다. 다른 스레드가 쥔 채 패닉했어도 이어 간다 — 패널 하나의 사고가 서버를 못 멈춘다.
pub fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}