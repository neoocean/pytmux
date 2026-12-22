//! 연결 하나 — 쓰기는 한 줄로 서고, 송신이 밀린 클라는 떼어 낸다.
//!
//! 정본은 `write_lock` 으로 한 writer 의 쓰기를 직렬화하고, 밀린 바이트가 8MiB 를 넘거나 쓰기가 5초를
//! 넘으면 그 클라를 떨군다(`_flush_to_client`·`_drop_slow_client`). 여기서는 연결마다 쓰기 스레드가
//! 하나 있고 [`ClientWriter::send`] 는 줄에 넣기만 한다 — 코어 스레드가 느린 클라를 기다리지 않는다.
//!
//! **의도한 차이**: 5초는 「한 배치 전체」가 아니라 「한 바이트도 못 나간 시간」이다. 느려도 조금씩
//! 받는 클라는 8MiB 상한까지 살려 둔다.

use std::collections::VecDeque;
use std::io::{BufReader, Write};
use std::net::Shutdown;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

use proto::framing::read_frame;
use proto::message::MAX_FRAME;
use proto::transport::Stream;
use serde_json::{Map, Value};

use super::lock;
use super::wire::encode_frame;

/// 송신 대기 상한(정본 `_CLIENT_WRITE_HIGH_WATER`). 이미 이만큼 밀렸으면 다음 프레임에서 떼어 낸다.
pub const WRITE_HIGH_WATER: usize = 8 * 1024 * 1024;
/// 한 바이트도 못 내보낸 채 견디는 시간(정본 `_CLIENT_WRITE_TIMEOUT`).
pub const WRITE_TIMEOUT: Duration = Duration::from_secs(5);
/// 다 보내고 닫을 때 상대가 먼저 닫기를 기다리는 시간. 받지 않은 바이트를 남긴 채 닫으면 RST 가
/// 나가 방금 보낸 `bye` 가 사라진다.
const LINGER: Duration = Duration::from_millis(500);
/// 한 번의 쓰기로 합치는 크기.
const COALESCE: usize = 64 * 1024;

/// 상대가 누구인가.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PeerInfo {
    /// 같은 상자인가(정본 `issue_pane_context.local_transport` — Unix 소켓이거나 루프백 주소).
    pub local: bool,
}

impl PeerInfo {
    pub(crate) fn of(stream: &Stream) -> Self {
        let local = match stream {
            #[cfg(unix)]
            Stream::Unix(_) => true,
            Stream::Tcp(s) => s
                .peer_addr()
                .is_ok_and(|a| a.ip().to_canonical().is_loopback()),
        };
        Self { local }
    }
}

/// 핸드셰이크를 지났고 아직 아무 응답도 안 나간 연결. 버리면 답 없이 닫힌다.
#[derive(Debug)]
pub struct PendingConn {
    stream: Stream,
    pub peer: PeerInfo,
}

impl PendingConn {
    pub(crate) fn new(stream: Stream, peer: PeerInfo) -> Self {
        Self { stream, peer }
    }

    /// 한 번 답하고 닫는다(`list`·`control`·`kill-server` …). 보냈으면 참.
    pub fn reply_and_close(mut self, value: &Value) -> bool {
        let Ok(frame) = encode_frame(value) else {
            return false;
        };
        let _ = self.stream.set_write_timeout(Some(WRITE_TIMEOUT));
        let sent = self.stream.write_all(&frame).is_ok();
        let _ = shutdown_write(&self.stream);
        sent
    }

    /// 클라로 받아들인다. `server_caps` 가 이 연결의 **첫 프레임**으로 나간다 — 클라는 첫 프레임일
    /// 때만 광고를 믿으므로, 쓰기 손잡이를 얻는 길이 이것뿐이다.
    pub fn admit(self, server_caps: &Value) -> std::io::Result<(ClientWriter, ClientReader)> {
        let first = encode_frame(server_caps).map_err(std::io::Error::other)?;
        self.stream.set_read_timeout(None)?;
        self.stream.set_write_timeout(Some(WRITE_TIMEOUT))?;
        let read_half = self.stream.try_clone()?;
        let write_half = self.stream.try_clone()?;
        let shared = Arc::new(Shared {
            out: Mutex::new(Out::default()),
            changed: Condvar::new(),
            stream: self.stream,
        });
        let writer = ClientWriter {
            handle: Arc::new(Handle(shared.clone())),
        };
        writer
            .send_frame(first)
            .map_err(|e| std::io::Error::other(e.to_string()))?;
        let for_thread = shared.clone();
        std::thread::Builder::new()
            .name("client-write".into())
            .spawn(move || write_loop(&for_thread, write_half))?;
        Ok((
            writer,
            ClientReader {
                inner: BufReader::with_capacity(64 * 1024, read_half),
                shared,
            },
        ))
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SendError {
    /// 이미 닫혔다.
    Closed,
    /// 상한보다 밀려 있어 방금 떼어 냈다.
    Overflow {
        buffered: usize,
    },
    Encode(String),
}

impl std::fmt::Display for SendError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Closed => write!(f, "연결이 닫혔다"),
            Self::Overflow { buffered } => {
                write!(f, "송신 버퍼 {buffered}B > 상한 {WRITE_HIGH_WATER}B")
            }
            Self::Encode(e) => write!(f, "프레임을 못 만들었다: {e}"),
        }
    }
}

impl std::error::Error for SendError {}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
enum Phase {
    #[default]
    Open,
    /// 줄에 선 것까지 보내고 닫는다.
    Draining,
    Closed,
}

#[derive(Debug, Default)]
struct Out {
    queue: VecDeque<Arc<[u8]>>,
    /// 줄에 섰거나 쓰는 중인 바이트.
    bytes: usize,
    phase: Phase,
    reader_done: bool,
    why: Option<String>,
}

#[derive(Debug)]
struct Shared {
    out: Mutex<Out>,
    changed: Condvar,
    stream: Stream,
}

impl Shared {
    fn kill(&self, why: Option<String>) {
        {
            let mut out = lock(&self.out);
            if out.phase == Phase::Closed {
                return;
            }
            out.phase = Phase::Closed;
            out.queue.clear();
            out.bytes = 0;
            out.why = why;
        }
        let _ = self.stream.shutdown(); // 읽기 스레드도 깨어난다.
        self.changed.notify_all();
    }

    fn drain(&self) {
        let mut out = lock(&self.out);
        if out.phase == Phase::Open {
            out.phase = Phase::Draining;
            self.changed.notify_all();
        }
    }
}

/// 손잡이가 모두 사라지면 남은 것을 보내고 닫는다.
#[derive(Debug)]
struct Handle(Arc<Shared>);
impl Drop for Handle {
    fn drop(&mut self) {
        self.0.drain();
    }
}

/// 쓰기 절반. 복제해도 같은 줄이다. 마지막 복제본이 사라지면 [`Self::close_after_flush`] 와 같다.
#[derive(Debug, Clone)]
pub struct ClientWriter {
    handle: Arc<Handle>,
}

impl ClientWriter {
    fn shared(&self) -> &Shared {
        &self.handle.0
    }

    pub fn send<T: serde::Serialize>(&self, value: &T) -> Result<(), SendError> {
        self.send_frame(encode_frame(value).map_err(|e| SendError::Encode(e.to_string()))?)
    }

    /// 이미 프레임으로 만든 바이트(여러 프레임을 이어 붙인 것도 된다)를 줄에 세운다. 같은 바이트를
    /// 여러 클라에 보낼 때는 `Arc<[u8]>` 를 복제해 준다. 넣은 차례대로 나가고 사이에 안 끼어든다.
    pub fn send_frame(&self, frame: impl Into<Arc<[u8]>>) -> Result<(), SendError> {
        let frame = frame.into();
        let shared = self.shared();
        let buffered = {
            let mut out = lock(&shared.out);
            if out.phase != Phase::Open {
                return Err(SendError::Closed);
            }
            if out.bytes <= WRITE_HIGH_WATER {
                out.bytes += frame.len();
                out.queue.push_back(frame);
                shared.changed.notify_all();
                return Ok(());
            }
            out.bytes
        };
        let err = SendError::Overflow { buffered };
        shared.kill(Some(err.to_string()));
        Err(err)
    }

    pub fn queued_bytes(&self) -> usize {
        lock(&self.shared().out).bytes
    }

    /// 밀린 것이 `limit` 이하가 될 때까지 기다린다(정본의 `drain` 자리 — 큰 그림 조각을 보낼 때).
    /// 코어 스레드에서 부르지 않는다. 시한이 지나거나 닫혔으면 거짓.
    pub fn wait_below(&self, limit: usize, timeout: Duration) -> bool {
        let shared = self.shared();
        let (out, _) = shared
            .changed
            .wait_timeout_while(lock(&shared.out), timeout, |o| {
                o.phase != Phase::Closed && o.bytes > limit
            })
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        out.phase != Phase::Closed && out.bytes <= limit
    }

    pub fn is_open(&self) -> bool {
        lock(&self.shared().out).phase == Phase::Open
    }

    /// 쓰기 쪽이 스스로 끊은 사유(느린 클라·쓰기 실패). 진단 한 줄로 남길 값이다.
    pub fn close_reason(&self) -> Option<String> {
        lock(&self.shared().out).why.clone()
    }

    /// 지금 끊는다. 줄에 선 것은 버린다.
    pub fn close(&self) {
        self.shared().kill(None);
    }

    /// 줄에 선 것까지 보내고 끊는다(`bye` 뒤).
    pub fn close_after_flush(&self) {
        self.shared().drain();
    }
}

fn write_loop(shared: &Shared, mut stream: Stream) {
    loop {
        let batch = {
            let mut out = lock(&shared.out);
            loop {
                if out.phase == Phase::Closed {
                    return;
                }
                if let Some(first) = out.queue.pop_front() {
                    break take_batch(first, &mut out.queue);
                }
                if out.phase == Phase::Draining {
                    drop(out);
                    finish(shared, &stream);
                    return;
                }
                out = shared
                    .changed
                    .wait(out)
                    .unwrap_or_else(std::sync::PoisonError::into_inner);
            }
        };
        // 조각으로 써야 시한이 «조금도 못 나갔다» 를 잰다. 한 번의 큰 쓰기는 Windows 에서 다 나갈
        // 때까지 안 돌아온다.
        for chunk in batch.chunks(COALESCE) {
            if let Err(e) = stream.write_all(chunk) {
                let why = if proto::framing::is_timeout(&e) {
                    format!("{}초 동안 한 바이트도 못 보냈다", WRITE_TIMEOUT.as_secs())
                } else {
                    format!("쓰기 실패: {e}")
                };
                shared.kill(Some(why));
                return;
            }
            let mut out = lock(&shared.out);
            out.bytes = out.bytes.saturating_sub(chunk.len());
            shared.changed.notify_all();
        }
    }
}

/// 작은 프레임들을 한 번의 쓰기로 합친다 — 클라가 한 화면을 반쪽으로 보는 일을 줄인다.
fn take_batch(first: Arc<[u8]>, queue: &mut VecDeque<Arc<[u8]>>) -> Arc<[u8]> {
    let fits = |have: usize, q: &VecDeque<Arc<[u8]>>| {
        q.front().is_some_and(|f| have + f.len() <= COALESCE)
    };
    if !fits(first.len(), queue) {
        return first;
    }
    let mut all = first.to_vec();
    while fits(all.len(), queue) {
        if let Some(next) = queue.pop_front() {
            all.extend_from_slice(&next);
        }
    }
    all.into()
}

fn finish(shared: &Shared, stream: &Stream) {
    let _ = shutdown_write(stream);
    let deadline = Instant::now() + LINGER;
    let mut out = lock(&shared.out);
    while !out.reader_done && out.phase != Phase::Closed {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            break;
        }
        out = shared
            .changed
            .wait_timeout(out, left)
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .0;
    }
    drop(out);
    shared.kill(None);
}

fn shutdown_write(stream: &Stream) -> std::io::Result<()> {
    match stream {
        #[cfg(unix)]
        Stream::Unix(s) => s.shutdown(Shutdown::Write),
        Stream::Tcp(s) => s.shutdown(Shutdown::Write),
    }
}

/// 읽기 절반. 연결 스레드가 돈다.
#[derive(Debug)]
pub struct ClientReader {
    inner: BufReader<Stream>,
    shared: Arc<Shared>,
}

impl ClientReader {
    /// 다음 메시지. 끊겼거나 프레임이 깨졌으면 `None` — 그때 연결을 정리한다. 객체가 아닌 JSON 은
    /// 건너뛴다(정본: 프레임 하나가 연결을 끊지 않게).
    #[allow(clippy::should_implement_trait)]
    pub fn next(&mut self) -> Option<Map<String, Value>> {
        loop {
            match read_frame(&mut self.inner, MAX_FRAME) {
                Ok(Value::Object(map)) => return Some(map),
                Ok(_) => {}
                Err(_) => {
                    self.mark_done();
                    return None;
                }
            }
        }
    }

    fn mark_done(&self) {
        lock(&self.shared.out).reader_done = true;
        self.shared.changed.notify_all();
    }
}

impl Drop for ClientReader {
    fn drop(&mut self) {
        self.mark_done();
    }
}
