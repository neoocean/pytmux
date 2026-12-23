//! 호스트 프로세스의 본체 — 정본 `ptyhost.py`.
//!
//! 셸을 이 프로세스가 쥐고, 서버 하나가 소켓으로 부린다. 서버가 끊겨도 셸은 산다. 그동안의 출력은
//! 패널마다 1MiB 까지 모았다가 다시 붙은 서버에 먼저 보낸다.
//!
//! # 스레드
//!
//! - 받기 하나, 연결마다 읽기·쓰기 하나씩.
//! - 패널마다 둘: **일꾼**(만들기 → 입력·크기)과 **읽기**. 만들기와 막힌 입력이 제 스레드에 있으므로
//!   프레임 하나가 다른 패널이나 연결을 세우지 못한다(정본은 루프 하나라 그것이 사고였다).
//! - 살림 하나: 고아 워치독과 닫히는 중인 PTY 회수.
//!
//! 상태는 [`State`] 하나이고 잠금은 짧게 쥔다. 그 안에서 하는 일은 표 고치기와 [`Link::send`](줄에
//! 넣기만 한다)뿐이다.
//!
//! # 의도한 차이
//!
//! - 못 띄운 패널에는 늘 `exit`(+`error`)로 답한다. 정본은 손상된 argv 에 `spawned pid=-1` 로 답해
//!   서버가 그 패널을 살아 있다고 믿는다.
//! - 새 서버가 붙으면 앞 서버가 걸어 둔 `pause` 를 푼다. 정본은 그대로 둬 그 패널이 영영 안 읽힌다.
//! - 서버가 못 받아 가면(줄이 8MiB 를 넘으면) 패널 읽기를 쉰다. 정본은 끝없이 쌓는다.
//! - 토큰·포트·pid 를 못 게시하면 뜨지 않는다. 정본은 삼키는데, 그러면 아무도 못 붙는다.
//! - `close` 뒤 POSIX 셸이 2초 안에 안 죽으면 SIGKILL 하고 좀비를 거둔다.

use std::collections::{BTreeMap, HashMap, VecDeque};
use std::io::{self, Read, Write as _};
use std::net::{SocketAddr, TcpListener, ToSocketAddrs};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, Weak};
use std::time::{Duration, Instant};

use proto::message::HANDSHAKE_MAX_FRAME;
use proto::transport::Stream;
use pty::{CloseKind, CloseTicket, Pixels, Pty, PtyReader};

use super::link::{FrameReader, Link, unless_gone};
use super::paths::HostPaths;
use super::proto::{
    Frame, How, Listing, MAX_FRAME, PaneId, PaneInfo, SpawnSpec, ToHost, ToServer, encode_data,
    exit_to_wire,
};
use crate::ipc::wire::constant_time_eq;
use crate::ipc::{lock, publish};

/// 서버가 없는 동안 패널마다 모으는 출력. 넘으면 앞에서 버린다.
pub const PENDING_MAX: usize = 1024 * 1024;
/// 인증 전 동시 연결.
pub const MAX_PREAUTH: usize = 128;
/// 소유 서버가 죽은 뒤 스스로 내려가기까지.
pub const ORPHAN_GRACE: Duration = Duration::from_secs(60);
/// hello 를 다 보내고 인증 프레임을 다 받을 때까지.
const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(10);
/// 워치독이 보는 간격의 상한.
const WATCH_INTERVAL: Duration = Duration::from_secs(5);
/// 연결 뒤 「나는 probe 다」 를 기다리는 시간. 정상 서버는 곧바로 `owner` 를 보낸다.
const PROBE_WAIT: Duration = Duration::from_millis(200);
/// 내려갈 때 만드는 중인 패널이 자리 잡기를 기다리는 상한.
const SPAWN_SETTLE: Duration = Duration::from_secs(3);
/// 내려갈 때 닫기가 끝나기를 기다리는 상한.
const CLOSE_SETTLE: Duration = Duration::from_secs(3);
/// 스스로 끝난 셸의 PTY 를 쥐고 있는 시간. 엇갈려 온 close-tab 이 손자까지 끝낼 수 있게 한다.
const REAPED_GRACE: Duration = Duration::from_secs(10);
/// POSIX 의 SIGHUP → SIGKILL.
const HANGUP_GRACE: Duration = Duration::from_secs(2);
/// 서버로 가는 줄이 이보다 길면 패널을 더 읽지 않는다.
const SEND_HIGH_WATER: usize = 8 * 1024 * 1024;
/// 앱이 안 읽어 밀린 입력의 상한. 넘는 입력은 버린다.
const INPUT_MAX: usize = 16 * 1024 * 1024;
/// 자식이 끝난 뒤 종료값을 기다리는 시간(Windows). POSIX 는 끝날 때까지 기다린다.
const REAP_WAIT: Duration = if cfg!(windows) {
    Duration::from_secs(5)
} else {
    Duration::MAX
};

/// 어디서 듣나.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Listen {
    Unix(PathBuf),
    Tcp { host: String, port: u16 },
}

#[derive(Debug, Clone)]
pub struct HostConfig {
    pub listen: Listen,
    /// TCP 의 실제 포트를 적을 자리.
    pub portfile: Option<PathBuf>,
    /// 인증 토큰을 적을 자리. 없으면 인증하지 않는다(시험용).
    pub tokenfile: Option<PathBuf>,
    pub pidfile: Option<PathBuf>,
    /// 고아 유예. `None` 이면 스스로 내려가지 않는다.
    pub grace: Option<Duration>,
    /// Windows 의 의사 콘솔을 하나 미리 만들어 둔다.
    pub warm_pool: bool,
}

impl HostConfig {
    pub fn new(paths: &HostPaths) -> Self {
        Self {
            listen: paths.listen(),
            portfile: Some(paths.port()),
            tokenfile: Some(paths.token()),
            pidfile: Some(paths.pid()),
            grace: orphan_grace(std::env::var("PYTMUX_PTYHOST_GRACE").ok().as_deref()),
            warm_pool: true,
        }
    }
}

/// `PYTMUX_PTYHOST_GRACE`(초). 비었거나 못 읽으면 기본값, 0 이하면 워치독을 끈다.
pub fn orphan_grace(raw: Option<&str>) -> Option<Duration> {
    let secs: f64 = match raw.map(str::trim).filter(|r| !r.is_empty()) {
        Some(r) => r.parse().unwrap_or(ORPHAN_GRACE.as_secs_f64()),
        None => return Some(ORPHAN_GRACE),
    };
    // 0 이하와 NaN 은 끈다. 너무 큰 값도 「안 내려간다」와 같다.
    if secs > 0.0 {
        Duration::try_from_secs_f64(secs).ok()
    } else {
        None
    }
}

/// 진단 한 줄. stderr 가 닫혀 있어도 죽지 않는다(`eprintln!` 은 죽는다).
fn note(text: &str) {
    let _ = writeln!(io::stderr(), "pytmux ptyhost: {text}");
}

/// 읽기를 잠깐 멈추는 문.
#[derive(Default)]
struct Gate {
    paused: Mutex<bool>,
    changed: Condvar,
}

impl Gate {
    fn set(&self, paused: bool) {
        *lock(&self.paused) = paused;
        self.changed.notify_all();
    }

    fn wait_open(&self) {
        let _open = self
            .changed
            .wait_while(lock(&self.paused), |p| *p)
            .unwrap_or_else(PoisonError::into_inner);
    }
}

/// 패널 일꾼이 차례로 하는 일.
enum Op {
    Input(Vec<u8>),
    Resize {
        cols: u16,
        rows: u16,
        pixels: Option<Pixels>,
        ack: Option<(i64, Arc<Link>)>,
    },
    // 아래 둘은 만드는 중에 왔을 때만 줄을 선다. 산 패널에는 곧바로 듣는다 — 막힌 입력 뒤에 서면
    // 멎은 앱을 끌 수 없다.
    Signal(How),
    Close,
}

struct Slot {
    /// 같은 번호로 다시 만든 패널과 섞이지 않게.
    generation: u64,
    cols: u16,
    rows: u16,
    /// 만드는 중이면 `None`.
    pty: Option<Pty>,
    /// 서버가 없는 동안의 출력.
    pending: VecDeque<u8>,
    gate: Arc<Gate>,
    ops: Sender<Op>,
    /// 줄에 선 입력 바이트.
    queued: Arc<AtomicUsize>,
}

struct Closing {
    pty: Pty,
    ticket: CloseTicket,
    since: Instant,
}

#[derive(Default)]
struct State {
    panes: BTreeMap<PaneId, Slot>,
    /// 지금 주인인 서버 연결.
    conn: Option<Arc<Link>>,
    /// 주인 연결이 없어진 때(고아 유예의 시작).
    idle_since: Option<Instant>,
    owner: Option<u32>,
    prev_owner: Option<u32>,
    stopping: bool,
    reaped: HashMap<PaneId, (Pty, Instant)>,
    closing: Vec<Closing>,
    links: Vec<Weak<Link>>,
    generation: u64,
}

impl State {
    fn send(&self, msg: &ToServer) -> bool {
        self.conn.as_ref().is_some_and(|c| c.send(msg.encode()))
    }

    fn slot(&mut self, pane: PaneId, generation: u64) -> Option<&mut Slot> {
        self.panes
            .get_mut(&pane)
            .filter(|s| s.generation == generation)
    }

    /// 닫기를 시작하고 다 끝날 때까지 손잡이를 쥔다.
    fn close_pty(&mut self, pty: Pty, kind: CloseKind) {
        // POSIX 의 Hangup 은 master 만 놓는다. 셸이 SIGHUP 을 확실히 받게 한다.
        let kind = match kind {
            CloseKind::Hangup if cfg!(unix) => CloseKind::Terminate,
            k => k,
        };
        let ticket = pty.begin_close(kind);
        self.closing.push(Closing {
            pty,
            ticket,
            since: Instant::now(),
        });
    }
}

struct Shared {
    state: Mutex<State>,
    changed: Condvar,
    token: Option<String>,
    preauth: AtomicUsize,
    accepting: AtomicBool,
    /// 한 번에 하나만 만든다(정본과 같다 — ConPTY 동시 생성은 검증된 적이 없다).
    spawn_turn: Mutex<()>,
    #[cfg(windows)]
    pool: Mutex<Option<pty::WarmPool>>,
}

/// 도는 호스트. 놓으면 패널을 닫고 내려간다.
pub struct Host {
    shared: Arc<Shared>,
    addr: Bound,
    accept: Option<std::thread::JoinHandle<()>>,
    published: Vec<(PathBuf, String)>,
    grace: Option<Duration>,
}

impl Host {
    /// 토큰 게시 → listen → 포트·pid 게시. 돌아왔을 때는 이미 붙을 수 있다.
    pub fn start(cfg: HostConfig) -> io::Result<Self> {
        let mut published = Vec::new();
        let started = Self::start_inner(cfg, &mut published);
        if started.is_err() {
            unpublish(&published);
        }
        started
    }

    fn start_inner(cfg: HostConfig, published: &mut Vec<(PathBuf, String)>) -> io::Result<Self> {
        let mut publish = |path: &Option<PathBuf>, body: String| -> io::Result<()> {
            if let Some(path) = path {
                publish::write_private_atomic(path, body.as_bytes())?;
                published.push((path.clone(), body));
            }
            Ok(())
        };
        // 토큰이 먼저다 — 포트를 본 서버가 곧바로 인증할 수 있어야 한다.
        let token = cfg.tokenfile.as_ref().map(|_| publish::new_token());
        let token = token.transpose()?;
        publish(&cfg.tokenfile, token.clone().unwrap_or_default())?;
        let (listener, addr) = bind(&cfg.listen)?;
        if let Bound::Tcp(a) = &addr {
            publish(&cfg.portfile, a.port().to_string())?;
        }
        publish(&cfg.pidfile, std::process::id().to_string())?;
        let shared = Arc::new(Shared {
            state: Mutex::new(State {
                idle_since: Some(Instant::now()),
                ..State::default()
            }),
            changed: Condvar::new(),
            token,
            preauth: AtomicUsize::new(0),
            accepting: AtomicBool::new(true),
            spawn_turn: Mutex::new(()),
            #[cfg(windows)]
            pool: Mutex::new(
                cfg.warm_pool
                    .then(|| pty::WarmPool::new(pty::ConptyHost::from_env())),
            ),
        });
        let me = shared.clone();
        let accept = std::thread::Builder::new()
            .name("ptyhost-accept".into())
            .spawn(move || me.accept_loop(&listener))?;
        Ok(Self {
            shared,
            addr,
            accept: Some(accept),
            published: std::mem::take(published),
            grace: cfg.grace,
        })
    }

    /// 실제로 듣는 TCP 포트.
    pub fn port(&self) -> Option<u16> {
        match &self.addr {
            Bound::Tcp(a) => Some(a.port()),
            Bound::Unix(..) => None,
        }
    }

    /// 내려가라고 할 때까지(서버의 `shutdown` · 고아 유예) 돌고, 정리한 뒤 돌아온다.
    pub fn wait(mut self) {
        self.shared.housekeep(self.grace);
        self.teardown();
    }

    fn teardown(&mut self) {
        let Some(accept) = self.accept.take() else {
            return;
        };
        self.shared.request_stop();
        self.shared.accepting.store(false, Ordering::SeqCst);
        // 못 깨웠으면 기다리지 않는다 — 스레드는 프로세스와 함께 끝난다.
        if self.addr.wake() {
            let _ = accept.join();
        }
        self.shared.close_all();
        // 상대가 EOF 를 봤을 때는 파일도 이미 없게 한다.
        unpublish(&self.published);
        if let Bound::Unix(path, ino) = &self.addr
            && ino.is_some()
            && publish::inode(path) == *ino
        {
            let _ = std::fs::remove_file(path);
        }
        self.shared.close_links();
    }
}

impl Drop for Host {
    fn drop(&mut self) {
        self.teardown();
    }
}

/// 내용이 아직 내 것인 파일만 지운다 — 새 호스트가 다시 게시했을 수 있다.
fn unpublish(published: &[(PathBuf, String)]) {
    for (path, mine) in published {
        if std::fs::read_to_string(path).is_ok_and(|body| body.trim() == mine) {
            let _ = std::fs::remove_file(path);
        }
    }
}

// ───────────────────────── 듣기 ─────────────────────────

enum Bound {
    Tcp(SocketAddr),
    /// 경로와 내가 만든 inode.
    #[cfg_attr(not(unix), allow(dead_code))]
    Unix(PathBuf, Option<u64>),
}

enum Listener {
    Tcp(TcpListener),
    #[cfg(unix)]
    Unix(std::os::unix::net::UnixListener),
}

fn bind(listen: &Listen) -> io::Result<(Listener, Bound)> {
    match listen {
        Listen::Tcp { host, port } => {
            let addrs: Vec<_> = (host.as_str(), *port).to_socket_addrs()?.collect();
            let l = TcpListener::bind(addrs.as_slice())?;
            let addr = l.local_addr()?;
            Ok((Listener::Tcp(l), Bound::Tcp(addr)))
        }
        Listen::Unix(path) => bind_unix(path),
    }
}

/// 임시 이름에 bind 하고 권한을 좁힌 뒤 바꿔 끼운다 — 넓은 권한으로 보이는 틈이 없다.
#[cfg(unix)]
fn bind_unix(path: &Path) -> io::Result<(Listener, Bound)> {
    use std::os::unix::fs::PermissionsExt;
    let mut tmp = path.as_os_str().to_owned();
    tmp.push(format!(".{}.tmp", std::process::id()));
    let tmp = PathBuf::from(tmp);
    let _ = std::fs::remove_file(&tmp); // 내 pid 이름의 잔재
    let l = std::os::unix::net::UnixListener::bind(&tmp)?;
    let placed = std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o600))
        .and_then(|()| std::fs::rename(&tmp, path));
    if let Err(e) = placed {
        let _ = std::fs::remove_file(&tmp);
        return Err(e);
    }
    let ino = publish::inode(path);
    Ok((Listener::Unix(l), Bound::Unix(path.to_owned(), ino)))
}

#[cfg(not(unix))]
fn bind_unix(_path: &Path) -> io::Result<(Listener, Bound)> {
    Err(io::Error::new(
        io::ErrorKind::Unsupported,
        "이 OS 에는 Unix 소켓 경로가 없다",
    ))
}

impl Listener {
    fn accept(&self) -> io::Result<Stream> {
        match self {
            Self::Tcp(l) => l.accept().map(|(s, _)| {
                let _ = s.set_nodelay(true); // 키 하나짜리 프레임이 묶여 늦지 않게.
                Stream::Tcp(s)
            }),
            #[cfg(unix)]
            Self::Unix(l) => l.accept().map(|(s, _)| Stream::Unix(s)),
        }
    }
}

impl Bound {
    /// 제 자리로 한 번 붙어 accept 를 깨운다.
    fn wake(&self) -> bool {
        match self {
            Self::Tcp(a) => std::net::TcpStream::connect_timeout(a, Duration::from_secs(1)).is_ok(),
            // 이름을 뺏겼으면 남의 소켓에 붙는다 — 그때는 깨운 것이 아니다.
            Self::Unix(path, ino) => {
                publish::inode(path) == *ino && Stream::connect_unix(path).is_ok()
            }
        }
    }
}

struct Preauth<'a>(&'a AtomicUsize);

impl Drop for Preauth<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

impl Shared {
    fn state(&self) -> MutexGuard<'_, State> {
        lock(&self.state)
    }

    fn accept_loop(self: Arc<Self>, listener: &Listener) {
        loop {
            let got = listener.accept();
            if !self.accepting.load(Ordering::SeqCst) {
                return;
            }
            let Ok(stream) = got else {
                // fd 고갈 같은 것 — 바로 되풀이하면 CPU 만 태운다.
                std::thread::sleep(Duration::from_millis(100));
                continue;
            };
            // 자리가 없으면 읽지도 답하지도 않고 닫는다.
            if self.preauth.load(Ordering::SeqCst) >= MAX_PREAUTH {
                continue;
            }
            self.preauth.fetch_add(1, Ordering::SeqCst);
            let me = self.clone();
            let spawned = std::thread::Builder::new()
                .name("ptyhost-conn".into())
                .spawn(move || me.serve(stream));
            if spawned.is_err() {
                self.preauth.fetch_sub(1, Ordering::SeqCst);
            }
        }
    }

    /// 연결 하나를 끝까지 맡는다.
    fn serve(self: Arc<Self>, stream: Stream) {
        let slot = Preauth(&self.preauth);
        let Some((mut reader, link)) = self.handshake(stream) else {
            return;
        };
        drop(slot); // 세는 것은 인증 구간뿐이다.
        self.talk(&mut reader, &link);
        let mut st = self.state();
        if st.conn.as_ref().is_some_and(|c| Arc::ptr_eq(c, &link)) {
            st.conn = None;
            st.idle_since = Some(Instant::now());
        }
        let stopping = st.stopping;
        drop(st);
        // 내려가는 중이면 [`Self::close_links`] 가 닫는다 — 상대의 EOF 가 「다 정리했다」 를 뜻하게.
        if !stopping {
            link.finish(); // 마지막 응답(shutdown_supported …)이 나갈 틈
            link.wait_finished(Duration::from_millis(500));
            link.kill();
        }
    }

    /// hello → (Unix) 피어 uid → 토큰. 채택하기 **전에** 한다 — 무인가 접속이 지금 서버를 밀어내거나
    /// 모아 둔 출력을 가져가지 못한다.
    fn handshake(&self, mut stream: Stream) -> Option<(FrameReader, Arc<Link>)> {
        // 옛 클라가 hello 를 먼저 읽고 나서 auth 를 보내므로 이 순서를 못 바꾼다. 그래서 버전도 pid 도
        // 싣지 않는다.
        // 부탁만 보내고 벌써 끊은 상대의 것도 읽는다([`unless_gone`]).
        unless_gone(stream.set_write_timeout(Some(HANDSHAKE_TIMEOUT))).ok()?;
        match stream.write_all(&ToServer::Hello.encode()) {
            Err(e) if e.kind() != io::ErrorKind::BrokenPipe => return None,
            _ => {}
        }
        unless_gone(stream.set_write_timeout(None)).ok()?;
        if super::peer::uid(&stream).is_some_and(|uid| uid != crate::ipc::env::current_uid()) {
            return None;
        }
        let mut reader = FrameReader::new(stream.try_clone().ok()?);
        if let Some(token) = &self.token {
            let deadline = Instant::now() + HANDSHAKE_TIMEOUT;
            reader.set_deadline(Some(deadline)).ok()?;
            let Some(Frame::Json(msg)) = reader.next(HANDSHAKE_MAX_FRAME) else {
                return None;
            };
            match ToHost::parse(&msg) {
                Some(ToHost::Auth { token: given }) if constant_time_eq(&given, token) => {}
                _ => return None,
            }
        }
        let link = Link::start(stream).ok()?;
        let mut st = self.state();
        st.links.retain(|l| l.strong_count() > 0);
        st.links.push(Arc::downgrade(&link));
        Some((reader, link))
    }

    /// 인증한 연결의 대화. 첫 프레임이 `probe` 면 주인이 되지 않는다 — 조회 한 번이 살아 있는 서버를
    /// 떼어내면 재연결 폭주가 된다.
    fn talk(self: &Arc<Self>, reader: &mut FrameReader, link: &Arc<Link>) {
        if reader
            .set_deadline(Some(Instant::now() + PROBE_WAIT))
            .is_err()
        {
            return;
        }
        let Ok(arrived) = reader.ready() else {
            return;
        };
        if reader.set_deadline(None).is_err() {
            return;
        }
        let first = if arrived {
            match reader.next(MAX_FRAME) {
                Some(f) => Some(f),
                None => {
                    // 정본은 아무것도 안 보내고 끊은 연결도 잠깐 채택한다. 그러면 살아 있는 서버가
                    // 이유 없이 밀려난다 — 여기서는 채택하지 않는다(의도한 차이).
                    return;
                }
            }
        } else {
            None // 조용한 상대도 채택한다. 모아 둔 출력이 늦지 않게.
        };
        let first_op = match &first {
            Some(Frame::Json(msg)) => ToHost::parse(msg),
            _ => None,
        };
        let probe = match first_op {
            Some(ToHost::ShutdownIfOrphan { owner }) => {
                self.shutdown_if_orphan(owner, link);
                return;
            }
            Some(ToHost::Probe) => true,
            _ => {
                if !self.adopt(link) {
                    return;
                }
                false
            }
        };
        let mut next = first;
        loop {
            let Some(frame) = next.take().or_else(|| reader.next(MAX_FRAME)) else {
                return;
            };
            match frame {
                Frame::Data { pane, data } if !probe => self.input(pane, data),
                Frame::Data { .. } => {} // probe 는 입력을 못 넣는다
                Frame::Json(msg) => match ToHost::parse(&msg) {
                    Some(ToHost::ShutdownIfOrphanSupported) if probe => {
                        link.send(ToServer::ShutdownSupported.encode());
                        return;
                    }
                    Some(ToHost::ShutdownIfOrphan { owner }) if probe => {
                        self.shutdown_if_orphan(owner, link);
                        return;
                    }
                    Some(op) => self.control(op, link),
                    None => {} // 모르는 op · 깨진 칸 — 그 프레임만 버린다
                },
            }
        }
    }

    /// 이 연결을 주인으로 삼는다. 앞 연결은 끊고, 모아 둔 출력을 먼저 보낸다.
    fn adopt(&self, link: &Arc<Link>) -> bool {
        let mut st = self.state();
        if st.stopping {
            return false;
        }
        let old = st.conn.replace(link.clone());
        st.idle_since = None;
        // 잠금을 쥔 채 전부 줄에 넣는다 — 새 출력이 모아 둔 것을 앞지르지 못한다.
        for (&pane, slot) in &mut st.panes {
            slot.gate.set(false);
            if !slot.pending.is_empty() {
                let held = std::mem::take(&mut slot.pending);
                link.send(encode_data(pane, &Vec::from(held)));
            }
        }
        drop(st);
        if let Some(old) = old {
            old.kill();
        }
        true
    }

    fn input(&self, pane: PaneId, data: Vec<u8>) {
        let mut st = self.state();
        let Some(slot) = st.panes.get_mut(&pane) else {
            return;
        };
        let n = data.len();
        if slot.queued.load(Ordering::SeqCst) + n > INPUT_MAX {
            drop(st);
            note(&format!(
                "패널 {pane} 의 앱이 입력을 안 읽는다 — {n} 바이트를 버린다"
            ));
            return;
        }
        slot.queued.fetch_add(n, Ordering::SeqCst);
        let _ = slot.ops.send(Op::Input(data));
    }

    fn control(self: &Arc<Self>, op: ToHost, link: &Arc<Link>) {
        match op {
            ToHost::Spawn {
                pane,
                cols,
                rows,
                spec,
            } => self.spawn(pane, cols, rows, spec),
            ToHost::Resize {
                pane,
                cols,
                rows,
                pixels,
                switch,
            } => {
                if let Some(slot) = self.state().panes.get_mut(&pane) {
                    let _ = slot.ops.send(Op::Resize {
                        cols,
                        rows,
                        pixels,
                        ack: switch.map(|n| (n, link.clone())),
                    });
                }
            }
            ToHost::Pause { pane } | ToHost::Resume { pane } => {
                if let Some(slot) = self.state().panes.get(&pane) {
                    slot.gate.set(matches!(op, ToHost::Pause { .. }));
                }
            }
            ToHost::Signal { pane, how } => {
                if !self.defer(pane, || Op::Signal(how)) {
                    self.signal(pane, how);
                }
            }
            ToHost::Close { pane } => {
                if !self.defer(pane, || Op::Close) {
                    self.close_pane(pane);
                }
            }
            ToHost::Owner { pid } => {
                link.send(ToServer::Caps(vec!["tree".into()]).encode());
                if pid.is_some() {
                    let mut st = self.state();
                    if st.owner != pid {
                        st.prev_owner = st.owner;
                        st.owner = pid;
                    }
                }
            }
            ToHost::List => {
                let prev = self.state().prev_owner;
                let prev_alive = prev.map(pty::proc::is_alive); // 느릴 수 있어 잠금 밖에서
                let st = self.state();
                let panes = st.panes.iter().map(|(&pane, s)| PaneInfo {
                    pane,
                    // 만드는 중인 것도 싣는다 — 빠지면 새 서버가 그 번호를 다시 발급한다.
                    pid: s.pty.as_ref().map(Pty::pid),
                    cols: s.cols,
                    rows: s.rows,
                    alive: true,
                    tree: s.pty.as_ref().is_some_and(Pty::tree_capable),
                    fwdq: s.pty.as_ref().is_some_and(Pty::forwards_queries),
                });
                let reply = ToServer::ListReply(Listing {
                    prev_owner_pid: prev,
                    prev_owner_alive: prev_alive,
                    panes: panes.collect(),
                });
                link.send(reply.encode());
            }
            ToHost::Ping => {
                link.send(ToServer::Pong.encode());
            }
            ToHost::Shutdown => self.request_stop(),
            // 첫 프레임이 아닌 자리에서는 뜻이 없다.
            ToHost::Auth { .. }
            | ToHost::Probe
            | ToHost::ShutdownIfOrphan { .. }
            | ToHost::ShutdownIfOrphanSupported => {}
        }
    }

    /// 만드는 중인 패널이면 그 일꾼의 줄에 세운다.
    fn defer(&self, pane: PaneId, op: impl FnOnce() -> Op) -> bool {
        let st = self.state();
        match st.panes.get(&pane) {
            Some(slot) if slot.pty.is_none() => slot.ops.send(op()).is_ok(),
            _ => false,
        }
    }

    // ───────────────────────── 패널의 수명 ─────────────────────────

    fn spawn(
        self: &Arc<Self>,
        pane: PaneId,
        cols: u16,
        rows: u16,
        spec: Result<SpawnSpec, String>,
    ) {
        let mut st = self.state();
        st.reaped.remove(&pane); // 같은 번호의 새 패널 — 앞의 것은 서버가 놓았다
        if let Some(slot) = st.panes.get(&pane) {
            // 이미 있으면 다시 알리기만 한다. 만드는 중이면 그 일꾼이 알린다.
            if let Some(pty) = &slot.pty {
                st.send(&spawned(pane, pty));
            }
            return;
        }
        if st.stopping {
            return;
        }
        let fail = |st: &State, why: String| {
            note(&format!("패널 {pane} 을 못 띄웠다: {why}"));
            st.send(&ToServer::Exit {
                pane,
                status: None,
                error: Some(why),
            });
        };
        let spec = match spec {
            Ok(spec) => spec,
            Err(why) => return fail(&st, why),
        };
        let (ops, inbox) = channel();
        st.generation += 1;
        let generation = st.generation;
        let queued = Arc::new(AtomicUsize::new(0));
        let worker = Worker {
            shared: self.clone(),
            pane,
            generation,
            gate: Arc::default(),
            queued: queued.clone(),
        };
        st.panes.insert(
            pane,
            Slot {
                generation,
                cols,
                rows,
                pty: None,
                pending: VecDeque::new(),
                gate: worker.gate.clone(),
                ops,
                queued,
            },
        );
        let thread = std::thread::Builder::new()
            .name(format!("ptyhost-pane-{pane}"))
            .spawn(move || worker.run(&spec, cols, rows, &inbox));
        if let Err(e) = thread {
            st.panes.remove(&pane);
            fail(&st, e.to_string());
        }
    }

    fn signal(self: &Arc<Self>, pane: PaneId, how: How) {
        if how == How::Tree {
            return self.close_tree(pane);
        }
        let pty = self.state().panes.get(&pane).and_then(|s| s.pty.clone());
        if let Some(pty) = pty {
            match how {
                How::Kill => pty.kill(),
                _ => pty.terminate(),
            }
        }
    }

    /// close-tab: 앱·셸·손자를 끝내고 패널을 닫은 뒤 `tree_closed` 로 답한다.
    fn close_tree(self: &Arc<Self>, pane: PaneId) {
        let mut st = self.state();
        let (pty, strict) = if let Some(slot) = st.panes.remove(&pane) {
            slot.gate.set(false);
            let Some(pty) = slot.pty else { return };
            (pty, false)
        } else {
            match st.reaped.remove(&pane) {
                Some((pty, until)) if until > Instant::now() => {
                    // 셸이 막 스스로 끝났다. Job 으로만 손자를 끝낼 수 있다 — 거둔 pid 로 그룹
                    // 시그널을 쏘면 재사용된 남의 그룹일 수 있다. 못 하면 거짓이다(«이미 없음» 이
                    // 아니다 — 서버는 `null` 을 알림 없이 넘긴다).
                    if !(cfg!(windows) && pty.tree_capable()) {
                        st.send(&ToServer::TreeClosed {
                            pane,
                            ok: Some(false),
                        });
                        return;
                    }
                    (pty, true)
                }
                _ => {
                    st.send(&ToServer::TreeClosed { pane, ok: None });
                    return;
                }
            }
        };
        st.close_pty(pty.clone(), CloseKind::Tree);
        drop(st);
        let me = self.clone();
        let answer = move || {
            let ticket = pty.begin_close(CloseKind::Tree); // 같은 닫기를 가리키는 손잡이
            ticket.wait(Some(REAPED_GRACE));
            let ok = ticket.tree_result();
            let ok = if strict { Some(ok == Some(true)) } else { ok };
            me.state().send(&ToServer::TreeClosed { pane, ok });
        };
        let _ = std::thread::Builder::new()
            .name("ptyhost-tree".into())
            .spawn(answer);
    }

    fn close_pane(&self, pane: PaneId) {
        let mut st = self.state();
        st.reaped.remove(&pane); // 서버가 은퇴시켰다 — 남겨 둔 것도 놓는다
        if let Some(slot) = st.panes.remove(&pane) {
            slot.gate.set(false);
            if let Some(pty) = slot.pty {
                st.close_pty(pty, CloseKind::Hangup);
            }
        }
    }

    fn output(&self, pane: PaneId, generation: u64, data: &[u8]) {
        let mut st = self.state();
        let sent = st
            .conn
            .as_ref()
            .map(|c| (c.clone(), st.panes.get(&pane).map(|s| s.generation)));
        if let Some((conn, now)) = sent {
            if now != Some(generation) {
                return;
            }
            if conn.send(encode_data(pane, data)) {
                return;
            }
            // 방금 끊긴 연결이다. 읽기 스레드가 알아채기 전의 출력도 모아 둔다.
        }
        if let Some(slot) = st.slot(pane, generation) {
            slot.pending.extend(data);
            let over = slot.pending.len().saturating_sub(PENDING_MAX);
            slot.pending.drain(..over);
        }
    }

    // ───────────────────────── 내려가기 ─────────────────────────

    fn request_stop(&self) {
        self.state().stopping = true;
        self.changed.notify_all();
    }

    fn shutdown_if_orphan(&self, expected: Option<u32>, link: &Arc<Link>) {
        let mut st = self.state();
        let orphan = self.token.is_some()
            && !st.stopping
            && st.conn.is_none()
            && match st.owner {
                None => st.panes.is_empty(),
                Some(owner) => {
                    expected.is_none_or(|e| e == owner)
                        && pty::proc::spawned_alive(owner) == Some(false)
                }
            };
        // 답을 줄에 세우는 것과 내려가기로 하는 것 사이에 다른 주인이 끼지 못한다.
        link.send(ToServer::ShutdownReply { ok: orphan }.encode());
        st.stopping |= orphan;
        drop(st);
        self.changed.notify_all();
    }

    /// 내려가기로 할 때까지 돈다: 고아 워치독 · 닫히는 PTY 회수.
    ///
    /// 주인이 살아 있으면 절대 내려가지 않는다. 죽었다는 판정은 두 번 이어져야 한다 — 한 번의 오판이
    /// 살아 있는 셸을 전부 죽인다.
    fn housekeep(&self, grace: Option<Duration>) {
        let interval = grace.map_or(WATCH_INTERVAL, |g| {
            (g / 4).clamp(Duration::from_millis(50), WATCH_INTERVAL)
        });
        let mut strikes = 0;
        let mut st = self.state();
        while !st.stopping {
            st = self
                .changed
                .wait_timeout_while(st, interval, |s| !s.stopping)
                .unwrap_or_else(PoisonError::into_inner)
                .0;
            if st.stopping {
                return;
            }
            let now = Instant::now();
            st.reaped.retain(|_, (_, until)| *until > now);
            st.closing.retain(|c| !settled(c));
            let (Some(grace), Some(idle)) = (grace, st.idle_since) else {
                strikes = 0;
                continue;
            };
            if now.saturating_duration_since(idle) < grace {
                continue;
            }
            let owner = st.owner;
            if let Some(owner) = owner {
                drop(st);
                let alive = pty::proc::is_alive(owner);
                st = self.state();
                if alive || st.conn.is_some() {
                    strikes = 0;
                    continue;
                }
                strikes += 1;
                if strikes < 2 {
                    continue;
                }
            }
            note(&format!(
                "소유 서버(pid={owner:?})가 없은 지 {}초가 넘었다 — 패널 {}개를 닫고 내려간다",
                grace.as_secs_f32(),
                st.panes.len()
            ));
            st.stopping = true;
        }
    }

    /// 만드는 중인 것을 기다린 뒤 모든 패널을 닫고, 닫기가 끝나기를 기다린다.
    fn close_all(&self) {
        let deadline = Instant::now() + SPAWN_SETTLE;
        let mut st = self.state();
        while st.panes.values().any(|s| s.pty.is_none()) {
            let left = deadline.saturating_duration_since(Instant::now());
            if left.is_zero() {
                break;
            }
            st = self
                .changed
                .wait_timeout(st, left)
                .unwrap_or_else(PoisonError::into_inner)
                .0;
        }
        for (_, slot) in std::mem::take(&mut st.panes) {
            slot.gate.set(false);
            if let Some(pty) = slot.pty {
                st.close_pty(pty, CloseKind::Hangup);
            }
        }
        st.reaped.clear();
        let closing = std::mem::take(&mut st.closing);
        drop(st);
        #[cfg(windows)]
        drop(lock(&self.pool).take()); // 안 쓴 의사 콘솔도 닫는다
        let deadline = Instant::now() + CLOSE_SETTLE;
        for c in closing {
            let left = || deadline.saturating_duration_since(Instant::now());
            c.ticket.wait(Some(left()));
            if c.pty.wait(left()).is_none() {
                c.pty.kill();
                c.pty.wait(Duration::from_millis(500));
            }
        }
    }

    fn close_links(&self) {
        let links = std::mem::take(&mut self.state().links);
        let links: Vec<_> = links.iter().filter_map(Weak::upgrade).collect();
        for l in &links {
            l.finish();
        }
        for l in &links {
            l.wait_finished(Duration::from_millis(500));
            l.kill();
        }
    }
}

/// 다 닫혔나. POSIX 에서 SIGHUP 을 무시하는 셸은 유예 뒤 SIGKILL 한다.
fn settled(c: &Closing) -> bool {
    let gone = c.pty.reap().is_some();
    let age = c.since.elapsed();
    if cfg!(unix) && !gone && age > HANGUP_GRACE {
        c.pty.kill();
    }
    (gone && c.ticket.wait(Some(Duration::ZERO))) || age > Duration::from_secs(30)
}

fn spawned(pane: PaneId, pty: &Pty) -> ToServer {
    ToServer::Spawned {
        pane,
        pid: Some(pty.pid()),
        tree: pty.tree_capable(),
        fwdq: pty.forwards_queries(),
    }
}

/// 패널 하나의 일꾼.
#[derive(Clone)]
struct Worker {
    shared: Arc<Shared>,
    pane: PaneId,
    generation: u64,
    gate: Arc<Gate>,
    queued: Arc<AtomicUsize>,
}

impl Worker {
    fn run(self, spec: &SpawnSpec, cols: u16, rows: u16, inbox: &Receiver<Op>) {
        let Some(pty) = self.create(spec, cols, rows) else {
            return;
        };
        // 줄은 패널이 표에서 빠질 때 닫힌다.
        while let Ok(op) = inbox.recv() {
            match op {
                Op::Input(data) => {
                    let _ = pty.write(&data); // 닫힌 패널이면 버린다
                    self.queued.fetch_sub(data.len(), Ordering::SeqCst);
                }
                Op::Resize {
                    cols,
                    rows,
                    pixels,
                    ack,
                } => {
                    if let Some(slot) = self.shared.state().slot(self.pane, self.generation) {
                        (slot.cols, slot.rows) = (cols, rows);
                    }
                    if pty.set_winsize(rows, cols, pixels)
                        && let Some((switch, link)) = ack
                    {
                        let st = self.shared.state();
                        if st.conn.as_ref().is_some_and(|c| Arc::ptr_eq(c, &link)) {
                            let pane = self.pane;
                            st.send(&ToServer::ResizeAck { pane, switch });
                        }
                    }
                }
                Op::Signal(how) => self.shared.signal(self.pane, how),
                Op::Close => self.shared.close_pane(self.pane),
            }
        }
    }

    /// 띄우고 표에 올린다. 못 띄웠거나 그 사이 내려가기로 했으면 `None`.
    fn create(&self, spec: &SpawnSpec, cols: u16, rows: u16) -> Option<Pty> {
        let shared = &self.shared;
        let made = {
            let _turn = lock(&shared.spawn_turn);
            if shared.state().stopping {
                Err(None)
            } else {
                shared.make(spec, cols, rows).map_err(Some)
            }
        };
        let made = made.and_then(|pty| match pty.take_reader() {
            Some(reader) => Ok((pty, reader)),
            None => Err(Some(io::Error::other("읽기 반쪽을 못 뗐다"))),
        });
        let mut st = shared.state();
        let result = match made {
            Ok((pty, reader)) if !st.stopping => self.enlist(&mut st, &pty, reader).map(|()| pty),
            Ok((pty, _)) => {
                st.close_pty(pty, CloseKind::Terminate); // 내려가는 중 — 고아를 안 남긴다
                Err(None)
            }
            Err(e) => Err(e),
        };
        if let Err(why) = &result {
            st.panes.remove(&self.pane);
            if let Some(e) = why {
                note(&format!("패널 {} 을 못 띄웠다: {e}", self.pane));
                st.send(&ToServer::Exit {
                    pane: self.pane,
                    status: None,
                    error: Some(e.to_string()),
                });
            }
        }
        drop(st);
        shared.changed.notify_all(); // 내려가는 쪽이 자리 잡기를 기다린다
        result.ok()
    }

    fn enlist(
        &self,
        st: &mut State,
        pty: &Pty,
        reader: PtyReader,
    ) -> Result<(), Option<io::Error>> {
        let (me, held) = (self.clone(), pty.clone());
        let thread = std::thread::Builder::new()
            .name(format!("ptyhost-read-{}", self.pane))
            .spawn(move || me.read_loop(&held, reader));
        if let Err(e) = thread {
            st.close_pty(pty.clone(), CloseKind::Terminate);
            return Err(Some(e));
        }
        if let Some(slot) = st.slot(self.pane, self.generation) {
            slot.pty = Some(pty.clone());
        }
        // 읽기 스레드는 이 잠금을 못 얻어 기다린다 — `spawned` 가 첫 출력보다 먼저다.
        st.send(&spawned(self.pane, pty));
        Ok(())
    }

    fn read_loop(&self, pty: &Pty, mut reader: PtyReader) {
        let mut buf = vec![0u8; 64 * 1024];
        loop {
            self.gate.wait_open();
            let conn = self.shared.state().conn.clone();
            if let Some(conn) = conn {
                conn.wait_below(SEND_HIGH_WATER);
            }
            match reader.read(&mut buf) {
                Ok(n) if n > 0 => self.shared.output(self.pane, self.generation, &buf[..n]),
                _ => break,
            }
        }
        drop(reader);
        let status = pty.wait(REAP_WAIT);
        let mut st = self.shared.state();
        if st.slot(self.pane, self.generation).is_none() {
            return; // 서버가 닫았다 — `exit` 를 안 보낸다
        }
        st.panes.remove(&self.pane);
        st.send(&ToServer::Exit {
            pane: self.pane,
            status: status.map(|s| exit_to_wire(s, cfg!(windows))),
            error: None,
        });
        st.close_pty(pty.clone(), CloseKind::Hangup);
        let until = Instant::now() + REAPED_GRACE;
        st.reaped.insert(self.pane, (pty.clone(), until));
    }
}

impl Shared {
    fn make(&self, spec: &SpawnSpec, cols: u16, rows: u16) -> io::Result<Pty> {
        let env: Option<pty::Env> = spec
            .env
            .as_ref()
            .map(|vars| vars.iter().map(|(k, v)| (k, v)).collect());
        let cwd = spec.cwd.as_deref();
        #[cfg(windows)]
        if let Some(pool) = lock(&self.pool).as_ref() {
            return pool.spawn(&spec.argv, cols, rows, cwd, env.as_ref());
        }
        pty::spawn(&spec.argv, cols, rows, cwd, env.as_ref())
    }
}
