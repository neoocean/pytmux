//! Unix PTY(정본 `pty_backend._UnixPty`)와 POSIX 쪽 프로세스 조회(`proc.py`).
//!
//! 지키는 것:
//! - fork 와 exec 사이에는 async-signal-safe 호출만 한다. argv·환경·실행 후보는 fork 전에 C 문자열로
//!   만든다(다중 스레드 프로세스라 자식에서 할당하면 잠긴 malloc 에 걸릴 수 있다).
//! - master 는 CLOEXEC 다. 새면 형제 패널의 출력이 섞인다.
//! - 읽기의 EIO 는 EOF 다. 쓰기는 부분 쓰기를 이어 쓰고 총 2초 뒤 버린다.
//! - 시그널은 [`crate::signal`] 로만 나간다. 이미 거둔 pid 에는 안 쏜다(재사용됐을 수 있다).
//!
//! 의도한 차이:
//! - 자식의 SIGPIPE 를 기본값으로, 시그널 마스크를 빈 것으로 되돌린다. Rust 런타임은 SIGPIPE 를
//!   무시로 두는데 exec 가 그것을 물려줘 `yes | head` 가 안 끝난다.
//! - 창 크기를 fork 전에 준다(정본은 뒤에 준다).
//! - 쓰기를 시한까지 다 못 하면 조용히 버리지 않고 `TimedOut` 을 돌려준다.

use crate::env::Env;
use crate::proc::{ProcessIdentity, ProcessTable};
use crate::signal;
use crate::{CloseKind, ExitStatus, Nudge, Pixels};
use std::ffi::{CString, OsStr, OsString};
use std::io::{self, Read};
use std::os::unix::ffi::{OsStrExt, OsStringExt};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// 자식이 stdin 을 안 읽어 버퍼가 찼을 때 쓰기가 기다리는 총 상한.
const WRITE_DEADLINE: Duration = Duration::from_secs(2);

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

fn check(r: libc::c_int) -> io::Result<libc::c_int> {
    if r < 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(r)
    }
}

/// 우리가 주인인 fd 하나.
struct Fd(libc::c_int);

impl Drop for Fd {
    fn drop(&mut self) {
        // SAFETY: 이 값만 이 fd 를 닫는다.
        unsafe { libc::close(self.0) };
    }
}

impl Fd {
    fn set_cloexec(&self, on: bool) -> io::Result<()> {
        // SAFETY: 살아 있는 fd 의 플래그만 만진다.
        unsafe {
            let flags = check(libc::fcntl(self.0, libc::F_GETFD))?;
            let flags = if on {
                flags | libc::FD_CLOEXEC
            } else {
                flags & !libc::FD_CLOEXEC
            };
            check(libc::fcntl(self.0, libc::F_SETFD, flags))?;
        }
        Ok(())
    }

    fn set_nonblocking(&self) -> io::Result<()> {
        // SAFETY: 위와 같다.
        unsafe {
            let flags = check(libc::fcntl(self.0, libc::F_GETFL))?;
            check(libc::fcntl(self.0, libc::F_SETFL, flags | libc::O_NONBLOCK))?;
        }
        Ok(())
    }

    fn read(&self, buf: &mut [u8]) -> io::Result<usize> {
        // SAFETY: 버퍼와 그 길이를 함께 준다.
        let n = unsafe { libc::read(self.0, buf.as_mut_ptr().cast(), buf.len()) };
        usize::try_from(n).map_err(|_| io::Error::last_os_error())
    }

    fn write(&self, buf: &[u8]) -> io::Result<usize> {
        // SAFETY: 위와 같다.
        let n = unsafe { libc::write(self.0, buf.as_ptr().cast(), buf.len()) };
        usize::try_from(n).map_err(|_| io::Error::last_os_error())
    }
}

/// 하나라도 준비될 때까지 기다린다. `None` 은 무한. 시그널에 깨면 준비된 것 없이 돌아올 수 있다.
fn poll(fds: &mut [libc::pollfd], timeout: Option<Duration>) -> io::Result<()> {
    let ms = timeout.map_or(-1, |t| {
        libc::c_int::try_from(t.as_millis()).unwrap_or(libc::c_int::MAX)
    });
    // SAFETY: 배열과 그 길이를 함께 준다.
    let r = unsafe { libc::poll(fds.as_mut_ptr(), fds.len() as libc::nfds_t, ms) };
    if r < 0 {
        let e = io::Error::last_os_error();
        if e.kind() != io::ErrorKind::Interrupted {
            return Err(e);
        }
    }
    // 옛 macOS 의 poll 은 tty 장치에 POLLNVAL 을 준다. fd 는 우리가 쥐고 있어 닫혔을 리 없다 —
    // 짧게 쉬고 부른 쪽이 직접 읽거나 써 보게 한다.
    if fds.iter().any(|f| f.revents & libc::POLLNVAL != 0) {
        std::thread::sleep(Duration::from_millis(5));
    }
    Ok(())
}

fn interest(fd: &Fd, events: libc::c_short) -> libc::pollfd {
    libc::pollfd {
        fd: fd.0,
        events,
        revents: 0,
    }
}

fn winsize(cols: u16, rows: u16, pixels: Option<Pixels>) -> libc::winsize {
    let (x, y) = pixels.unwrap_or((0, 0));
    libc::winsize {
        ws_row: rows,
        ws_col: cols,
        ws_xpixel: x,
        ws_ypixel: y,
    }
}

struct Shell {
    status: Option<ExitStatus>,
    /// 다른 누가 거뒀거나 내 자식이 아니다. 그 pid 에 더는 안 쏜다.
    gone: bool,
}

struct Inner {
    /// 닫으면 비운다. 읽기·쓰기는 쓰는 동안만 복제를 쥔다.
    master: Mutex<Option<Arc<Fd>>>,
    /// 닫을 때 막혀 있는 읽기를 깨우는 파이프.
    wake: (Fd, Fd),
    pid: i32,
    stop: AtomicBool,
    reading: AtomicBool,
    write_lock: Mutex<()>,
    shell: Mutex<Shell>,
}

impl Drop for Inner {
    fn drop(&mut self) {
        // master 가 닫히면 커널이 전경 그룹에 SIGHUP 을 준다. 좀비는 부른 쪽이 거둔다(retire).
        self.shut();
    }
}

/// 의사 터미널에 붙은 셸. 복제는 싸고 같은 패널을 가리킨다.
#[derive(Clone)]
pub struct Pty {
    inner: Arc<Inner>,
}

impl Pty {
    pub(crate) fn spawn(
        argv: &[String],
        cols: u16,
        rows: u16,
        cwd: Option<&Path>,
        env: Option<&Env>,
    ) -> io::Result<Pty> {
        let plan = ExecPlan::new(argv, cwd, env)?;
        // openpty 와 CLOEXEC 사이에 형제 패널이 fork 하면 master 가 샌다. 우리 fork 끼리는 막는다.
        static SPAWN: Mutex<()> = Mutex::new(());
        let turn = lock(&SPAWN);
        let (mut master, mut slave) = (-1, -1);
        let mut size = winsize(cols.max(1), rows.max(1), None);
        // SAFETY: 받는 자리는 지역 변수이고 이름·termios 는 안 준다.
        check(unsafe {
            libc::openpty(
                &mut master,
                &mut slave,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                &mut size,
            )
        })?;
        let (master, slave) = (Fd(master), Fd(slave));
        master.set_cloexec(true)?;
        slave.set_cloexec(true)?;
        master.set_nonblocking()?;
        let wake = wake_pipe()?;
        // SAFETY: 자식은 run_child 만 돌고 그 안에서는 async-signal-safe 호출만 한다.
        let pid = unsafe { libc::fork() };
        if pid == 0 {
            // SAFETY: fork 직후의 자식이다. plan 의 버퍼는 fork 가 복사한 메모리에 그대로 있다.
            unsafe { run_child(slave.0, &plan) }
        }
        check(pid)?;
        drop(turn);
        Ok(Self::from_parts(master, wake, pid))
    }

    fn from_parts(master: Fd, wake: (Fd, Fd), pid: i32) -> Pty {
        Pty {
            inner: Arc::new(Inner {
                master: Mutex::new(Some(Arc::new(master))),
                wake,
                pid,
                stop: AtomicBool::new(false),
                reading: AtomicBool::new(false),
                write_lock: Mutex::new(()),
                shell: Mutex::new(Shell {
                    status: None,
                    gone: false,
                }),
            }),
        }
    }

    /// 제자리 재시작(exec) 뒤 물려받은 master fd 와 자식을 다시 감싼다(정본 `adopt`).
    ///
    /// # Safety
    /// `fd` 는 열려 있는 PTY master 이고 이 호출이 그 주인이 된다.
    pub unsafe fn adopt(fd: i32, pid: u32, cols: u16, rows: u16) -> io::Result<Pty> {
        let master = Fd(fd);
        let pid = pid_arg(pid)
            .filter(|&p| p > 1)
            .ok_or(io::ErrorKind::InvalidInput)?;
        master.set_cloexec(true)?;
        master.set_nonblocking()?;
        let pty = Self::from_parts(master, wake_pipe()?, pid);
        pty.set_winsize(rows, cols, None);
        Ok(pty)
    }

    /// 제자리 재시작에 넘길 master fd. CLOEXEC 를 푼다 — exec 가 실패하면 `false` 로 다시 건다.
    pub fn inherit_master(&self, inheritable: bool) -> io::Result<i32> {
        let master = self.inner.master()?;
        master.set_cloexec(!inheritable)?;
        Ok(master.0)
    }

    pub fn pid(&self) -> u32 {
        self.inner.pid.unsigned_abs()
    }

    /// 읽기 반쪽. 한 번에 하나만 있고(이미 있으면 `None`), 버리면 다시 뗄 수 있다.
    pub fn take_reader(&self) -> Option<PtyReader> {
        if self.inner.reading.swap(true, Ordering::AcqRel) {
            return None;
        }
        Some(PtyReader {
            master: self.inner.master().ok(),
            inner: self.inner.clone(),
        })
    }

    /// 읽기만 멈춘다. 읽는 이는 읽던 것을 마저 받은 뒤 EOF 를 받고, 셸과 master 는 그대로다(제자리
    /// 재시작). 안 읽은 출력은 커널이 쥐고 있다가 [`adopt`](Self::adopt) 한 쪽에 준다. 되돌릴 수 없다.
    pub fn halt_reader(&self) {
        self.inner.stop.store(true, Ordering::Release);
        let _ = self.inner.wake.1.write(b"x");
    }

    /// 자식의 입력에 전부 쓴다. 닫혔으면 `BrokenPipe`, 2초 안에 다 못 쓰면 `TimedOut`(나머지는 버린다).
    pub fn write(&self, data: &[u8]) -> io::Result<()> {
        let _turn = lock(&self.inner.write_lock);
        let master = self.inner.master()?;
        let mut rest = data;
        let mut deadline = None;
        while !rest.is_empty() {
            match master.write(rest) {
                Ok(n) => rest = rest.get(n..).unwrap_or_default(),
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    let until = *deadline.get_or_insert_with(|| Instant::now() + WRITE_DEADLINE);
                    let left = until.saturating_duration_since(Instant::now());
                    if left.is_zero() || self.inner.stop.load(Ordering::Acquire) {
                        return Err(io::ErrorKind::TimedOut.into());
                    }
                    let mut fds = [
                        interest(&master, libc::POLLOUT),
                        interest(&self.inner.wake.0, libc::POLLIN),
                    ];
                    poll(&mut fds, Some(left))?;
                }
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }

    /// 적용됐으면 `true`. 커널이 전경 그룹에 SIGWINCH 를 준다.
    pub fn set_winsize(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> bool {
        let Ok(master) = self.inner.master() else {
            return false;
        };
        let size = winsize(cols.max(1), rows.max(1), pixels);
        // SAFETY: 살아 있는 fd 와 지역 구조체.
        unsafe { libc::ioctl(master.0, libc::TIOCSWINSZ as _, &raw const size) == 0 }
    }

    /// 앱이 화면을 다시 그리게 한 줄 줄였다 곧바로 되돌린다.
    pub fn nudge(&self, rows: u16, cols: u16, pixels: Option<Pixels>) -> Nudge {
        if self.set_winsize(crate::nudge_rows(rows, false), cols, pixels)
            && self.set_winsize(rows, cols, pixels)
        {
            Nudge::Done
        } else {
            Nudge::Failed
        }
    }

    /// 셸 그룹에 SIGHUP — 종료 훅이 돌 틈을 준다.
    pub fn terminate(&self) {
        self.inner.signal_shell(libc::SIGHUP);
    }

    /// 셸 그룹에 SIGKILL.
    pub fn kill(&self) {
        self.inner.signal_shell(libc::SIGKILL);
    }

    pub fn tree_capable(&self) -> bool {
        true
    }

    /// 전경 작업 그룹과 셸 그룹에 SIGHUP. 작업 제어 셸은 앱을 제 그룹에 띄워 셸 그룹만 치면 앱이
    /// 남는다. 다 끝났는지 확인할 길이 없어 늘 `None` 이다.
    pub fn kill_tree(&self) -> Option<bool> {
        if let Some(group) = self.foreground_group() {
            signal::signal_group(group, libc::SIGHUP);
        }
        self.terminate();
        None
    }

    /// PTY 의 전경 프로세스 그룹. 모르면 `None`(0·1 은 그룹 id 로 안 내보낸다).
    pub fn foreground_group(&self) -> Option<i32> {
        let master = self.inner.master().ok()?;
        // SAFETY: 살아 있는 fd 의 조회다.
        let group = unsafe { libc::tcgetpgrp(master.0) };
        (group > 1).then_some(group)
    }

    /// 전경 명령 이름(`-zsh` 는 `zsh` 로).
    pub fn foreground_command(&self) -> Option<String> {
        group_command(u32::try_from(self.foreground_group()?).ok()?)
    }

    /// 끝났으면 거두고 종료값을 준다. 기다리지 않는다.
    pub fn reap(&self) -> Option<ExitStatus> {
        self.inner.reap()
    }

    pub fn wait(&self, timeout: Duration) -> Option<ExitStatus> {
        let deadline = Instant::now().checked_add(timeout);
        loop {
            // 잠금을 쥔 채 막히면 그동안 kill 이 못 나간다 — 짧게 되묻는다.
            let status = self.inner.reap();
            let over = deadline.is_some_and(|d| Instant::now() >= d);
            if status.is_some() || over || lock(&self.inner.shell).gone {
                return status;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    /// 시그널을 보내고 master 를 놓는다. 여기서는 곧바로 끝난다. 좀비는 `reap`·`wait`·`retire` 가 거둔다.
    ///
    /// 읽는 이는 깨어나 EOF 를 받는다. 읽는 이가 `read` 밖에 멈춰 있으면 그 손잡이를 버리거나 다시
    /// 읽을 때 master 가 닫힌다.
    pub fn begin_close(&self, kind: CloseKind) -> CloseTicket {
        match kind {
            CloseKind::Hangup => {}
            CloseKind::Terminate => self.terminate(),
            CloseKind::Tree => {
                self.kill_tree();
            }
        }
        self.inner.shut();
        CloseTicket(())
    }

    pub fn close(&self) {
        self.begin_close(CloseKind::Hangup);
    }

    /// 패널에서 떼어낸 셸을 거둔다(정본 `_retire_pty`): SIGHUP → `grace` 안에 안 죽으면 SIGKILL →
    /// 좀비 회수. 뒤에서 하고 곧바로 돌아온다.
    ///
    /// SIGKILL 로 시작하지 않는다 — Claude Code 는 종료 훅을 못 돌리면 다음 화면 모드를 망가뜨리는
    /// 기록을 남긴다(pytmux-415).
    pub fn retire(self, grace: Duration) {
        self.begin_close(CloseKind::Terminate);
        let me = self.clone();
        let work = move || {
            if me.wait(grace).is_none() {
                me.kill();
                me.wait(Duration::from_secs(5));
            }
        };
        let spawned = std::thread::Builder::new()
            .name("pty-retire".into())
            .spawn(work);
        if spawned.is_err() {
            self.kill(); // 뒤에서 못 하면 확실한 쪽으로
        }
    }

    /// 커널 PTY 는 질의를 다루지 않는다 — 답은 늘 패널 파서의 몫이다(Windows 번들 호스트용 값).
    pub fn forwards_queries(&self) -> bool {
        false
    }
}

impl Inner {
    fn master(&self) -> io::Result<Arc<Fd>> {
        lock(&self.master)
            .clone()
            .ok_or_else(|| io::ErrorKind::BrokenPipe.into())
    }

    fn shut(&self) {
        self.stop.store(true, Ordering::Release);
        // 넣기만 하고 안 읽는다 — 그 뒤의 모든 poll 이 곧바로 깬다. 꽉 차도 이미 깬 상태다.
        let _ = self.wake.1.write(b"x");
        *lock(&self.master) = None;
    }

    fn reap_locked(&self, shell: &mut Shell) -> Option<ExitStatus> {
        if shell.status.is_some() || shell.gone || self.pid <= 1 {
            return shell.status;
        }
        let mut raw = 0;
        // SAFETY: pid 는 1 보다 크다 — 0 이하면 «아무 자식» 을 거둬 남의 회수를 굶긴다.
        let r = unsafe { libc::waitpid(self.pid, &mut raw, libc::WNOHANG) };
        if r == self.pid {
            shell.status = Some(decode_status(raw));
        } else if r < 0 && io::Error::last_os_error().raw_os_error() == Some(libc::ECHILD) {
            shell.gone = true;
        }
        shell.status
    }

    fn reap(&self) -> Option<ExitStatus> {
        self.reap_locked(&mut lock(&self.shell))
    }

    /// 거두기와 같은 잠금 아래에서 쏜다 — 그 사이 pid 가 풀려 재사용될 틈이 없다.
    fn signal_shell(&self, sig: i32) {
        let mut shell = lock(&self.shell);
        self.reap_locked(&mut shell);
        if shell.status.is_none() && !shell.gone {
            signal::signal_child_group(self.pid, sig);
        }
    }
}

fn decode_status(raw: i32) -> ExitStatus {
    if libc::WIFSIGNALED(raw) {
        let sig = libc::WTERMSIG(raw);
        ExitStatus {
            code: 128 + sig,
            signal: Some(sig),
        }
    } else {
        ExitStatus {
            code: libc::WEXITSTATUS(raw),
            signal: None,
        }
    }
}

fn wake_pipe() -> io::Result<(Fd, Fd)> {
    let mut ends = [-1; 2];
    // SAFETY: 받는 자리는 두 칸짜리 지역 배열이다.
    check(unsafe { libc::pipe(ends.as_mut_ptr()) })?;
    let pair = (Fd(ends[0]), Fd(ends[1]));
    for fd in [&pair.0, &pair.1] {
        fd.set_cloexec(true)?;
        fd.set_nonblocking()?;
    }
    Ok(pair)
}

/// fork 전에 다 만들어 두는 exec 재료.
struct ExecPlan {
    /// 차례로 시도할 실행 파일(PATH 를 미리 편 것).
    programs: Vec<CString>,
    cwd: Option<CString>,
    argv: Vec<*const libc::c_char>,
    envp: Vec<*const libc::c_char>,
    /// 위 포인터들의 주인.
    _owned: Vec<CString>,
}

fn c_string(s: impl Into<Vec<u8>>) -> io::Result<CString> {
    CString::new(s).map_err(|e| io::Error::new(io::ErrorKind::InvalidInput, e))
}

impl ExecPlan {
    fn new(argv: &[String], cwd: Option<&Path>, env: Option<&Env>) -> io::Result<Self> {
        let name = argv
            .first()
            .filter(|a| !a.is_empty())
            .ok_or(io::ErrorKind::InvalidInput)?;
        let current;
        let env = match env {
            Some(e) => e,
            None => {
                current = Env::current();
                &current
            }
        };
        let programs = if name.contains('/') {
            vec![c_string(name.as_bytes())?]
        } else {
            let path = env.get("PATH").map(OsStr::to_os_string);
            let path = path.unwrap_or_else(|| OsString::from("/bin:/usr/bin"));
            std::env::split_paths(&path)
                .map(|d| c_string(d.join(name).into_os_string().into_vec()))
                .collect::<io::Result<_>>()?
        };
        let args = argv
            .iter()
            .map(|a| c_string(a.as_bytes()))
            .collect::<io::Result<Vec<_>>>()?;
        let vars = env
            .iter()
            .filter_map(|(k, v)| CString::new([k.as_bytes(), b"=", v.as_bytes()].concat()).ok())
            .collect::<Vec<_>>();
        // CString 의 바이트는 힙에 있어 Vec 이 옮겨져도 포인터가 그대로다.
        let list = |v: &[CString]| {
            v.iter()
                .map(|s| s.as_ptr())
                .chain([std::ptr::null()])
                .collect::<Vec<_>>()
        };
        let (argv, envp) = (list(&args), list(&vars));
        Ok(ExecPlan {
            programs,
            cwd: cwd
                .map(|c| c_string(c.as_os_str().as_bytes()))
                .transpose()?,
            argv,
            envp,
            _owned: args.into_iter().chain(vars).collect(),
        })
    }
}

/// fork 직후의 자식. 돌아오지 않는다.
///
/// # Safety
/// fork 한 자식에서만 부른다. async-signal-safe 호출만 하고 할당·잠금·패닉이 없어야 한다.
unsafe fn run_child(slave: libc::c_int, plan: &ExecPlan) -> ! {
    // SAFETY: 아래는 전부 async-signal-safe 다(signal-safety(7)). 포인터는 fork 전에 만든 버퍼다.
    unsafe {
        let mut none: libc::sigset_t = std::mem::zeroed();
        libc::sigemptyset(&mut none);
        libc::sigprocmask(libc::SIG_SETMASK, &none, std::ptr::null_mut());
        libc::signal(libc::SIGPIPE, libc::SIG_DFL);
        libc::setsid();
        libc::ioctl(slave, libc::TIOCSCTTY as _, 0);
        for target in 0..3 {
            if libc::dup2(slave, target) < 0 {
                libc::_exit(127);
            }
        }
        if slave > 2 {
            libc::close(slave);
        } else {
            // 서버가 표준 fd 없이 떴으면 slave 자신이 0~2 다 — dup2 가 CLOEXEC 를 안 풀어 준다.
            libc::fcntl(slave, libc::F_SETFD, 0);
        }
        if let Some(cwd) = &plan.cwd {
            libc::chdir(cwd.as_ptr()); // 없는 디렉터리면 서버의 cwd 에서 시작한다(정본)
        }
        for program in &plan.programs {
            libc::execve(program.as_ptr(), plan.argv.as_ptr(), plan.envp.as_ptr());
        }
        libc::_exit(127)
    }
}

/// 닫기 손잡이 — POSIX 의 닫기는 그 자리에서 끝난다.
pub struct CloseTicket(());

impl CloseTicket {
    pub fn wait(&self, _timeout: Option<Duration>) -> bool {
        true
    }

    pub fn tree_result(&self) -> Option<bool> {
        None
    }
}

/// 읽기 반쪽. `read` 는 출력이 올 때까지 막히고, 자식이 끝나거나 닫히면 0 을 준다.
pub struct PtyReader {
    inner: Arc<Inner>,
    master: Option<Arc<Fd>>,
}

impl Read for PtyReader {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() {
            return Ok(0);
        }
        loop {
            if self.inner.stop.load(Ordering::Acquire) {
                self.master = None; // 마지막 손잡이면 여기서 master 가 닫힌다
            }
            let Some(master) = &self.master else {
                return Ok(0);
            };
            // 먼저 읽어 본다 — 출력이 쏟아질 때 poll 을 아낀다.
            match master.read(buf) {
                Ok(0) => {}
                Ok(n) => return Ok(n),
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    let mut fds = [
                        interest(master, libc::POLLIN),
                        interest(&self.inner.wake.0, libc::POLLIN),
                    ];
                    poll(&mut fds, None)?;
                    continue;
                }
                // slave 를 쥔 이가 다 사라졌다 — 정상 EOF.
                Err(e) if e.raw_os_error() == Some(libc::EIO) => {}
                Err(e) => return Err(e),
            }
            self.master = None;
            return Ok(0);
        }
    }
}

impl Drop for PtyReader {
    fn drop(&mut self) {
        self.inner.reading.store(false, Ordering::Release);
    }
}

// ───────────────────────── 프로세스 조회 ─────────────────────────

/// 시스템콜에 넘길 pid. 0 과 i32 를 넘는 값은 없는 프로세스다.
pub(crate) fn pid_arg(pid: u32) -> Option<i32> {
    i32::try_from(pid).ok().filter(|&p| p > 0)
}

pub(crate) fn spawned_alive(pid: u32) -> Option<bool> {
    let pid = pid_arg(pid)?;
    let mut raw = 0;
    // SAFETY: pid 는 0 보다 크다.
    let r = unsafe { libc::waitpid(pid, &mut raw, libc::WNOHANG) };
    if r >= 0 {
        return Some(r == 0);
    }
    match io::Error::last_os_error().raw_os_error() {
        // 내 자식이 아니거나 이미 거뒀다. 남의 자식은 그 부모가 거두기 전까지 좀비일 수 있다.
        Some(libc::ECHILD) => Some(signal::exists(pid) && !is_zombie(pid.cast_unsigned())),
        _ => None,
    }
}

pub(crate) fn terminate_matching(pid: u32, expected: &ProcessIdentity) -> bool {
    // POSIX 는 확인과 시그널 사이에 틈이 있다. 시작 시각까지 맞춘 직후라 그 틈은 마이크로초다.
    let Some(raw) = pid_arg(pid) else {
        return false;
    };
    identity(pid).as_ref() == Some(expected) && signal::signal_process(raw, libc::SIGKILL)
}

pub(crate) fn spawn_detached(
    argv: &[String],
    cwd: Option<&Path>,
    env: Option<&Env>,
    stderr: Option<&Path>,
) -> io::Result<u32> {
    let (program, args) = argv.split_first().ok_or(io::ErrorKind::InvalidInput)?;
    let log = stderr.and_then(|p| std::fs::File::create(p).ok());
    let mut cmd = Command::new(program);
    cmd.args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(log.map_or_else(Stdio::null, Stdio::from));
    if let Some(dir) = cwd {
        cmd.current_dir(dir);
    }
    if let Some(env) = env {
        cmd.env_clear().envs(env.iter());
    }
    // SAFETY: fork 와 exec 사이에 setsid 하나만 부른다(async-signal-safe).
    unsafe {
        cmd.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
    Ok(cmd.spawn()?.id())
}

pub(crate) struct PidWatch {
    pid: u32,
    /// Linux pidfd. 없으면 pid 로 되묻는다.
    fd: Option<Fd>,
    /// 처음부터 없던 프로세스거나 한 번 끝난 것을 봤다.
    gone: AtomicBool,
}

impl PidWatch {
    pub(crate) fn open(pid: u32) -> Self {
        PidWatch {
            pid,
            gone: AtomicBool::new(!pid_arg(pid).is_some_and(signal::exists)),
            fd: pidfd(pid),
        }
    }

    pub(crate) fn wait(&self, timeout: Duration) -> bool {
        let deadline = Instant::now().checked_add(timeout);
        loop {
            if self.gone.load(Ordering::Acquire) {
                return true;
            }
            let left = deadline.map(|d| d.saturating_duration_since(Instant::now()));
            let gone = match &self.fd {
                Some(fd) => {
                    let mut fds = [interest(fd, libc::POLLIN)];
                    poll(&mut fds, left).is_ok() && fds[0].revents & libc::POLLIN != 0
                }
                None => spawned_alive(self.pid) == Some(false),
            };
            if gone {
                self.gone.store(true, Ordering::Release);
                return true;
            }
            if left.is_some_and(|l| l.is_zero()) {
                return false;
            }
            if self.fd.is_none() {
                std::thread::sleep(Duration::from_millis(20));
            }
        }
    }
}

#[cfg(target_os = "linux")]
fn pidfd(pid: u32) -> Option<Fd> {
    let pid = pid_arg(pid)?;
    // SAFETY: 인자 둘짜리 시스템콜. 옛 커널은 ENOSYS 를 준다. 받은 fd 는 CLOEXEC 다.
    let fd = unsafe { libc::syscall(libc::SYS_pidfd_open, pid, 0) };
    libc::c_int::try_from(fd).ok().filter(|&f| f >= 0).map(Fd)
}

#[cfg(not(target_os = "linux"))]
fn pidfd(_pid: u32) -> Option<Fd> {
    None
}

/// 그룹 대표의 명령 이름(`-zsh` 는 `zsh` 로).
pub(crate) fn group_command(group: u32) -> Option<String> {
    let raw = command_name(group)?;
    let name = crate::shell::base_name(raw.split_whitespace().next()?);
    let name = name.strip_prefix('-').unwrap_or(name);
    (!name.is_empty()).then(|| name.into())
}

pub(crate) fn process_command_line(pid: u32) -> Option<String> {
    Some(process_argv(pid)?.join(" "))
}

/// `ps` 가 보여 주는 명령줄(정본 `proc.command_line`). 커널이 인자를 안 내주는 프로세스도 `ps` 는 읽는다.
pub(crate) fn shown_command_line(pid: u32) -> Option<String> {
    let pid = pid_arg(pid)?.to_string();
    let text = ps(&["-p", pid.as_str(), "-o", "args="], Duration::from_secs(10))?;
    let text = text.trim();
    (!text.is_empty()).then(|| text.to_owned())
}

/// `ps` 한 번을 시한 안에서 돌린다.
fn ps(args: &[&str], timeout: Duration) -> Option<String> {
    output("ps", args, timeout).and_then(|(ok, text)| ok.then_some(text))
}

/// 도구 하나를 시한 안에서 돌려 (성공했나, 출력)을 받는다.
fn output(program: &str, args: &[&str], timeout: Duration) -> Option<(bool, String)> {
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let mut out = child.stdout.take()?;
    let reader = std::thread::spawn(move || {
        let mut buf = Vec::new();
        out.read_to_end(&mut buf).ok().map(|_| buf)
    });
    let deadline = Instant::now() + timeout;
    let ok = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status.success(),
            Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(5)),
            _ => {
                if let Some(pid) = pid_arg(child.id()) {
                    signal::signal_process(pid, libc::SIGKILL);
                }
                let _ = child.wait();
                break false;
            }
        }
    };
    let buf = reader.join().ok()??;
    Some((ok, String::from_utf8_lossy(&buf).into_owned()))
}

/// `pid` 가 연 파일들. Linux 는 `/proc`, 없으면 `lsof` 다.
pub(crate) fn open_files(pid: u32) -> Vec<PathBuf> {
    if let Ok(dir) = std::fs::read_dir(format!("/proc/{pid}/fd")) {
        return dir.flatten().filter_map(|e| std::fs::read_link(e.path()).ok()).collect();
    }
    // `lsof` 는 못 본 항목이 하나만 있어도 0 이 아닌 코드로 끝난다. 나온 것은 쓴다.
    let out = output("lsof", &["-p", &pid.to_string(), "-Fn"], Duration::from_secs(3));
    let text = out.map(|o| o.1).unwrap_or_default();
    text.lines().filter_map(|l| l.strip_prefix('n')).map(PathBuf::from).collect()
}

pub(crate) fn process_table() -> Option<ProcessTable> {
    let text = ps(&["-Ao", "pid=,ppid=,command="], Duration::from_secs(5))?;
    let mut table = ProcessTable::default();
    for line in text.lines() {
        let line = line.trim_start();
        let Some((pid, rest)) = line.split_once(char::is_whitespace) else {
            continue;
        };
        let rest = rest.trim_start();
        let (parent, command) = rest.split_once(char::is_whitespace).unwrap_or((rest, ""));
        if let (Ok(pid), Ok(parent)) = (pid.parse(), parent.parse()) {
            table.insert(pid, parent, command.trim_start().into());
        }
    }
    Some(table)
}

#[cfg(target_os = "linux")]
mod query {
    use super::*;

    /// 끝났는데 부모가 아직 안 거둔 프로세스인가. 모르면 `false`(산 것을 죽었다고 하지 않는다).
    pub(crate) fn is_zombie(pid: u32) -> bool {
        let Ok(stat) = std::fs::read(format!("/proc/{pid}/stat")) else {
            return false;
        };
        let stat = String::from_utf8_lossy(&stat);
        let Some((_, rest)) = stat.rsplit_once(')') else {
            return false;
        };
        let mut fields = rest.split_whitespace();
        // 3번째 칸이 상태, 20번째가 스레드 수다. 주 스레드만 먼저 끝난 프로세스도 `Z` 라 함께 본다.
        fields.next() == Some("Z")
            && fields.nth(16).and_then(|n| n.parse::<u32>().ok()).is_some_and(|n| n <= 1)
    }

    pub(crate) fn process_cwd(pid: u32) -> Option<PathBuf> {
        std::fs::read_link(format!("/proc/{pid}/cwd")).ok()
    }

    pub(crate) fn process_argv(pid: u32) -> Option<Vec<String>> {
        let raw = std::fs::read(format!("/proc/{pid}/cmdline")).ok()?;
        let raw = raw.strip_suffix(b"\0").unwrap_or(&raw);
        (!raw.is_empty()).then(|| {
            raw.split(|&b| b == 0)
                .map(|a| String::from_utf8_lossy(a).into_owned())
                .collect()
        })
    }

    pub(crate) fn command_name(pid: u32) -> Option<String> {
        std::fs::read_to_string(format!("/proc/{pid}/comm")).ok()
    }

    /// `pid` 의 제어 단말의 전경 그룹(`tpgid`). 단말이 없으면 `None`.
    pub(crate) fn terminal_group(pid: u32) -> Option<u32> {
        let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
        // 8번째 칸이다. 세는 법은 아래 `identity` 와 같다. 단말이 없으면 -1 이라 파싱에서 걸린다.
        let group = stat.rsplit_once(')')?.1.split_whitespace().nth(5)?;
        group.parse().ok().filter(|&g| g > 1)
    }

    pub(crate) fn identity(pid: u32) -> Option<ProcessIdentity> {
        let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
        // 이름에 공백과 괄호가 들 수 있어 마지막 `)` 뒤부터 센다. 시작 시각은 22번째 칸이다.
        let started = stat.rsplit_once(')')?.1.split_whitespace().nth(19)?;
        let image = std::fs::read_link(format!("/proc/{pid}/exe")).ok()?;
        Some(ProcessIdentity {
            image: image.to_string_lossy().into_owned(),
            started: started.parse().ok()?,
        })
    }
}

#[cfg(any(target_os = "macos", target_os = "ios"))]
mod query {
    use super::*;
    use std::ffi::{CStr, c_void};

    /// `proc_pidinfo` 로 구조체 하나를 받는다. 커널이 정확히 채웠을 때만 믿는다.
    ///
    /// # Safety
    /// `T` 는 `flavor` 가 정한 C 구조체이고 0 이 올바른 값이어야 한다.
    unsafe fn pid_info<T>(pid: u32, flavor: libc::c_int, arg: u64) -> Option<T> {
        let pid = pid_arg(pid)?;
        let size = libc::c_int::try_from(size_of::<T>()).ok()?;
        // SAFETY: 위 조건. 버퍼와 그 크기를 함께 준다.
        unsafe {
            let mut info: T = std::mem::zeroed();
            let p = (&raw mut info).cast::<c_void>();
            (libc::proc_pidinfo(pid, flavor, arg, p, size) == size).then_some(info)
        }
    }

    /// 끝났는데 부모가 아직 안 거둔 프로세스인가. 모르면 `false`(산 것을 죽었다고 하지 않는다).
    pub(crate) fn is_zombie(pid: u32) -> bool {
        // arg 1 이라야 커널이 좀비도 찾아 준다.
        // SAFETY: 이 flavor 의 구조체다.
        unsafe { pid_info::<libc::proc_bsdinfo>(pid, libc::PROC_PIDTBSDINFO, 1) }
            .is_some_and(|i| i.pbi_status == libc::SZOMB)
    }

    pub(crate) fn process_cwd(pid: u32) -> Option<PathBuf> {
        // SAFETY: 이 flavor 의 구조체다.
        let info =
            unsafe { pid_info::<libc::proc_vnodepathinfo>(pid, libc::PROC_PIDVNODEPATHINFO, 0) }?;
        let path = &info.pvi_cdir.vip_path;
        // SAFETY: [[c_char; 32]; 32] 은 이어진 1024 바이트다.
        let bytes =
            unsafe { std::slice::from_raw_parts(path.as_ptr().cast::<u8>(), size_of_val(path)) };
        let path = CStr::from_bytes_until_nul(bytes).ok()?.to_bytes();
        (!path.is_empty()).then(|| OsStr::from_bytes(path).into())
    }

    /// KERN_PROCARGS2: `argc | 실행 경로 \0… | argv \0 …`.
    pub(crate) fn process_argv(pid: u32) -> Option<Vec<String>> {
        let mut mib = [libc::CTL_KERN, libc::KERN_PROCARGS2, pid_arg(pid)?];
        let mut size = 0usize;
        // SAFETY: 크기를 먼저 묻고 그만큼 잡아 다시 부른다.
        let raw = unsafe {
            let none = std::ptr::null_mut();
            if libc::sysctl(mib.as_mut_ptr(), 3, none, &mut size, none, 0) != 0 {
                return None;
            }
            let mut raw = vec![0u8; size];
            let p = raw.as_mut_ptr().cast::<c_void>();
            if libc::sysctl(mib.as_mut_ptr(), 3, p, &mut size, none, 0) != 0 {
                return None;
            }
            raw.truncate(size);
            raw
        };
        parse_procargs(&raw)
    }

    pub(crate) fn parse_procargs(raw: &[u8]) -> Option<Vec<String>> {
        let (argc, rest) = raw.split_first_chunk::<4>()?;
        let argc = usize::try_from(i32::from_ne_bytes(*argc)).ok()?;
        let rest = &rest[rest.iter().position(|&b| b == 0)?..];
        let rest = &rest[rest.iter().position(|&b| b != 0)?..];
        let argv: Vec<String> = rest
            .split(|&b| b == 0)
            .take(argc)
            .map(|a| String::from_utf8_lossy(a).into_owned())
            .collect();
        (!argv.is_empty()).then_some(argv)
    }

    /// `ps -o comm=` 와 같은 출처(argv[0]) — 제목을 바꾼 프로세스(claude)는 그 제목이 나온다.
    pub(crate) fn command_name(pid: u32) -> Option<String> {
        process_argv(pid)?.into_iter().next()
    }

    /// `pid` 의 제어 단말의 전경 그룹(`e_tpgid`). 단말이 없으면 `None`.
    pub(crate) fn terminal_group(pid: u32) -> Option<u32> {
        // SAFETY: 이 flavor 의 구조체다.
        let info = unsafe { pid_info::<libc::proc_bsdinfo>(pid, libc::PROC_PIDTBSDINFO, 0) }?;
        // 단말이 없으면 0 이나 -1(u32 로는 최댓값)이다.
        Some(info.e_tpgid).filter(|&g| g > 1 && pid_arg(g).is_some())
    }

    pub(crate) fn identity(pid: u32) -> Option<ProcessIdentity> {
        // SAFETY: 이 flavor 의 구조체다.
        let info = unsafe { pid_info::<libc::proc_bsdinfo>(pid, libc::PROC_PIDTBSDINFO, 0) }?;
        let mut path = vec![0u8; 4096];
        // SAFETY: 버퍼와 그 크기를 함께 준다.
        let n = unsafe {
            libc::proc_pidpath(pid_arg(pid)?, path.as_mut_ptr().cast(), path.len() as u32)
        };
        let path = path.get(..usize::try_from(n).ok().filter(|&n| n > 0)?)?;
        Some(ProcessIdentity {
            image: String::from_utf8_lossy(path).into_owned(),
            started: info
                .pbi_start_tvsec
                .wrapping_mul(1_000_000)
                .wrapping_add(info.pbi_start_tvusec),
        })
    }
}

pub(crate) use query::*;

#[cfg(test)]
mod tests {
    use super::*;

    fn sh(script: &str) -> Pty {
        let argv = ["/bin/sh", "-c", script].map(String::from);
        Pty::spawn(&argv, 80, 24, None, None).expect("셸을 못 띄웠다")
    }

    fn read_all(pty: &Pty) -> String {
        let mut out = Vec::new();
        pty.take_reader().unwrap().read_to_end(&mut out).unwrap();
        String::from_utf8_lossy(&out).into_owned()
    }

    /// pytmux-1093 — 안 거둔 자식은 `kill(pid, 0)` 에 «있다» 고 답하지만 죽은 것이다.
    #[test]
    fn an_unreaped_child_is_not_alive() {
        let mut child = Command::new("/bin/sleep").arg("60").spawn().unwrap();
        let pid = child.id();
        assert!(crate::proc::is_alive(pid) && !is_zombie(pid));
        child.kill().unwrap();
        let deadline = Instant::now() + Duration::from_secs(10);
        while crate::proc::is_alive(pid) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(5));
        }
        assert!(signal::exists(pid_arg(pid).unwrap()), "전제: 아직 안 거뒀다");
        assert!(is_zombie(pid) && !crate::proc::is_alive(pid));
        child.wait().unwrap();
        assert!(!crate::proc::is_alive(pid));
    }

    #[test]
    fn output_then_eof_then_status() {
        let pty = sh("stty size; echo hi; exit 7");
        let out = read_all(&pty);
        assert!(out.contains("24 80") && out.contains("hi"), "{out:?}");
        let status = pty.wait(Duration::from_secs(10)).unwrap();
        assert_eq!((status.code, status.signal), (7, None));
        // 거둔 뒤의 시그널은 재사용됐을지 모를 pid 로 안 나간다.
        pty.kill();
        assert_eq!(pty.reap(), Some(status));
    }

    #[test]
    fn child_has_its_own_session_and_default_sigpipe() {
        let pty = sh("yes | head -1; echo done $?");
        assert!(read_all(&pty).contains("done 0"));
        assert!(pty.wait(Duration::from_secs(10)).is_some());
    }

    /// 만들자마자 죽여도(setsid 전의 창) 우리는 산다.
    #[test]
    fn immediate_kill_does_not_hit_our_group() {
        for _ in 0..20 {
            let pty = sh("sleep 60");
            pty.kill_tree();
            pty.kill();
            assert!(pty.wait(Duration::from_secs(10)).is_some());
        }
    }

    #[test]
    fn close_wakes_a_blocked_reader() {
        let pty = sh("sleep 60");
        let mut reader = pty.take_reader().unwrap();
        let t = std::thread::spawn(move || reader.read(&mut [0u8; 64]).unwrap());
        std::thread::sleep(Duration::from_millis(100));
        pty.close();
        assert_eq!(t.join().unwrap(), 0);
        pty.kill();
        assert!(pty.wait(Duration::from_secs(10)).is_some());
    }

    #[test]
    fn a_child_that_ignores_stdin_cannot_block_write_forever() {
        let pty = sh("stty raw -echo; sleep 60");
        std::thread::sleep(Duration::from_millis(300));
        let start = Instant::now();
        let _ = pty.write(&vec![b'x'; 1 << 20]);
        assert!(start.elapsed() < Duration::from_secs(5));
        pty.kill();
        assert!(pty.wait(Duration::from_secs(10)).is_some());
    }

    /// pty-host 의 패널처럼 pid 만 알아도 fd 로 물은 것과 같은 답이 나온다.
    #[test]
    fn the_foreground_command_is_known_from_the_pid_alone() {
        let argv = ["/bin/sh".to_owned()];
        let pty = Pty::spawn(&argv, 80, 24, None, None).unwrap();
        // 맥은 안 읽은 출력이 남은 단말의 셸을 끝내지 않고 붙들어 둔다 — 계속 읽는다.
        let mut reader = pty.take_reader().unwrap();
        std::thread::spawn(move || io::copy(&mut reader, &mut io::sink()));
        let by_pid = || crate::proc::foreground_command(pty.pid());
        let wait = |name: &str| {
            let deadline = Instant::now() + Duration::from_secs(20);
            while by_pid().as_deref() != Some(name) {
                assert!(Instant::now() < deadline, "{name}: {:?}", by_pid());
                std::thread::sleep(Duration::from_millis(20));
            }
            assert_eq!(pty.foreground_command().as_deref(), Some(name));
        };
        wait("sh");
        pty.write(b"sleep 300\n").unwrap();
        wait("sleep");
        pty.write(b"\x03").unwrap();
        wait("sh");
        pty.kill_tree();
        pty.kill();
        assert!(pty.wait(Duration::from_secs(10)).is_some());
        assert_eq!(by_pid(), None);
    }

    /// `ps` 의 한 줄은 띄운 인자를 이어 보여 준다. 끝난 프로세스는 없다.
    #[test]
    fn ps_shows_the_command_line_of_a_live_process() {
        let argv = ["/bin/sh", "-c", "echo ready; read x; exit 0"].map(String::from);
        let pty = Pty::spawn(&argv, 80, 24, None, None).unwrap();
        let mut reader = pty.take_reader().unwrap();
        assert!(reader.read(&mut [0u8; 64]).unwrap() > 0);
        assert_eq!(shown_command_line(pty.pid()).as_deref(), Some("/bin/sh -c echo ready; read x; exit 0"));
        pty.kill();
        assert!(pty.wait(Duration::from_secs(10)).is_some());
        assert_eq!(shown_command_line(pty.pid()), None);
    }

    #[test]
    fn queries_about_a_live_shell() {
        let dir = std::fs::canonicalize(std::env::temp_dir()).unwrap();
        let argv = ["/bin/sh", "-c", "echo ready; read x; exit 0"].map(String::from);
        let pty = Pty::spawn(&argv, 80, 24, Some(&dir), None).unwrap();
        let mut reader = pty.take_reader().unwrap();
        assert!(reader.read(&mut [0u8; 64]).unwrap() > 0);
        assert_eq!(process_cwd(pty.pid()), Some(dir));
        assert_eq!(process_argv(pty.pid()).unwrap()[1], "-c");
        assert!(pty.foreground_command().is_some());
        let id = identity(pty.pid()).unwrap();
        let other = ProcessIdentity {
            started: id.started + 1,
            ..id.clone()
        };
        assert!(!terminate_matching(pty.pid(), &other));
        assert!(terminate_matching(pty.pid(), &id));
        let status = pty.wait(Duration::from_secs(10)).unwrap();
        assert_eq!(status.signal, Some(libc::SIGKILL));
    }
}
