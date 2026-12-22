//! 엔드포인트 문자열과 거기서 나오는 파일 자리 — 정본 `parse_endpoint`·`tcp_endpoint`·`state_base`·
//! `durable_state_base` 와 접미사들.
//!
//! `proto::endpoint::parse` 와 다른 점: 잘못된 이름·포트를 `default`·0 으로 접지 않고 **오류**로
//! 낸다(정본과 같다). 서버가 접으면 오타 하나가 남의 서버 토큰을 덮는 길이 된다. 상태 디렉터리도
//! 프로세스 환경이 아니라 넘겨받은 [`StateEnv`] 에서 온다.

use std::path::{Path, PathBuf};

use proto::endpoint::{DEFAULT_ENDPOINT_NAME, Endpoint};

use super::env::{StateEnv, validate_state_dir};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EndpointKind {
    Unix(PathBuf),
    Tcp {
        /// 상태 파일 이름(`tcp:NAME@…`). 안 쓰면 `default`.
        name: String,
        host: String,
        /// 0 이면 빈 포트를 잡아 포트파일에 게시한다.
        port: u16,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EndpointSpec {
    raw: String,
    kind: EndpointKind,
}

/// 이름은 그대로 파일명이 된다. 그래서 `[A-Za-z0-9][A-Za-z0-9._-]{0,63}` 만 받는다.
fn valid_name(name: &str) -> bool {
    name.len() <= 64
        && name.starts_with(|c: char| c.is_ascii_alphanumeric())
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
}

impl EndpointSpec {
    pub fn parse(spec: &str) -> Result<Self, String> {
        let Some(rest) = spec.strip_prefix("tcp:") else {
            return Ok(Self {
                raw: spec.to_owned(),
                kind: EndpointKind::Unix(PathBuf::from(spec)),
            });
        };
        let (name, addr) = match rest.split_once('@') {
            None => (DEFAULT_ENDPOINT_NAME, rest),
            Some((name, addr)) if valid_name(name) => (name, addr),
            Some((name, _)) => {
                return Err(format!("잘못된 엔드포인트 이름: {name:?} ({spec:?})"));
            }
        };
        // 호스트가 비면 통째로 포트로 읽는다 — `tcp:5000` 은 되고 `tcp::5000` 은 오류다(정본과 같다).
        let (host, port) = match addr.rsplit_once(':') {
            Some((h, p)) if !h.is_empty() => (h, p),
            _ => ("127.0.0.1", addr),
        };
        let port = port
            .trim()
            .parse()
            .map_err(|_| format!("잘못된 tcp 엔드포인트: {spec:?}"))?;
        Ok(Self {
            raw: spec.to_owned(),
            kind: EndpointKind::Tcp {
                name: name.to_owned(),
                host: host.to_owned(),
                port,
            },
        })
    }

    pub fn as_str(&self) -> &str {
        &self.raw
    }

    pub fn kind(&self) -> &EndpointKind {
        &self.kind
    }

    pub fn is_tcp(&self) -> bool {
        matches!(self.kind, EndpointKind::Tcp { .. })
    }

    /// 실제 포트를 넣은 문자열. 이름도 싣는다 — 빼면 받은 쪽이 계산한 토큰 자리가 `default` 로
    /// 돌아간다(pytmux-152). Unix 는 그대로다.
    pub fn resolved(&self, actual: u16) -> String {
        match &self.kind {
            EndpointKind::Unix(_) => self.raw.clone(),
            EndpointKind::Tcp { name, host, .. } if name == DEFAULT_ENDPOINT_NAME => {
                format!("tcp:{host}:{actual}")
            }
            EndpointKind::Tcp { name, host, .. } => format!("tcp:{name}@{host}:{actual}"),
        }
    }
}

/// 한 엔드포인트에 딸린 상태 파일들의 자리.
#[derive(Debug, Clone)]
pub struct EndpointPaths {
    pub spec: EndpointSpec,
    /// 정본 `state_base` — 모든 상태 파일의 앞부분.
    pub base: PathBuf,
    /// 상태 디렉터리(`sshwrap.tok` 이 사는 곳). 못 정하면 `None`.
    pub state_dir: Option<PathBuf>,
}

impl EndpointPaths {
    /// 자리만 계산한다(만들지 않는다).
    pub fn new(spec: EndpointSpec, env: &StateEnv) -> Result<Self, String> {
        let state_dir = env.state_dir();
        let base = match &spec.kind {
            EndpointKind::Unix(path) => path.clone(),
            EndpointKind::Tcp { name, .. } => state_dir.clone()?.join(name),
        };
        Ok(Self {
            spec,
            base,
            state_dir: state_dir.ok(),
        })
    }

    /// `<base><suffix>` — 다른 모듈의 파일(`.resume.json`·`.error.log`·`.ptyhost.pid` …)도 이것으로 짓는다.
    pub fn with_suffix(&self, suffix: &str) -> PathBuf {
        append(&self.base, suffix)
    }

    pub fn portfile(&self) -> PathBuf {
        self.with_suffix(".port")
    }
    pub fn token(&self) -> PathBuf {
        self.with_suffix(".token")
    }
    pub fn server_pid(&self) -> PathBuf {
        self.with_suffix(".server.pid")
    }
    pub fn startlock(&self) -> PathBuf {
        self.with_suffix(".server.startlock")
    }
    pub fn cold_reservation(&self) -> PathBuf {
        self.with_suffix(".server.cold")
    }

    /// 재부팅 뒤에도 남아야 하는 파일의 앞부분(정본 `durable_state_base` · pytmux-974). Unix 기본
    /// 자리면 `$XDG_STATE_HOME/pytmux` 아래로 옮기고, 그 디렉터리를 만든다. 못 만들면 [`Self::base`] 다.
    pub fn durable_base(&self, env: &StateEnv) -> PathBuf {
        let Some(moved) = self.durable_base_path(env) else {
            return self.base.clone();
        };
        let ok = moved.parent().is_some_and(|dir| {
            create_private_dir(dir).is_ok() && validate_state_dir(dir).is_ok()
        });
        if ok { moved } else { self.base.clone() }
    }

    /// 옮길 자리(계산만). 옮기지 않으면 `None`.
    pub fn durable_base_path(&self, env: &StateEnv) -> Option<PathBuf> {
        if env.windows || env.pytmux_home.is_some() {
            return None;
        }
        let parent = self.base.parent()?;
        if !env.volatile_dirs().iter().any(|d| d == parent) {
            return None;
        }
        Some(env.durable_dir()?.join(self.base.file_name()?))
    }

    /// 같은 자리를 가리키는 `proto` 의 엔드포인트(연결용). 프로세스 환경을 안 읽는다.
    pub fn connect_target(&self) -> Endpoint {
        match &self.spec.kind {
            EndpointKind::Unix(path) => Endpoint::Unix {
                path: path.clone(),
                token: self.token(),
            },
            EndpointKind::Tcp { host, port, .. } => Endpoint::Tcp {
                host: host.clone(),
                port: *port,
                portfile: self.portfile(),
                token: self.token(),
            },
        }
    }
}

pub(crate) fn append(path: &Path, suffix: &str) -> PathBuf {
    let mut s = path.as_os_str().to_owned();
    s.push(suffix);
    PathBuf::from(s)
}

fn create_private_dir(dir: &Path) -> std::io::Result<()> {
    let mut b = std::fs::DirBuilder::new();
    b.recursive(true);
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(&mut b, 0o700);
    b.create(dir)
}
