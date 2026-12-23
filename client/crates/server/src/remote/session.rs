//! 상류 연결 하나의 스레드들. 읽기 스레드가 열고·hello 를 보내고·프레임을 읽는다. 쓰기 스레드가 상류로
//! 갈 것을 차례대로 쓰고 5초마다 `ping` 을 보낸다.
//!
//! 화면처럼 보는 클라에게 넘기기만 하는 프레임은 읽기 스레드가 [`Relay`] 로 끝낸다. 코어에는 상태를
//! 바꾸는 프레임만 간다 — 큰 화면을 푸는 일이 코어에 있으면 그동안 로컬 화면이 늦는다.
//!
//! 온 차례는 두 길을 합쳐서도 지킨다: 코어에 맡긴 프레임이 끝나야([`Ticket`]) 그 뒤의 프레임을 넘긴다.
//! 그래서 코어의 줄에는 한 번에 하나만 서고, 나머지는 읽지 않고 두므로 상류가 스스로 늦춘다. 받는
//! 클라가 느릴 때도 읽지 않고 기다린다.

use std::collections::VecDeque;
use std::io::Write;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use proto::framing::read_frame;
use proto::message::MAX_FRAME;
use serde_json::{Value, json};

use super::child::{self, Closer, Dial, Writer};
use super::link::{Intake, intake};
use super::notice::RemoteError;
use super::relay::{Relay, SLOW_BYTES};
use super::transport::{Hello, PING_INTERVAL};
use crate::ipc::SendError;
use crate::ipc::wire::encode_frame;
use crate::pipeline::lock;

/// 상류로 밀린 바이트의 상한. 넘으면 링크를 끊는다.
const UP_MAX: usize = 8 * 1024 * 1024;
/// 느린 클라 하나를 기다려 주는 상한.
const SLOW_WAIT: Duration = Duration::from_secs(5);

/// 상류로 가는 쪽. 코어와 링크의 스레드가 함께 쥔다.
#[derive(Default)]
pub struct Uplink {
    out: Mutex<Out>,
    more: Condvar,
}

#[derive(Default)]
struct Out {
    queue: VecDeque<Vec<u8>>,
    bytes: usize,
    closed: bool,
    closer: Option<Closer>,
}

impl Uplink {
    /// 줄에 세운다. 막지 않는다. 닫혔거나 너무 밀려 있으면 거짓이다.
    pub fn send(&self, msg: &Value) -> bool {
        let Ok(frame) = encode_frame(msg) else { return false };
        let full = {
            let mut out = lock(&self.out);
            if out.closed {
                return false;
            }
            out.bytes += frame.len();
            out.queue.push_back(frame);
            out.bytes > UP_MAX
        };
        if full {
            self.close();
        }
        self.more.notify_all();
        !full
    }

    /// 끊는다. 여는 중이면 여는 것을 그만둔다.
    pub fn close(&self) {
        let closer = {
            let mut out = lock(&self.out);
            out.closed = true;
            out.queue.clear();
            out.closer.clone()
        };
        self.more.notify_all();
        if let Some(c) = closer {
            c.close();
        }
    }

    /// 끊는 손잡이를 맡는다. 이미 닫혔으면 거짓이고, 부른 쪽이 치운다.
    pub(super) fn bind(&self, closer: Closer) -> bool {
        let mut out = lock(&self.out);
        out.closer = Some(closer);
        !out.closed
    }

    fn write_loop(&self, mut to: Writer) {
        let mut ping_at = Instant::now() + PING_INTERVAL;
        let zero = Instant::now();
        loop {
            let batch: Vec<Vec<u8>> = {
                let out = lock(&self.out);
                let wait = ping_at.saturating_duration_since(Instant::now());
                let (mut out, _) = self
                    .more
                    .wait_timeout_while(out, wait, |o| !o.closed && o.queue.is_empty())
                    .unwrap_or_else(PoisonError::into_inner);
                if out.closed {
                    return;
                }
                out.queue.drain(..).collect()
            };
            let mut all = batch.concat();
            let sent = all.len();
            if Instant::now() >= ping_at {
                ping_at = Instant::now() + PING_INTERVAL;
                let ts = zero.elapsed().as_secs_f64();
                all.extend(encode_frame(&json!({"t": "ping", "ts": ts})).unwrap_or_default());
            }
            if to.write_all(&all).and_then(|()| to.flush()).is_err() {
                // 읽기 스레드가 깨어나 끝을 알린다.
                return self.close();
            }
            let mut out = lock(&self.out);
            out.bytes = out.bytes.saturating_sub(sent);
        }
    }
}

/// 코어에 가 있는 일 하나. 버리면 그 뒤의 프레임이 나간다.
pub struct Ticket(Arc<Gate>);

impl Drop for Ticket {
    fn drop(&mut self) {
        *lock(&self.0.busy) = false;
        self.0.free.notify_all();
    }
}

#[derive(Default)]
struct Gate {
    busy: Mutex<bool>,
    free: Condvar,
}

impl Gate {
    /// 코어에 맡긴 것이 끝날 때까지 기다린다. 코어가 내려가면 표도 함께 버려진다.
    fn wait(&self) -> MutexGuard<'_, bool> {
        self.free.wait_while(lock(&self.busy), |b| *b).unwrap_or_else(PoisonError::into_inner)
    }

    fn enter(self: &Arc<Self>) -> Ticket {
        *self.wait() = true;
        Ticket(self.clone())
    }
}

/// 링크의 스레드가 코어에 하는 말.
pub enum LinkEvent {
    /// 통로가 열리고 hello 가 나갔다.
    Opened(Ticket),
    /// 못 열었다. 이것이 마지막이다.
    Failed(RemoteError),
    /// 링크의 상태를 바꾸는 프레임.
    Frame(Value, Ticket),
    /// 이 클라에 화면을 못 보냈다.
    Unsent(u64, SendError),
    /// 끊겼다. 이것이 마지막이다.
    Ended,
}

/// hello 의 재료 가운데 토큰을 뺀 것.
pub struct Greeting {
    pub cols: u16,
    pub rows: u16,
    pub ambiguous_wide: bool,
    pub cell_px: Option<(u16, u16)>,
}

/// 하류 클라에 넘길 수 있는 프레임(정본의 기능들이 상류에 광고하는 능력).
const CAPS: [&str; 3] = ["blocks", "claude", "cwd"];

/// 연결 하나를 연다. 곧바로 돌아온다.
pub fn start(
    name: &str,
    dial: Dial,
    hello: Greeting,
    up: Arc<Uplink>,
    relay: Arc<Relay>,
    tell: impl Fn(LinkEvent) + Send + 'static,
) -> std::io::Result<()> {
    let run = move || {
        let end = match connect(&dial, &hello, &up) {
            Ok(mut reader) => {
                let gate = Arc::new(Gate::default());
                tell(LinkEvent::Opened(gate.enter()));
                // 끊겼거나 스트림이 깨졌으면 정본처럼 여기서 끝내고 다시 붙는다.
                while let Ok(v) = read_frame(&mut reader, MAX_FRAME) {
                    match intake(v) {
                        Intake::Ignore => {}
                        Intake::State(v) => tell(LinkEvent::Frame(v, gate.enter())),
                        Intake::Relay(d) => {
                            drop(gate.wait());
                            let after = relay.deliver(d);
                            for (client, e) in after.failed {
                                tell(LinkEvent::Unsent(client, e));
                            }
                            for w in after.slow {
                                w.wait_below(SLOW_BYTES, SLOW_WAIT);
                            }
                        }
                    }
                }
                LinkEvent::Ended
            }
            Err(e) => LinkEvent::Failed(e),
        };
        up.close();
        let closer = lock(&up.out).closer.take();
        if let Some(c) = closer {
            c.reap();
        }
        tell(end);
    };
    std::thread::Builder::new().name(format!("remote-{name}")).spawn(run).map(drop)
}

fn connect(dial: &Dial, hello: &Greeting, up: &Arc<Uplink>) -> Result<child::Reader, RemoteError> {
    let wire = child::open(dial, up)?;
    let hello = Hello {
        cols: hello.cols,
        rows: hello.rows,
        ambiguous_wide: hello.ambiguous_wide,
        caps: &CAPS,
        cell_px: hello.cell_px,
        token: &wire.token,
    };
    let mut writer = wire.writer;
    let frame = encode_frame(&hello.to_value()).map_err(|e| RemoteError::hello_failed(&e.to_string()))?;
    writer
        .write_all(&frame)
        .and_then(|()| writer.flush())
        .map_err(|e| RemoteError::hello_failed(&e.to_string()))?;
    let mine = up.clone();
    std::thread::Builder::new()
        .name("remote-write".into())
        .spawn(move || mine.write_loop(writer))
        .map_err(|e| RemoteError::hello_failed(&e.to_string()))?;
    Ok(wire.reader)
}