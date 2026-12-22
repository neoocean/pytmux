//! 진단과 계측. 정본 `serverdiag.py`·`serverperf.py`·`serveralert.py` 와 `serverio._log_error`·
//! `serverpersist._write_restore_manifest`.
//!
//! # 쓰는 차례
//!
//! 1. 엔드포인트 자리가 정해지면 [`ErrorLog::at`] 을 만들고 곧바로 [`install_panic_hook`] 을 부른다
//!    (프로세스에서 한 번, `main` 에서). 그 뒤 어느 스레드가 패닉해도 `<base>.error.log` 에 남는다.
//! 2. [`Perf`] 하나를 `Arc` 로 나눠 준다. 모든 갱신은 원자 연산이라 락이 없다.
//! 3. `debug_stats` 요청에는 [`collect_stats`] 로 답한다. 트리·클라 수는 소유한 쪽이 [`ServerView`] 로
//!    넘긴다.
//! 4. 패널마다 [`AlertQueue`] 를 두고, flush 가 [`collect_alerts`] 로 걷는다.
//!
//! # 여기 없는 것
//!
//! `rtthist`·`mouse.log`·`netdbg`·`tabdbg` 는 **클라**의 파일이고 `token-debug` 는 은퇴했다
//! (pytmux-885). 서버 쪽 디버그 켬/끔 스위치는 정본에 하나도 없다.

pub mod alert;
pub mod errlog;
pub mod perf;
pub mod restartdbg;
pub mod stats;

pub use alert::{
    Alert, AlertKind, AlertQueue, AlertSource, AlertTab, collect_alerts, parse_osc_alert,
};
pub use errlog::{ErrorLog, install_panic_hook};
pub use perf::{Perf, Phase};
pub use restartdbg::{PaneSnapshot, RestorePhase, write_restore_manifest};
pub use stats::{ServerView, collect_stats, debug_stats_msg};

/// 정본 `round(x, digits)`. Rust 의 자릿수 서식은 정확한 십진 전개를 쓰고 동점이면 짝수로 간다.
fn py_round(x: f64, digits: usize) -> f64 {
    format!("{x:.digits$}").parse().unwrap_or(x)
}
