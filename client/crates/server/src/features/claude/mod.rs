//! Claude 패널 판독과 자동화. 정본 pytmuxlib/claude.
//!
//! 여기 있는 것은 화면 글·기록·시각을 받아 값을 돌려주는 규칙과 상태 기계다. 언제 부르고 무엇을
//! 보낼지는 `core::claude` 가 정한다.

pub mod exactedit;
pub mod exitbang;
pub mod footerzones;
pub mod fullscreen;
pub mod input_box;
pub mod issuehook;
pub mod keys;
pub mod marks;
pub mod namesync;
pub mod panestate;
pub mod promptblocks;
pub mod promptedit;
pub mod prompthistory;
pub mod promptsel;
pub mod promptvim;
pub mod pytext;
pub mod resume;
pub mod rx;
pub mod scan;
pub mod screenspec;
pub mod sessionrestore;
pub mod state;
pub mod statusbadges;
pub mod transcript;
pub mod turns;
pub mod turnspanel;
pub mod usage;
pub mod usageapi;
pub mod usagefetch;

// 클라와 같은 규칙이라 한 벌을 쓴다.
pub use proto::claude_edit as edit_keys;
pub use proto::prompt_replace;