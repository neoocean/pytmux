//! Windows PTY — 직접 소유하는 ConPTY(정본 `conpty._ConPty` + `pty_backend._OwnedConPty`).
//!
//! 지키는 것:
//! - 동기 명명 파이프 128KiB. 읽기와 쓰기는 **다른 파이프**라 서로 안 막는다.
//! - `bInheritHandles=FALSE`, SUSPENDED 생성 → 패널 Job 배정 → Resume.
//! - Job 은 BREAKAWAY_OK 이고 KILL_ON_JOB_CLOSE 는 없다. 트리 종료는 `TerminateJobObject` 뿐이다
//!   (ppid 순회·`taskkill /T` 는 PID 재사용으로 남을 죽인다).
//! - 자식이 죽어도 conhost 가 살아 있으면 EOF 가 안 온다. 감시 스레드가 자식 핸들을 기다렸다가
//!   의사 콘솔을 닫아 읽기를 EOF 로 깨운다.
//! - `ClosePseudoConsole` 은 출력이 다 빠질 때까지 멎을 수 있다. 늘 작업 스레드에서 하고 그동안
//!   읽기를 유지한다.
//!
//! 의도한 차이:
//! - 호스트 기본이 시스템 conhost 다. `PYTMUX_CONPTY_DIR` 에 `conpty.dll`+`OpenConsole.exe` 가 있으면
//!   그것을 쓴다(정본은 pywinpty 가 동봉한 것을 빌린다). `PYTMUX_CONPTY_DLL=system|conhost` 는
//!   정본처럼 시스템을 강제한다.
//! - 셸이 스스로 끝난 패널의 Job 핸들을 10초 타이머 대신 [`Pty`] 의 수명 동안 쥔다. 늦게 온
//!   close-tab 도 손자까지 끝낸다.
//! - 자식의 표준 핸들을 무효 값으로 **명시한다**(`STARTF_USESTDHANDLES`). 그래서 서버의 stdout·
//!   stderr 가 파이프나 NUL 이어도 자식이 그것을 물려받지 않고, 정본처럼 서버의 표준 핸들을 숨은
//!   콘솔로 바꿔치울 필요가 없다(서버 로그가 살아 있다).

mod child;
mod host;
mod query;

pub(crate) use child::{registry_path, spawn_detached};
pub use host::ConptyHost;
pub(crate) use query::*;

use crate::env::Env;
use crate::handshake::{self, LateStrip, Verdict};
use crate::{CloseKind, ExitStatus, Nudge, Pixels};
use child::{Child, Job};
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::{INVALID_HANDLE_VALUE, WAIT_OBJECT_0};
use windows_sys::Win32::Storage::FileSystem::{
    CreateFileW, FILE_FLAG_FIRST_PIPE_INSTANCE, OPEN_EXISTING, PIPE_ACCESS_INBOUND,
    PIPE_ACCESS_OUTBOUND,
};
use windows_sys::Win32::System::Console::{COORD, HPCON};
use windows_sys::Win32::System::Pipes::{
    CreateNamedPipeW, PIPE_TYPE_BYTE, PIPE_WAIT, PeekNamedPipe,
};
use windows_sys::Win32::System::Threading::{
    CreateEventW, INFINITE, SetEvent, WaitForMultipleObjects, WaitForSingleObject,
};

const PIPE_BUF: u32 = 128 * 1024;
/// 시작 핸드셰이크를 엿보는 시한.
const HANDSHAKE_WAIT: Duration = Duration::from_secs(1);
/// 코드페이지 도우미의 시한. 넘으면 죽인다 — 셸이 그린 뒤에 도는 chcp 는 화면을 지운다.
///
/// 의도한 차이: 정본은 이벤트 루프를 막으므로 1.5초다. 여기서는 패널을 띄우는 스레드만 기다린다. 바쁜
/// 상자에서는 프로세스 하나에 수 초가 걸리고, 짧게 끊으면 그 셸은 끝까지 949 로 남아 한글이 깨진다.
/// 서버가 내려가며 만들기를 기다리는 시한(10초)보다는 짧게 둔다.
const CODEPAGE_WAIT: Duration = Duration::from_secs(8);
/// 트리 종료를 확인하는 시한.
const TREE_WAIT: Duration = Duration::from_secs(2);

/// 패닉으로 오염된 잠금도 그대로 쓴다 — 지키는 값이 전부 단순 상태다.
fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

pub(crate) fn wide(s: impl AsRef<std::ffi::OsStr>) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    s.as_ref().encode_wide().chain([0]).collect()
}

fn millis(d: Duration) -> u32 {
    // INFINITE(0xFFFFFFFF) 로 접히지 않게 하나 아래에서 자른다.
    u32::try_from(d.as_millis())
        .unwrap_or(INFINITE)
        .min(INFINITE - 1)
}

fn coord(cols: u16, rows: u16) -> COORD {
    let side = |v: u16| v.clamp(1, i16::MAX as u16) as i16;
    COORD {
        X: side(cols),
        Y: side(rows),
    }
}

/// 동기 명명 파이프 한 쌍 `(우리 끝, conhost 끝)`. `inbound` 면 우리가 읽는다.
fn sync_pipe(inbound: bool) -> io::Result<(File, OwnedHandle)> {
    // 이름 충돌만 막는 번호다. 상태가 아니다.
    static SEQ: AtomicU32 = AtomicU32::new(0);
    let name = wide(format!(
        r"\\.\pipe\pytmux-server-conpty-{}-{}-{}",
        std::process::id(),
        SEQ.fetch_add(1, Ordering::Relaxed),
        u8::from(inbound)
    ));
    let (ours, theirs) = if inbound {
        (
            PIPE_ACCESS_INBOUND,
            windows_sys::Win32::Foundation::GENERIC_WRITE,
        )
    } else {
        (
            PIPE_ACCESS_OUTBOUND,
            windows_sys::Win32::Foundation::GENERIC_READ,
        )
    };
    // SAFETY: 이름은 NUL 로 끝나는 살아 있는 버퍼다.
    let srv = unsafe {
        CreateNamedPipeW(
            name.as_ptr(),
            ours | FILE_FLAG_FIRST_PIPE_INSTANCE,
            PIPE_TYPE_BYTE | PIPE_WAIT,
            1,
            PIPE_BUF,
            PIPE_BUF,
            0,
            std::ptr::null(),
        )
    };
    if srv == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: 방금 받은 유효 핸들의 유일한 주인이 된다.
    let srv = unsafe { File::from_raw_handle(srv) };
    // SAFETY: 위와 같은 이름 버퍼.
    let cli = unsafe {
        CreateFileW(
            name.as_ptr(),
            theirs,
            0,
            std::ptr::null(),
            OPEN_EXISTING,
            0,
            std::ptr::null_mut(),
        )
    };
    if cli == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: 방금 받은 유효 핸들의 유일한 주인이 된다.
    Ok((srv, unsafe { OwnedHandle::from_raw_handle(cli) }))
}

/// 셸을 아직 안 붙인 의사 콘솔. [`WarmPool`] 이 미리 만들어 둘 수 있다.
pub struct PseudoConsole {
    host: ConptyHost,
    hpc: Mutex<Option<HPCON>>,
    size: Mutex<(u16, u16)>,
    read: Arc<File>,
    write: File,
    /// 핸드셰이크를 엿보느라 먼저 읽은 출력 머리.
    head: Mutex<Vec<u8>>,
    strip: Mutex<LateStrip>,
    handshake_pending: AtomicBool,
    codepage_done: AtomicBool,
}

impl PseudoConsole {
    pub fn new(host: ConptyHost, cols: u16, rows: u16) -> io::Result<Self> {
        host::ensure_hidden_console();
        let (read, pty_out) = sync_pipe(true)?;
        let (write, pty_in) = sync_pipe(false)?;
        let hpc = host.create(coord(cols, rows), &pty_in, &pty_out)?;
        // conhost 가 제 몫을 복제했다. 여기서 놓아야 conhost 가 죽을 때 EOF 가 온다.
        drop((pty_in, pty_out));
        Ok(PseudoConsole {
            host,
            hpc: Mutex::new(Some(hpc)),
            size: Mutex::new((cols.max(1), rows.max(1))),
            read: Arc::new(read),
            write,
            head: Mutex::default(),
            strip: Mutex::default(),
            handshake_pending: AtomicBool::new(host.is_bundled()),
            codepage_done: AtomicBool::new(false),
        })
    }

    fn resize(&self, cols: u16, rows: u16) -> bool {
        let hpc = lock(&self.hpc);
        let Some(h) = *hpc else { return false };
        *lock(&self.size) = (cols.max(1), rows.max(1));
        self.host.resize(h, coord(cols, rows))
    }

    /// 콘솔 코드페이지를 UTF-8 로 맞춘다(정본 `force_utf8_codepage`). 한 번만.
    ///
    /// 콘솔 코드페이지는 붙어 있는 프로세스만 바꿀 수 있어 `chcp` 도우미를 잠깐 붙인다. 반드시
    /// 셸 **전**이다: DBCS 콘솔(949·932)에서 65001 로 바꾸면 conhost 가 화면을 통째로 지운다.
    pub fn prepare_codepage(&self) {
        if self.codepage_done.swap(true, Ordering::AcqRel) {
            return;
        }
        let keep = std::env::var("PYTMUX_KEEP_CODEPAGE").is_ok_and(|v| !v.trim().is_empty());
        // SAFETY: 인자 없는 조회다.
        if keep || unsafe { windows_sys::Win32::Globalization::GetOEMCP() } == 65001 {
            return;
        }
        let Some(hpc) = *lock(&self.hpc) else { return };
        let comspec = std::env::var("COMSPEC")
            .ok()
            .filter(|v| !v.is_empty())
            .unwrap_or_else(|| "cmd.exe".into());
        let line = crate::cmdline::join(&[comspec.as_str(), "/d", "/c"]) + " chcp 65001>nul";
        let Ok(helper) = Child::attach(hpc, &line, None, None, None) else {
            return;
        };
        // 도우미가 이 콘솔의 첫 클라다 — 번들 호스트는 지금 DA1 을 묻는다.
        self.answer_handshake();
        if !helper.wait_exit(CODEPAGE_WAIT) {
            helper.terminate();
        }
    }

    /// 번들 호스트의 시작 DA1 에 한 번 답한다([`crate::handshake`]). 첫 클라를 붙인 직후에만 돈다.
    fn answer_handshake(&self) {
        if !self.handshake_pending.swap(false, Ordering::AcqRel) {
            return;
        }
        let deadline = Instant::now() + HANDSHAKE_WAIT;
        let mut head = Vec::new();
        let mut timed_out = false;
        loop {
            let mut avail = 0u32;
            // SAFETY: 읽기 핸들은 self 가 쥐고 있고 받는 자리는 지역 변수다.
            let ok = unsafe {
                PeekNamedPipe(
                    self.read.as_raw_handle(),
                    std::ptr::null_mut(),
                    0,
                    std::ptr::null_mut(),
                    &mut avail,
                    std::ptr::null_mut(),
                )
            };
            if ok == 0 {
                break; // 호스트가 벌써 닫혔다
            }
            if avail > 0 {
                let mut buf = vec![0u8; avail.min(PIPE_BUF) as usize];
                let Ok(n) = (&*self.read).read(&mut buf) else {
                    break;
                };
                head.extend_from_slice(&buf[..n]);
                match handshake::judge(&head) {
                    Verdict::Answer(rest) => {
                        let _ = (&self.write).write_all(handshake::DA1_REPLY);
                        head = rest;
                        break;
                    }
                    Verdict::NotAsked => break,
                    Verdict::More => continue,
                }
            }
            if Instant::now() >= deadline {
                timed_out = true;
                break;
            }
            std::thread::sleep(Duration::from_millis(2));
        }
        *lock(&self.head) = head;
        if timed_out {
            *lock(&self.strip) = LateStrip::armed();
        }
    }

    /// 셸을 붙인다. 실패하면 의사 콘솔은 닫힌다.
    pub fn spawn(self, argv: &[String], cwd: Option<&Path>, env: Option<&Env>) -> io::Result<Pty> {
        self.prepare_codepage();
        let line = child::command_line(argv, env)?;
        let hpc = lock(&self.hpc).ok_or(io::ErrorKind::BrokenPipe)?;
        let job = Job::new();
        let child = Child::attach(hpc, &line, cwd, env, job.as_ref())?;
        let job = job.filter(|_| child.in_job);
        // 도우미가 안 돌았으면 셸이 첫 클라다.
        self.answer_handshake();
        // conhost 킥: 같은 크기는 무시될 수 있어 한 줄 토글한다(그린 것이 아직 없다).
        let (cols, rows) = *lock(&self.size);
        self.host.resize(hpc, coord(cols, rows.saturating_sub(1)));
        self.host.resize(hpc, coord(cols, rows));
        let stop_event = Event::new()?;
        Ok(Pty {
            owner: Arc::new(Owner(Arc::new(Inner {
                console: self,
                child,
                job,
                stop: AtomicBool::new(false),
                stop_event,
                reader: Mutex::default(),
                write_lock: Mutex::new(()),
                close: Mutex::default(),
                closed: Condvar::new(),
            }))),
        })
    }

    /// 의사 콘솔을 닫는다. 출력을 다 읽어 줄 때까지 멎을 수 있다.
    fn hangup(&self) {
        let hpc = lock(&self.hpc).take();
        if let Some(h) = hpc {
            self.host.close(h);
        }
    }
}

impl Drop for PseudoConsole {
    fn drop(&mut self) {
        // 셸을 못 붙였거나 풀에 남은 것. 읽는 이가 없으니 비우면서 닫는다.
        if let Some(h) = lock(&self.hpc).take() {
            let host = self.host;
            spawn_drain(self.read.clone());
            run_worker("pty-conpty-drop", move || host.close(h));
        }
    }
}

/// 남은 출력을 읽어 버린다. conhost 가 쓰기 끝을 닫으면 끝난다.
fn spawn_drain(read: Arc<File>) {
    run_worker("pty-conpty-drain", move || {
        let mut buf = vec![0u8; 65536];
        while matches!((&*read).read(&mut buf), Ok(n) if n > 0) {}
    });
}

fn run_worker(name: &str, f: impl FnOnce() + Send + 'static) {
    // 스레드를 못 만드는 상자면 할 수 있는 것이 없다 — 핸들 하나가 남을 뿐 멈추지는 않는다.
    let _ = std::thread::Builder::new().name(name.into()).spawn(f);
}

struct Event(OwnedHandle);

impl Event {
    fn new() -> io::Result<Self> {
        // SAFETY: 이름·보안 속성 없는 수동 리셋 이벤트.
        let h = unsafe { CreateEventW(std::ptr::null(), 1, 0, std::ptr::null()) };
        if h.is_null() {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: 방금 받은 유효 핸들의 유일한 주인이 된다.
        Ok(Event(unsafe { OwnedHandle::from_raw_handle(h) }))
    }

    fn set(&self) {
        // SAFETY: 살아 있는 이벤트 핸들.
        unsafe { SetEvent(self.0.as_raw_handle()) };
    }
}

#[derive(Default)]
struct ReaderState {
    active: bool,
    watching: bool,
}

#[derive(Default)]
struct CloseState {
    started: bool,
    done: bool,
    tree: bool,
    tree_done: bool,
    tree_result: Option<bool>,
    draining: bool,
}

struct Inner {
    console: PseudoConsole,
    child: Child,
    job: Option<Job>,
    /// 명시적으로 닫았다 — 남은 출력은 버린다.
    stop: AtomicBool,
    stop_event: Event,
    reader: Mutex<ReaderState>,
    /// 한 번의 write 가 다른 write 와 섞이지 않게.
    write_lock: Mutex<()>,
    close: Mutex<CloseState>,
    closed: Condvar,
}

/// 마지막 [`Pty`] 가 사라지면 닫는다. 감시·작업 스레드는 `Inner` 만 쥔다.
struct Owner(Arc<Inner>);

impl Drop for Owner {
    fn drop(&mut self) {
        self.0.begin_close(CloseKind::Hangup, false);
    }
}

/// 의사 콘솔에 붙은 셸. 복제는 싸고 같은 패널을 가리킨다.
#[derive(Clone)]
pub struct Pty {
    owner: Arc<Owner>,
}

impl Pty {
    pub(crate) fn spawn(
        argv: &[String],
        cols: u16,
        rows: u16,
        cwd: Option<&Path>,
        env: Option<&Env>,
    ) -> io::Result<Pty> {
        PseudoConsole::new(ConptyHost::from_env(), cols, rows)?.spawn(argv, cwd, env)
    }

    fn inner(&self) -> &Arc<Inner> {
        &self.owner.0
    }

    pub fn pid(&self) -> u32 {
        self.inner().child.pid
    }

    /// 읽기 반쪽. 한 번에 하나만 있고(이미 있으면 `None`), 버리면 다시 뗄 수 있다.
    ///
    /// 자식 종료 감시는 여기서 시작한다 — 읽는 이가 없을 때 닫으면 마지막 출력을 잃는다.
    pub fn take_reader(&self) -> Option<PtyReader> {
        let inner = self.inner();
        let mut state = lock(&inner.reader);
        if state.active {
            return None;
        }
        if !state.watching {
            let watched = inner.clone();
            std::thread::Builder::new()
                .name(format!("pty-wait-{}", self.pid()))
                .spawn(move || watched.watch_exit())
                .ok()?;
            state.watching = true;
        }
        state.active = true;
        Some(PtyReader {
            head: std::mem::take(&mut *lock(&inner.console.head)),
            inner: inner.clone(),
        })
    }

    /// 자식의 입력에 전부 쓴다. 닫혔으면 `BrokenPipe`.
    ///
    /// 파이프 버퍼(128KiB)를 넘는 붙여넣기는 conhost 가 읽을 때까지 기다린다. 읽기는 안 막는다.
    pub fn write(&self, data: &[u8]) -> io::Result<()> {
        let inner = self.inner();
        let _turn = lock(&inner.write_lock);
        if lock(&inner.close).started {
            return Err(io::ErrorKind::BrokenPipe.into());
        }
        (&inner.console.write).write_all(data)
    }

    /// 적용됐으면 `true`. 픽셀 크기는 ConPTY 에 칸이 없어 버린다.
    pub fn set_winsize(&self, rows: u16, cols: u16, _pixels: Option<Pixels>) -> bool {
        self.inner().console.resize(cols, rows)
    }

    /// 앱이 화면을 다시 그리게 한 줄 **늘린다**. 부른 쪽이 간격 뒤에 `set_winsize` 로 되돌린다.
    ///
    /// 곧바로 되돌리면 앱은 «안 바뀌었다» 로 본다. 다시 칠한 줄이 스크롤백에 한 번 더 남는 것은 화면
    /// 모델 쪽이 거둔다(`vt` 의 `Screen::watch_repaint`).
    pub fn nudge(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> Nudge {
        if self.set_winsize(crate::nudge_rows(rows, true), cols, pixels) {
            Nudge::RestoreLater
        } else {
            Nudge::Failed
        }
    }

    /// 셸을 끝낸다. Windows 에는 graceful 과 강제의 구분이 없다.
    pub fn terminate(&self) {
        self.inner().child.terminate();
    }

    pub fn kill(&self) {
        self.terminate();
    }

    /// 자손까지 끝낼 수 있나 = 패널 Job 이 있나.
    pub fn tree_capable(&self) -> bool {
        self.inner().job.is_some()
    }

    /// 셸과 자손을 전부 끝낸다. `Some(true)` = Job 이 빈 것을 확인, `Some(false)` = 셸만 끝냈거나
    /// 확인을 못 했다. 최대 2초 막힌다.
    pub fn kill_tree(&self) -> Option<bool> {
        Some(self.inner().kill_tree())
    }

    /// 끝났으면 종료값. 기다리지 않는다.
    pub fn reap(&self) -> Option<ExitStatus> {
        self.wait(Duration::ZERO)
    }

    pub fn wait(&self, timeout: Duration) -> Option<ExitStatus> {
        let child = &self.inner().child;
        child.wait_exit(timeout).then(|| child.exit_status())
    }

    /// 닫기를 시작하고 곧바로 돌아온다. 여러 번 불러도 되고, 나중에 `Tree` 로 올릴 수도 있다.
    pub fn begin_close(&self, kind: CloseKind) -> CloseTicket {
        self.inner().begin_close(kind, false);
        CloseTicket {
            inner: self.inner().clone(),
        }
    }

    /// 닫고 끝날 때까지 기다린다(느릴 수 있다).
    pub fn close(&self) {
        self.begin_close(CloseKind::Hangup).wait(None);
    }

    /// 패널에서 떼어낸 셸을 거둔다. `grace` 는 POSIX 의 SIGHUP 유예다(여기서는 쓸 일이 없다).
    pub fn retire(self, _grace: Duration) {
        self.begin_close(CloseKind::Terminate);
    }

    /// 호스트가 자식의 단말 질의(DA1·DSR·CPR)에 스스로 답하지 않고 넘기나. 번들만 그렇다.
    /// `true` 면 패널 파서가 답해야 한다.
    pub fn forwards_queries(&self) -> bool {
        self.inner().console.host.is_bundled()
    }

    /// 전경 명령 이름의 추정(최심 자손).
    pub fn foreground_command(&self) -> Option<String> {
        crate::proc::foreground_command(self.pid())
    }
}

impl Inner {
    fn watch_exit(self: Arc<Self>) {
        let handles = [self.child.raw(), self.stop_event.0.as_raw_handle()];
        // SAFETY: 두 핸들 다 self 가 쥐고 있어 기다리는 동안 살아 있다.
        let r = unsafe { WaitForMultipleObjects(2, handles.as_ptr(), 0, INFINITE) };
        if r == WAIT_OBJECT_0 {
            self.begin_close(CloseKind::Hangup, true);
        }
    }

    fn kill_tree(&self) -> bool {
        let Some(job) = &self.job else {
            self.child.terminate();
            return false;
        };
        if !job.terminate() {
            self.child.terminate();
            return false;
        }
        let deadline = Instant::now() + TREE_WAIT;
        loop {
            match job.active() {
                Some(0) => return true,
                None => return false, // 못 물은 것을 0 으로 접지 않는다
                Some(_) if Instant::now() >= deadline => return false,
                Some(_) => std::thread::sleep(Duration::from_millis(20)),
            }
        }
    }

    /// `natural` = 자식이 스스로 끝났다. 마지막 출력은 읽는 이에게 그대로 간다.
    fn begin_close(self: &Arc<Self>, kind: CloseKind, natural: bool) {
        if !natural {
            self.stop.store(true, Ordering::Release);
            self.stop_event.set();
        }
        // 잠금 차례는 늘 reader → close 다.
        let has_reader = lock(&self.reader).active;
        let mut c = lock(&self.close);
        let tree = kind == CloseKind::Tree && !c.tree;
        c.tree |= tree;
        let first = !std::mem::replace(&mut c.started, true);
        // 명시적 닫기는 읽는 이가 멈춰 있어도 진행돼야 한다 — 어차피 버릴 출력이니 같이 비운다.
        if (!natural || !has_reader) && !c.draining && !c.done {
            c.draining = true;
            spawn_drain(self.console.read.clone());
        }
        drop(c);
        if !first && !tree {
            return;
        }
        let me = self.clone();
        run_worker("pty-conpty-close", move || {
            if tree {
                let r = me.kill_tree();
                let mut c = lock(&me.close);
                c.tree_done = true;
                c.tree_result = Some(r);
                me.closed.notify_all();
            } else if kind == CloseKind::Terminate {
                me.child.terminate();
            }
            if first {
                me.console.hangup();
                lock(&me.close).done = true;
                me.closed.notify_all();
            }
        });
    }
}

/// 진행 중인 닫기. 버려도 닫기는 계속된다.
pub struct CloseTicket {
    inner: Arc<Inner>,
}

impl CloseTicket {
    /// 닫기(와 요청한 트리 종료)가 끝나면 `true`. `None` 이면 끝까지 기다린다.
    pub fn wait(&self, timeout: Option<Duration>) -> bool {
        let deadline = timeout.map(|t| Instant::now() + t);
        let mut c = lock(&self.inner.close);
        loop {
            if c.done && (!c.tree || c.tree_done) {
                return true;
            }
            c = match deadline {
                None => (self.inner.closed.wait(c)).unwrap_or_else(PoisonError::into_inner),
                Some(d) => {
                    let left = d.saturating_duration_since(Instant::now());
                    if left.is_zero() {
                        return false;
                    }
                    (self.inner.closed.wait_timeout(c, left))
                        .unwrap_or_else(PoisonError::into_inner)
                        .0
                }
            };
        }
    }

    /// `Tree` 로 닫았을 때 자손까지 다 끝났나. 아직이면 `None`.
    pub fn tree_result(&self) -> Option<bool> {
        lock(&self.inner.close).tree_result
    }
}

/// 읽기 반쪽. `read` 는 출력이 올 때까지 막히고, 자식이 끝나거나 닫히면 0 을 준다.
///
/// 읽기를 잠시 멈추는 것(백프레셔)은 그냥 `read` 를 안 부르는 것이다.
pub struct PtyReader {
    inner: Arc<Inner>,
    head: Vec<u8>,
}

impl PtyReader {
    /// 늦게 온 핸드셰이크 질의를 걷고 남은 길이.
    fn strip(&self, buf: &mut [u8], n: usize) -> usize {
        match lock(&self.inner.console.strip).cut(&buf[..n]) {
            Some((a, b)) => {
                buf.copy_within(b..n, a);
                n - (b - a)
            }
            None => n,
        }
    }
}

impl Read for PtyReader {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        if !self.head.is_empty() && !self.inner.stop.load(Ordering::Acquire) {
            let n = self.head.len().min(buf.len());
            buf[..n].copy_from_slice(&self.head[..n]);
            self.head.drain(..n);
            let n = self.strip(buf, n);
            if n > 0 {
                return Ok(n);
            }
        }
        loop {
            // std 가 파이프의 BROKEN_PIPE 를 EOF(0)로 접어 준다.
            let n = (&*self.inner.console.read).read(buf)?;
            if n == 0 {
                return Ok(0);
            }
            if self.inner.stop.load(Ordering::Acquire) {
                continue; // 닫는 중 — 비우기만 한다
            }
            let n = self.strip(buf, n);
            if n > 0 {
                return Ok(n);
            }
        }
    }
}

impl Drop for PtyReader {
    fn drop(&mut self) {
        // 안 읽은 머리는 다음 읽는 이의 몫이다.
        *lock(&self.inner.console.head) = std::mem::take(&mut self.head);
        lock(&self.inner.reader).active = false;
        let mut c = lock(&self.inner.close);
        // 자연 닫기가 이 읽기를 믿고 진행 중이었다면 이어서 비운다 — 안 그러면 닫기가 멎는다.
        if c.started && !c.done && !c.draining {
            c.draining = true;
            spawn_drain(self.inner.console.read.clone());
        }
    }
}

/// 의사 콘솔 하나를 미리 만들어 두는 풀(정본 §6A). 새 탭에서 호스트 기동과 코드페이지 도우미의
/// 시간을 뺀다. 서버가 하나 쥐고, 놓으면 남은 콘솔도 닫힌다.
pub struct WarmPool {
    host: ConptyHost,
    slot: Arc<Mutex<PoolSlot>>,
}

#[derive(Default)]
struct PoolSlot {
    ready: Option<PseudoConsole>,
    filling: bool,
    closed: bool,
}

impl WarmPool {
    /// 만들고 곧바로 백그라운드에서 한 칸을 채운다.
    pub fn new(host: ConptyHost) -> Self {
        let pool = WarmPool {
            host,
            slot: Arc::default(),
        };
        pool.refill();
        pool
    }

    fn refill(&self) {
        let mut slot = lock(&self.slot);
        if slot.filling || slot.ready.is_some() {
            return;
        }
        let (host, shared) = (self.host, self.slot.clone());
        slot.filling = std::thread::Builder::new()
            .name("pty-conpty-pool".into())
            .spawn(move || {
                let made = PseudoConsole::new(host, 120, 30);
                if let Ok(pc) = &made {
                    pc.prepare_codepage();
                }
                let mut slot = lock(&shared);
                slot.filling = false;
                if !slot.closed {
                    slot.ready = made.ok();
                }
            })
            .is_ok();
    }

    /// 준비된 것이 있으면 그것에, 없으면 새로 만들어 셸을 붙인다. 뒤에서 다시 채운다.
    pub fn spawn(
        &self,
        argv: &[String],
        cols: u16,
        rows: u16,
        cwd: Option<&Path>,
        env: Option<&Env>,
    ) -> io::Result<Pty> {
        let ready = lock(&self.slot).ready.take();
        self.refill();
        let pc = match ready {
            Some(pc) => {
                pc.resize(cols, rows);
                pc
            }
            None => PseudoConsole::new(self.host, cols, rows)?,
        };
        pc.spawn(argv, cwd, env)
    }
}

impl Drop for WarmPool {
    fn drop(&mut self) {
        let mut slot = lock(&self.slot);
        slot.closed = true;
        slot.ready = None;
    }
}

/// 핸들이 `timeout` 안에 시그널됐나.
pub(crate) fn wait_handle(h: windows_sys::Win32::Foundation::HANDLE, timeout: Duration) -> bool {
    // SAFETY: 부르는 쪽이 살아 있는 핸들을 넘긴다. 잘못된 값이면 WAIT_FAILED 다.
    unsafe { WaitForSingleObject(h, millis(timeout)) == WAIT_OBJECT_0 }
}
