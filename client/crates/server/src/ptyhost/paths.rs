//! pty-host 의 상태 파일 자리 — 정본 `ptyhostmgr` 의 `host_*file`. 이름을 바꾸면 파이썬 서버·CLI 가
//! 이 호스트를 못 찾는다.

use std::path::{Path, PathBuf};

use super::host::Listen;
use crate::ipc::EndpointPaths;
use crate::ipc::endpoint::append;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HostPaths {
    base: PathBuf,
}

impl HostPaths {
    pub fn new(endpoint: &EndpointPaths) -> Self {
        Self::at(&endpoint.base)
    }

    /// `base` = 정본 `ipc.state_base(sock_path)`.
    pub fn at(base: &Path) -> Self {
        Self {
            base: append(base, ".ptyhost"),
        }
    }

    pub fn port(&self) -> PathBuf {
        append(&self.base, ".port")
    }
    pub fn pid(&self) -> PathBuf {
        append(&self.base, ".pid")
    }
    pub fn token(&self) -> PathBuf {
        append(&self.base, ".token")
    }
    pub fn sock(&self) -> PathBuf {
        append(&self.base, ".sock")
    }
    /// 두 서버가 호스트를 함께 띄우지 못하게 하는 락.
    pub fn spawnlock(&self) -> PathBuf {
        append(&self.base, ".spawnlock")
    }
    /// 호스트의 stderr. 뜨다 죽으면 까닭이 여기 남는다.
    pub fn stderr(&self) -> PathBuf {
        append(&self.base, ".stderr")
    }

    /// 호스트가 들을 자리. Windows 는 빈 포트를 잡아 포트파일로 알린다.
    pub fn listen(&self) -> Listen {
        if cfg!(windows) {
            Listen::Tcp {
                host: "127.0.0.1".into(),
                port: 0,
            }
        } else {
            Listen::Unix(self.sock())
        }
    }
}
