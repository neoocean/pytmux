//! 상태 디렉터리·게시 파일·listen·핸드셰이크·퇴거. 정본 `ipc.py`·`serverio.handle_client`·`serverpersist.py`.
//!
//! # 쓰는 차례
//!
//! 1. [`BootConfig::from_process_env`] 로 설정을 짓고 [`boot`] 를 부른다. 코어는 [`ServerCore`] 를
//!    구현해 넘긴다.
//! 2. `boot` 이 ACL → 토큰 → 게이트 → 시작 락 → 퇴거 부탁 → 토큰 쓰기 → bind → pid 게시 →
//!    (코어: host 연결 · 복원) → 게이트 열기를 이 차례로 한다.
//! 3. 핸드셰이크를 지난 연결은 [`ServerCore::handle`] 로 온다(연결마다 제 스레드). hello 면
//!    [`PendingConn::admit`] 로 읽기·쓰기 절반을 받는다 — 서버 능력 광고를 건네야만 받을 수 있어
//!    그 프레임이 언제나 첫 응답이다.
//! 4. 내려갈 때 [`Server::shutdown`] 이 내 것인 게시 파일만 지운다.
//!
//! 환경 변수는 [`StateEnv`] 와 [`BootConfig`] 가 한 번 읽고, 그 뒤로는 값으로만 넘긴다. 시험이
//! `set_var` 없이 격리 홈을 줄 수 있고, 프로세스 전역 상태가 생기지 않는다.

pub mod acl;
pub mod boot;
pub mod conn;
pub mod endpoint;
pub mod env;
pub mod evict;
pub mod handshake;
pub mod keeper;
pub mod listen;
pub mod publish;
pub mod startlock;
pub mod wire;

pub use boot::{BootConfig, BootError, Booted, Published, Secured, Server, ServerCore, boot};
pub use conn::{ClientReader, ClientWriter, PeerInfo, PendingConn, SendError};
pub use endpoint::{EndpointKind, EndpointPaths, EndpointSpec};
pub use env::StateEnv;
pub use evict::{ProcIdentity, ProcInspect};
pub use handshake::{FirstFrame, Gate, HelloInfo, Incoming, Limits};
pub use keeper::Kept;

/// 진단 기록 — `(where, detail)`. 정본 `_log_error(where, detail, exc=False)` 의 자리다.
pub type LogFn = std::sync::Arc<dyn Fn(&str, &str) + Send + Sync>;

/// 오염된 잠금도 그냥 이어 쓴다 — 한 연결 스레드의 패닉이 서버 전체를 멈추지 않게.
pub(crate) fn lock<T>(m: &std::sync::Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}
