//! 게시 파일(포트·토큰·pid)을 쓰고, 읽고, 내 것일 때만 지운다 — 정본 `_write_portfile`·`write_token`·
//! `_publish_server_pid`·`_cleanup_endpoint_files`.
//!
//! 쓰기는 언제나 **이름이 겹치지 않는 임시 파일 → 원자 교체**다. 두 서버가 거의 동시에 뜰 때 공유
//! `<path>.tmp` 를 쓰면 Windows 에서 공유 위반으로 기동 직후 죽는다.

use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::Duration;

use proto::endpoint::read_token_at;

use super::endpoint::EndpointPaths;

/// 정본은 텍스트 모드로 써서 Windows 의 pid 파일 줄끝이 CRLF 다. 읽는 쪽은 양끝을 떼지만 형식을 맞춘다.
const NEWLINE: &str = if cfg!(windows) { "\r\n" } else { "\n" };

/// `n` 바이트 난수를 소문자 16진수로.
pub(crate) fn random_hex(n: usize) -> io::Result<String> {
    use std::fmt::Write as _;
    let mut buf = vec![0u8; n];
    getrandom::getrandom(&mut buf).map_err(|e| io::Error::other(e.to_string()))?;
    let mut out = String::with_capacity(n * 2);
    for b in buf {
        let _ = write!(out, "{b:02x}");
    }
    Ok(out)
}

/// 새 인증 토큰(정본 `secrets.token_hex(32)`).
pub fn new_token() -> io::Result<String> {
    random_hex(32)
}

/// 소유자 전용(0600) 임시 파일에 쓰고 한 번에 바꿔 끼운다. 실패하면 임시 파일을 치운다.
pub fn write_private_atomic(path: &Path, data: &[u8]) -> io::Result<()> {
    replace_with(path, data, |_| {})
}

/// [`write_private_atomic`] 와 같되, 바꿔 끼우기 전에 디스크에 내린다. 정전 뒤에도 남아야 하는 파일의 것이다.
pub fn write_private_durable(path: &Path, data: &[u8]) -> io::Result<()> {
    replace_with(path, data, |tmp| {
        // 못 내려도 쓰기는 한다. 옛 내용이 백업에 있다.
        if let Ok(f) = std::fs::OpenOptions::new().write(true).open(tmp) {
            let _ = f.sync_all();
        }
    })
}

/// `before_swap` 은 이름이 드러나기 **전**의 임시 파일을 받는다(ACL 조이기 자리).
fn replace_with(path: &Path, data: &[u8], before_swap: impl Fn(&Path)) -> io::Result<()> {
    let tmp = super::endpoint::append(
        path,
        &format!(".{}.{}.tmp", std::process::id(), random_hex(4)?),
    );
    let mut opts = std::fs::OpenOptions::new();
    opts.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut opts, 0o600);
    let result = (|| {
        let mut f = opts.open(&tmp)?;
        f.write_all(data)?;
        drop(f);
        before_swap(&tmp);
        retry_sharing(|| std::fs::rename(&tmp, path))
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(&tmp);
    }
    result
}

/// Windows 에서 파이썬 클라가 읽는 짧은 순간에는 교체·삭제가 거절된다(삭제 공유 없이 연다). 조금 기다려
/// 다시 한다 — 정본에는 없는 재시도다(의도한 차이).
fn retry_sharing(mut op: impl FnMut() -> io::Result<()>) -> io::Result<()> {
    let mut left = if cfg!(windows) { 10 } else { 0 };
    loop {
        match op() {
            Err(e) if left > 0 && is_sharing(&e) => {
                left -= 1;
                std::thread::sleep(Duration::from_millis(20));
            }
            other => return other,
        }
    }
}

fn is_sharing(e: &io::Error) -> bool {
    // 5 = ACCESS_DENIED · 32 = SHARING_VIOLATION
    matches!(e.raw_os_error(), Some(5 | 32))
}

pub fn write_port(paths: &EndpointPaths, port: u16) -> io::Result<()> {
    write_private_atomic(&paths.portfile(), port.to_string().as_bytes())
}

/// 토큰을 게시한다. `dir_private` 가 거짓이면(상태 디렉터리의 DACL 을 확인 못 했으면) 파일 하나라도
/// 조인다. 정본은 교체한 **뒤** 조이는데 여기는 앞에서 한다 — 읽을 수 있는 틈이 없다(의도한 차이).
pub fn write_token(paths: &EndpointPaths, token: &str, dir_private: bool) -> io::Result<()> {
    replace_with(&paths.token(), token.as_bytes(), |tmp| {
        if !dir_private {
            let _ = super::acl::harden(tmp, false);
        }
    })
}

pub fn write_pid(paths: &EndpointPaths) -> io::Result<()> {
    let body = format!("{}{NEWLINE}", std::process::id());
    write_private_atomic(&paths.server_pid(), body.as_bytes())
}

pub fn read_token(paths: &EndpointPaths) -> Option<String> {
    read_token_at(&paths.token())
}

/// pid 파일 하나. 없거나 양의 정수가 아니면 `None`.
pub fn read_pid_at(path: &Path) -> Option<u32> {
    let pid: u32 = std::fs::read_to_string(path).ok()?.trim().parse().ok()?;
    (pid > 0).then_some(pid)
}

pub fn read_server_pid(paths: &EndpointPaths) -> Option<u32> {
    read_pid_at(&paths.server_pid())
}

/// 이 서버가 게시한 것 — 「내 것인가」를 내용으로 가른다.
#[derive(Debug, Clone, Default)]
pub struct Ownership {
    /// TCP 의 실제 포트.
    pub port: Option<u16>,
    pub token: Option<String>,
    /// 내가 bind 한 Unix 소켓의 inode.
    pub sock_ino: Option<u64>,
}

/// 지금 이 엔드포인트에 답하는 것이 나인가(TCP=포트파일 · Unix=소켓 inode).
pub fn endpoint_still_mine(paths: &EndpointPaths, own: &Ownership) -> bool {
    if paths.spec.is_tcp() {
        own.port.is_some() && proto::endpoint::read_port(&paths.portfile()) == own.port
    } else {
        own.sock_ino.is_some() && inode(&paths.base) == own.sock_ino
    }
}

#[cfg(unix)]
pub(crate) fn inode(path: &Path) -> Option<u64> {
    use std::os::unix::fs::MetadataExt;
    std::fs::metadata(path).ok().map(|m| m.ino())
}

#[cfg(not(unix))]
pub(crate) fn inode(_path: &Path) -> Option<u64> {
    None
}

/// 종료 때 게시 파일을 치운다. **내용이 내 것인 파일만** 지운다 — 늦게 내려가는 앞 서버가 새 서버의
/// 파일을 지우면 다음 attach 가 서버를 또 띄운다. 읽을 수 없는 쓰레기 포트파일은 해로우니 지운다.
pub fn cleanup_owned(paths: &EndpointPaths, own: &Ownership) {
    for path in owned_files(paths, own) {
        let _ = retry_sharing(|| std::fs::remove_file(&path));
    }
}

fn owned_files(paths: &EndpointPaths, own: &Ownership) -> Vec<PathBuf> {
    let mut out = Vec::new();
    let portfile = paths.portfile();
    if paths.spec.is_tcp() {
        if let Ok(body) = std::fs::read_to_string(&portfile) {
            let mine = match body.trim().parse::<i64>() {
                Ok(n) => own.port.map(i64::from) == Some(n),
                Err(_) => true,
            };
            if mine {
                out.push(portfile);
            }
        }
    } else {
        out.push(portfile); // Unix 에서 포트파일은 흔적일 뿐이다.
        if own.sock_ino.is_some() && inode(&paths.base) == own.sock_ino {
            out.push(paths.base.clone());
        }
    }
    if read_server_pid(paths) == Some(std::process::id()) {
        out.push(paths.server_pid());
    }
    if own.token.is_some() && read_token(paths) == own.token {
        out.push(paths.token());
    }
    out
}

/// 접근·수정 시각을 지금으로(정본 `os.utime(path)`). OS 정리 작업의 나이 조건을 끊는다.
pub(crate) fn touch(path: &Path) {
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        if let Ok(c) = std::ffi::CString::new(path.as_os_str().as_bytes()) {
            // SAFETY: NUL 로 끝나는 경로다. 소켓 파일은 열 수 없어 경로로 부른다. null 은 「지금」이다.
            unsafe { libc::utimensat(libc::AT_FDCWD, c.as_ptr(), std::ptr::null(), 0) };
        }
    }
    #[cfg(not(unix))]
    {
        let now = std::time::SystemTime::now();
        let times = std::fs::FileTimes::new().set_accessed(now).set_modified(now);
        if let Ok(f) = std::fs::OpenOptions::new().write(true).open(path) {
            let _ = f.set_times(times);
        }
    }
}
