//! 기동 순서 한 벌 — 정본 `serverio.serve` 의 앞부분.
//!
//! ACL → 토큰 → 게이트 → 시작 락 → 퇴거 부탁 → 토큰 쓰기 → bind → pid 게시 → (락 풀기) → 앞 주인
//! 지켜보기 → 코어: host 연결 → host 게이트 → 코어: 복원 → resume 게이트.
//!
//! 차례의 까닭:
//! - 토큰은 listen **전에** 쓴다. 뒤에 쓰면 막 붙는 클라가 옛 토큰을 읽는다.
//! - 퇴거 부탁은 bind **앞**이다. 뒤에 하면 나에게 온다.
//! - pid 는 bind **뒤**다. 앞에 쓰면 bind 에 실패한 프로세스가 주인으로 남는다.

use std::io;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize};
use std::time::Duration;

use serde_json::{Map, Value};

use super::conn::PeerInfo;
use super::endpoint::{EndpointPaths, EndpointSpec};
use super::env::StateEnv;
use super::evict::{self, Asked, ProcInspect};
use super::handshake::{Door, Gate, Incoming, Limits};
use super::keeper::{self, Keeper, Kept};
use super::listen::{self, Accepting};
use super::publish::{self, Ownership};
use super::startlock;

/// 서버만 쓰고 **자식에게 물려주면 안 되는** 환경 변수. 정본은 읽으면서 지운다. Rust 에서는
/// 스레드가 생기기 전에 `main` 이 지우거나, 패널 환경을 만들 때 뺀다.
pub const CONSUMED_ENV: [&str; 2] = ["PYTMUX_COLD_START_NO_EVICT", "PYTMUX_START_GENERATION"];

/// 기동 설정.
#[derive(Debug, Clone)]
pub struct BootConfig {
    pub env: StateEnv,
    /// `--socket` 값.
    pub endpoint: String,
    /// 복원할 것이 있나(`--resume` 파일이 있거나 Claude 세션 복원이 켜졌다). 참이면 복원이 끝날 때까지
    /// 들어온 연결을 붙잡는다.
    pub hold_for_resume: bool,
    /// pty-host 를 쓰나. 참이면 host 연결이 끝날 때까지 패널을 만들 연결을 붙잡는다.
    pub hold_for_host: bool,
    /// 앞 주인을 거두나(정본 `_evict_stale_owner` — 제품 서버만).
    pub evict: bool,
    /// `PYTMUX_STRICT_ACL=1` — 상태 디렉터리가 전용임을 확인 못 하면 뜨지 않는다.
    pub strict_acl: bool,
    /// `PYTMUX_COLD_START_NO_EVICT=1` — 완전 재시작이 띄운 서버다.
    pub cold_start: bool,
    /// `PYTMUX_START_GENERATION` — 띄운 쪽이 본 예약 세대. 그 사이 바뀌었으면 물러난다.
    pub start_generation: Option<String>,
    pub limits: Limits,
    pub evict_grace: Duration,
    pub keep_interval: Duration,
}

impl BootConfig {
    /// 제품 기본값. 환경은 `env` 밖에서 읽지 않는다.
    pub fn new(env: StateEnv, endpoint: impl Into<String>) -> Self {
        Self {
            env,
            endpoint: endpoint.into(),
            hold_for_resume: false,
            hold_for_host: false,
            evict: true,
            strict_acl: false,
            cold_start: false,
            start_generation: None,
            limits: Limits::default(),
            evict_grace: evict::GRACE,
            keep_interval: keeper::INTERVAL,
        }
    }

    /// 프로세스 환경에서. `socket` 이 없으면 OS 기본 엔드포인트다.
    pub fn from_process_env(socket: Option<&str>) -> Result<Self, BootError> {
        let env = StateEnv::from_process_env();
        let endpoint = match socket {
            Some(s) => s.to_owned(),
            None => env.default_endpoint().map_err(BootError::Endpoint)?,
        };
        let var = |n: &str| std::env::var(n).ok();
        Ok(Self {
            strict_acl: var("PYTMUX_STRICT_ACL").as_deref() == Some("1"),
            cold_start: var(CONSUMED_ENV[0]).as_deref() == Some("1"),
            start_generation: var(CONSUMED_ENV[1]),
            ..Self::new(env, endpoint)
        })
    }
}

/// 토큰이 정해졌고 아직 듣지 않는다.
#[derive(Debug, Clone)]
pub struct Secured {
    pub paths: EndpointPaths,
    pub token: String,
    /// 상태 디렉터리가 전용임을 확인했나. 거짓이면 이슈 연동 키를 만들지 않는다.
    pub private_state: bool,
}

/// 듣고 있다.
#[derive(Debug, Clone)]
pub struct Published {
    pub paths: EndpointPaths,
    pub token: String,
    /// 실제 포트가 든 엔드포인트. 패널 환경 `PYTMUX` 에 심는다.
    pub resolved: String,
}

/// 코어가 구현하는 것.
pub trait ServerCore: Send + Sync + 'static {
    /// 듣기 **전**. 이슈 연동 키를 읽는 자리다.
    fn on_secured(&self, _s: &Secured) {}
    /// 듣기 시작한 뒤, host 게이트를 열기 전. 연결 스레드는 이미 돈다.
    fn connect_host(&self, _p: &Published) {}
    /// host 게이트를 연 뒤, resume 게이트를 열기 전. 재개 상태나 레이아웃을 되살린다.
    fn restore(&self, _p: &Published) {}
    /// 인증을 지난 요청을 게이트에서 기다리게 하기 **전에** 거절할까. 답을 주면 그것을 보내고 닫는다
    /// (패널 조회·이슈·Claude 도우미 요청의 설치 키 증명 자리).
    fn reject_before_gate(
        &self,
        _t: &str,
        _msg: &Map<String, Value>,
        _peer: PeerInfo,
    ) -> Option<Value> {
        None
    }
    /// 핸드셰이크를 지난 연결. 연결마다 제 스레드에서 불리므로 오래 머물러도 된다.
    fn handle(&self, incoming: Incoming);
    /// 지워진 `sshwrap.tok` 을 패널들이 가진 값으로 되살렸으면 `Ok(true)`(정본 `_keep_sshwrap_token`).
    fn keep_sshwrap_token(&self) -> io::Result<bool> {
        Ok(false)
    }
    /// `<state_base>.error.log` 의 진단 한 줄.
    fn log(&self, place: &str, detail: &str);
}

#[derive(Debug)]
pub enum BootError {
    /// 엔드포인트 문자열이 틀렸거나 자리를 못 정했다.
    Endpoint(String),
    /// 상태 디렉터리를 못 만들었거나 남의 것이다.
    StateDir(io::Error),
    /// `PYTMUX_STRICT_ACL=1` 인데 전용임을 확인 못 했다.
    Acl(String),
    /// 완전 재시작인데 엔드포인트에 다른 서버의 흔적이 있다.
    ColdStartTaken,
    Io(&'static str, io::Error),
}

impl std::fmt::Display for BootError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Endpoint(e) => write!(f, "{e}"),
            Self::StateDir(e) => write!(f, "상태 디렉터리를 쓸 수 없다: {e}"),
            Self::Acl(e) => write!(f, "상태 디렉터리의 ACL 을 확인하지 못했다: {e}"),
            Self::ColdStartTaken => write!(f, "cold start endpoint acquired another server"),
            Self::Io(what, e) => write!(f, "{what}: {e}"),
        }
    }
}

impl std::error::Error for BootError {}

pub enum Booted {
    Running(Box<Server>),
    /// 완전 재시작이 이 엔드포인트를 쥐었다. 조용히 끝난다(오류가 아니다).
    SteppedAside,
}

/// 듣고 있는 서버. 버리면 [`Server::shutdown`] 과 같다.
pub struct Server {
    published: Published,
    own: Ownership,
    door: Arc<Door>,
    accepting: Accepting,
    /// 후속 서버에 넘기고 내려간다 — 게시 파일을 남긴다.
    released: bool,
}

/// 기동한다. 돌아왔을 때는 게이트가 모두 열려 있다.
pub fn boot(
    cfg: BootConfig,
    core: Arc<dyn ServerCore>,
    procs: Arc<dyn ProcInspect>,
) -> Result<Booted, BootError> {
    let spec = EndpointSpec::parse(&cfg.endpoint).map_err(BootError::Endpoint)?;
    let paths = EndpointPaths::new(spec, &cfg.env).map_err(BootError::Endpoint)?;
    // Unix 의 기본 소켓도 상태 디렉터리에 산다. 직접 고른 소켓이면 그 디렉터리를 만들지 않는다.
    if paths.spec.is_tcp() || paths.state_dir.as_deref() == paths.base.parent() {
        cfg.env.prepare_state_dir().map_err(BootError::StateDir)?;
    }
    let private_state = check_acl(&paths, cfg.strict_acl, &*core)?;
    let token = publish::new_token().map_err(|e| BootError::Io("token", e))?;
    core.on_secured(&Secured {
        paths: paths.clone(),
        token: token.clone(),
        private_state,
    });

    let cold = cfg.cold_start;
    let start_lock = startlock::acquire(&paths, cold, &*procs)
        .map_err(|e| BootError::Io("server start lock", e))?;
    let mut pending = None;
    if cold {
        if endpoint_taken(&paths) {
            return Err(BootError::ColdStartTaken);
        }
    } else {
        let outdated = cfg
            .start_generation
            .is_some_and(|g| g != startlock::cold_generation(&paths).to_string());
        if outdated || startlock::cold_reserved(&paths, &*procs) {
            return Ok(Booted::SteppedAside);
        }
        if cfg.evict
            && let Asked::Pending(p) =
                evict::ask(&paths, &*procs, &|m| core.log("evict_previous_owner", m))
        {
            pending = Some(p);
        }
    }

    let mut own = Ownership {
        token: Some(token.clone()),
        ..Default::default()
    };
    if let Err(e) = publish::write_token(&paths, &token, private_state) {
        if cold {
            return Err(BootError::Io("write_token", e));
        }
        core.log("write_token", &e.to_string());
    }
    let started = (|| {
        let bound = listen::bind(&paths, !cold)?;
        own.port = bound.port;
        own.sock_ino = bound.sock_ino;
        if let Err(e) = publish::write_pid(&paths) {
            core.log("publish_server_pid", &e.to_string());
        }
        let door = Arc::new(Door {
            core: core.clone(),
            token: Some(token.clone()),
            limits: cfg.limits,
            running: AtomicBool::new(true),
            resume_gate: Gate::new(!cfg.hold_for_resume),
            host_gate: Gate::new(!cfg.hold_for_host),
            preauth: AtomicUsize::new(0),
            keeper: Keeper::start(
                paths.clone(),
                own.clone(),
                private_state,
                core.clone(),
                cfg.keep_interval,
            )?,
        });
        let resolved = bound.resolved.clone();
        let accepting = bound.accept_on(door.clone())?;
        Ok((door, accepting, resolved))
    })();
    let (door, accepting, resolved) = match started {
        Ok(x) => x,
        Err(e) => {
            // 듣지도 못하면서 토큰만 남기면 다음 attach 가 헛것에 매달린다.
            publish::cleanup_owned(&paths, &own);
            return Err(BootError::Io("listen", e));
        }
    };
    drop(start_lock);
    // 여기부터는 무엇이 잘못돼도 `server` 가 사라지며 게이트를 열고 게시 파일을 치운다.
    let server = Server {
        published: Published {
            paths,
            token,
            resolved,
        },
        own,
        door,
        accepting,
        released: false,
    };

    if let Some(p) = pending {
        let (core, grace) = (core.clone(), cfg.evict_grace);
        let watcher = std::thread::Builder::new()
            .name("ipc-evict".into())
            .spawn(move || p.finish(&*procs, grace, &|m| core.log("evict_previous_owner", m)));
        if let Err(e) = watcher {
            server.door.core.log("finish_eviction", &e.to_string());
        }
    }
    core.connect_host(&server.published);
    server.door.host_gate.open();
    core.restore(&server.published);
    server.door.resume_gate.open();
    Ok(Booted::Running(Box::new(server)))
}

/// 게시 파일을 쓰기 전에 상태 디렉터리가 전용인지 본다(Windows). Unix 는 언제나 참.
fn check_acl(
    paths: &EndpointPaths,
    strict: bool,
    core: &dyn ServerCore,
) -> Result<bool, BootError> {
    let token = paths.token();
    let Some(dir) = token.parent() else {
        return Ok(true);
    };
    match super::acl::ensure_private_dir(dir) {
        Ok(()) => Ok(true),
        Err(why) => {
            core.log("acl_verify", &format!("{}: {why}", dir.display()));
            if strict {
                Err(BootError::Acl(why))
            } else {
                Ok(false)
            }
        }
    }
}

/// 완전 재시작은 앞 서버와 host 가 다 치워진 자리에만 뜬다.
fn endpoint_taken(paths: &EndpointPaths) -> bool {
    publish::read_server_pid(paths).is_some()
        || publish::read_token(paths).is_some()
        || publish::read_pid_at(&paths.with_suffix(".ptyhost.pid")).is_some()
        || proto::endpoint::read_token_at(&paths.with_suffix(".ptyhost.token")).is_some()
        || evict::probe(paths)
}

impl Server {
    pub fn published(&self) -> &Published {
        &self.published
    }

    /// 아직 이 엔드포인트의 주인인가.
    pub fn still_owner(&self) -> bool {
        publish::endpoint_still_mine(&self.published.paths, &self.own)
    }

    /// 게시 파일을 지금 점검한다.
    pub fn keep_endpoint_files(&self, why: &str) -> Kept {
        self.door.keeper.keep(why)
    }

    /// 새 요청을 코어로 넘기지 않는다(정본 `running = False`). 소켓과 게시 파일은 그대로다.
    pub fn stop_serving(&self) {
        self.door.stop();
    }

    /// 듣기를 멈추고, 내 것인 게시 파일을 지운다.
    pub fn shutdown(self) {
        drop(self);
    }

    /// 후속 서버에 자리를 넘기고 내려간다(작업 보존 재시작). Unix 소켓 이름만 내 것이면 지우고, 포트·
    /// 토큰·pid 파일은 후속이 덮어쓰게 둔다.
    pub fn release_to_successor(mut self) {
        self.released = true;
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.door.stop();
        self.door.keeper.stop();
        let paths = &self.published.paths;
        if !self.released {
            // 파일을 먼저 지운다 — 소켓이 닫힌 뒤에도 포트파일이 남아 있는 틈을 없앤다.
            publish::cleanup_owned(paths, &self.own);
        } else if !paths.spec.is_tcp() && self.still_owner() {
            let _ = std::fs::remove_file(&paths.base);
        }
        self.accepting.stop();
    }
}
