//! 한/영 배지와 교정. 정본 `pytmuxlib/ime`.
//!
//! 판정은 클라가 하고(낱말 버퍼) 실행은 서버가 한다 — 화면 모델·대체 화면·다른 클라의 입력은 서버만
//! 안다. 이 모듈은 상태를 갖지 않는다. 에코를 기다리는 일과 그동안 그 클라의 뒤 메시지를 줄 세우는
//! 일은 `core::featwire` 가 한다.
//!
//! 부르는 순서(명령 `ime-fix`):
//!
//! 1. [`fix::Request::parse`]`(&Map) -> Option<Request>` — 없으면 까닭은 `"bad"`.
//! 2. [`fix::judge`]`(&Request, &Facts, &vt::screen::Screen) -> Result<(), &'static str>` — `"echo"` 만
//!    기다렸다 다시 묻는다. 패널을 못 찾은 갈래(`popup`·`pane`·`content`·`dead`·`sync`)는 트리를 아는
//!    코어가 먼저 가른다.
//! 3. 통과면 [`fix::Request::bytes`], 아니면 [`fix::fallback`]`(&Map) -> &str` 를 패널에 쓴다.
//! 4. [`fix::reply`]`(&Map, Result<(), &str>) -> Value` 를 요청한 클라에게 한 번 보낸다.
//!
//! [`fix`](fix()) 는 1~3 을 한 번에 하는 편의 함수다(기다림 없음).

pub mod cells;
pub mod fix;

pub use fix::fix;
