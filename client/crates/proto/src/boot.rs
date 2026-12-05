//! 서버가 없으면 띄운다 — **기동은 정본이 한다**.
//!
//! # 왜 여기서 직접 spawn 하지 않나
//!
//! "분리된 서버를 창 없이 띄우고 인증까지 기다린다"는 레시피는 이미 정본에 있다
//! (`pytmuxlib/launcher.py::run_start_server` → `spawn_server` → `proc.spawn_detached`).
//! 그 한 곳이 아는 것이 넷이다:
//!
//! - 창 없는 인터프리터 고르기(Windows `pythonw.exe` — 없으면 콘솔 창이 뜬다),
//! - 분리 플래그(`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` /
//!   POSIX `setsid`) — 이게 없으면 **클라를 닫을 때 서버가 같이 죽는다**,
//! - 소켓 디렉터리를 0o700 으로 미리 만들기(토큰이 사는 곳),
//! - 부팅 실패 사유를 `<sock>.boot.log` 로 회수하기(없으면 실패가 통째로 사라진다 —
//!   2026-07-28 원격 실측).
//!
//! 이 넷을 Rust 로 다시 적으면 **두 벌이 되고**, 갈리는 순간 증상은 "GUI 로 띄운 서버만
//! 이상하다"가 된다. 그래서 여기서 하는 일은 정본 런처를 **찾아서 부르는 것**뿐이다.
//!
//! # 살아 있는가는 붙어 보고 판정한다
//!
//! 소켓 파일·포트파일은 서버가 죽은 뒤에도 잠깐 남는다(루트 `CLAUDE.md` ⛔ — `kill-server`
//! 는 0.2초 지연 shutdown, 실측 1.5초 안에 사라진다). 그래서 [`connect_or_start`] 는 파일
//! 존재를 묻지 않고 **먼저 붙어 본다**. 실패 사유가 "서버가 없다" 부류일 때만 띄운다.

use std::ffi::OsString;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use base::i18n::{t, tf};

use crate::client::AttachError;
use crate::link::ServerLink;

/// 정본 런처를 부르는 argv(하위명령 앞까지).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Launcher(pub Vec<String>);

impl Launcher {
    /// `start-server` 까지 붙인 완성 argv.
    pub fn start_server_argv(&self) -> Vec<String> {
        self.start_server_argv_at(None)
    }

    /// 지목한 엔드포인트에 띄우는 argv(pytmux-586 G2). ⚠ `--socket` 은 서브커맨드 **앞**이다 —
    /// 정본 argparse 는 그것을 최상위 옵션으로만 받는다(`pytmux start-server --socket X` 는 거절).
    pub fn start_server_argv_at(&self, socket: Option<&str>) -> Vec<String> {
        let mut argv = self.0.clone();
        if let Some(socket) = socket {
            argv.push("--socket".to_owned());
            argv.push(socket.to_owned());
        }
        argv.push("start-server".to_owned());
        argv
    }
}

/// 정본 런처를 어디서 찾았나. 필드를 **주입받는** 이유는 `endpoint::Rules` 와 같다 —
/// 파일시스템을 안 만지고 우선순위를 재려면 탐색과 판단이 갈려 있어야 한다.
/// (`PartialEq` 는 없다 — 함수 포인터 칸 [`Search::bundled`] 는 비교해도 뜻이 없다.)
#[derive(Debug, Clone, Default)]
pub struct Search {
    /// `$PYTMUX_BIN` — 명시 지정. 있으면 나머지는 안 본다.
    pub bin: Option<String>,
    /// PATH 에서 찾은 `pytmux` 런처(설치 스크립트가 만드는 얇은 래퍼).
    pub on_path: Option<PathBuf>,
    /// 저장소 트리의 `pytmux.py`(설치 없이 개발 중 실행하는 경우).
    pub script: Option<PathBuf>,
    /// 그 스크립트를 돌릴 인터프리터. 없으면 스크립트 후보는 못 쓴다.
    pub python: Option<String>,
    /// 이진에 실린 서버 런타임(pytmux-739 · [`crate::bundle`]). **마지막 후보이자 구명줄**이다 —
    /// 위 셋이 없을 때 쓰고, 위 셋으로 띄우다 실패해도 이것으로 한 번 더 띄운다.
    /// 함수인 이유: 고르기만 했는데 수십 MB 를 풀면 안 된다 — 실제로 부를 때만 푼다.
    pub bundled: Option<fn() -> Result<Launcher, String>>,
}

/// 런처를 못 찾은 이유. **갈라 두는 이유**는 사용자가 할 일이 다르기 때문이다.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Missing {
    /// `pytmux.py` 는 찾았는데 **그것을 돌릴 파이썬이 없다**.
    ///
    /// 서버는 파이썬이다(정본 `pytmuxlib`). 이 클라는 네이티브 이진이라 파이썬 없는
    /// 상자에도 설치되지만, **그 상자에서는 서버를 띄울 수 없다** — 우회로가 있는
    /// 문제가 아니라 제품의 경계다. 그래서 "못 찾았다"로 뭉뚱그리지 않고 이 갈래를
    /// 따로 둔다: 사용자가 할 일이 "pytmux 를 설치"가 아니라 "파이썬을 설치"다.
    Python { script: PathBuf },
    /// 설치본도 트리도 없다.
    Nothing { tried: String },
    /// 내장 런타임은 실렸는데 풀지 못했다(디스크·권한 등) — 사유를 그대로 싣는다.
    Bundle { reason: String },
}

impl Search {
    /// 우선순위대로 하나를 고른다.
    ///
    /// 순서의 이유: 명시 지정(`$PYTMUX_BIN`) > 설치본(PATH) > 개발 트리. 개발 트리를
    /// 먼저 보면 **설치된 pytmux 를 쓰는 사용자가 우리 워크스페이스 옆의 낡은 트리로**
    /// 서버를 띄우게 된다 — 서버와 클라의 프로토콜이 조용히 갈리는 가장 싼 길이다.
    pub fn launcher(&self) -> Result<Launcher, Missing> {
        if let Some(bin) = self.bin.as_ref().filter(|s| !s.is_empty()) {
            return Ok(Launcher(vec![bin.clone()]));
        }
        if let Some(path) = &self.on_path {
            return Ok(Launcher(vec![path.display().to_string()]));
        }
        match (&self.script, &self.python) {
            (Some(script), Some(python)) => Ok(Launcher(vec![
                python.clone(),
                script.display().to_string(),
            ])),
            // 아무것도 없거나 파이썬이 없는 상자 — 이진이 싣고 온 런타임으로 띄운다(pytmux-739).
            _ if self.bundled.is_some() => {
                (self.bundled.unwrap())().map_err(|reason| Missing::Bundle { reason })
            }
            // 스크립트만 있고 인터프리터가 없으면 부를 길이 없다. "찾았다"고 말하면
            // 실패가 spawn 단계로 미뤄져 사유가 흐려진다.
            (Some(script), None) => Err(Missing::Python {
                script: script.clone(),
            }),
            _ => Err(Missing::Nothing {
                tried: self.tried(),
            }),
        }
    }

    /// 무엇을 봤는지 — 못 찾았을 때 사용자에게 보여 줄 목록.
    pub fn tried(&self) -> String {
        let mut out = vec!["$PYTMUX_BIN".to_owned(), t("PATH 의 pytmux").to_owned()];
        out.push(match &self.script {
            Some(p) => p.display().to_string(),
            None => t("트리의 pytmux.py").to_owned(),
        });
        out.join(", ")
    }

    /// 지금 이 프로세스의 환경에서 찾는다.
    pub fn discover() -> Self {
        let env = |name: &str| {
            std::env::var(name)
                .ok()
                .filter(|v| !v.is_empty())
        };
        let script = find_script();
        Self {
            bin: env("PYTMUX_BIN"),
            // 낡은 설치 래퍼(가리키는 진입점이 사라진 것)는 설치본이 아니다(pytmux-739).
            on_path: which("pytmux").filter(|p| !is_stale_wrapper(p)),
            python: env("PYTMUX_PYTHON").or_else(find_python),
            script,
            bundled: crate::bundle::available()
                .then_some(crate::bundle::launcher as fn() -> Result<Launcher, String>),
        }
    }
}

/// 설치 스크립트가 만든 래퍼인데 **그것이 가리키는 진입점이 이제 없나**(pytmux-739).
///
/// `install.ps1` 은 `rem Generated by pytmux install.ps1 - launcher. entry: <경로>` 를,
/// `install.sh` 는 `# pytmux 런처 — install.sh 가 생성. 진입점: <경로>` 를 적는다. 워크스페이스를
/// 지우거나 옮긴 상자에는 그 래퍼만 PATH 에 남고, 종전 GUI 는 그것을 설치본으로 믿고 불러
/// `python: can't open file '…\pytmux.py'` 로 죽었다(제보 2026-12-05 · Windows). 표식이 없는
/// 래퍼(손으로 만든 것·패키지 관리자의 것)는 판단하지 않는다 — 모르는 것은 믿는다.
pub(crate) fn is_stale_wrapper(path: &std::path::Path) -> bool {
    use std::io::Read;
    let Ok(file) = std::fs::File::open(path) else {
        return false;
    };
    let mut head = Vec::new();
    // 래퍼는 몇 줄이다. 이진(진짜 설치 실행 파일)을 통째로 읽지 않는다.
    if file.take(4096).read_to_end(&mut head).is_err() {
        return false;
    }
    match wrapper_entry(&String::from_utf8_lossy(&head)) {
        Some(entry) => !std::path::Path::new(&entry).is_file(),
        None => false,
    }
}

/// 래퍼 글에서 진입점 경로를 읽는다 — 우리 설치 스크립트의 표식이 있을 때만.
pub(crate) fn wrapper_entry(text: &str) -> Option<String> {
    const MARKS: [(&str, &str); 2] = [
        ("Generated by pytmux install.ps1", "entry:"),
        ("install.sh 가 생성", "진입점:"),
    ];
    text.lines().find_map(|line| {
        MARKS.iter().find_map(|(mark, key)| {
            if !line.contains(mark) {
                return None;
            }
            let at = line.find(key)? + key.len();
            let entry = line[at..].trim().trim_matches('"');
            (!entry.is_empty()).then(|| entry.to_owned())
        })
    })
}

/// 실행 파일이 있는 자리부터 위로 걸어 `pytmux.py` 를 찾는다.
///
/// 개발 중에는 이진이 `client/target/{debug,release}/` 에, 배포 스냅샷은
/// `client/build/` 에 있다 — 둘 다 저장소 루트에서 두세 칸 아래다. 무한정 올라가지
/// 않는 이유: 위로 갈수록 **남의 트리의 `pytmux.py`** 를 집을 확률만 올라간다.
fn find_script() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let mut dir = exe.parent()?;
    for _ in 0..6 {
        let candidate = dir.join("pytmux.py");
        if candidate.is_file() {
            return Some(candidate);
        }
        dir = dir.parent()?;
    }
    None
}

/// 스크립트를 돌릴 인터프리터.
fn find_python() -> Option<String> {
    let names: &[&str] = if cfg!(windows) {
        &["python", "python3"]
    } else {
        &["python3", "python"]
    };
    names
        .iter()
        .find_map(|n| which(n))
        .map(|p| p.display().to_string())
}

/// PATH 에서 실행 파일 하나를 찾는다(Windows 는 PATHEXT 도 본다).
fn which(name: &str) -> Option<PathBuf> {
    which_in(
        name,
        &std::env::var_os("PATH")?,
        std::env::var_os("PATHEXT").as_deref(),
        cfg!(windows),
    )
}

/// `which` 의 순수 판 — 시험이 환경변수를 안 건드리고 부른다.
///
/// ★ Windows 는 **PATHEXT 를 확장자 없는 이름보다 먼저** 본다(2026-10-16 실측). 종전엔 빈
///   확장자를 맨 앞에 두어, `install.sh` 가 만든 `~/.local/bin/pytmux`(`#!/bin/sh` 셔뮬)를
///   `pytmux.cmd` 보다 먼저 집었고 GUI 의 서버 자동 기동이 `%1 is not a valid Win32
///   application (os error 193)` 로 죽었다. 확장자 없는 파일은 Windows 에서 실행할 수 없다 —
///   이름 자체에 확장자가 붙어 온 경우(`pytmux.exe`)만 그대로 본다.
pub(crate) fn which_in(
    name: &str,
    path: &std::ffi::OsStr,
    pathext: Option<&std::ffi::OsStr>,
    windows: bool,
) -> Option<PathBuf> {
    let exts: Vec<OsString> = if windows {
        let raw = pathext
            .map(OsString::from)
            .unwrap_or_else(|| OsString::from(".COM;.EXE;.BAT;.CMD"));
        let mut v: Vec<OsString> = raw
            .to_string_lossy()
            .split(';')
            .filter(|s| !s.is_empty())
            .map(OsString::from)
            .collect();
        if std::path::Path::new(name).extension().is_some() {
            v.insert(0, OsString::new());
        }
        v
    } else {
        vec![OsString::new()]
    };
    for dir in std::env::split_paths(path) {
        for ext in &exts {
            let mut file = OsString::from(name);
            file.push(ext);
            let candidate = dir.join(&file);
            if candidate.is_file() {
                return Some(candidate);
            }
            // PATHEXT 는 대문자(`.CMD`)로 오고 파일은 소문자(`pytmux.cmd`)로 산다. Windows 파일
            // 시스템은 가리지 않지만 대소문자를 가리는 곳(리눅스 CI 의 시험 · WSL 마운트)에서는
            // 못 찾았다 — 소문자도 본다(pytmux-773).
            if windows && !ext.is_empty() {
                let mut lower = OsString::from(name);
                lower.push(ext.to_string_lossy().to_lowercase());
                let candidate = dir.join(&lower);
                if candidate.is_file() {
                    return Some(candidate);
                }
            }
        }
    }
    None
}

/// 서버를 띄우려다 생긴 일.
#[derive(Debug, thiserror::Error)]
pub enum BootError {
    /// 붙기 자체가 실패했다(서버는 있는데 못 붙는 부류 포함).
    #[error("{0}")]
    Attach(#[from] AttachError),
    /// 정본 런처를 못 찾았다 — 우리가 서버를 띄울 방법이 없다.
    #[error("{}", err_no_launcher(.0))]
    NoLauncher(Missing),
    /// 런처를 부르지 못했다(권한·실행 불가 등).
    #[error("{}", err_spawn(.argv, .source))]
    Spawn {
        argv: String,
        source: std::io::Error,
    },
    /// 런처가 실패를 보고했다. `detail` 은 **정본이 낸 사유**다(boot.log 를 읽은 그 줄).
    #[error("{}", err_start_failed(.detail))]
    StartFailed { detail: String },
    /// 런처가 시한 안에 안 끝났다.
    #[error("{}", err_start_timeout())]
    Timeout,
}

/// 못 띄운 이유 + **그 상자에 아직 남아 있는 길**.
///
/// 두 번째가 없으면 사용자는 막다른 길을 본다. 파이썬이 없는 상자에서도 이 클라는
/// 여전히 쓸모가 있다 — 이미 떠 있는 서버(다른 상자·다른 계정이 띄운 것)를 지목해
/// 붙을 수 있다. 그것을 말해 주는 것이 이 문장의 절반이다.
fn err_no_launcher(missing: &Missing) -> String {
    let hint = t("이미 떠 있는 서버가 있으면 `pytmux-gui --socket <엔드포인트>` 로 지목하고, \
그리기만 보려면 `pytmux-gui demo`");
    match missing {
        Missing::Python { script } => tf(
            "서버는 파이썬으로 돕니다 — 그 파이썬을 찾지 못했습니다 ({script}). \
파이썬을 설치하거나 $PYTMUX_PYTHON 으로 지목하세요. {hint}",
            &[("hint", hint), ("script", script.display().to_string().as_str())],
        ),
        Missing::Nothing { tried } => tf(
            "서버를 띄울 pytmux 를 찾지 못했습니다 (찾아본 곳: {tried}). {hint}",
            &[("hint", hint), ("tried", tried)],
        ),
        Missing::Bundle { reason } => tf(
            "내장 서버 런타임을 준비하지 못했습니다: {reason}. {hint}",
            &[("hint", hint), ("reason", reason)],
        ),
    }
}

fn err_spawn(argv: &str, source: &std::io::Error) -> String {
    tf(
        "서버 기동을 실행하지 못했습니다: {source} ({argv})",
        &[("source", source.to_string().as_str()), ("argv", argv)],
    )
}

fn err_start_failed(detail: &str) -> String {
    if detail.is_empty() {
        return t("서버 기동 실패").to_owned();
    }
    tf("서버 기동 실패: {detail}", &[("detail", detail)])
}

fn err_start_timeout() -> String {
    t("서버 기동이 시한 안에 끝나지 않았습니다").to_owned()
}

/// 이 붙기 실패가 **"서버가 없다"** 는 뜻인가.
///
/// 여기서 갈리는 것이 제품의 성격이다: 없다는 뜻이면 우리가 띄우고, 아니면 띄우지
/// 않는다. 핸드셰이크 실패는 **서버가 대답을 했다**는 뜻이라 새로 띄우면 안 된다 —
/// 프로토콜이 안 맞는 서버 옆에 한 벌을 더 세우는 꼴이고, 사용자는 자기 탭이 사라진
/// 화면을 본다.
///
/// 토큰·포트파일을 못 읽은 경우는 "없다" 쪽이다. 정본의 `start-server` 가 그 자리를
/// 좀비로 판정해 새 서버로 교체하는 것과 같은 판단이다(`run_start_server`).
pub fn means_no_server(err: &AttachError) -> bool {
    match err {
        AttachError::NoServer(_)
        | AttachError::Connect { .. }
        | AttachError::NoPort(_)
        | AttachError::NoToken(_) => true,
        AttachError::Handshake(_) => false,
        // ⛔ 원격 호스트를 지목했는데 토큰 때문에 거절한 것은 «서버가 없다» 가 아니다 —
        //    여기서 로컬 서버를 띄우면 사용자가 지목하지 않은 곳에 붙는다(검수 pytmux-34 #7).
        AttachError::NonLoopback(_) => false,
        // 남의 소켓(심링크·다른 소유자·열린 권한) — 그 자리에 새 서버를 띄울 일이 아니다.
        AttachError::Unsafe(_) => false,
    }
}

/// 런처가 끝나기를 기다리는 상한.
///
/// 정본은 자기 안에서 인증까지 기다린다(로컬 예산 ≈4초). 그보다 넉넉히 두되 **무한은
/// 아니다** — 여기서 매달리면 창이 아직 없어서 사용자에게는 "아무 일도 안 일어난다"로
/// 보인다(그 침묵이 이 슬라이스가 없애려는 바로 그 증상이다).
const START_TIMEOUT: Duration = Duration::from_secs(30);
const POLL: Duration = Duration::from_millis(50);

/// 정본 런처로 서버를 띄운다. 돌아오면 서버는 **인증까지 통과한 상태**다(정본이 기다린다).
pub fn start_server() -> Result<(), BootError> {
    start_server_with(&Search::discover())
}

/// [`start_server`] 를 그 엔드포인트에(`None` 이면 정본이 자리를 정한다).
pub fn start_server_at(socket: Option<&str>) -> Result<(), BootError> {
    start_server_with_at(&Search::discover(), socket)
}

/// [`start_server`] 의 탐색 결과 주입판.
pub fn start_server_with(search: &Search) -> Result<(), BootError> {
    start_server_with_at(search, None)
}

/// [`start_server_with`] 를 그 엔드포인트에.
pub fn start_server_with_at(search: &Search, socket: Option<&str>) -> Result<(), BootError> {
    let launcher = search.launcher().map_err(BootError::NoLauncher)?;
    let first = run_launcher(&launcher, socket);
    // 고른 런처가 실패했고 그것이 내장 런타임이 아니면 — 내장 런타임으로 한 번 더(pytmux-739).
    // 표식 없는 낡은 래퍼·지워진 파이썬을 가리키는 래퍼는 [`is_stale_wrapper`] 가 못 거른다.
    // 그 실패를 사용자에게 막다른 길로 보이지 않게 하는 것이 이 이진이 런타임을 싣고 온 까닭이다.
    let Err(err) = first else { return Ok(()) };
    if !matches!(err, BootError::Spawn { .. } | BootError::StartFailed { .. }) {
        return Err(err);
    }
    let Some(bundled) = search.bundled else { return Err(err) };
    let Ok(rescue) = bundled() else { return Err(err) };
    if rescue == launcher {
        return Err(err);
    }
    eprintln!("pytmux-gui: {err} — 내장 서버 런타임으로 다시 띄웁니다");
    run_launcher(&rescue, socket).map_err(|again| BootError::StartFailed {
        detail: format!("{err} / {again}"),
    })
}

/// 런처 하나로 `start-server` 를 부르고 끝나기를 기다린다.
fn run_launcher(launcher: &Launcher, socket: Option<&str>) -> Result<(), BootError> {
    let argv = launcher.start_server_argv_at(socket);
    let shown = argv.join(" ");
    let mut command = Command::new(&argv[0]);
    command
        .args(&argv[1..])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    no_window(&mut command);
    let mut child = command.spawn().map_err(|source| BootError::Spawn {
        argv: shown.clone(),
        source,
    })?;

    let deadline = Instant::now() + START_TIMEOUT;
    loop {
        match child.try_wait() {
            Ok(Some(_)) => break,
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    return Err(BootError::Timeout);
                }
                std::thread::sleep(POLL);
            }
            Err(source) => {
                return Err(BootError::Spawn {
                    argv: shown,
                    source,
                });
            }
        }
    }
    let out = child.wait_with_output().map_err(|source| BootError::Spawn {
        argv: shown,
        source,
    })?;
    if out.status.success() {
        // 정본이 성공하면서도 stderr 에 남기는 말이 있다 — 좀비 서버를 교체했다는 경고
        // (`run_start_server` · pytmux-586 G4). 그대로 보인다(삼키면 «탭이 사라졌다» 의
        // 까닭이 사라진다).
        let warn = String::from_utf8_lossy(&out.stderr);
        if !warn.trim().is_empty() {
            eprint!("{warn}");
        }
        return Ok(());
    }
    // 정본은 실패 사유를 stderr 한 줄로 낸다(boot.log 에서 뽑은 것 — `server_boot_error`).
    // 그 줄이 여기서 사라지면 사용자는 "안 뜬다"만 보게 된다.
    Err(BootError::StartFailed {
        detail: last_line(&out.stderr).or_else(|| last_line(&out.stdout)).unwrap_or_default(),
    })
}

/// 진단으로 쓸 마지막 비어 있지 않은 줄.
fn last_line(bytes: &[u8]) -> Option<String> {
    String::from_utf8_lossy(bytes)
        .lines()
        .map(str::trim)
        .filter(|l| !l.is_empty())
        .next_back()
        .map(|l| l.to_owned())
}

/// Windows 에서 **콘솔 창이 번쩍이지 않게** 한다.
///
/// 설치본 런처는 `.cmd` 래퍼라 `cmd.exe` 를 지난다 — 이 플래그가 없으면 GUI 를 띄울
/// 때마다 검은 창이 한 번 뜬다. 정본의 `proc.no_window_kwargs()` 와 같은 값이다.
#[cfg(windows)]
fn no_window(command: &mut Command) {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    command.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
fn no_window(_command: &mut Command) {}

/// 붙는다. 서버가 없으면 **정본으로 띄우고 다시 붙는다**.
///
/// tmux 의 `attach` 가 서버를 띄우는 것과 같은 모델이고, 정본 클라도 같은 순서다
/// (`launcher.main` 의 `need_spawn`). GUI 만 데모로 떨어지면 사용자는 자기 세션이
/// 사라졌다고 읽는다.
///
/// ★ **연결만 한다** — hello 는 뷰가 격자를 잰 뒤 [`ServerLink::send_hello`] 로 보낸다
/// (pytmux-639 G6 · [`ServerLink::connect`] 문서). 서버가 있나·토큰을 받나는 연결에서 갈린다.
pub fn connect_or_start() -> Result<ServerLink, BootError> {
    // 좀비 서버(pytmux-586 G4) — 정본 `existing_server_usable` 와 같은 물음을 붙기 **전에**.
    if let Some(endpoint) = crate::endpoint::resolve()
        && refuses_auth(&endpoint)
    {
        start_server_at(None)?;
    }
    match ServerLink::connect() {
        Ok(link) => Ok(link),
        Err(e) if means_no_server(&e) => {
            start_server()?;
            Ok(ServerLink::connect()?)
        }
        Err(e) => Err(e.into()),
    }
}

/// 지목한 곳에 붙는다. 서버가 없으면 **그 자리에** 정본으로 띄우고 다시 붙는다(pytmux-586 G2).
///
/// 정본 `main` 은 `--socket` 을 받아도 `need_spawn` 이면 `spawn_server(sock_path)` 로 그 자리에
/// 띄운다. 「지목받은 곳은 폴백하지 않는다」는 **다른 서버·데모로 가지 않는다**는 뜻이지
/// 그 자리에 띄우지 않는다는 뜻이 아니다.
///
/// [`connect_or_start`] 처럼 **연결만** 한다.
pub fn connect_or_start_at(spec: &str) -> Result<ServerLink, BootError> {
    let endpoint = crate::endpoint::parse(spec);
    if endpoint.probe() && refuses_auth(&endpoint) {
        start_server_at(Some(spec))?;
    }
    match ServerLink::connect_to(spec) {
        Ok(link) => Ok(link),
        Err(e) if means_no_server(&e) => {
            start_server_at(Some(spec))?;
            Ok(ServerLink::connect_to(spec)?)
        }
        Err(e) => Err(e.into()),
    }
}

/// 이 서버가 우리 토큰을 거절하나 — 정본 `existing_server_usable` 의 물음(가벼운 `list` 왕복).
///
/// `auth_failed` 는 ⑴ 토큰 파일만 지워진 **살아 있는** 서버(정본이 곧 다시 게시한다)와 ⑵ 좀비
/// 둘 다다. 가르는 일은 정본 `start-server` 가 한다(재게시를 기다리고, 안 되면 교체) — 여기서는
/// 묻기만 한다. 이 상자 밖(비루프백) 서버에는 묻지 않는다(토큰을 실어 보내는 물음이다).
pub fn refuses_auth(endpoint: &crate::endpoint::Endpoint) -> bool {
    if let crate::endpoint::Endpoint::Tcp { host, .. } = endpoint
        && !crate::client::is_loopback_host(host)
    {
        return false;
    }
    crate::client::control_request(endpoint, serde_json::json!({"t": "list"}))
        .is_some_and(|reply| reply.get("error").and_then(|e| e.as_str()) == Some("auth_failed"))
}

#[cfg(test)]
#[path = "boot_tests.rs"]
mod tests;
