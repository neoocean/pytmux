//! Claude 패널 판독과 자동화. 정본 pytmuxlib/claude.
//!
//! 지금 있는 것은 **순수 규칙**뿐이다 — 화면 글과 기록을 받아 값으로 돌려준다. 언제 부르고
//! 무엇을 보낼지(스캔 상태 기계 · 프롬프트 편집 · 세션 복원)는 아직 없다.

pub mod footerzones;
pub mod input_box;
pub mod marks;
pub mod panestate;
pub mod promptblocks;
pub mod pytext;
pub mod rx;
pub mod screenspec;
pub mod state;
pub mod statusbadges;
pub mod transcript;
pub mod turns;
pub mod usage;
pub mod usageapi;

// 클라와 같은 규칙이라 한 벌을 쓴다.
pub use proto::claude_edit as edit_keys;
pub use proto::prompt_replace;