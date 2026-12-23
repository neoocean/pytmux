//! 상류로 가는 바이트 통로를 연다 — `ssh` 자식 프로세스나 같은 머신의 소켓. 정본 `_remote_transport`.
//!
//! 전부 부르는 스레드에서 기다린다. 코어 스레드에서 부르지 않는다. 다른 스레드는 [`Uplink::close`]
//! 로 어느 단계에서든 끊는다.

use std::io::{BufRead, BufReader, Read, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{RecvTimeoutError, channel};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use proto::endpoint::{Endpoint, read_token_at, validate_local_socket};
use proto::transport::Stream;

use super::notice::RemoteError;
use super::session::Uplink;
use super::transport::{HANDSHAKE_TIMEOUT, LinkSpec, STDERR_READ, STDERR_TIMEOUT, read_token};
use crate::ipc::{EndpointPaths, EndpointSpec, StateEnv};
use crate::pipeline::lock;

/// `TOKEN` 줄의 길이 상한.
const LINE_MAX: u64 = 64 * 1024;

pub type Reader = BufReader<Box<dyn Read + Send>>;
pub type Writer = Box<dyn Write + Send>;

/// 열린 통로. 자식이 있으면 [`Closer`] 가 쥔다.
pub struct Wire {
    pub reader: Reader,
    pub writer: Writer,
    /// 상류의 인증 토큰. 소켓 직결에 토큰 파일이 없으면 빈 글이다.
    pub token: String,
}

/// 통로를 끊는 손잡이. 막혀 있는 읽기와 쓰기가 깨어난다.
#[derive(Clone)]
pub enum Closer {
    Socket(Arc<Stream>),
    Child(Arc<Mutex<Child>>),
}

impl Closer {
    /// 기다리지 않는다.
    pub fn close(&self) {
        match self {
            Self::Socket(s) => {
                let _ = s.shutdown();
            }
            Self::Child(c) => {
                let _ = lock(c).kill();
            }
        }
    }

    /// 끊고 자식을 거둔다. 링크의 스레드가 부른다.
    pub fn reap(&self) {
        self.close();
        let Self::Child(c) = self else { return };
        // 잠금을 쥔 채 기다리지 않는다 — 그동안 `close` 를 부른 코어가 막힌다.
        while matches!(lock(c).try_wait(), Ok(None)) {
            std::thread::sleep(Duration::from_millis(10));
        }
    }
}

/// 여는 데 필요한 것.
pub struct Dial {
    pub spec: LinkSpec,
    /// 옵션 `remote_allowed_hosts`.
    pub allow: Vec<String>,
    /// 이 서버의 토큰 파일. ssh 로 자기 자신에 되붙은 것을 가른다.
    pub own_token: PathBuf,
}

fn plain(e: impl std::fmt::Display) -> RemoteError {
    RemoteError::plain(e.to_string())
}

/// 끊는 손잡이를 `up` 에 맡긴다. 여는 사이 취소됐으면 오류다.
fn bind(up: &Uplink, closer: &Closer) -> Result<(), RemoteError> {
    if up.bind(closer.clone()) {
        return Ok(());
    }
    closer.reap();
    Err(plain("취소됐다"))
}

pub fn open(dial: &Dial, up: &Uplink) -> Result<Wire, RemoteError> {
    match &dial.spec.endpoint {
        Some(endpoint) => open_socket(endpoint, up),
        None => open_ssh(dial, up),
    }
}

fn open_socket(endpoint: &str, up: &Uplink) -> Result<Wire, RemoteError> {
    let spec = EndpointSpec::parse(endpoint).map_err(plain)?;
    let target = EndpointPaths::new(spec, &StateEnv::from_process_env()).map_err(plain)?.connect_target();
    let stream = match &target {
        Endpoint::Unix { path, .. } => {
            validate_local_socket(path).map_err(plain)?;
            Stream::connect_unix(path)
        }
        Endpoint::Tcp { host, .. } => {
            let port = target.resolve_port().ok_or_else(|| plain(format!("{endpoint}: 포트파일이 없다")))?;
            Stream::connect_tcp(host, port)
        }
    }
    .map_err(plain)?;
    let reader = stream.try_clone().map_err(plain)?;
    let writer = stream.try_clone().map_err(plain)?;
    bind(up, &Closer::Socket(Arc::new(stream)))?;
    Ok(Wire {
        reader: BufReader::with_capacity(64 * 1024, Box::new(reader)),
        writer: Box::new(writer),
        token: read_token_at(target.token_path()).unwrap_or_default(),
    })
}

fn open_ssh(dial: &Dial, up: &Uplink) -> Result<Wire, RemoteError> {
    let argv = dial.spec.ssh_argv(&dial.allow)?;
    let mut cmd = Command::new(&argv[0]);
    cmd.args(&argv[1..]).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // 콘솔 없는 서버가 콘솔 프로그램을 띄우면 빈 창이 번쩍인다(pytmux-1005).
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    let mut child = cmd.spawn().map_err(|e| plain(format!("ssh: {e}")))?;
    let pipes = (child.stdin.take(), child.stdout.take(), child.stderr.take());
    let closer = Closer::Child(Arc::new(Mutex::new(child)));
    let (Some(stdin), Some(stdout), Some(stderr)) = pipes else {
        closer.reap();
        return Err(plain("ssh 의 파이프를 못 얻었다"));
    };
    bind(up, &closer)?;
    let r = shake(dial, stdout, stderr);
    match r {
        Ok((reader, token)) => Ok(Wire { reader, writer: Box::new(stdin), token }),
        Err(e) => {
            closer.reap();
            Err(e)
        }
    }
}

/// `TOKEN` 줄을 받는다. 그 뒤로도 stderr 를 계속 비운다 — 안 비우면 파이프가 찬 날 ssh 가 통째로 멎는다.
fn shake(
    dial: &Dial,
    stdout: impl Read + Send + 'static,
    stderr: impl Read + Send + 'static,
) -> Result<(Reader, String), RemoteError> {
    let errors = Arc::new(Tail::default());
    let sink = errors.clone();
    spawn("remote-stderr", move || sink.drain(stderr))?;
    let (tx, rx) = channel();
    spawn("remote-token", move || {
        let mut reader: Reader = BufReader::with_capacity(64 * 1024, Box::new(stdout));
        let mut line = Vec::new();
        let read = reader.by_ref().take(LINE_MAX).read_until(b'\n', &mut line);
        let _ = tx.send((read.map(|_| line), reader));
    })?;
    let (line, reader) = match rx.recv_timeout(HANDSHAKE_TIMEOUT) {
        Ok((line, reader)) => (line.map_err(plain)?, reader),
        // 정본의 `asyncio.TimeoutError` 는 글이 비어 «로그 참조» 로 보인다. 여기서는 까닭을 말한다.
        Err(RecvTimeoutError::Timeout) => return Err(dial.spec.handshake_error(&errors.wait(Duration::ZERO))),
        Err(RecvTimeoutError::Disconnected) => return Err(plain("ssh 읽기 스레드가 끝났다")),
    };
    match read_token(&line, &read_token_at(&dial.own_token).unwrap_or_default()) {
        Some(token) => Ok((reader, token?)),
        None => {
            let said = errors.wait(STDERR_TIMEOUT);
            Err(dial.spec.handshake_error(if said.is_empty() { &line } else { &said }))
        }
    }
}

fn spawn(name: &str, f: impl FnOnce() + Send + 'static) -> Result<(), RemoteError> {
    std::thread::Builder::new().name(name.into()).spawn(f).map(drop).map_err(plain)
}

/// 상대가 stderr 에 쓴 것의 끝부분. 실패의 까닭은 마지막 줄에 있고 앞에는 배너가 올 수 있다.
#[derive(Default)]
struct Tail {
    got: Mutex<(Vec<u8>, bool)>,
    ended: Condvar,
}

impl Tail {
    fn drain(&self, mut from: impl Read) {
        let mut buf = [0; 4096];
        loop {
            match from.read(&mut buf) {
                Ok(n) if n > 0 => {
                    let mut got = lock(&self.got);
                    got.0.extend_from_slice(&buf[..n]);
                    let extra = got.0.len().saturating_sub(STDERR_READ);
                    got.0.drain(..extra);
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                _ => break,
            }
        }
        lock(&self.got).1 = true;
        self.ended.notify_all();
    }

    /// 다 끝나거나 시한이 지날 때까지 기다린다.
    fn wait(&self, limit: Duration) -> Vec<u8> {
        let got = self.ended.wait_timeout_while(lock(&self.got), limit, |g| !g.1);
        got.unwrap_or_else(std::sync::PoisonError::into_inner).0.0.clone()
    }
}
