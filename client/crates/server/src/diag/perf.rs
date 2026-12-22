//! 단계별 시간과 루프 지연 — 정본 `serverperf.py`. `debug_stats` 의 `perf` 칸.
//!
//! 바깥 칸(`feed`·`flush_tick`·`flush_kick`·`write`)은 정본에서 단일 스레드라 서로 겹치지 않는다.
//! 여기서는 패널마다 파서 스레드가 따로 돌아 `feed` 끼리도 겹칠 수 있다. 칸마다의 값은 그대로 맞지만
//! 바깥 칸의 합은 벽시계보다 커질 수 있다(의도한 차이).
//!
//! 갱신은 원자 덧셈 몇 번이고 락이 없다. 읽는 순간에 쓰는 중이던 표본 하나가 옛 값으로 보일 수 있다.

use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::time::{Duration, Instant};

use serde_json::{Map, Value, json};

use super::py_round;

/// 백분위를 내는 최근 표본 수.
pub const RECENT: usize = 512;

/// 재는 구간. 차례가 와이어 차례다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Phase {
    /// 패널 파서에 바이트를 한 번 먹이기.
    Feed,
    /// flush 본문 한 번(박자). 송신 시간은 뺀다.
    FlushTick,
    /// flush 본문 한 번(입력 빠른 길). 송신 시간은 뺀다.
    FlushKick,
    /// 클라 한 곳에 프레임 묶음 쓰기.
    Write,
    /// 패널 하나 그리기.
    Render,
    /// 화면 프레임 하나 만들기(델타 + JSON).
    Serialize,
    /// 그 안의 JSON 부호화.
    Json,
    /// 기능 스캔 한 번.
    Scan,
}

impl Phase {
    pub const ALL: [Phase; 8] = [
        Phase::Feed,
        Phase::FlushTick,
        Phase::FlushKick,
        Phase::Write,
        Phase::Render,
        Phase::Serialize,
        Phase::Json,
        Phase::Scan,
    ];

    pub fn name(self) -> &'static str {
        match self {
            Phase::Feed => "feed",
            Phase::FlushTick => "flush_tick",
            Phase::FlushKick => "flush_kick",
            Phase::Write => "write",
            Phase::Render => "render",
            Phase::Serialize => "serialize",
            Phase::Json => "json",
            Phase::Scan => "scan",
        }
    }
}

/// 한 칸의 누적과 최근 표본(나노초).
struct Series {
    n: AtomicU64,
    total: AtomicU64,
    bytes: AtomicU64,
    max: AtomicU64,
    recent: [AtomicU64; RECENT],
}

impl Series {
    fn new() -> Self {
        Self {
            n: AtomicU64::new(0),
            total: AtomicU64::new(0),
            bytes: AtomicU64::new(0),
            max: AtomicU64::new(0),
            recent: std::array::from_fn(|_| AtomicU64::new(0)),
        }
    }

    fn add(&self, took: Duration, bytes: u64) {
        let ns = u64::try_from(took.as_nanos()).unwrap_or(u64::MAX);
        let slot = self.n.fetch_add(1, Relaxed) % RECENT as u64;
        self.recent[slot as usize].store(ns, Relaxed);
        self.total.fetch_add(ns, Relaxed);
        self.bytes.fetch_add(bytes, Relaxed);
        self.max.fetch_max(ns, Relaxed);
    }

    /// 최근 표본을 정렬해 돌려준다.
    fn sorted(&self) -> Vec<u64> {
        let have = self.n.load(Relaxed).min(RECENT as u64) as usize;
        let mut out: Vec<u64> = self.recent[..have]
            .iter()
            .map(|v| v.load(Relaxed))
            .collect();
        out.sort_unstable();
        out
    }
}

fn ms(ns: u64) -> f64 {
    py_round(ns as f64 / 1e9 * 1000.0, 3)
}

/// 표본이 없으면 `None` 이다(0 이 아니다).
fn percentile(sorted: &[u64], q: f64) -> Option<f64> {
    let last = sorted.len().checked_sub(1)?;
    let i = ((q * last as f64 + 0.5) as usize).min(last);
    Some(ms(sorted[i]))
}

/// 서버 하나의 계측. `Arc` 로 나눠 쓴다.
pub struct Perf {
    phases: [Series; 8],
    lag: Series,
    reads: AtomicU64,
    read_bytes: AtomicU64,
    started: Instant,
    started_cpu: Option<Duration>,
}

impl Default for Perf {
    fn default() -> Self {
        Self::new()
    }
}

impl Perf {
    pub fn new() -> Self {
        Self {
            phases: std::array::from_fn(|_| Series::new()),
            lag: Series::new(),
            reads: AtomicU64::new(0),
            read_bytes: AtomicU64::new(0),
            started: Instant::now(),
            started_cpu: process_cpu(),
        }
    }

    /// 한 구간을 센다. 바이트를 안 세는 칸은 0 을 넘긴다.
    pub fn add(&self, phase: Phase, took: Duration, bytes: u64) {
        self.phases[phase as usize].add(took, bytes);
    }

    /// `f` 를 돌리며 잰다.
    pub fn time<T>(&self, phase: Phase, f: impl FnOnce() -> T) -> T {
        let t0 = Instant::now();
        let out = f();
        self.add(phase, t0.elapsed(), 0);
        out
    }

    /// 한 칸의 누적 시간. flush 는 이 값의 앞뒤 차이로 송신 시간을 뺀다.
    pub fn total(&self, phase: Phase) -> Duration {
        Duration::from_nanos(self.phases[phase as usize].total.load(Relaxed))
    }

    /// PTY 읽기 한 번.
    pub fn read(&self, bytes: u64) {
        self.reads.fetch_add(1, Relaxed);
        self.read_bytes.fetch_add(bytes, Relaxed);
    }

    /// 박자 틱이 `interval` 을 기다리려다 `waited` 만에 깼다. 일찍 깬 것은 0 으로 접는다. 깨우개로
    /// 깬 것과 주차 시한으로 깬 것은 박자가 아니니 부르지 않는다.
    pub fn loop_woke(&self, waited: Duration, interval: Duration) {
        self.lag.add(waited.saturating_sub(interval), 0);
    }

    /// 지금의 한 장.
    pub fn snapshot(&self) -> Value {
        let cpu = match (self.started_cpu, process_cpu()) {
            (Some(a), Some(b)) => Some(b.saturating_sub(a)),
            _ => None,
        };
        self.snapshot_at(self.started.elapsed(), cpu)
    }

    /// 시각을 받는 한 장. CPU 시간을 못 재면 `null` 이다.
    pub fn snapshot_at(&self, wall: Duration, cpu: Option<Duration>) -> Value {
        let mut phases = Map::new();
        for p in Phase::ALL {
            let s = &self.phases[p as usize];
            let recent = s.sorted();
            phases.insert(
                p.name().to_owned(),
                json!({
                    "n": s.n.load(Relaxed),
                    "total_s": py_round(s.total.load(Relaxed) as f64 / 1e9, 6),
                    "bytes": s.bytes.load(Relaxed),
                    "p50_ms": percentile(&recent, 0.50),
                    "p95_ms": percentile(&recent, 0.95),
                }),
            );
        }
        let lag = self.lag.sorted();
        let lag_n = self.lag.n.load(Relaxed);
        json!({
            "wall_s": py_round(wall.as_secs_f64(), 3),
            "cpu_s": cpu.map(|c| py_round(c.as_secs_f64(), 3)),
            "reads": self.reads.load(Relaxed),
            "read_bytes": self.read_bytes.load(Relaxed),
            "phases": phases,
            "loop_lag": {
                "n": lag_n,
                "p50_ms": percentile(&lag, 0.50),
                "p95_ms": percentile(&lag, 0.95),
                "max_ms": (lag_n > 0).then(|| ms(self.lag.max.load(Relaxed))),
            },
        })
    }
}

/// 이 프로세스가 쓴 CPU 시간(사용자 + 커널).
#[cfg(windows)]
fn process_cpu() -> Option<Duration> {
    use windows_sys::Win32::Foundation::FILETIME;
    use windows_sys::Win32::System::Threading::{GetCurrentProcess, GetProcessTimes};
    const ZERO: FILETIME = FILETIME {
        dwLowDateTime: 0,
        dwHighDateTime: 0,
    };
    let (mut created, mut exited, mut kernel, mut user) = (ZERO, ZERO, ZERO, ZERO);
    // SAFETY: 의사 핸들은 닫을 것이 없고, 네 포인터는 이 함수의 지역 변수다.
    let ok = unsafe {
        GetProcessTimes(
            GetCurrentProcess(),
            &mut created,
            &mut exited,
            &mut kernel,
            &mut user,
        )
    };
    let ticks = |t: FILETIME| (u64::from(t.dwHighDateTime) << 32) | u64::from(t.dwLowDateTime);
    let sum = ticks(kernel).saturating_add(ticks(user));
    (ok != 0).then(|| Duration::from_nanos(sum.saturating_mul(100)))
}

#[cfg(unix)]
fn process_cpu() -> Option<Duration> {
    // SAFETY: 0 으로 채운 timespec 은 유효한 값이고, 호출이 그 자리에만 쓴다.
    let (rc, ts) = unsafe {
        let mut ts: libc::timespec = std::mem::zeroed();
        (
            libc::clock_gettime(libc::CLOCK_PROCESS_CPUTIME_ID, &mut ts),
            ts,
        )
    };
    let secs = u64::try_from(ts.tv_sec).ok()?;
    let nanos = u32::try_from(ts.tv_nsec).ok()?;
    (rc == 0).then(|| Duration::new(secs, nanos))
}

#[cfg(not(any(unix, windows)))]
fn process_cpu() -> Option<Duration> {
    None
}
