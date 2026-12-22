//! 호스트를 찾거나 띄워 붙기, 그리고 동기 종료 — 정본 `ptyhostmgr.py`.
//!
//! 호스트는 서버보다 오래 산다. 그래서 먼저 이미 도는 것에 붙어 보고, 없을 때만 떼어서 띄운다.
//!
//! 옮기지 않은 것: `prespawn_host`·`reap_unused_prespawned_host`. 파이썬의 무거운 import 와 겹치려는
//! 장치인데 이 이진은 곧바로 뜬다.

use std::fs;
use std::io::{self, Write as _};
use std::path::Path;
use std::time::{Duration, Instant};

use proto::transport::Stream;
use pty::proc::{ExitWatch, is_alive, spawn_detached};

use super::link::{FrameReader, shutdown_write};
use super::paths::HostPaths;
use super::proto::{Frame, Listing, MAX_FRAME, ToHost, ToServer};
use crate::ipc::publish;

/// 띄운 호스트를 기다리는 총 예산(`PYTMUX_PTY_HOST_BUDGET` 으로 덮는다 · pytmux-565).
pub const CONNECT_BUDGET: Duration = Duration::from_secs(20);
/// 이미 도는 호스트에 붙어 보는 시간.
const FIRST_TRY: Duration = Duration::from_millis(1500);
const POLL_TRY: Duration = Duration::from_secs(1);
const POLL_INITIAL: Duration = Duration::from_millis(5);
const POLL_BACKOFF: f64 = 1.6;
const POLL_CAP: Duration = Duration::from_millis(100);
/// 크래시로 남은 spawn 락이 스스로 풀리는 시간.
pub const SPAWN_LOCK_TTL: Duration = Duration::from_secs(20);
const SYNC_TIMEOUT: Duration = Duration::from_secs(1);

/// `PYTMUX_PTY_HOST`. 안 세웠으면 Windows 에서만 켠다.
pub fn host_enabled(raw: Option<&str>, windows: bool) -> bool {
    match raw.unwrap_or("").trim().to_lowercase().as_str() {
        "0" | "off" | "no" | "false" => false,
        "1" | "on" | "yes" | "true" => true,
        _ => windows,
    }
}

/// `PYTMUX_PTY_HOST_BUDGET`(초). 못 읽거나 0 이하면 기본값.
pub fn connect_budget(raw: Option<&str>) -> Duration {
    raw.and_then(|r| r.trim().parse::<f64>().ok())
        .filter(|s| *s > 0.0)
        .and_then(|s| Duration::try_from_secs_f64(s).ok())
        .unwrap_or(CONNECT_BUDGET)
}

/// 호스트를 띄우는 명령줄. `server_exe` 는 `pytmux-server` 이고 `endpoint` 는 서버의 것이다.
pub fn launch_argv(server_exe: &Path, endpoint: &str) -> Vec<String> {
    vec![
        server_exe.to_string_lossy().into_owned(),
        "--socket".into(),
        endpoint.to_owned(),
        "ptyhost".into(),
    ]
}

pub fn read_host_pid(paths: &HostPaths) -> Option<u32> {
    publish::read_pid_at(&paths.pid()).filter(|&p| p > 0)
}

/// 호스트가 떠 있나. pid 파일이 있으면 그 pid 의 생존으로, 없으면 소켓·포트파일로 가늠한다.
pub fn host_running(paths: &HostPaths) -> bool {
    match read_host_pid(paths) {
        Some(pid) => is_alive(pid),
        None if cfg!(windows) => ::proto::endpoint::read_port(&paths.port()).is_some(),
        None => paths.sock().exists(),
    }
}

/// 붙어서 인증까지 보낸 연결.
pub(crate) struct Connection {
    pub reader: FrameReader,
    pub stream: Stream,
}

fn open(paths: &HostPaths) -> Result<Stream, String> {
    const ABSENT: &str = "endpoint not published yet (no portfile/socket)";
    if cfg!(windows) {
        let port = ::proto::endpoint::read_port(&paths.port()).ok_or(ABSENT)?;
        return Stream::connect_tcp("127.0.0.1", port)
            .map_err(|e| format!("connect to tcp:127.0.0.1:{port} failed: {e}"));
    }
    let sock = paths.sock();
    if !sock.exists() {
        return Err(ABSENT.into());
    }
    // 토큰을 보내기 **전에** 내 소켓인지 본다 — 남이 경로를 먼저 잡았으면 토큰을 가져간다(PTYH-2).
    ::proto::endpoint::validate_local_socket(&sock)?;
    Stream::connect_unix(&sock).map_err(|e| format!("connect to {} failed: {e}", sock.display()))
}

/// hello 를 받고 토큰과 내 pid 를 보낸다. 이 뒤로 이 연결이 호스트의 주인이다.
pub(crate) fn connect(paths: &HostPaths, timeout: Duration) -> Result<Connection, String> {
    let mut stream = open(paths)?;
    let fail = |e: io::Error| format!("pty-host handshake failed: {e}");
    let mut reader = FrameReader::new(stream.try_clone().map_err(fail)?);
    reader
        .set_deadline(Some(Instant::now() + timeout))
        .map_err(fail)?;
    match reader.next(MAX_FRAME) {
        Some(Frame::Json(m)) if ToServer::parse(&m) == Some(ToServer::Hello) => {}
        _ => return Err(format!("no hello from pty-host within {timeout:?}")),
    }
    let mut out = Vec::new();
    if let Some(token) = ::proto::endpoint::read_token_at(&paths.token()) {
        out.extend(ToHost::Auth { token }.encode());
    }
    let pid = Some(std::process::id());
    out.extend(ToHost::Owner { pid }.encode());
    out.extend(ToHost::Ping.encode());
    stream.write_all(&out).map_err(fail)?;
    // 토큰이 틀리면 호스트는 말없이 끊는다. 정본은 그것을 안 봐서 «붙었다가 곧 끊김» 으로 읽고
    // 재연결을 되풀이한다. 여기서는 무엇이든(적어도 pong) 오는지 본다. 시한 안에 안 오면 바쁜 호스트다 —
    // 정본처럼 붙은 것으로 본다. 실패로 읽으면 두 번째 호스트를 띄워 산 셸을 고아로 만든다.
    let answered = reader.ready().map_err(fail)?;
    reader.set_deadline(None).map_err(fail)?;
    if answered {
        let first = reader
            .next(MAX_FRAME)
            .ok_or("pty-host closed the connection (bad token?)")?;
        reader.unread(first);
    }
    Ok(Connection { reader, stream })
}

/// 붙는다. 없으면 `launch` 로 띄우고 `budget` 동안 기다린다. 오류는 사유다 — 서버는 제 프로세스의
/// PTY 로 떨어지고 그 사유를 재시작 드라이런 회신에도 싣는다.
pub(crate) fn ensure_connected(
    paths: &HostPaths,
    launch: &[String],
    budget: Duration,
) -> Result<Connection, String> {
    if let Ok(c) = connect(paths, FIRST_TRY) {
        return Ok(c);
    }
    let lock = SpawnLock::acquire(paths);
    let mut child = None;
    if lock.is_some() {
        let pid = spawn_detached(launch, None, None, Some(&paths.stderr()))
            .map_err(|e| format!("spawning pty-host failed: {e}"))?;
        child = ExitWatch::open(pid).ok();
    } // 락을 못 얻었으면 남이 띄우는 중이다 — 그 호스트를 기다린다.
    let deadline = Instant::now() + budget;
    let mut delay = POLL_INITIAL;
    loop {
        // 붙어 보기 **전에** 묻는다 — 죽은 뒤에도 남의 호스트가 떠 있으면 그것에 붙는다.
        let died = child.as_ref().is_some_and(ExitWatch::exited);
        let last = match connect(paths, POLL_TRY) {
            Ok(c) => return Ok(c),
            Err(e) => e,
        };
        if died || Instant::now() >= deadline {
            let mut why = if died {
                format!("pty-host exited during startup — last attempt: {last}")
            } else {
                format!(
                    "pty-host did not come up within {}s — last attempt: {last}",
                    budget.as_secs_f64()
                )
            };
            if let Some(tail) = stderr_tail(&paths.stderr()) {
                why.push_str(&format!(" — host stderr: {tail}"));
            }
            return Err(why);
        }
        std::thread::sleep(delay);
        delay = delay.mul_f64(POLL_BACKOFF).min(POLL_CAP);
    }
}

/// stderr 의 마지막 세 줄(끝 4KiB 안에서).
fn stderr_tail(path: &Path) -> Option<String> {
    use std::io::{Read, Seek, SeekFrom};
    let mut f = fs::File::open(path).ok()?;
    let len = f.metadata().ok()?.len();
    f.seek(SeekFrom::Start(len.saturating_sub(4096))).ok()?;
    let mut raw = Vec::new();
    f.take(4096).read_to_end(&mut raw).ok()?;
    let text = String::from_utf8_lossy(&raw);
    let lines: Vec<_> = text
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .collect();
    let tail = lines[lines.len().saturating_sub(3)..].join(" | ");
    let skip = tail.chars().count().saturating_sub(300);
    (!tail.is_empty()).then(|| tail.chars().skip(skip).collect())
}

/// 호스트를 띄울 권리. 놓으면 내 것일 때만 푼다.
#[derive(Debug)]
pub struct SpawnLock {
    path: Option<std::path::PathBuf>,
}

impl SpawnLock {
    /// 남이 띄우는 중이면 `None`. 락 파일을 못 만드는 상자면 락 없이 준다(정본과 같다).
    pub fn acquire(paths: &HostPaths) -> Option<Self> {
        let path = paths.spawnlock();
        for _ in 0..2 {
            let mut opts = fs::OpenOptions::new();
            opts.write(true).create_new(true);
            #[cfg(unix)]
            std::os::unix::fs::OpenOptionsExt::mode(&mut opts, 0o600);
            match opts.open(&path) {
                Ok(mut f) => {
                    let _ = write!(f, "{}", std::process::id());
                    return Some(Self { path: Some(path) });
                }
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {
                    let age = fs::metadata(&path)
                        .and_then(|m| m.modified())
                        .ok()
                        .map(|t| t.elapsed().unwrap_or(Duration::ZERO)); // 앞선 시각은 새것이다
                    if age.is_some_and(|a| a < SPAWN_LOCK_TTL) {
                        return None;
                    }
                    let _ = fs::remove_file(&path);
                }
                Err(_) => return Some(Self { path: None }),
            }
        }
        None
    }
}

impl Drop for SpawnLock {
    fn drop(&mut self) {
        if let Some(path) = &self.path
            && publish::read_pid_at(path) == Some(std::process::id())
        {
            let _ = fs::remove_file(path);
        }
    }
}

/// 주인이 되지 않는 단발 연결.
fn probe(paths: &HostPaths, token: Option<&str>) -> Option<Connection> {
    let mut stream = open(paths).ok()?;
    stream.set_write_timeout(Some(SYNC_TIMEOUT)).ok()?;
    let token = match token {
        Some(t) => Some(t.to_owned()),
        None => ::proto::endpoint::read_token_at(&paths.token()),
    };
    let mut out = Vec::new();
    if let Some(token) = token {
        out.extend(ToHost::Auth { token }.encode());
    }
    out.extend(ToHost::Probe.encode());
    stream.write_all(&out).ok()?;
    let reader = FrameReader::new(stream.try_clone().ok()?);
    Some(Connection { reader, stream })
}

impl Connection {
    /// 묻고, 고른 답이 올 때까지 읽는다.
    fn ask<T>(&mut self, op: &ToHost, pick: impl Fn(ToServer) -> Option<T>) -> Option<T> {
        self.stream.write_all(&op.encode()).ok()?;
        self.reader
            .set_deadline(Some(Instant::now() + SYNC_TIMEOUT))
            .ok()?;
        loop {
            if let Frame::Json(m) = self.reader.next(MAX_FRAME)?
                && let Some(got) = ToServer::parse(&m).and_then(&pick)
            {
                return Some(got);
            }
        }
    }
}

/// 호스트가 쥔 패널. 주인을 밀어내지 않는다.
pub fn peek_listing(paths: &HostPaths) -> Option<Listing> {
    probe(paths, None)?.ask(&ToHost::List, |m| match m {
        ToServer::ListReply(l) => Some(l),
        _ => None,
    })
}

/// 남은 호스트를 내린다. 실제로 보냈으면 `true`.
///
/// `idle_only` 면 패널이 하나도 없을 때만 — 있으면 다른 서버가 쓰는 호스트다. 사용자의 명시적
/// `kill-server` 만 `false` 로 부른다.
pub fn shutdown_host_sync(paths: &HostPaths, idle_only: bool) -> bool {
    let Some(mut conn) = probe(paths, None) else {
        return false;
    };
    if idle_only {
        let idle = conn.ask(&ToHost::List, |m| match m {
            ToServer::ListReply(l) => Some(l.panes.is_empty()),
            _ => None,
        });
        if idle != Some(true) {
            return false;
        }
    }
    if conn.stream.write_all(&ToHost::Shutdown.encode()).is_err() {
        return false;
    }
    let _ = shutdown_write(&conn.stream);
    // 받은 것을 다 읽고 닫아야 RST 가 `shutdown` 을 지우지 않는다(pytmux-134).
    let _ = conn
        .reader
        .set_deadline(Some(Instant::now() + SYNC_TIMEOUT));
    while conn.reader.next(MAX_FRAME).is_some() {}
    true
}

/// 완전 재시작 때 죽은 서버의 호스트를 내린다. 토큰은 **내리기로 한 그 호스트**의 것이라 그 사이 새
/// 호스트가 떴으면 거절당한다. `query` 면 그 부탁을 알아듣는 호스트인지만 묻는다.
pub fn shutdown_orphan_sync(
    paths: &HostPaths,
    token: &str,
    expected_owner: Option<u32>,
    query: bool,
) -> bool {
    let op = if query {
        ToHost::ShutdownIfOrphanSupported
    } else {
        ToHost::ShutdownIfOrphan {
            owner: expected_owner,
        }
    };
    let answer = probe(paths, Some(token)).and_then(|mut c| {
        c.ask(&op, |m| match m {
            ToServer::ShutdownSupported if query => Some(true),
            ToServer::ShutdownReply { ok } if !query => Some(ok),
            _ => None,
        })
    });
    answer == Some(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn switches_read_like_the_original() {
        assert!(host_enabled(None, true) && !host_enabled(None, false));
        assert!(!host_enabled(Some(" OFF "), true) && host_enabled(Some("yes"), false));
        assert!(host_enabled(Some("wat"), true));
        assert_eq!(connect_budget(Some("2.5")), Duration::from_millis(2500));
        for bad in [
            None,
            Some(""),
            Some("x"),
            Some("0"),
            Some("-1"),
            Some("nan"),
        ] {
            assert_eq!(connect_budget(bad), CONNECT_BUDGET);
        }
    }
}
