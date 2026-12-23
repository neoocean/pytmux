//! pytmux 서버(Rust). 파이썬 서버(`pytmuxlib/server*.py`)와 같은 소켓 프로토콜을 말한다.
//!
//! 기동은 `pytmux-server --socket <엔드포인트> server [--resume <파일>]` 이다 —
//! 파이썬 `proc.server_argv` 가 `PYTMUX_SERVER_BIN` 을 보면 이 모양으로 부른다.

pub mod args;
pub mod core;
pub mod ipc;
pub mod panehelper;
pub mod tree;
pub mod cmd;
pub mod pipeline;
pub mod persist;
pub mod ptyhost;
pub mod remote;
pub mod diag;
pub mod features;
