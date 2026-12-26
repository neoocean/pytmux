//! GUI 가 **내장 Rust 서버**를 직접 띄우는 길 (pytmux-1081 E2 · pytmux-1082 E3).
//!
//! # 왜 있나
//!
//! 종전 GUI 는 서버를 «정본 런처»(`pytmuxlib/launcher.py`)에 맡겼다 — 파이썬이 `start-server` 로
//! 분리 기동·인증 대기·실패 사유 회수를 한다. Windows 배포 이진은 이제 **Rust 서버(`pytmux-server.exe`)
//! 를 덩어리에 싣고 다니므로**([`crate::bundle::server_exe`]) 파이썬 없이도 같은 일을 해야 한다. 이
//! 모듈이 그 일의 Rust 판이다. 의미는 정본 그대로다 — 갈리면 증상이 «GUI 로 띄운 서버만 이상하다»다.
//!
//! # 어느 길을 타나 — [`choose`] (순수 함수)
//!
//! GUI 가 서버를 **띄워야 할 때만** 묻는다(이미 떠 있으면 종전대로 붙기만 한다).
//!
//! 1. `$PYTMUX_SERVER_BIN` · `$PYTMUX_BIN` 이 서 있다 → **종전 런처 길**(사람이 고른 것이 이긴다).
//! 2. 설정 파일이 `set server-impl python` 이라 적었다 → 종전 길(탈출구).
//! 3. 내장 서버가 있다(Windows 덩어리에 `server/` 가 실렸다) → **내장 Rust 서버**.
//! 4. 아니면(macOS · 서버 없는 덩어리 · 개발 빌드) → 종전 길.
//!
//! # 시작 의미(정본 `run_start_server` · `spawn_server` · `spawn_detached`)
//!
//! - 이미 **인증까지 되는** 서버가 있으면 아무것도 안 한다(멱등).
//! - listen 은 하는데 인증이 안 되면 곧 스스로 토큰을 다시 게시할 수 있다 — 2초 기다리고, 그래도
//!   안 되면 **좀비로 보고 교체한다**(stderr 에 경고).
//! - 완전 재시작 예약이 새것이면(70초 이내 · 예약한 pid 가 살아 있음) 끝나기를 기다린 뒤 **세대**
//!   (`.server.startlock` 의 크기)를 `PYTMUX_START_GENERATION` 으로 싣는다.
//! - 서버는 분리해 띄운다(Windows `DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` ·
//!   Unix `setsid`) — GUI 를 닫아도 서버는 남는다. stdin/stdout 은 null, stderr 는 `<상태>.boot.log`
//!   (매번 비운다 — 서버가 제 로그를 열기 **전** 단계의 죽음이 사유를 남기는 유일한 자리).
//! - 환경: `PYTMUX_SERVER_DIR` 는 뺀다(패널 셸로 샌다). 완전 재시작 기동은 `PYTMUX`·`PYTMUX_PANE_REF`·
//!   `LC_PYTMUX`·`PYTMUX_SSHWRAP_TOK`·`PYTMUX_DEVICE_ID` 도 빼고 `PYTMUX_COLD_START_NO_EVICT=1`.
//! - 인증을 기다리되(기본 4초) 띄운 프로세스가 **살아 있는 동안은 30초까지** 더 기다리고, 죽으면 바로
//!   `boot.log` 마지막 줄과 함께 실패한다.
//!
//! # 완전 재시작 — [`restart_cold`]
//!
//! 정본 `launcher.restart_cold` 의 포팅이다. ⛔ 옛 서버와 pty-host 는 **그 엔드포인트의 상태 파일에
//! 적힌 pid 와 토큰으로만** 내린다(`cold-restart-stop` 요청 → pty-host 의 `shutdown-if-orphan`).
//! 프로세스 이름으로 찾지 않고 강제 종료도 하지 않는다 — 안 내려가면 시간 초과로 **실패한다**.

use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use crate::boot::BootError;
use crate::endpoint::{self, Endpoint};

// ───────────────────────── 고르기 ─────────────────────────

/// [`choose`] 의 입력 — 환경을 **주입받는다**(macOS 상자에서 Windows 규칙을 잰다).
#[derive(Debug, Clone, Copy, Default)]
pub struct ChoiceInputs<'a> {
    pub windows: bool,
    /// `$PYTMUX_SERVER_BIN`.
    pub server_bin_env: Option<&'a str>,
    /// `$PYTMUX_BIN`.
    pub bin_env: Option<&'a str>,
    /// 설정 파일의 `set server-impl <값>`(없으면 `None`).
    pub config_impl: Option<&'a str>,
}

/// 서버를 어떻게 띄우나.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Choice {
    /// 종전 길 — 정본 런처(`Search::launcher`).
    Launcher,
    /// 내장 Rust 서버를 직접 띄운다.
    Embedded(PathBuf),
}

fn set(v: Option<&str>) -> bool {
    v.is_some_and(|s| !s.trim().is_empty())
}

/// 위 머리말의 순서대로 고른다. `embedded` 는 마지막에, Windows 이고 앞 길이 안 막았을 때만 **부른다**
/// (고르기만 했는데 덩어리를 풀지 않으려고 함수로 받는다).
pub fn choose(inputs: &ChoiceInputs<'_>, embedded: impl FnOnce() -> Option<PathBuf>) -> Choice {
    if set(inputs.server_bin_env) || set(inputs.bin_env) {
        return Choice::Launcher;
    }
    if inputs.config_impl.is_some_and(|v| v.trim().eq_ignore_ascii_case("python")) {
        return Choice::Launcher;
    }
    if !inputs.windows {
        return Choice::Launcher;
    }
    match embedded() {
        Some(exe) => Choice::Embedded(exe),
        None => Choice::Launcher,
    }
}

/// 설정 글에서 `set server-impl <값>` 을 읽는다 — 정본 `keymap.read_set_option` 과 같다:
/// **마지막 줄이 이긴다** · 밑줄 표기(`server_impl`)도 받는다 · 값은 나머지 단어를 공백 하나로 잇는다.
pub fn server_impl_in(text: &str) -> Option<String> {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let mut found = None;
    for line in text.lines() {
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.len() >= 3 && parts[0] == "set" && matches!(parts[1], "server-impl" | "server_impl") {
            found = Some(parts[2..].join(" "));
        }
    }
    found
}

/// 이 상자의 설정 파일에서 읽는다(탐색 차례는 `base::config` 가 쥔다 — 정본 `config_file_for_read`).
pub fn read_server_impl() -> Option<String> {
    let path = base::config::Config::path()?;
    server_impl_in(&std::fs::read_to_string(path).ok()?)
}

/// 지금 이 프로세스의 환경으로 고른다.
pub fn choose_from_env(embedded: impl FnOnce() -> Option<PathBuf>) -> Choice {
    let env = |n: &str| std::env::var(n).ok().filter(|v| !v.trim().is_empty());
    let server_bin = env("PYTMUX_SERVER_BIN");
    let bin = env("PYTMUX_BIN");
    let config = read_server_impl();
    choose(
        &ChoiceInputs {
            windows: cfg!(windows),
            server_bin_env: server_bin.as_deref(),
            bin_env: bin.as_deref(),
            config_impl: config.as_deref(),
        },
        embedded,
    )
}

// ───────────────────────── 엔드포인트와 상태 파일 ─────────────────────────

/// 서버에 `--socket` 으로 줄 글. Unix 는 소켓 경로, TCP 는 `tcp:host:port`(포트 0 = 서버가 잡는다).
pub fn spec_of(ep: &Endpoint) -> String {
    ep.display()
}

/// 이 엔드포인트의 모든 상태 파일의 앞부분(정본 `state_base`).
pub fn state_base(ep: &Endpoint) -> PathBuf {
    match ep {
        Endpoint::Unix { path, .. } => path.clone(),
        Endpoint::Tcp { portfile, .. } => portfile.with_extension(""),
    }
}

fn with_suffix(base: &Path, suffix: &str) -> PathBuf {
    let mut s = base.as_os_str().to_owned();
    s.push(suffix);
    PathBuf::from(s)
}

/// 이 상자에서 서버를 띄울 엔드포인트 — 지목이 있으면 그것, 없으면 기본 후보 중 첫째.
pub fn endpoint_for(socket: Option<&str>) -> Option<Endpoint> {
    match socket {
        Some(spec) => Some(endpoint::parse(spec)),
        None => endpoint::candidates().into_iter().next(),
    }
}

fn read_pid(path: &Path) -> Option<u32> {
    std::fs::read_to_string(path).ok()?.trim().parse::<u32>().ok().filter(|p| *p > 0)
}

// ───────────────────────── 프로세스 ─────────────────────────

/// pid 가 살아 있나. 모르면 `None`.
#[cfg(unix)]
pub fn pid_alive(pid: u32) -> Option<bool> {
    if pid == 0 || pid > i32::MAX as u32 {
        return None; // ⛔ pid 0 은 «자기 그룹» 이다
    }
    // 내 자식이 이미 죽었으면 좀비로 남아 `kill(pid, 0)` 이 «산다» 고 답한다 — 먼저 거둔다(정본
    // `proc.spawned_alive` 의 `waitpid(WNOHANG)`). 내 자식이 아니면 ECHILD 로 아무 일도 없다.
    let mut status = 0;
    // SAFETY: WNOHANG 이라 막히지 않고, 거두는 것은 내 자식뿐이다.
    if unsafe { libc::waitpid(pid as i32, &mut status, libc::WNOHANG) } == pid as i32 {
        return Some(false);
    }
    // SAFETY: 신호 0 은 존재 확인뿐이다.
    let rc = unsafe { libc::kill(pid as i32, 0) };
    if rc == 0 {
        return Some(true);
    }
    match std::io::Error::last_os_error().raw_os_error() {
        Some(libc::ESRCH) => Some(false),
        Some(libc::EPERM) => Some(true),
        _ => None,
    }
}

#[cfg(windows)]
pub fn pid_alive(pid: u32) -> Option<bool> {
    use windows_sys::Win32::Foundation::{CloseHandle, STILL_ACTIVE};
    use windows_sys::Win32::System::Threading::{
        GetExitCodeProcess, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION,
    };
    if pid == 0 {
        return None;
    }
    // SAFETY: 핸들은 곧 닫는다.
    unsafe {
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if handle.is_null() {
            // 접근 거부 = 있다 · 그 밖(잘못된 매개변수)은 없다.
            return Some(std::io::Error::last_os_error().raw_os_error() == Some(5));
        }
        let mut code = 0u32;
        let ok = GetExitCodeProcess(handle, &mut code);
        CloseHandle(handle);
        if ok == 0 { None } else { Some(code == STILL_ACTIVE as u32) }
    }
}

#[cfg(not(any(unix, windows)))]
pub fn pid_alive(_pid: u32) -> Option<bool> {
    None
}

fn child_alive(child: &mut Child) -> Option<bool> {
    child.try_wait().ok().map(|status| status.is_none())
}

// ───────────────────────── 대기 ─────────────────────────

const POLL_INTERVAL: Duration = Duration::from_millis(20);
const POLL_INITIAL: Duration = Duration::from_millis(2);
/// 기본 인증 대기 예산: 200 × 20ms.
const AUTH_POLLS: u32 = 200;
/// 살아 있는 서버의 자가 복구 대기: 100 × 20ms(= 2초).
const HEAL_POLLS: u32 = 100;
/// 방금 띄운 서버가 살아 있는 동안 더 기다리는 상한.
const BOOT_ALIVE_CAP: Duration = Duration::from_secs(30);
/// 완전 재시작 예약이 유효한 시간.
pub const COLD_RESERVATION_WAIT: Duration = Duration::from_secs(70);

/// 정본 `_poll_until` — 기본 예산(`polls × 20ms`) 뒤에도 `child` 가 **살아 있으면** `alive_cap` 까지,
/// 죽으면 예산이 남았어도 마지막으로 한 번 더 묻고 끝낸다.
fn poll_until(
    mut check: impl FnMut() -> bool,
    polls: u32,
    mut child: Option<&mut Child>,
    alive_cap: Option<Duration>,
) -> bool {
    let start = Instant::now();
    let budget = POLL_INTERVAL * polls;
    let deadline = start + budget;
    let hard = start + alive_cap.unwrap_or_default().max(budget);
    let mut delay = POLL_INITIAL;
    loop {
        if check() {
            return true;
        }
        let alive = child.as_deref_mut().and_then(child_alive);
        if alive == Some(false) {
            return check();
        }
        let now = Instant::now();
        if now >= deadline && !(alive == Some(true) && now < hard) {
            return false;
        }
        std::thread::sleep(delay);
        delay = next_delay(delay);
    }
}

/// 다음 폴링 간격. ⛔ 값 자체를 묶는다 — 자는 시간만 묶으면 백몇 번(약 2.5초) 만에 `Duration` 이
/// 넘쳐 패닉한다(pytmux-1099).
fn next_delay(delay: Duration) -> Duration {
    delay.mul_f64(1.5).min(POLL_INTERVAL)
}

// ───────────────────────── 인증·예약 ─────────────────────────

/// 정본 `server_auth_ok` — 가벼운 `list` 왕복이 오류 없이 돌아오나.
pub fn auth_ok(ep: &Endpoint) -> bool {
    crate::client::control_request(ep, serde_json::json!({"t": "list"}))
        .is_some_and(|r| r.get("t").and_then(|v| v.as_str()) != Some("error"))
}

fn cold_marker(base: &Path) -> PathBuf {
    with_suffix(base, ".server.cold")
}

fn start_lock(base: &Path) -> PathBuf {
    with_suffix(base, ".server.startlock")
}

/// 정본 `cold_reserved` — `<pid> <시각>` 이 새것이고 그 pid 가 살아 있다.
pub fn cold_reserved(base: &Path) -> bool {
    let Ok(text) = std::fs::read_to_string(cold_marker(base)) else { return false };
    let mut words = text.split_whitespace();
    let (Some(pid), Some(stamp), None) = (words.next(), words.next(), words.next()) else {
        return false;
    };
    let (Ok(pid), Ok(stamp)) = (pid.parse::<u32>(), stamp.parse::<f64>()) else { return false };
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0.0, |d| d.as_secs_f64());
    let age = now - stamp;
    (0.0..COLD_RESERVATION_WAIT.as_secs_f64()).contains(&age) && pid > 0 && pid_alive(pid) != Some(false)
}

/// 정본 `cold_generation` — 시작 락 파일의 크기(완전 재시작을 예약할 때마다 1바이트).
pub fn cold_generation(base: &Path) -> u64 {
    std::fs::metadata(start_lock(base)).map_or(0, |m| m.len())
}

fn wait_cold_reservation(base: &Path, limit: Duration) -> Result<(), String> {
    let deadline = Instant::now() + limit;
    while cold_reserved(base) {
        if Instant::now() >= deadline {
            return Err("완전 재시작이 이미 진행 중입니다 — 잠시 후 다시 시도하세요.".to_owned());
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    Ok(())
}

/// 완전 재시작 예약 — 놓으면(Drop) 우리 표식을 지운다(정본 `reserve_cold_start`).
pub struct ColdReservation {
    base: PathBuf,
    mine: String,
}

impl ColdReservation {
    /// 예약한다. 이미 새 예약이 있으면 `None`.
    pub fn reserve(base: &Path) -> std::io::Result<Option<Self>> {
        let mut lock = std::fs::OpenOptions::new()
            .read(true)
            .append(true)
            .create(true)
            .open(start_lock(base))?;
        lock.try_lock().map_err(|e| match e {
            std::fs::TryLockError::Error(e) => e,
            std::fs::TryLockError::WouldBlock => std::io::Error::from(std::io::ErrorKind::WouldBlock),
        })?;
        if cold_reserved(base) {
            return Ok(None);
        }
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0.0, |d| d.as_secs_f64());
        lock.write_all(b"1")?;
        lock.flush()?;
        let mine = format!("{} {stamp}", std::process::id());
        let tmp = with_suffix(base, &format!(".server.cold.tmp-{}", std::process::id()));
        std::fs::write(&tmp, &mine)?;
        std::fs::rename(&tmp, cold_marker(base))?;
        // 닫는 것만으로는 모자란다: 그 사이 다른 스레드가 fork 한 자식이 exec 하기 전까지 같은 락을 쥐고
        // 있다. 푸는 것은 그 사본까지 푼다(pytmux-1105).
        let _ = lock.unlock();
        Ok(Some(Self { base: base.to_path_buf(), mine }))
    }
}

impl Drop for ColdReservation {
    fn drop(&mut self) {
        // 새 주인과 겹치지 않게 락을 잡고 «내 표식일 때만» 지운다. Windows 는 읽는 쪽이 잠깐
        // 파일을 쥘 수 있어 몇 번 다시 해 본다.
        for _ in 0..50 {
            let Ok(lock) = std::fs::OpenOptions::new().read(true).append(true).create(true).open(start_lock(&self.base))
            else {
                return;
            };
            if lock.try_lock().is_err() {
                std::thread::sleep(Duration::from_millis(20));
                continue;
            }
            if std::fs::read_to_string(cold_marker(&self.base)).is_ok_and(|t| t == self.mine) {
                let _ = std::fs::remove_file(cold_marker(&self.base));
            }
            let _ = lock.unlock();
            return;
        }
    }
}

// ───────────────────────── 띄우기 ─────────────────────────

/// 키를 뺄 **완전 재시작 기동** 전용 환경 변수(정본 `spawn_server`).
const COLD_STRIPPED_ENV: [&str; 5] =
    ["PYTMUX", "PYTMUX_PANE_REF", "LC_PYTMUX", "PYTMUX_SSHWRAP_TOK", "PYTMUX_DEVICE_ID"];

/// 서버 기동에 쓸 명령과 환경. 시험이 환경을 읽는다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SpawnPlan {
    pub argv: Vec<String>,
    pub env_set: Vec<(String, String)>,
    pub env_remove: Vec<String>,
}

/// 기동 계획(순수). `generation` 은 보통 기동만 싣는다.
pub fn spawn_plan(exe: &Path, spec: &str, cold: bool, generation: u64) -> SpawnPlan {
    let mut env_remove = vec!["PYTMUX_SERVER_DIR".to_owned()];
    let mut env_set = Vec::new();
    if cold {
        env_remove.extend(COLD_STRIPPED_ENV.map(str::to_owned));
        env_set.push(("PYTMUX_COLD_START_NO_EVICT".to_owned(), "1".to_owned()));
    } else {
        env_set.push(("PYTMUX_START_GENERATION".to_owned(), generation.to_string()));
    }
    SpawnPlan {
        argv: vec![exe.display().to_string(), "--socket".to_owned(), spec.to_owned(), "server".to_owned()],
        env_set,
        env_remove,
    }
}

#[cfg(windows)]
fn detach(command: &mut Command) {
    use std::os::windows::process::CommandExt;
    const DETACHED_PROCESS: u32 = 0x0000_0008;
    const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    command.creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW);
}

#[cfg(unix)]
fn detach(command: &mut Command) {
    use std::os::unix::process::CommandExt;
    // SAFETY: setsid 는 async-signal-safe 이고 자식의 세션만 바꾼다.
    unsafe {
        command.pre_exec(|| {
            if libc::setsid() == -1 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
}

/// 서버를 분리해 띄우고 자식을 돌려준다(정본 `spawn_server` + `spawn_detached`).
///
/// 보통 기동은 완전 재시작 예약이 끝나기를 기다린 뒤(70초 상한) 세대를 싣는다 — 그새 **새 서버가
/// 이미 섰으면** `Ok(None)`.
pub fn spawn_server(exe: &Path, ep: &Endpoint, cold: bool, generation: Option<u64>) -> Result<Option<Child>, BootError> {
    let base = state_base(ep);
    let spec = spec_of(ep);
    let boot_log = with_suffix(&base, ".boot.log");
    if let Some(dir) = boot_log.parent() {
        // 소켓 디렉터리는 미리 만든다(0700) — 없으면 서버가 bind 에서 죽고 error.log 도 못 쓴다.
        let _ = create_private_dir(dir);
    }
    let mut generation = generation.unwrap_or_else(|| cold_generation(&base));
    if !cold {
        while cold_reserved(&base) || generation != cold_generation(&base) {
            wait_cold_reservation(&base, COLD_RESERVATION_WAIT)
                .map_err(|detail| BootError::StartFailed { detail })?;
            generation = cold_generation(&base);
            if auth_ok(ep) {
                return Ok(None); // 대체 서버가 이미 돈다.
            }
        }
    }
    let plan = spawn_plan(exe, &spec, cold, generation);
    let mut command = Command::new(&plan.argv[0]);
    command.args(&plan.argv[1..]).stdin(Stdio::null()).stdout(Stdio::null());
    for key in &plan.env_remove {
        command.env_remove(key);
    }
    for (key, value) in &plan.env_set {
        command.env(key, value);
    }
    match std::fs::File::create(&boot_log) {
        Ok(file) => command.stderr(Stdio::from(file)),
        Err(_) => command.stderr(Stdio::null()),
    };
    detach(&mut command);
    command
        .spawn()
        .map(Some)
        .map_err(|source| BootError::Spawn { argv: plan.argv.join(" "), source })
}

fn create_private_dir(dir: &Path) -> std::io::Result<()> {
    let mut builder = std::fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(dir)
}

/// `boot.log` 의 사람이 읽을 마지막 줄(없으면 `None`) — 정본 `server_boot_error` 의 뼈대.
pub fn boot_error(base: &Path) -> Option<String> {
    let bytes = std::fs::read(with_suffix(base, ".boot.log")).ok()?;
    let tail = &bytes[bytes.len().saturating_sub(4096)..];
    String::from_utf8_lossy(tail)
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .next_back()
        .map(str::to_owned)
}

fn failure_detail(base: &Path, child: &mut Child, waited: Duration) -> String {
    if let Some(line) = boot_error(base) {
        return line;
    }
    match child_alive(child) {
        Some(true) => format!(
            "{}초 기다려도 인증 응답이 없습니다 — 서버 프로세스(pid {})는 아직 살아 있습니다(부팅이 끝나지 않았거나 멎었습니다)",
            waited.as_secs(),
            child.id()
        ),
        Some(false) => format!("서버 프로세스(pid {})가 인증 전에 종료됐습니다(boot.log 에 사유 없음)", child.id()),
        None => String::new(),
    }
}

/// `pytmux start-server` 의 Rust 판(정본 `run_start_server`). 돌아오면 **인증까지 통과**한 서버가 있다.
pub fn start_server(exe: &Path, socket: Option<&str>) -> Result<(), BootError> {
    let ep = endpoint_for(socket).ok_or_else(|| BootError::StartFailed {
        detail: "서버를 띄울 엔드포인트를 정하지 못했습니다".to_owned(),
    })?;
    let base = state_base(&ep);
    let mut generation = cold_generation(&base);
    if cold_reserved(&base) {
        wait_cold_reservation(&base, COLD_RESERVATION_WAIT).map_err(|detail| BootError::StartFailed { detail })?;
        generation = cold_generation(&base);
    }
    if auth_ok(&ep) {
        return Ok(()); // 멱등
    }
    if ep.probe() {
        // listen 은 하는데 인증이 안 된다 — 토큰만 지워진 살아 있는 서버면 곧 다시 게시한다.
        if poll_until(|| auth_ok(&ep), HEAL_POLLS, None, None) {
            return Ok(());
        }
        eprintln!("pytmux: 기존 서버가 인증을 거부하고 스스로 복구하지도 못했습니다(좀비 서버로 추정) — 새 서버로 교체합니다.");
    }
    let Some(mut child) = spawn_server(exe, &ep, false, Some(generation))? else {
        return Ok(());
    };
    if poll_until(|| auth_ok(&ep), AUTH_POLLS, Some(&mut child), Some(BOOT_ALIVE_CAP)) {
        return Ok(());
    }
    Err(BootError::StartFailed { detail: failure_detail(&base, &mut child, BOOT_ALIVE_CAP) })
}

/// 완전 재시작의 **기동 반쪽**(정본 `run_start_server(cold=True)`): 아무도 안 듣고 pid 파일도 없을 때만
/// 띄우고, 새 서버가 `cold-restart-ready` 에 **자기 pid** 로 답할 때까지 기다린다.
pub fn start_server_cold(exe: &Path, ep: &Endpoint) -> Result<(), BootError> {
    let base = state_base(ep);
    if ep.probe() || read_pid(&with_suffix(&base, ".server.pid")).is_some() {
        return Err(BootError::StartFailed { detail: "옛 서버가 아직 남아 있습니다".to_owned() });
    }
    let Some(mut child) = spawn_server(exe, ep, true, None)? else {
        return Ok(());
    };
    let pid = child.id();
    let ready = || {
        if read_pid(&with_suffix(&base, ".server.pid")) != Some(pid) {
            return false;
        }
        crate::client::control_request(ep, serde_json::json!({"t": "cold-restart-ready"}))
            .is_some_and(|r| {
                r.get("t").and_then(|v| v.as_str()) == Some("cold-restart-ready")
                    && r.get("pid").and_then(|v| v.as_u64()) == Some(u64::from(pid))
            })
    };
    if poll_until(ready, AUTH_POLLS, Some(&mut child), Some(BOOT_ALIVE_CAP)) {
        return Ok(());
    }
    Err(BootError::StartFailed { detail: failure_detail(&base, &mut child, BOOT_ALIVE_CAP) })
}

// ───────────────────────── pty-host 에 말하기 ─────────────────────────

fn host_frame(value: &serde_json::Value) -> Vec<u8> {
    let payload = serde_json::to_vec(value).unwrap_or_default();
    let mut body = Vec::with_capacity(payload.len() + 1);
    body.push(b'J');
    body.extend_from_slice(&payload);
    let mut out = (body.len() as u32).to_be_bytes().to_vec();
    out.extend_from_slice(&body);
    out
}

fn host_read(stream: &mut impl Read) -> Option<serde_json::Value> {
    let mut hdr = [0u8; 4];
    stream.read_exact(&mut hdr).ok()?;
    let len = u32::from_be_bytes(hdr) as usize;
    if !(1..=16 * 1024 * 1024).contains(&len) {
        return None;
    }
    let mut body = vec![0u8; len];
    stream.read_exact(&mut body).ok()?;
    if body[0] != b'J' {
        return None;
    }
    serde_json::from_slice(&body[1..]).ok()
}

fn host_connect(base: &Path, token: &str) -> Option<crate::transport::Stream> {
    let stream = if cfg!(windows) {
        let port = std::fs::read_to_string(with_suffix(base, ".ptyhost.port")).ok()?.trim().parse().ok().filter(|p| *p > 0)?;
        crate::transport::Stream::connect_tcp("127.0.0.1", port).ok()?
    } else {
        let path = with_suffix(base, ".ptyhost.sock");
        if !path.exists() {
            return None;
        }
        crate::transport::Stream::connect_unix(&path).ok()?
    };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(2)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(2)));
    let mut writer = stream.try_clone().ok()?;
    // 단발 probe 선언 — 조회 한 번이 살아 있는 서버를 host 에서 떼어내지 않게 한다.
    writer.write_all(&host_frame(&serde_json::json!({"op": "auth", "token": token}))).ok()?;
    writer.write_all(&host_frame(&serde_json::json!({"op": "probe"}))).ok()?;
    Some(stream)
}

/// 정본 `shutdown_orphan_sync` — 잡아 둔 host 에게 «주인이 `owner` 면 내려가라»(`query` 면 지원 여부만).
pub fn host_shutdown(base: &Path, token: &str, owner: Option<u32>, query: bool) -> bool {
    let Some(mut stream) = host_connect(base, token) else { return false };
    let op = if query { "shutdown-if-orphan-supported" } else { "shutdown-if-orphan" };
    if stream.write_all(&host_frame(&serde_json::json!({"op": op, "owner": owner}))).is_err() {
        return false;
    }
    for _ in 0..4 {
        let Some(msg) = host_read(&mut stream) else { return false };
        let name = msg.get("op").and_then(|v| v.as_str());
        if query && name == Some("shutdown_supported") {
            return true;
        }
        if !query && name == Some("shutdown_reply") {
            return msg.get("ok").and_then(|v| v.as_bool()) == Some(true);
        }
    }
    false
}

// ───────────────────────── 완전 재시작 ─────────────────────────

/// 로컬 엔드포인트인가(정본 `_cold_restart_local`).
pub fn is_local(ep_spec: &str) -> bool {
    crate::boot::restart_cold_is_local(ep_spec)
}

fn present(path: &Path) -> bool {
    std::fs::symlink_metadata(path).is_ok()
}

/// 완전 재시작(정본 `restart_cold`): 옛 서버·pty-host 를 **상태 파일에 적힌 pid·토큰으로만** 내리고
/// 새 서버를 띄운다. `expected_token` 은 GUI 가 붙어 있던 서버의 토큰 — 그 사이 다른 서버로 바뀌었으면
/// 아무것도 건드리지 않고 실패한다.
pub fn restart_cold(exe: &Path, spec: &str, expected_token: &str, timeout: Duration) -> Result<(), String> {
    if !is_local(spec) {
        return Err("완전 재시작은 로컬 서버에서만 사용할 수 있습니다.".to_owned());
    }
    let ep = endpoint::parse(spec);
    let base = state_base(&ep);
    let deadline = Instant::now() + timeout;
    let timeout_msg = format!("완전 재시작 대기 시간이 초과됐습니다. ({spec})");
    let stop_failed = format!("서버를 멈추지 못했습니다 — 서버 상태가 바뀌었습니다. ({spec})");

    let server_pidfile = with_suffix(&base, ".server.pid");
    let host_pidfile = with_suffix(&base, ".ptyhost.pid");
    let host_tokenfile = with_suffix(&base, ".ptyhost.token");
    let mut server_files = vec![ep_portfile(&ep), server_pidfile.clone(), ep.token_path().to_path_buf()];
    if let Endpoint::Unix { path, .. } = &ep {
        server_files.push(path.clone());
    }
    let host_files = vec![
        if cfg!(windows) { with_suffix(&base, ".ptyhost.port") } else { with_suffix(&base, ".ptyhost.sock") },
        host_pidfile.clone(),
        host_tokenfile.clone(),
        with_suffix(&base, ".ptyhost.spawnlock"),
    ];
    let read_host_token = || endpoint::read_token_at(&host_tokenfile);

    let server_pid = read_pid(&server_pidfile);
    let token = endpoint::read_token(&ep);
    if token.as_deref().unwrap_or("") != expected_token {
        return Err(stop_failed);
    }
    if let (Endpoint::Tcp { port, .. }, Some(on_file)) = (&ep, endpoint::read_port(&ep_portfile(&ep))) {
        if *port != 0 && *port != on_file {
            return Err(stop_failed);
        }
    }
    let host_pid = read_pid(&host_pidfile);
    let host_token = read_host_token();
    let listening = ep.probe();
    if listening && (server_pid.is_none() || token.is_none()) {
        return Err(format!("서버의 pid 를 알 수 없어 안전하게 멈출 수 없습니다. ({spec})"));
    }
    if server_pid.is_some() && !listening {
        return Err(stop_failed);
    }

    let reservation = match ColdReservation::reserve(&base) {
        Ok(Some(r)) => r,
        Ok(None) => return Err("완전 재시작이 이미 진행 중입니다 — 잠시 후 다시 시도하세요.".to_owned()),
        Err(e) => return Err(format!("완전 재시작을 예약하지 못했습니다: {e}")),
    };
    let _held = &reservation;
    if read_pid(&server_pidfile) != server_pid
        || endpoint::read_token(&ep) != token
        || read_pid(&host_pidfile) != host_pid
        || read_host_token() != host_token
    {
        return Err(stop_failed);
    }
    if host_token.is_some() || host_pid.is_some() || host_files.iter().any(|f| present(f)) {
        let supported = host_token
            .as_deref()
            .is_some_and(|t| host_shutdown(&base, t, server_pid, true));
        if !supported {
            return Err(format!("pty-host 가 완전 재시작을 지원하지 않습니다. ({spec})"));
        }
    }

    if listening {
        if Instant::now() >= deadline {
            return Err(timeout_msg);
        }
        let reply = crate::client::control_request(
            &ep,
            serde_json::json!({"t": "cold-restart-stop", "token": token, "pid": server_pid}),
        );
        if reply.as_ref().and_then(|r| r.get("t")).and_then(|v| v.as_str()) != Some("ok") {
            return Err(stop_failed);
        }
    }

    let mut host_shutdown_sent = false;
    let exited = |pid: Option<u32>| pid.is_none_or(|p| pid_alive(p) == Some(false));
    while Instant::now() < deadline {
        let changed = read_pid(&server_pidfile).is_some_and(|p| Some(p) != server_pid)
            || endpoint::read_token(&ep).is_some_and(|t| Some(&t) != token.as_ref())
            || read_pid(&host_pidfile).is_some_and(|p| Some(p) != host_pid)
            || read_host_token().is_some_and(|t| Some(&t) != host_token.as_ref());
        if changed {
            return Err(stop_failed);
        }
        if exited(server_pid) && !ep.probe() {
            if exited(host_pid) && !host_files.iter().chain(server_files.iter()).any(|f| present(f)) {
                if Instant::now() >= deadline {
                    break;
                }
                return match start_server_cold(exe, &ep) {
                    Ok(()) => Ok(()),
                    Err(e) => Err(format!("새 서버를 띄우지 못했습니다: {e} ({spec})")),
                };
            }
            if let (Some(t), false, false) = (host_token.as_deref(), exited(host_pid), host_shutdown_sent) {
                host_shutdown_sent = host_shutdown(&base, t, server_pid, false);
            }
        }
        std::thread::sleep(Duration::from_millis(50).min(deadline.saturating_duration_since(Instant::now())));
    }
    Err(timeout_msg)
}

fn ep_portfile(ep: &Endpoint) -> PathBuf {
    match ep {
        Endpoint::Tcp { portfile, .. } => portfile.clone(),
        // Unix 는 포트파일이 없다 — 있을 수 없는 자리를 가리켜 «없음» 으로 읽히게 한다.
        Endpoint::Unix { path, .. } => with_suffix(path, ".port"),
    }
}

#[cfg(test)]
#[path = "native_start_tests.rs"]
mod tests;
