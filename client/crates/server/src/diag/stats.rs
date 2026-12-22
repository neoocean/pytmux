//! `debug_stats` 회신 — 정본 `serverdiag.py`.
//!
//! 숫자와 이름만 싣는다. 문장은 클라가 제 로케일로 짓는다. 못 잰 값은 `null` 이다. 0 은 「없다」로
//! 읽힌다.

use std::time::Duration;

use serde_json::{Value, json};

use super::{ErrorLog, Perf, py_round};

/// 트리와 클라 목록을 소유한 쪽이 세어 넘기는 값.
#[derive(Debug, Clone, Default)]
pub struct ServerView {
    /// 기동 뒤 흐른 시간. 모르면 `None`.
    pub uptime: Option<Duration>,
    /// 클라마다 마지막 수신 뒤 흐른 시간. 아직 받은 것이 없으면 `None`.
    pub client_idle: Vec<Option<Duration>>,
    pub sessions: usize,
    pub windows: usize,
    pub panes: usize,
    /// 전 패널 주 화면의 스크롤백 행 합. 하나라도 못 세면 `None`.
    pub scrollback_rows: Option<u64>,
    pub remote_links: usize,
    pub remote_reconnecting: usize,
    /// 산 스레드 수. 코어가 세지 않으면 `None` 이고, Linux 는 여기서 센다.
    pub threads: Option<usize>,
}

/// `stats` 한 장.
///
/// 파이썬에만 있는 칸: `tasks`·`objects` 는 `null`, `gc`·`top` 은 빈 목록이다. 두 클라가 이미 그렇게
/// 읽는다. `python` 은 판의 「python …」 자리에 그대로 찍히는 글이라 여기서는 이 서버의 판을 적는다.
pub fn collect_stats(view: &ServerView, log: &ErrorLog, perf: Option<&Perf>) -> Value {
    let secs = |d: Duration| py_round(d.as_secs_f64(), 1);
    json!({
        "pid": std::process::id(),
        "python": concat!("- (rust ", env!("CARGO_PKG_VERSION"), ")"),
        "uptime_s": view.uptime.map(secs),
        "rss": rss_bytes(),
        "fds": open_fds(),
        "threads": view.threads.or_else(os_threads),
        "tasks": null,
        "clients": view.client_idle.len(),
        "client_idle_s": view.client_idle.iter().map(|d| d.map(secs)).collect::<Vec<_>>(),
        "sessions": view.sessions,
        "windows": view.windows,
        "panes": view.panes,
        "scrollback_rows": view.scrollback_rows,
        "remote_links": view.remote_links,
        "remote_reconnecting": view.remote_reconnecting,
        "objects": null,
        "gc": [],
        "top": [],
        // `/usage` 프로브는 은퇴했다(pytmux-880). 칸은 늘 `null` 로 남는다.
        "usage_probe": null,
        "error_log_bytes": log.bytes(),
        "perf": perf.map(Perf::snapshot),
    })
}

/// `debug_stats` 명령의 회신 메시지.
pub fn debug_stats_msg(stats: Value) -> Value {
    json!({"t": "debug_stats", "stats": stats})
}

/// 상주 메모리. Windows 는 현재 작업 집합이고, POSIX 는 정본처럼 최고 수위(`ru_maxrss`)다.
#[cfg(windows)]
pub fn rss_bytes() -> Option<u64> {
    use windows_sys::Win32::System::ProcessStatus::{
        GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS,
    };
    use windows_sys::Win32::System::Threading::GetCurrentProcess;
    let size = std::mem::size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
    // SAFETY: 정수뿐인 구조체라 0 으로 채워도 유효하고, 크기를 함께 넘긴다.
    let (ok, counters) = unsafe {
        let mut c: PROCESS_MEMORY_COUNTERS = std::mem::zeroed();
        c.cb = size;
        (GetProcessMemoryInfo(GetCurrentProcess(), &mut c, size), c)
    };
    (ok != 0).then_some(counters.WorkingSetSize as u64)
}

#[cfg(unix)]
pub fn rss_bytes() -> Option<u64> {
    // SAFETY: 정수뿐인 구조체라 0 으로 채워도 유효하고, 호출이 그 자리에만 쓴다.
    let (rc, usage) = unsafe {
        let mut u: libc::rusage = std::mem::zeroed();
        (libc::getrusage(libc::RUSAGE_SELF, &mut u), u)
    };
    let raw = u64::try_from(usage.ru_maxrss).ok()?;
    // macOS 는 바이트, 그 밖은 KiB 다.
    let unit = if cfg!(target_os = "macos") { 1 } else { 1024 };
    (rc == 0).then_some(raw * unit)
}

#[cfg(not(any(unix, windows)))]
pub fn rss_bytes() -> Option<u64> {
    None
}

/// 열린 fd 수. 세는 길이 없으면 `None`.
pub fn open_fds() -> Option<usize> {
    if cfg!(windows) {
        return None;
    }
    ["/proc/self/fd", "/dev/fd"]
        .iter()
        .find_map(|d| std::fs::read_dir(d).ok().map(Iterator::count))
}

fn os_threads() -> Option<usize> {
    if !cfg!(target_os = "linux") {
        return None;
    }
    std::fs::read_dir("/proc/self/task")
        .ok()
        .map(Iterator::count)
}
