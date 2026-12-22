//! 앞 주인 거두기 — 정본 `_evict_previous_owner`·`_finish_eviction`(pytmux-435).
//!
//! 한 엔드포인트에는 서버가 하나다. 새 서버가 이름을 가져가면 앞 서버는 아무도 못 붙는 채로 계속
//! 돈다. 그래서 두 걸음으로 거둔다.
//!
//! 1. bind **앞** — [`ask`]. pid 파일이 가리키는 산 서버에 `kill-server` 를 부탁한다. bind 뒤에 하면
//!    그 요청은 나에게 온다.
//! 2. listen **뒤** — [`Pending::finish`]. 물러나는지 지켜보고, 안 물러나면 정체를 확인한 **그 pid
//!    하나만** 끝낸다. bind 앞에서 기다리면 붙는 클라의 기동 예산(4초)을 넘긴다.
//!
//! ⛔ 이름으로 찾지 않는다. 프로세스 그룹·자식 트리로 넓히지 않는다. 확인하지 못하면 두고 본다 —
//! pid 파일이 낡아 그 번호를 남의 프로세스가 쓰고 있을 수 있다.

use std::io::Write;
use std::time::{Duration, Instant};

use proto::endpoint::Endpoint;
use proto::message::{MAX_FRAME, PROTO_VERSION};
use proto::transport::Stream;
use serde_json::{Value, json};

use super::endpoint::EndpointPaths;
use super::publish;
use super::wire::{encode_frame, read_frame_by};

/// 앞 서버가 「퇴거」임을 아는 `reason`(그때 세션 기록을 보존한다).
pub const REASON: &str = "evict-previous-owner";
/// 부탁의 답을 기다리는 시한. 답을 못 하는 서버가 거두려는 바로 그 부류라 꼭 있어야 한다.
pub const ASK_TIMEOUT: Duration = Duration::from_secs(2);
/// 물러나기를 지켜보는 시간. 질서 있는 종료의 실측은 2.3~3.7초다.
pub const GRACE: Duration = Duration::from_secs(8);

/// 프로세스의 신원 — 같은 pid 라도 다시 쓰인 번호면 다르다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProcIdentity {
    pub image: String,
    /// 생성 시각(Windows FILETIME 64비트).
    pub created: u64,
}

/// 프로세스 조회와 종료. `pty` 크레이트의 함수를 이어 붙인다.
pub trait ProcInspect: Send + Sync {
    /// 살아 있나. 모르면 `None`(권한이 없어 못 여는 프로세스 등) — 살아 있는 것으로 다룬다.
    fn alive(&self, pid: u32) -> Option<bool>;
    /// 명령줄 전체. 못 읽으면 `None`.
    fn command_line(&self, pid: u32) -> Option<String>;
    /// Windows 의 신원. Unix 는 `None`.
    fn identity(&self, pid: u32) -> Option<ProcIdentity>;
    /// **그 pid 하나만** 강제로 끝낸다. 보냈으면 참.
    ///
    /// Windows: `expected` 가 없으면 하지 않는다. 있으면 핸들 하나로 신원 비교와 종료를 함께 한다
    /// (정본 `win_terminate_matching`). Unix: `kill(pid, SIGKILL)` — `killpg` 가 아니다.
    fn terminate(&self, pid: u32, expected: Option<&ProcIdentity>) -> bool;
}

/// [`ask`] 의 결과.
#[derive(Debug)]
pub enum Asked {
    /// pid 파일이 없다.
    Nobody,
    /// 그 pid 가 나다(`execv` 재시작).
    Myself,
    /// pid 파일만 남았다.
    Stale,
    /// 부탁했다. listen 뒤에 [`Pending::finish`] 로 끝을 본다.
    Pending(Pending),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    /// 스스로 물러났다.
    Gone,
    /// 확인하고 끝냈다.
    Killed,
    /// 끝내려 했지만 살아 있다.
    Alive,
    /// 우리 것인지 확인하지 못해 건드리지 않았다.
    Unverified,
}

/// 부탁받은 앞 주인.
#[derive(Debug)]
pub struct Pending {
    pub pid: u32,
    /// 우리 프로토콜로 답했나 — 답했으면 pytmux 서버가 맞다.
    pub answered: bool,
    /// 부탁하기 **전**의 신원.
    identity: Option<ProcIdentity>,
}

/// 겨눠도 되는 번호인가. Unix 에서 0 이하는 프로세스 그룹이고, `u32` 의 큰 값은 음수로 바뀐다.
fn targetable(pid: u32) -> bool {
    pid != 0 && pid != std::process::id() && (cfg!(windows) || i32::try_from(pid).is_ok())
}

pub fn ask(paths: &EndpointPaths, procs: &dyn ProcInspect, log: &dyn Fn(&str)) -> Asked {
    let Some(pid) = publish::read_server_pid(paths) else {
        return Asked::Nobody;
    };
    if pid == std::process::id() {
        return Asked::Myself;
    }
    if !targetable(pid) || procs.alive(pid) == Some(false) {
        return Asked::Stale;
    }
    let identity = procs.identity(pid);
    let answered = exchange(
        paths,
        json!({"t": "kill-server", "reason": REASON}),
        ASK_TIMEOUT,
    )
    .is_some_and(|r| truthy(&r));
    log(&format!(
        "앞 서버 pid={pid} 에게 물러나라고 부탁했다(응답={answered}) — listen 뒤에 실제로 죽는지 지켜본다"
    ));
    Asked::Pending(Pending {
        pid,
        answered,
        identity,
    })
}

impl Pending {
    pub fn finish(self, procs: &dyn ProcInspect, grace: Duration, log: &dyn Fn(&str)) -> Outcome {
        let pid = self.pid;
        let deadline = Instant::now() + grace;
        while Instant::now() < deadline {
            if procs.alive(pid) == Some(false) {
                log(&format!("앞 서버 pid={pid} 가 질서 있게 물러났다"));
                return Outcome::Gone;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let ours = self.answered
            || procs
                .command_line(pid)
                .is_some_and(|c| c.to_lowercase().contains("pytmux"));
        if !ours || !targetable(pid) {
            log(&format!(
                "앞 서버 pid={pid} 가 안 물러났지만 «우리 것»임을 확인 못 했다 — 쏘지 않는다(pid 재사용일 수 있다)"
            ));
            return Outcome::Unverified;
        }
        if !procs.terminate(pid, self.identity.as_ref()) {
            let outcome = if procs.alive(pid) == Some(false) {
                Outcome::Gone
            } else if procs.identity(pid) != self.identity {
                Outcome::Unverified
            } else {
                Outcome::Alive
            };
            log(&format!("앞 서버 pid={pid} 를 내리지 못했다({outcome:?})"));
            return outcome;
        }
        // 종료는 비동기라 잠깐 기다려 확인한다.
        let deadline = Instant::now() + Duration::from_secs(1);
        let mut gone = procs.alive(pid) == Some(false);
        while !gone && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
            gone = procs.alive(pid) == Some(false);
        }
        log(&format!(
            "앞 서버 pid={pid} 가 부탁에 안 물러나 pid 로 내렸다(죽었나={gone})"
        ));
        if gone { Outcome::Killed } else { Outcome::Alive }
    }
}

/// 파이썬 `bool(reply)` — 빈 객체·null 은 답이 아니다.
fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// 제어 요청 한 번. 붙기부터 답까지 전체 시한이 있다(정본은 읽기 한 번마다라 조금씩 흘리는 상대에게
/// 더 매인다 — 의도한 차이).
pub(crate) fn exchange(paths: &EndpointPaths, mut req: Value, timeout: Duration) -> Option<Value> {
    let deadline = Instant::now() + timeout;
    let mut stream = connect(&paths.connect_target(), timeout)?;
    req["proto"] = json!(PROTO_VERSION);
    if let Some(token) = publish::read_token(paths) {
        req["token"] = json!(token);
    }
    let left = deadline.saturating_duration_since(Instant::now());
    stream
        .set_write_timeout(Some(left.max(Duration::from_millis(1))))
        .ok()?;
    stream.write_all(&encode_frame(&req).ok()?).ok()?;
    read_frame_by(&mut stream, MAX_FRAME, deadline)
}

/// 지금 이 엔드포인트에 누가 답하나(정본 `ipc.probe`).
pub(crate) fn probe(paths: &EndpointPaths) -> bool {
    connect(&paths.connect_target(), ASK_TIMEOUT).is_some()
}

fn connect(target: &Endpoint, timeout: Duration) -> Option<Stream> {
    match target {
        // 루프백 connect 의 상한(0.5초)은 `connect_tcp` 가 건다.
        Endpoint::Tcp { host, .. } => Stream::connect_tcp(host, target.resolve_port()?).ok(),
        Endpoint::Unix { path, .. } => {
            proto::endpoint::validate_local_socket(path).ok()?;
            // 줄이 꽉 찬 Unix 소켓의 connect 는 막힌다 — 답 못 하는 서버가 그 모양이라 시한을 건다.
            let (tx, rx) = std::sync::mpsc::channel();
            let path = path.clone();
            std::thread::Builder::new()
                .name("ipc-connect".into())
                .spawn(move || {
                    let _ = tx.send(Stream::connect_unix(&path));
                })
                .ok()?;
            rx.recv_timeout(timeout).ok()?.ok()
        }
    }
}
