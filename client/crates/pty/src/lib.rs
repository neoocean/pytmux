//! pytmux 서버의 PTY 쪽 — ConPTY(Windows)·Unix PTY 와 프로세스 조회.
//!
//! 정본은 파이썬(`pytmuxlib/pty_backend.py`·`conpty.py`·`proc.py`)이다.
//!
//! 안전 규칙(정본 `_signal_group` 의 사고에서 왔다): 시그널 대상으로 pid·pgid 0 이하와
//! 내 프로세스 그룹을 받지 않는다. 프로세스 이름이나 ppid 순회로 정리하지 않는다.
//!
//! # 쓰는 법
//!
//! ```no_run
//! use std::io::Read;
//! let pty = pty::spawn(&["cmd.exe".to_string()], 80, 24, None, None).unwrap();
//! let mut reader = pty.take_reader().unwrap();
//! let keys = pty.clone(); // 싸다(Arc). 다른 스레드에서 write 한다.
//! std::thread::spawn(move || {
//!     let mut buf = [0u8; 8192];
//!     while let Ok(n) = reader.read(&mut buf) {
//!         if n == 0 { break; } // EOF — 자식이 끝났거나 닫았다
//!     }
//! });
//! keys.write(b"echo hi\r").unwrap();
//! ```
//!
//! `Pty` 의 표면은 두 OS 가 같다: `pid` · `take_reader` · `write` · `set_winsize` · `nudge` ·
//! `terminate` · `kill` · `kill_tree` · `tree_capable` · `reap` · `wait` · `close` · `begin_close` ·
//! `retire` · `forwards_queries` · `foreground_command`.
//! 마지막 손잡이가 사라지면 의사 터미널은 닫힌다(자식은 콘솔 hangup / SIGHUP 을 받는다).

pub mod cmdline;
pub mod env;
pub mod handshake;
pub mod proc;
pub mod shell;
pub mod signal;

#[cfg(windows)]
mod win;
#[cfg(windows)]
pub use win::{CloseTicket, ConptyHost, PseudoConsole, Pty, PtyReader, WarmPool};

#[cfg(unix)]
mod unix;
#[cfg(unix)]
pub use unix::{CloseTicket, Pty, PtyReader};

pub use env::{Env, PaneIdentity, panel_env};

use std::io;
use std::path::Path;

/// 셀 픽셀 크기까지 아는 클라가 있을 때의 창 전체 픽셀 `(x, y)`. ConPTY 에는 칸이 없어 버린다.
pub type Pixels = (u16, u16);

/// 셸/프로그램을 의사 터미널에 띄운다(정본 `pty_backend.spawn`).
///
/// `cwd` 가 없으면 서버의 것을, `env` 가 없으면 서버의 환경을 물려준다.
pub fn spawn(
    argv: &[String],
    cols: u16,
    rows: u16,
    cwd: Option<&Path>,
    env: Option<&Env>,
) -> io::Result<Pty> {
    Pty::spawn(argv, cols, rows, cwd, env)
}

/// 거둔 자식의 종료값. 시그널로 죽었으면 `signal` 이 서고 `code` 는 `128 + 시그널` 이다.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct ExitStatus {
    pub code: i32,
    pub signal: Option<i32>,
}

/// 닫을 때 자식을 어떻게 할지.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CloseKind {
    /// 의사 터미널만 닫는다(콘솔 hangup / 커널의 SIGHUP).
    Hangup,
    /// 셸을 끝내고 닫는다.
    Terminate,
    /// 셸과 그 자손까지 끝내고 닫는다(close-tab).
    Tree,
}

/// [`Pty::nudge`] 의 결과.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Nudge {
    /// 크기를 못 바꿨다 — 할 일이 없다.
    Failed,
    /// 이미 되돌렸다(POSIX).
    Done,
    /// 부른 쪽이 간격을 둔 뒤 `set_winsize(그 시점의 rows, cols)` 로 되돌려야 한다(Windows).
    RestoreLater,
}

/// 넛지 때 잠깐 줄 행 수. Windows 는 **늘린다** — conhost 는 줄일 때 맨 윗줄을 버려 버퍼가
/// 한 줄 밀린다(정본 `_nudge_winsize` · pytmux-553). POSIX 는 종전대로 줄인다.
pub fn nudge_rows(rows: u16, windows: bool) -> u16 {
    if windows {
        rows.saturating_add(1)
    } else {
        rows.saturating_sub(1).max(1)
    }
}
