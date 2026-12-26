//! 명령 표. 정본 `servercmd._CMD_TABLE`·`server.handle_control` 과 옵션(`<state_base>.opts.json`).
//!
//! 명령은 상태([`Ctx`])를 바꾸고 바깥일은 [`Host`] 로 내보낸다. 소켓·PTY·화면을 직접 만지지 않는다.
//!
//! - `table` — 와이어 action 의 이름·응답 방식·읽는 칸
//! - `options` — 서버 옵션의 값·고치는 규칙·저장 형식
//! - `names` — 기능 명령 이름 → action 과 인자
//! - `dispatch` — action 하나를 실행한다
//! - `control` — `pytmux cmd …` 한 줄을 실행한다
//! - `claude`·`search` — 코어가 직접 하는 명령의 이름과 인자
//! - `args` — 와이어 값을 파이썬처럼 읽는 함수들
//!
//! 정본 서버는 사용자 설정 파일(`~/.config/pytmux/config`)을 읽지 않는다. 서버가 읽는 설정은
//! `opts.json` 하나다.

pub mod args;
pub mod claude;
pub mod control;
pub mod dispatch;
pub mod host;
pub mod names;
pub mod options;
pub mod search;
pub mod table;

pub use claude::CORE_ACTIONS;
pub use control::handle_control;
pub use dispatch::{CLOSE_ASK_ID, Ctx, Locale, UNIMPLEMENTED, dispatch};
pub use host::{
    ClientId, ClientState, CloseAsk, CloseScope, Host, Outcome, Report, SpawnReq, Stop,
};
pub use options::{Loaded, Options};
