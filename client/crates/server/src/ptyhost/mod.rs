//! pty-host — 서버가 내려가 있는 동안에도 셸을 쥐는 프로세스와, 서버가 거기 붙는 길.
//!
//! 정본은 `ptyhost.py`(호스트) · `ptyhostproto.py`(프레임) · `ptyhostclient.py`(서버 쪽 손잡이) ·
//! `ptyhostmgr.py`(찾기·띄우기·내리기)다. 프레임·메시지·상태 파일이 정본과 같아 파이썬 서버와 Rust
//! 호스트, 또는 그 반대가 섞여 돌 수 있다.
//!
//! - [`proto`] 프레임과 메시지
//! - [`paths`] 상태 파일 자리
//! - [`host`] 호스트 프로세스의 본체. `pytmux-server --socket <EP> ptyhost` 가 [`run`] 을 부른다.
//! - [`manager`] 호스트를 찾거나 띄워 붙기, 동기 종료
//! - [`client`] 붙은 뒤의 손잡이([`HostLink`]·[`HostPane`])와 재연결
//! - [`pane`] 패널이 PTY 를 제 프로세스에 두든 호스트에 두든 같게 쓰는 [`PaneIo`]

pub mod client;
pub mod host;
mod link;
pub mod manager;
pub mod pane;
pub mod paths;
mod peer;
pub mod proto;

use std::process::ExitCode;

pub use client::{HostEvents, HostLink, HostPane, ReconnectPolicy};
pub use host::{Host, HostConfig};
pub use pane::PaneIo;
pub use paths::HostPaths;

use crate::ipc::{EndpointPaths, EndpointSpec, StateEnv};

/// 호스트 프로세스의 본체. `socket` 은 **서버**의 엔드포인트(없으면 OS 기본)이고, 상태 파일 자리만
/// 거기서 나온다. 내려가라고 할 때까지 돌아오지 않는다.
pub fn run(socket: Option<&str>) -> ExitCode {
    let started = resolve(socket).and_then(|paths| {
        Host::start(HostConfig::new(&paths)).map_err(|e| format!("pty-host 를 못 띄웠다: {e}"))
    });
    match started {
        Ok(host) => {
            host.wait();
            ExitCode::SUCCESS
        }
        Err(e) => {
            // 서버가 stderr 파일의 끝을 실패 사유에 싣는다.
            eprintln!("pytmux ptyhost: {e}");
            ExitCode::FAILURE
        }
    }
}

fn resolve(socket: Option<&str>) -> Result<HostPaths, String> {
    let env = StateEnv::from_process_env();
    let spec = match socket {
        Some(s) => s.to_owned(),
        None => env.default_endpoint()?,
    };
    let endpoint = EndpointPaths::new(EndpointSpec::parse(&spec)?, &env)?;
    // 토큰이 놓일 디렉터리다. 소켓 경로를 따로 준 경우에는 그 자리의 권한이 부른 쪽 책임이다.
    if endpoint.base.parent() == endpoint.state_dir.as_deref() {
        env.prepare_state_dir().map_err(|e| e.to_string())?;
    }
    Ok(HostPaths::new(&endpoint))
}
