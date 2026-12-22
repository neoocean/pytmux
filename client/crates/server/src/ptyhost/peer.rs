//! Unix 소켓 상대의 uid. `ipc::handshake` 의 비공개 함수와 같다 — 그쪽을 `pub(crate)` 로 열면 이 파일은
//! 지운다.

use proto::transport::Stream;

/// 알 수 없으면 `None`(TCP 이거나 조회 실패) — 파일 권한과 토큰이 먼저 막는다.
#[cfg(any(target_os = "linux", target_os = "android"))]
pub fn uid(stream: &Stream) -> Option<u32> {
    use std::os::fd::AsRawFd;
    let Stream::Unix(s) = stream else {
        return None;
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
pub fn uid(stream: &Stream) -> Option<u32> {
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
pub fn uid(_stream: &Stream) -> Option<u32> {
    None
}
