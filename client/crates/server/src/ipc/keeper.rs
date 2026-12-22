//! 게시 파일 지킴이 — 정본 `_keep_endpoint_files`·`_heal_endpoint_soon`(pytmux-543).
//!
//! 토큰과 pid 파일은 `/tmp` 의 보통 파일이라 OS 정리 작업이 며칠 뒤 지운다. 지워지면 서버는 살아
//! 있는데 아무도 인증하지 못한다. 그래서 30분마다, 그리고 인증 실패가 있을 때 시각을 새로 고치고,
//! 없거나 다르면 메모리의 값으로 다시 쓴다.
//!
//! ⛔ 엔드포인트를 뺏긴 서버는 **아무것도 안 쓴다** — 새 주인의 토큰을 덮으면 그쪽 클라가 전부 끊긴다.

use std::path::PathBuf;
use std::sync::mpsc::{RecvTimeoutError, Sender, channel};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use super::boot::ServerCore;
use super::endpoint::EndpointPaths;
use super::lock;
use super::publish::{self, Ownership};

pub const INTERVAL: Duration = Duration::from_secs(30 * 60);
/// 인증 실패가 부르는 점검의 최소 간격 — 재시도가 몰려도 겹쳐 돌지 않는다.
pub const HEAL_MIN_GAP: Duration = Duration::from_secs(1);
/// 토큰이 달라 보일 때 다시 보기 전의 틈. 새 주인은 토큰을 먼저 쓰고 엔드포인트를 가져가므로, 그
/// 사이에 본 «다름» 은 내 일이 아니다.
const RECHECK: Duration = Duration::from_millis(300);

/// 점검 한 번의 결과.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Kept {
    /// 인증을 안 쓰는 서버다.
    NoToken,
    /// 엔드포인트를 뺏겼다. 아무것도 안 썼다.
    NotMine,
    /// 시각만 새로 고쳤다.
    Kept,
    /// 이것들을 다시 썼다.
    Republished(Vec<&'static str>),
}

struct Inner {
    paths: EndpointPaths,
    own: Ownership,
    dir_private: bool,
    core: Arc<dyn ServerCore>,
}

/// 지킴이 스레드의 손잡이. [`Keeper::stop`] 하거나 사라지면 스레드가 끝난다.
pub(crate) struct Keeper {
    inner: Arc<Inner>,
    /// 마지막 자가 점검 시각과 깨우는 줄. 줄을 놓으면 스레드가 끝난다.
    wake: Mutex<(Option<Instant>, Option<Sender<&'static str>>)>,
}

impl Keeper {
    pub fn start(
        paths: EndpointPaths,
        own: Ownership,
        dir_private: bool,
        core: Arc<dyn ServerCore>,
        interval: Duration,
    ) -> std::io::Result<Self> {
        let inner = Arc::new(Inner {
            paths,
            own,
            dir_private,
            core,
        });
        let (tx, rx) = channel::<&'static str>();
        let worker = inner.clone();
        std::thread::Builder::new()
            .name("ipc-keeper".into())
            .spawn(move || {
                loop {
                    match rx.recv_timeout(interval) {
                        Ok(why) => worker.keep(why),
                        Err(RecvTimeoutError::Timeout) => worker.keep("periodic"),
                        Err(RecvTimeoutError::Disconnected) => return,
                    };
                }
            })?;
        Ok(Self {
            inner,
            wake: Mutex::new((None, Some(tx))),
        })
    }

    /// 지금 한 번 점검한다(부른 스레드에서).
    pub fn keep(&self, why: &str) -> Kept {
        self.inner.keep(why)
    }

    /// 곧 점검하라고 부탁만 한다.
    pub fn heal_soon(&self, why: &'static str) {
        let mut wake = lock(&self.wake);
        if wake.0.is_some_and(|t| t.elapsed() < HEAL_MIN_GAP) {
            return;
        }
        wake.0 = Some(Instant::now());
        if let Some(tx) = &wake.1 {
            let _ = tx.send(why);
        }
    }

    pub fn stop(&self) {
        lock(&self.wake).1 = None;
    }
}

impl Inner {
    fn mine(&self) -> bool {
        publish::endpoint_still_mine(&self.paths, &self.own)
    }

    fn keep(&self, why: &str) -> Kept {
        let Some(token) = &self.own.token else {
            return Kept::NoToken;
        };
        if !self.mine() {
            return Kept::NotMine;
        }
        let mut fixed = Vec::new();
        let differs = || publish::read_token(&self.paths).as_ref() != Some(token);
        if differs() {
            std::thread::sleep(RECHECK);
            if !self.mine() {
                return Kept::NotMine;
            }
            if differs() {
                match publish::write_token(&self.paths, token, self.dir_private) {
                    Ok(()) => fixed.push("token"),
                    Err(e) => self.core.log("endpoint_keeper_token", &e.to_string()),
                }
            }
        }
        if publish::read_server_pid(&self.paths) != Some(std::process::id()) {
            match publish::write_pid(&self.paths) {
                Ok(()) => fixed.push("pid"),
                Err(e) => self.core.log("publish_server_pid", &e.to_string()),
            }
        }
        match self.core.keep_sshwrap_token() {
            Ok(true) => fixed.push("sshwrap.tok"),
            Ok(false) => {}
            Err(e) => self.core.log("endpoint_keeper_sshwrap", &e.to_string()),
        }
        for path in self.touch_paths() {
            publish::touch(&path);
        }
        if fixed.is_empty() {
            return Kept::Kept;
        }
        self.core.log(
            "endpoint_keeper",
            &format!(
                "{why}: 사라졌거나 달라진 게시 파일을 다시 썼다 — {}",
                fixed.join(", ")
            ),
        );
        Kept::Republished(fixed)
    }

    /// 시각을 새로 고칠 파일들 — 토큰·pid·소켓(TCP 면 포트파일)·ssh 래퍼.
    fn touch_paths(&self) -> Vec<PathBuf> {
        let p = &self.paths;
        let door = if p.spec.is_tcp() {
            p.portfile()
        } else {
            p.base.clone()
        };
        let mut out = vec![p.token(), p.server_pid(), door];
        if let Some(dir) = &p.state_dir {
            out.push(dir.join("sshwrap.tok"));
            if let Ok(entries) = std::fs::read_dir(dir.join("sshwrap")) {
                out.extend(entries.flatten().map(|e| e.path()));
            }
        }
        out
    }
}
