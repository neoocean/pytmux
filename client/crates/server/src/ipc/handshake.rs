//! 첫 프레임의 검사 — 정본 `serverio.handle_client` 의 접속 구간.
//!
//! 차례(바꾸지 않는다): 연결 수 → 크기·시한 → 객체인가 → proto → Unix 피어 uid → 토큰 →
//! (코어의 이른 거절) → resume 게이트 → 요청 종류 → host 게이트.
//!
//! 여기서 끝나는 것: 거절 응답 셋(`proto_mismatch`·`auth_failed`·`cold_restart_owner_changed`). 나머지는
//! [`FirstFrame`] 으로 코어에 넘긴다.

use std::collections::BTreeSet;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use proto::message::{HANDSHAKE_MAX_FRAME, MAX_H, MAX_W, MIN_H, MIN_W, PROTO_VERSION};
use proto::transport::Stream;
use serde_json::{Map, Value, json};

use super::boot::ServerCore;
use super::conn::{PeerInfo, PendingConn};
use super::keeper::Keeper;
use super::lock;
use super::wire::{cell_px, clamp_dim, constant_time_eq, read_frame_by};

/// 광고한 능력의 개수 상한(정본 `_MAX_CAPS`).
pub const MAX_CAPS: usize = 64;

/// 핸드셰이크의 상한들. 값은 정본과 같고, 시험만 줄여서 쓴다.
#[derive(Debug, Clone, Copy)]
pub struct Limits {
    /// 인증 전 동시 연결 수. 인증한 클라는 안 센다.
    pub max_preauth: usize,
    /// 첫 프레임을 다 받을 때까지의 전체 시한.
    pub handshake: Duration,
    pub resume_gate: Duration,
    pub host_gate: Duration,
}

impl Default for Limits {
    fn default() -> Self {
        Self {
            max_preauth: 128,
            handshake: Duration::from_secs(10),
            resume_gate: Duration::from_secs(30),
            host_gate: Duration::from_secs(2),
        }
    }
}

/// 한 번 열리면 닫히지 않는 문.
#[derive(Debug)]
pub struct Gate {
    open: Mutex<bool>,
    changed: Condvar,
}

impl Gate {
    pub fn new(open: bool) -> Self {
        Self {
            open: Mutex::new(open),
            changed: Condvar::new(),
        }
    }

    pub fn open(&self) {
        *lock(&self.open) = true;
        self.changed.notify_all();
    }

    pub fn is_open(&self) -> bool {
        *lock(&self.open)
    }

    /// 열릴 때까지 기다린다. 시한 안에 안 열렸으면 거짓.
    pub fn wait(&self, timeout: Duration) -> bool {
        *self
            .changed
            .wait_timeout_while(lock(&self.open), timeout, |open| !*open)
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .0
    }
}

/// `hello` 에서 읽은 것.
#[derive(Debug, Clone, PartialEq)]
pub struct HelloInfo {
    pub cols: u16,
    pub rows: u16,
    /// 붙을 세션 이름. 없거나 문자열이 아니면 `None`(기본 세션).
    pub session: Option<String>,
    /// 모호폭 글자를 두 칸으로 보는 단말인가. 칸이 없으면 거짓이다 — 「현행 유지」가 아니다.
    pub ambig_wide: bool,
    /// 클라가 알아듣는 확장. 여기 있는 것만 보낸다.
    pub caps: BTreeSet<String>,
    pub cell_px: Option<(u16, u16)>,
    pub raw: Map<String, Value>,
}

impl HelloInfo {
    fn from_msg(raw: Map<String, Value>) -> Self {
        let text = |k: &str| raw.get(k).and_then(Value::as_str);
        Self {
            cols: clamp_dim(raw.get("cols"), MIN_W, MAX_W, 80),
            rows: clamp_dim(raw.get("rows"), MIN_H, MAX_H, 24),
            session: text("session").map(str::to_owned),
            ambig_wide: text("ambig") == Some("wide"),
            caps: raw
                .get("caps")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .take(MAX_CAPS)
                .filter_map(|c| c.as_str().map(str::to_owned))
                .collect(),
            cell_px: cell_px(&raw),
            raw,
        }
    }
}

/// 검사를 다 지난 첫 요청.
#[derive(Debug, Clone, PartialEq)]
pub enum FirstFrame {
    /// 클라가 붙는다. [`PendingConn::admit`] 으로 받는다.
    Hello(Box<HelloInfo>),
    /// `{"t":"list","sessions":[{name,windows,panes}…]}` 로 답한다.
    List,
    /// `{"t":"ok"}` 로 답하고 내려간다. `evicting` 이면 다음 서버가 부탁한 것이라 Claude 세션
    /// 기록을 보존한다(정본 `sessionrestore.stopping(…, "preserve")`).
    KillServer { evicting: bool },
    /// `{"t":"ok","result":…}` 로 답한다.
    Control { line: String },
    /// [`cold_ready_reply`] 로 답한다.
    ColdRestartReady,
    /// `{"t":"ok"}` 로 답하고 완전 재시작으로 내려간다. pid 가 나인지는 이미 확인했다.
    ColdRestartStop,
    /// 패널 조회 · 이슈 · Claude 도우미 요청. 모르는 `t` 면 답 없이 닫는다(연결을 버리면 된다).
    Other { t: String, msg: Map<String, Value> },
}

/// 핸드셰이크를 지난 연결 하나.
#[derive(Debug)]
pub struct Incoming {
    pub first: FirstFrame,
    pub conn: PendingConn,
}

/// `cold-restart-ready` 의 답.
pub fn cold_ready_reply() -> Value {
    json!({"t": "cold-restart-ready", "pid": std::process::id()})
}

/// 접속을 받는 쪽이 함께 보는 상태.
pub(crate) struct Door {
    pub core: Arc<dyn ServerCore>,
    pub token: Option<String>,
    pub limits: Limits,
    pub running: AtomicBool,
    pub resume_gate: Gate,
    pub host_gate: Gate,
    pub preauth: AtomicUsize,
    pub keeper: Keeper,
}

impl Door {
    pub fn running(&self) -> bool {
        self.running.load(Ordering::SeqCst)
    }

    /// 더 받지 않는다. 붙잡힌 연결을 풀어 준다 — 그들은 `running` 을 보고 끊는다.
    pub fn stop(&self) {
        self.running.store(false, Ordering::SeqCst);
        self.resume_gate.open();
        self.host_gate.open();
    }

    fn wait_host_gate(&self) -> bool {
        if !self.host_gate.wait(self.limits.host_gate) {
            // 정본과 같이 그냥 간다 — 이 기동의 첫 패널은 재시작을 못 견딘다.
            self.core.log(
                "host_gate_timeout",
                &format!(
                    "pty-host not connected within {}s; this attach spawns in-process",
                    self.limits.host_gate.as_secs_f32()
                ),
            );
        }
        self.running()
    }
}

/// 인증 전 자리 하나. 놓으면 자리가 난다.
pub(crate) struct PreauthSlot(Arc<Door>);

impl PreauthSlot {
    pub fn take(door: &Arc<Door>) -> Option<Self> {
        let slot = Self(door.clone());
        // 넘치면 `slot` 이 사라지며 되돌린다.
        (door.preauth.fetch_add(1, Ordering::SeqCst) < door.limits.max_preauth).then_some(slot)
    }
}

impl Drop for PreauthSlot {
    fn drop(&mut self) {
        self.0.preauth.fetch_sub(1, Ordering::SeqCst);
    }
}

/// 연결 하나를 끝까지 맡는다(연결 스레드가 부른다).
pub(crate) fn serve(door: &Arc<Door>, slot: PreauthSlot, mut stream: Stream) {
    let deadline = Instant::now() + door.limits.handshake;
    let first = read_frame_by(&mut stream, HANDSHAKE_MAX_FRAME, deadline);
    drop(slot); // 세는 것은 첫 프레임을 읽는 동안뿐이다.
    let Some(Value::Object(msg)) = first else {
        return;
    };
    let uid_ok = peer_uid(&stream).is_none_or(|uid| uid == super::env::current_uid());
    let peer = PeerInfo::of(&stream);
    let conn = PendingConn::new(stream, peer);

    if !proto_matches(msg.get("proto")) {
        conn.reply_and_close(
            &json!({"t": "error", "error": "proto_mismatch", "server_proto": PROTO_VERSION}),
        );
        return;
    }
    if !uid_ok {
        conn.reply_and_close(&json!({"t": "error", "error": "auth_failed"}));
        return;
    }
    if let Some(expected) = &door.token {
        let given = msg.get("token").and_then(Value::as_str);
        if !given.is_some_and(|t| constant_time_eq(t, expected)) {
            // 토큰 파일이 OS 정리 작업에 지워졌을 수 있다 — 같은 토큰을 곧 다시 게시한다(pytmux-543).
            door.keeper.heal_soon("auth_failed");
            conn.reply_and_close(&json!({"t": "error", "error": "auth_failed"}));
            return;
        }
    }

    let t = msg.get("t").and_then(Value::as_str).unwrap_or("").to_owned();
    if let Some(reply) = door.core.reject_before_gate(&t, &msg, peer) {
        conn.reply_and_close(&reply);
        return;
    }
    // 복원 전에 hello 가 기본 세션을 만들면 살아 있는 패널 채택을 건너뛴다(pytmux-663). 종료 요청은
    // 지나간다 — 복원 중에도 새 서버가 앞 주인을 내보낼 수 있어야 한다.
    if !door.resume_gate.is_open() && !matches!(t.as_str(), "kill-server" | "cold-restart-stop") {
        door.resume_gate.wait(door.limits.resume_gate);
        if !door.running() {
            return;
        }
    }

    let first = match t.as_str() {
        "list" => FirstFrame::List,
        "cold-restart-ready" => {
            if door.token.is_none() || !door.wait_host_gate() {
                return;
            }
            FirstFrame::ColdRestartReady
        }
        "cold-restart-stop" => {
            let mine = msg.get("pid").and_then(Value::as_u64) == Some(std::process::id().into());
            if door.token.is_none() || !mine || !door.running() {
                conn.reply_and_close(&json!({"t": "error", "error": "cold_restart_owner_changed"}));
                return;
            }
            FirstFrame::ColdRestartStop
        }
        "kill-server" => FirstFrame::KillServer {
            evicting: msg.get("reason").and_then(Value::as_str) == Some(super::evict::REASON),
        },
        "control" | "hello" if !door.wait_host_gate() => return,
        "control" => FirstFrame::Control {
            line: msg
                .get("line")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_owned(),
        },
        "hello" => FirstFrame::Hello(Box::new(HelloInfo::from_msg(msg))),
        _ => FirstFrame::Other { t, msg },
    };
    door.core.handle(Incoming { first, conn });
}

/// 칸이 없으면(옛 클라) 통과한다. 파이썬의 `!=` 처럼 `1.0`·`true` 도 1 이다.
fn proto_matches(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => true,
        Some(Value::Bool(b)) => u32::from(*b) == PROTO_VERSION,
        Some(Value::Number(n)) => n.as_f64() == Some(PROTO_VERSION.into()),
        Some(_) => false,
    }
}

/// Unix 소켓 상대의 uid. 알 수 없으면 `None` — 통과시킨다(파일 권한과 토큰이 먼저 막는다).
#[cfg(any(target_os = "linux", target_os = "android"))]
fn peer_uid(stream: &Stream) -> Option<u32> {
    use std::os::fd::AsRawFd;
    let Stream::Unix(s) = stream else {
        return None; // TCP 에 물으면 Linux 는 오류 대신 uid 0 을 준다.
    };
    let mut cred = libc::ucred {
        pid: 0,
        uid: 0,
        gid: 0,
    };
    let mut len = size_of::<libc::ucred>() as libc::socklen_t;
    // SAFETY: 살아 있는 소켓과, 길이가 맞는 출력 버퍼다.
    let rc = unsafe {
        libc::getsockopt(
            s.as_raw_fd(),
            libc::SOL_SOCKET,
            libc::SO_PEERCRED,
            (&raw mut cred).cast(),
            &mut len,
        )
    };
    (rc == 0).then_some(cred.uid)
}

#[cfg(all(unix, not(any(target_os = "linux", target_os = "android"))))]
fn peer_uid(stream: &Stream) -> Option<u32> {
    use std::os::fd::AsRawFd;
    let Stream::Unix(s) = stream else {
        return None;
    };
    let (mut uid, mut gid) = (0, 0);
    // SAFETY: 살아 있는 소켓과 유효한 출력 포인터다.
    let rc = unsafe { libc::getpeereid(s.as_raw_fd(), &mut uid, &mut gid) };
    (rc == 0).then_some(uid)
}

#[cfg(not(unix))]
fn peer_uid(_stream: &Stream) -> Option<u32> {
    None
}
