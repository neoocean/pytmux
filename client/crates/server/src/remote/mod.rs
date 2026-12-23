//! 원격 페더레이션. 정본 `serverremote.py`·`sshwrap.py`.
//!
//! 이 서버가 다른 pytmux 서버의 **클라이언트**가 되어 그 탭을 우리 탭바에 얹는다. 원격 탭을 보는 클라는
//! 상류의 화면을 그대로 받고, 그 클라의 입력과 명령은 상류로 간다. 패널 번호는 고쳐 쓰지 않는다. 탭
//! 번호만 병합 번호와 상류의 자리 사이를 오간다.
//!
//! [`child`] 와 [`session`] 만 바깥(ssh·소켓·스레드)을 만지고 나머지는 규칙뿐이다. 둘을 트리와 클라에
//! 잇고 시간을 재는 것은 `core::remote` 다.
//!
//! - [`child`] · [`session`] — ssh 자식과 소켓 · 링크의 스레드들
//! - [`transport`] — ssh 명령줄 · `TOKEN` 줄 · hello · 재연결 간격
//! - [`federation`] · [`link`] — 붙은 상류들 · 온 프레임의 갈래 · 병합 탭바 · 저장
//! - [`relay`] — 상류의 화면을 보는 클라들에게. 코어 스레드를 거치지 않는다
//! - [`route`] — 클라 명령이 갈 곳
//! - [`search`] — 전역 검색
//! - [`nest`] · [`sshwrap`] — 패널 속 ssh 의 자동 승격
//! - [`notice`] — 알림 문구
//!
//! # 한 연결의 차례
//!
//! 1. [`LinkSpec::ssh_argv`] 로 띄우고 첫 줄을 [`transport::read_token`] 에 넘긴다.
//! 2. [`transport::Hello`] 를 보낸 뒤 [`Federation::attach`]. 돌려받은 [`Link::serial`] 을 쥔다.
//! 3. 프레임마다 [`intake`]. 상태를 바꾸는 것은 [`Federation::on_frame`], 넘길 것은 [`relay::Relay::deliver`].
//! 4. 끝나면 [`Federation::drop_link`]. [`LinkEnd::reconnects`] 면 [`Backoff`] 로 다시 붙는다.

pub mod actions;
pub mod child;
pub mod federation;
pub mod link;
pub mod nest;
pub mod notice;
pub mod relay;
pub mod route;
pub mod sanitize;
pub mod search;
pub mod session;
pub mod sshwrap;
mod text;
pub mod transport;

pub use federation::{Federation, TabDetach};
pub use link::{Delivery, Intake, Link, PushScope, PushStep, StatusChange, StatusPush, Upstream, intake};
pub use nest::{NestEvent, NestPane, NestScanner, NestTarget, nest_target};
pub use notice::RemoteError;
pub use route::{Route, Routed, route_command};
pub use transport::{Backoff, LinkEnd, LinkSpec};
