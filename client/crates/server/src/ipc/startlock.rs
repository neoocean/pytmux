//! 시작 락과 완전 재시작 예약 — 정본 `server_start_lock`·`cold_reserved`·`cold_generation`.
//!
//! 락 파일은 지우지 않는다(여는 쪽이 늘 같은 파일을 잠그게). 크기가 곧 **세대**다: 런처가 완전
//! 재시작을 예약할 때마다 1바이트씩 는다. 정본은 Windows 에서 첫 바이트(`msvcrt.locking`), Unix 에서
//! `flock` 을 쓴다. `File::try_lock` 은 Windows 에서 파일 전체, Unix 에서 `flock` 이라 서로 막는다.

use std::fs::{File, TryLockError};
use std::io;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use super::endpoint::EndpointPaths;
use super::evict::ProcInspect;

/// 붙는 클라의 기동 예산(4초)보다 짧다.
pub const START_LOCK_WAIT: Duration = Duration::from_secs(1);
/// 예약이 유효한 시간(초).
pub const COLD_RESERVATION_WAIT: f64 = 70.0;

/// 완전 재시작이 이 엔드포인트를 예약해 두었나 — `<pid> <시각>` 이 새것이고 그 pid 가 살아 있다.
pub fn cold_reserved(paths: &EndpointPaths, procs: &dyn ProcInspect) -> bool {
    let Ok(text) = std::fs::read_to_string(paths.cold_reservation()) else {
        return false;
    };
    let mut words = text.split_whitespace();
    let (Some(pid), Some(stamp), None) = (words.next(), words.next(), words.next()) else {
        return false;
    };
    let (Ok(pid), Ok(stamp)) = (pid.parse::<u32>(), stamp.parse::<f64>()) else {
        return false;
    };
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64());
    let age = now - stamp;
    (0.0..COLD_RESERVATION_WAIT).contains(&age) && pid > 0 && procs.alive(pid) != Some(false)
}

/// 지금까지 예약된 횟수(락 파일 크기). 파일이 없으면 0.
pub fn cold_generation(paths: &EndpointPaths) -> u64 {
    std::fs::metadata(paths.startlock()).map_or(0, |m| m.len())
}

/// 락을 잡는다. 돌려준 파일을 놓으면 풀린다.
///
/// 보통 기동은 락 때문에 실패하지 않는다 — 시한까지 못 잡거나 못 열면 `Ok(None)` 으로 그냥 간다.
/// 완전 재시작(`cold`)은 락 없이 돌지 않는다.
pub fn acquire(
    paths: &EndpointPaths,
    cold: bool,
    procs: &dyn ProcInspect,
) -> io::Result<Option<File>> {
    match try_acquire(paths, cold, procs) {
        Ok(f) => Ok(Some(f)),
        Err(e) if cold => Err(e),
        Err(_) => Ok(None),
    }
}

fn try_acquire(paths: &EndpointPaths, cold: bool, procs: &dyn ProcInspect) -> io::Result<File> {
    let deadline = Instant::now() + START_LOCK_WAIT;
    let file = std::fs::OpenOptions::new()
        .read(true)
        .append(true)
        .create(true)
        .open(paths.startlock())?;
    loop {
        match file.try_lock() {
            Ok(()) => return Ok(file),
            Err(TryLockError::Error(e)) => return Err(e),
            Err(TryLockError::WouldBlock) => {
                if Instant::now() >= deadline || (cold && !cold_reserved(paths, procs)) {
                    return Err(io::Error::new(
                        io::ErrorKind::WouldBlock,
                        "server start lock is busy",
                    ));
                }
            }
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}
