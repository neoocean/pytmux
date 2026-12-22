//! `<base>.error.log` — 정본 `serverio._log_error`.
//!
//! 회전은 없다(정본과 같다). 크기는 `debug_stats` 의 `error_log_bytes` 가 알린다.
//!
//! # 트레이스백 자리
//!
//! Rust 에는 파이썬 트레이스백이 없다. 그래도 시험의 오류 판정(`tests/blackbox_cmd.py` 의
//! `error_blocks`, `tests/harness.py` 의 `server_error_blocks`)은 `\n==== ` 로 자른 블록 안에
//! [`TRACEBACK_HEAD`] 가 있는지로 「서버가 예외를 삼켰나」를 센다. 그래서 정본이 예외를 적는 자리
//! (패닉과 잡은 `Err`)는 여기서도 그 머리줄로 시작한다. 없으면 Rust 서버의 결함이 그 판정을 조용히
//! 지나간다.

use std::fmt::Display;
use std::io::Write;
use std::panic::Location;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};

/// 파이썬 트레이스백의 첫 줄. 시험의 오류 판정이 이 글자를 찾는다.
pub const TRACEBACK_HEAD: &str = "Traceback (most recent call last):";

/// 예외가 없는데 `exc=True` 로 부른 정본이 남기는 줄. 판정은 이것을 세지 않는다.
const NO_EXCEPTION: &str = "NoneType: None\n";

/// 한 프로세스에서 스택까지 뜨는 패닉 수. 심볼 풀이가 느려서 패닉이 쏟아지면 서버가 멎는다. 넘으면
/// 자리와 글만 남긴다.
const BACKTRACE_BUDGET: u32 = 16;

/// 블록의 끝 — 정본 `traceback.format_exc()` 자리.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Trace {
    /// `exc=False`. 설계된 경로다.
    Omit,
    /// 예외 없이 부른 진단.
    NoException,
    /// 잡은 오류나 패닉.
    Raised {
        file: String,
        line: u32,
        /// 스택 등 덧붙일 글. 없으면 빈 문자열.
        frames: String,
        /// 마지막 줄(`Panic: …`).
        message: String,
    },
}

/// 한 블록의 글. `stamp` 는 `%Y-%m-%d %H:%M:%S`(지역 시각)다.
pub fn format_block(stamp: &str, place: &str, detail: &str, trace: &Trace) -> String {
    let mut out = format!("\n==== {stamp} [{place}] ====\n");
    if !detail.is_empty() {
        out.push_str(detail);
        out.push('\n');
    }
    match trace {
        Trace::Omit => {}
        Trace::NoException => out.push_str(NO_EXCEPTION),
        Trace::Raised {
            file,
            line,
            frames,
            message,
        } => {
            out.push_str(TRACEBACK_HEAD);
            out.push_str(&format!("\n  File \"{file}\", line {line}, in {place}\n"));
            for l in frames.lines() {
                out.push_str("    ");
                out.push_str(l);
                out.push('\n');
            }
            out.push_str(message);
            out.push('\n');
        }
    }
    out
}

/// 종료 시그널 블록(정본 `_on_term_signal`). 머리줄 안에 글이 이어진다.
pub fn format_signal(stamp: &str, signame: &str) -> String {
    format!("\n==== {stamp} [signal {signame}] 서버 종료 시그널 수신 → shutdown ====\n")
}

/// 오류 로그 하나. 경로만 쥐고 쓸 때마다 연다. 적기에 실패해도 부른 쪽에 알리지 않는다(정본과 같다).
#[derive(Debug, Clone)]
pub struct ErrorLog {
    path: PathBuf,
}

impl ErrorLog {
    pub fn at(paths: &crate::ipc::EndpointPaths) -> Self {
        Self::new(paths.with_suffix(".error.log"))
    }

    pub fn new(path: PathBuf) -> Self {
        Self { path }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// 파일 크기. 없거나 못 재면 `None`(0 이 아니다).
    pub fn bytes(&self) -> Option<u64> {
        std::fs::metadata(&self.path).ok().map(|m| m.len())
    }

    /// 오류가 아닌 진단(정본 `_log_error(…, exc=False)`). `ipc` 의 `ServerCore::log` 가 이것이다.
    pub fn note(&self, place: &str, detail: &str) {
        self.append(&format_block(&stamp(), place, detail, &Trace::Omit));
    }

    /// 예외 없이 부른 진단(정본 `_log_error(where, detail)` 을 `except` 밖에서 부른 꼴).
    pub fn diagnostic(&self, place: &str, detail: &str) {
        self.append(&format_block(&stamp(), place, detail, &Trace::NoException));
    }

    /// 잡은 오류(정본이 `except` 안에서 부르는 `_log_error`). 시험의 오류 판정이 **센다**. 설계된
    /// 실패는 [`Self::note`] 로 적는다.
    #[track_caller]
    pub fn failure(&self, place: &str, detail: &str, err: &dyn Display) {
        let at = Location::caller();
        self.append(&failure_block(&stamp(), place, detail, at, err));
    }

    /// 서버를 끝내는 오류(정본 `run_server(fatal)`). 런처가 사유를 읽는 stderr(`boot.log`)에도 적는다.
    #[track_caller]
    pub fn fatal(&self, err: &dyn Display) {
        let at = Location::caller();
        let block = failure_block(&stamp(), "run_server(fatal)", "", at, err);
        self.append(&block);
        let _ = std::io::stderr().write_all(block.as_bytes());
    }

    pub fn signal(&self, signame: &str) {
        self.append(&format_signal(&stamp(), signame));
    }

    /// 블록 하나를 한 번의 쓰기로 덧붙인다. 여러 스레드의 블록이 서로 섞이지 않게.
    fn append(&self, block: &str) {
        let opened = std::fs::OpenOptions::new()
            .append(true)
            .create(true)
            .open(&self.path);
        if let Ok(mut f) = opened {
            let _ = f.write_all(block.as_bytes());
        }
    }
}

fn failure_block(
    stamp: &str,
    place: &str,
    detail: &str,
    at: &Location<'_>,
    err: &dyn Display,
) -> String {
    let trace = Trace::Raised {
        file: at.file().to_owned(),
        line: at.line(),
        frames: String::new(),
        message: format!("Error: {err}"),
    };
    format_block(stamp, place, detail, &trace)
}

fn stamp() -> String {
    chrono::Local::now().format("%Y-%m-%d %H:%M:%S").to_string()
}

/// 모든 스레드의 패닉을 `log` 에 적는다. 앞서 있던 훅도 이어서 부른다 — 기본 훅이 stderr
/// (`boot.log`)에 사유를 남긴다.
///
/// 훅은 프로세스에 하나뿐이라 `main` 에서 한 번만 부른다. 스택 넘침·abort·OS 예외는 훅을 지나지
/// 않아 여기 안 남는다.
pub fn install_panic_hook(log: ErrorLog) {
    let previous = std::panic::take_hook();
    let seen = AtomicU32::new(0);
    std::panic::set_hook(Box::new(move |info| {
        let thread = std::thread::current();
        let place = format!("panic({})", thread.name().unwrap_or("?"));
        let frames = if seen.fetch_add(1, Ordering::Relaxed) < BACKTRACE_BUDGET {
            std::backtrace::Backtrace::force_capture().to_string()
        } else {
            String::new()
        };
        let trace = Trace::Raised {
            file: info.location().map_or("?", |l| l.file()).to_owned(),
            line: info.location().map_or(0, |l| l.line()),
            frames,
            message: format!("Panic: {}", panic_text(info.payload())),
        };
        log.append(&format_block(&stamp(), &place, "", &trace));
        previous(info);
    }));
}

fn panic_text(payload: &dyn std::any::Any) -> &str {
    if let Some(s) = payload.downcast_ref::<&str>() {
        s
    } else if let Some(s) = payload.downcast_ref::<String>() {
        s
    } else {
        "(글이 아닌 패닉 값)"
    }
}
