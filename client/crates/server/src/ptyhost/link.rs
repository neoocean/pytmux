//! 연결 하나의 양쪽 절반 — 호스트와 서버가 함께 쓴다.
//!
//! 쓰기는 줄에 넣기만 하고 스레드 하나가 내보낸다. 그래서 상태 잠금을 쥔 채 [`Link::send`] 를 불러도
//! 소켓을 기다리지 않는다. 줄이 길어지는 것은 [`Link::wait_below`] 로 만드는 쪽(패널 읽기 스레드)이
//! 기다려 막는다.

use std::collections::VecDeque;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::Shutdown;
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::time::{Duration, Instant};

use proto::transport::Stream;

use super::proto::{Frame, read_frame};
use crate::ipc::lock;

/// 한 번의 쓰기로 합치는 크기.
const COALESCE: usize = 64 * 1024;

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
enum Phase {
    #[default]
    Open,
    /// 줄에 선 것까지 보내고 쓰기단만 닫는다.
    Finishing,
    HalfClosed,
    Closed,
}

#[derive(Default)]
struct Out {
    queue: VecDeque<Vec<u8>>,
    /// 줄에 섰거나 쓰는 중인 바이트.
    bytes: usize,
    phase: Phase,
}

pub(crate) struct Link {
    out: Mutex<Out>,
    changed: Condvar,
    stream: Stream,
}

impl Link {
    /// 쓰기 스레드를 띄운다. 끝낼 때는 [`Self::finish`] 나 [`Self::kill`] 을 불러야 스레드가 끝난다.
    pub fn start(stream: Stream) -> io::Result<Arc<Self>> {
        let write_half = stream.try_clone()?;
        let link = Arc::new(Self {
            out: Mutex::default(),
            changed: Condvar::new(),
            stream,
        });
        let me = link.clone();
        std::thread::Builder::new()
            .name("ptyhost-write".into())
            .spawn(move || me.write_loop(write_half))?;
        Ok(link)
    }

    /// 줄에 세운다. 닫혔으면 거짓.
    pub fn send(&self, frame: Vec<u8>) -> bool {
        let mut out = lock(&self.out);
        if out.phase != Phase::Open {
            return false;
        }
        out.bytes += frame.len();
        out.queue.push_back(frame);
        self.changed.notify_all();
        true
    }

    /// 밀린 것이 `limit` 이하가 되거나 연결이 닫힐 때까지 기다린다.
    pub fn wait_below(&self, limit: usize) {
        let out = lock(&self.out);
        let _out = self
            .changed
            .wait_while(out, |o| {
                matches!(o.phase, Phase::Open | Phase::Finishing) && o.bytes > limit
            })
            .unwrap_or_else(PoisonError::into_inner);
    }

    /// 줄에 선 것까지 보내고 **쓰기단만** 닫는다. 읽기단은 열려 있어 상대의 응답이 RST 를 부르지
    /// 않는다 — 통째로 닫으면 상대가 아직 안 읽은 `shutdown` 프레임이 RST 로 사라진다(pytmux-134).
    pub fn finish(&self) {
        let mut out = lock(&self.out);
        if out.phase == Phase::Open {
            out.phase = Phase::Finishing;
            self.changed.notify_all();
        }
    }

    /// [`Self::finish`] 가 끝나기를 기다린다.
    pub fn wait_finished(&self, timeout: Duration) {
        let _out = self
            .changed
            .wait_timeout_while(lock(&self.out), timeout, |o| {
                matches!(o.phase, Phase::Open | Phase::Finishing)
            })
            .unwrap_or_else(PoisonError::into_inner);
    }

    /// 지금 끊는다. 줄에 선 것은 버린다. 막혀 있는 읽기·쓰기 스레드도 깨어난다.
    pub fn kill(&self) {
        {
            let mut out = lock(&self.out);
            if out.phase == Phase::Closed {
                return;
            }
            out.phase = Phase::Closed;
            out.queue.clear();
            out.bytes = 0;
        }
        let _ = self.stream.shutdown();
        self.changed.notify_all();
    }

    fn write_loop(&self, mut stream: Stream) {
        loop {
            let batch = {
                let mut out = lock(&self.out);
                loop {
                    match out.phase {
                        Phase::Closed | Phase::HalfClosed => return,
                        _ if !out.queue.is_empty() => break take_batch(&mut out.queue),
                        Phase::Finishing => {
                            out.phase = Phase::HalfClosed;
                            let _ = shutdown_write(&self.stream);
                            self.changed.notify_all();
                            return;
                        }
                        Phase::Open => {}
                    }
                    out = self
                        .changed
                        .wait(out)
                        .unwrap_or_else(PoisonError::into_inner);
                }
            };
            if stream.write_all(&batch).is_err() {
                self.kill();
                return;
            }
            let mut out = lock(&self.out);
            out.bytes = out.bytes.saturating_sub(batch.len());
            self.changed.notify_all();
        }
    }
}

fn take_batch(queue: &mut VecDeque<Vec<u8>>) -> Vec<u8> {
    let mut all = queue.pop_front().unwrap_or_default();
    while queue
        .front()
        .is_some_and(|f| all.len() + f.len() <= COALESCE)
    {
        all.extend(queue.pop_front().unwrap_or_default());
    }
    all
}

pub(crate) fn shutdown_write(stream: &Stream) -> io::Result<()> {
    match stream {
        #[cfg(unix)]
        Stream::Unix(s) => s.shutdown(Shutdown::Write),
        Stream::Tcp(s) => s.shutdown(Shutdown::Write),
    }
}

/// 시한을 거는 호출의 결과를 거른다. 맥은 상대가 벌써 닫은 소켓이면 EINVAL 을 준다. 그래도 상대가 보내
/// 둔 것은 읽히므로 실패로 보지 않는다 — 정본의 `shutdown_host_sync` 는 `shutdown` 을 보내고 곧바로
/// 끊어서, 여기서 그만두면 호스트가 셸과 함께 남는다.
pub(crate) fn unless_gone(set: io::Result<()>) -> io::Result<()> {
    match set {
        Err(e) if cfg!(unix) && e.kind() == io::ErrorKind::InvalidInput => Ok(()),
        other => other,
    }
}

/// 시한이 있는 소켓 읽기. 시한은 「마지막 바이트 뒤로」가 아니라 **전체**다.
struct Timed {
    stream: Stream,
    deadline: Option<Instant>,
}

impl Read for Timed {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        loop {
            if let Some(deadline) = self.deadline {
                let left = deadline.saturating_duration_since(Instant::now());
                if left.is_zero() {
                    return Err(io::ErrorKind::TimedOut.into());
                }
                let left = left.max(Duration::from_millis(1));
                unless_gone(self.stream.set_read_timeout(Some(left)))?;
            }
            match self.stream.read(buf) {
                Err(e) if self.deadline.is_some() && proto::framing::is_timeout(&e) => {}
                other => return other,
            }
        }
    }
}

/// 프레임을 읽는 절반.
pub(crate) struct FrameReader {
    from: BufReader<Timed>,
    unread: Option<Frame>,
}

impl FrameReader {
    pub fn new(stream: Stream) -> Self {
        let timed = Timed {
            stream,
            deadline: None,
        };
        Self {
            from: BufReader::with_capacity(64 * 1024, timed),
            unread: None,
        }
    }

    pub fn set_deadline(&mut self, deadline: Option<Instant>) -> io::Result<()> {
        let timed = self.from.get_mut();
        timed.deadline = deadline;
        if deadline.is_none() {
            unless_gone(timed.stream.set_read_timeout(None))?;
        }
        Ok(())
    }

    /// 시한 안에 무엇이든 왔나(읽지는 않는다). 끊긴 것도 「왔다」다 — 다음 읽기가 알려 준다.
    pub fn ready(&mut self) -> io::Result<bool> {
        match self.from.fill_buf() {
            Ok(_) => Ok(true),
            Err(e) if proto::framing::is_timeout(&e) => Ok(false),
            Err(e) => Err(e),
        }
    }

    /// 다음 [`Self::next`] 가 이 프레임부터 준다.
    pub fn unread(&mut self, frame: Frame) {
        self.unread = Some(frame);
    }

    pub fn next(&mut self, limit: usize) -> Option<Frame> {
        self.unread
            .take()
            .or_else(|| read_frame(&mut self.from, limit))
    }
}
