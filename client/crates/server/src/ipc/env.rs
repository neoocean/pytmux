//! 상태 디렉터리가 어디인가 — 정본 `ipc.pytmux_home`·`default_state_dir`·`default_endpoint`·
//! `default_endpoint_candidates`.
//!
//! `proto::endpoint::Rules` 를 그대로 쓰지 않는 까닭: 그쪽은 **클라가 서버를 찾는** 규칙이라 Unix
//! 의 XDG 자리에 `/pytmux` 를 붙인다(정본의 후보 탐색과 같다). 정본 **서버**가 실제로 여는 기본
//! 자리는 `$XDG_RUNTIME_DIR/default.sock` 로 `/pytmux` 가 없다(`ipc.py` `default_state_dir`).
//! 여기는 서버 쪽 값을 따른다.

use std::ffi::OsString;
use std::io;
use std::path::{Path, PathBuf};

/// 자리를 정하는 데 필요한 환경. 주입받아서 어느 OS 규칙이든 어느 상자에서나 잰다.
#[derive(Debug, Clone, Default)]
pub struct StateEnv {
    pub windows: bool,
    pub uid: u32,
    /// `abspath(expanduser($PYTMUX_HOME))`. 있으면 `LOCALAPPDATA`·`XDG_RUNTIME_DIR` 를 안 본다.
    pub pytmux_home: Option<PathBuf>,
    /// `PYTMUX_HOME` 이 서 있는데 절대 경로로 못 폈다. 이때 다른 자리로 넘어가면 격리하려던 서버가
    /// 사용자의 라이브 상태 디렉터리에 쓴다 — [`Self::state_dir`] 가 오류를 낸다.
    pub pytmux_home_unresolved: bool,
    pub localappdata: Option<PathBuf>,
    pub xdg_runtime_dir: Option<PathBuf>,
    pub xdg_state_home: Option<PathBuf>,
    pub home: Option<PathBuf>,
}

impl StateEnv {
    pub fn from_process_env() -> Self {
        let cwd = std::env::current_dir().ok();
        Self::from_lookup(cfg!(windows), current_uid(), cwd.as_deref(), |n| {
            std::env::var_os(n)
        })
    }

    /// 환경을 물어보는 함수로 짓는다. 빈 값은 없는 것과 같다(정본의 `if not h` · `or`).
    pub fn from_lookup(
        windows: bool,
        uid: u32,
        cwd: Option<&Path>,
        lookup: impl Fn(&str) -> Option<OsString>,
    ) -> Self {
        let var = |n: &str| lookup(n).filter(|v| !v.is_empty()).map(PathBuf::from);
        // 파이썬 3.8+ 의 Windows `expanduser` 는 `HOME` 을 안 보고 USERPROFILE → HOMEDRIVE+HOMEPATH 다.
        let home = if windows {
            var("USERPROFILE").or_else(|| {
                let path = lookup("HOMEPATH").filter(|v| !v.is_empty())?;
                let mut full = lookup("HOMEDRIVE").unwrap_or_default();
                full.push(path);
                Some(PathBuf::from(full))
            })
        } else {
            var("HOME")
        };
        let raw_home = var("PYTMUX_HOME");
        let pytmux_home = raw_home
            .clone()
            .and_then(|raw| base::config::normalize_home_in(raw, home.as_deref(), cwd));
        Self {
            windows,
            uid,
            pytmux_home_unresolved: raw_home.is_some() && pytmux_home.is_none(),
            pytmux_home,
            localappdata: var("LOCALAPPDATA"),
            xdg_runtime_dir: var("XDG_RUNTIME_DIR"),
            xdg_state_home: var("XDG_STATE_HOME"),
            home,
        }
    }

    /// 상태 디렉터리의 **자리**(만들지 않는다). 못 정하면 오류다 — cwd 상대 경로로 떨어지면 소켓과
    /// 토큰이 실행 자리마다 흩어진다(pytmux-877).
    pub fn state_dir(&self) -> Result<PathBuf, String> {
        if let Some(home) = &self.pytmux_home {
            return Ok(home.join("state"));
        }
        if self.pytmux_home_unresolved {
            return Err("PYTMUX_HOME 을 절대 경로로 펴지 못했다".to_owned());
        }
        if self.windows {
            return match self.localappdata.as_ref().or(self.home.as_ref()) {
                Some(base) => Ok(base.join("pytmux")),
                None => Err("pytmux 상태 디렉터리를 정할 수 없다 — LOCALAPPDATA 가 없고 홈\
                             (USERPROFILE)도 풀리지 않는다. PYTMUX_HOME 을 세우라."
                    .to_owned()),
            };
        }
        Ok(self
            .xdg_runtime_dir
            .clone()
            .unwrap_or_else(|| self.tmp_dir()))
    }

    fn tmp_dir(&self) -> PathBuf {
        PathBuf::from(format!("/tmp/pytmux-{}", self.uid))
    }

    /// 상태 디렉터리를 만들고 소유자 전용으로 좁힌다. 이 상자의 OS 규칙으로만 뜻이 있다.
    ///
    /// Unix: 심볼릭 링크이거나 남의 것이면 거부한다(F3) — `/tmp` 아래를 남이 먼저 만들어 두면 키
    /// 입력이 그쪽으로 간다. Windows: DACL 이 이미 전용이면 안 건드린다([`super::acl`]).
    pub fn prepare_state_dir(&self) -> io::Result<PathBuf> {
        let dir = self
            .state_dir()
            .map_err(|e| io::Error::new(io::ErrorKind::NotFound, e))?;
        std::fs::create_dir_all(&dir)?;
        validate_state_dir(&dir)?;
        let home = self.pytmux_home.as_deref();
        for d in home.into_iter().chain([dir.as_path()]) {
            narrow(d);
        }
        Ok(dir)
    }

    /// OS 기본 엔드포인트(정본 `default_endpoint`). 디렉터리는 만들지 않는다.
    pub fn default_endpoint(&self) -> Result<String, String> {
        if self.windows {
            return Ok("tcp:127.0.0.1:0".to_owned());
        }
        Ok(self
            .state_dir()?
            .join("default.sock")
            .to_string_lossy()
            .into_owned())
    }

    /// Unix 기본 자리의 후보 소켓들(정본 `default_endpoint_candidates` — XDG 는 `/pytmux` 를 붙인다).
    pub(crate) fn candidate_sockets(&self) -> Vec<PathBuf> {
        if let Some(home) = &self.pytmux_home {
            return vec![home.join("state").join("default.sock")];
        }
        let mut out: Vec<PathBuf> = Vec::new();
        if let Some(xdg) = &self.xdg_runtime_dir {
            out.push(xdg.join("pytmux").join("default.sock"));
        }
        let tmp = self.tmp_dir().join("default.sock");
        if !out.contains(&tmp) {
            out.push(tmp);
        }
        out
    }

    /// 재부팅이 비우는 디렉터리들(정본 `durable_state_base` 의 `volatile`). `XDG_RUNTIME_DIR` 가
    /// 없으면 빈 경로가 들어간다 — 정본이 그렇다.
    pub(crate) fn volatile_dirs(&self) -> Vec<PathBuf> {
        let mut out: Vec<PathBuf> = self
            .candidate_sockets()
            .iter()
            .filter_map(|p| p.parent().map(Path::to_path_buf))
            .collect();
        out.push(self.xdg_runtime_dir.clone().unwrap_or_default());
        out
    }

    pub(crate) fn durable_dir(&self) -> Option<PathBuf> {
        self.xdg_state_home
            .clone()
            .or_else(|| self.home.as_ref().map(|h| h.join(".local").join("state")))
            .map(|root| root.join("pytmux"))
    }
}

#[cfg(unix)]
pub fn current_uid() -> u32 {
    // SAFETY: getuid 는 실패하지 않고 상태를 바꾸지 않는다.
    unsafe { libc::getuid() }
}

#[cfg(not(unix))]
pub fn current_uid() -> u32 {
    0
}

/// 심볼릭 링크가 아니고 내 소유인가(정본 `_validate_state_dir`).
#[cfg(unix)]
pub(crate) fn validate_state_dir(dir: &Path) -> io::Result<()> {
    use std::os::unix::fs::MetadataExt;
    let meta = std::fs::symlink_metadata(dir)?;
    let deny = |what: &str| {
        Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            format!("{what}(보안상 거부): {}", dir.display()),
        ))
    };
    if meta.file_type().is_symlink() {
        return deny("상태 디렉터리가 심볼릭 링크임");
    }
    if meta.uid() != current_uid() {
        return deny("상태 디렉터리 소유자가 현재 사용자가 아님");
    }
    Ok(())
}

#[cfg(not(unix))]
pub(crate) fn validate_state_dir(_dir: &Path) -> io::Result<()> {
    Ok(())
}

#[cfg(unix)]
fn narrow(dir: &Path) {
    use std::os::unix::fs::PermissionsExt;
    let _ = std::fs::set_permissions(dir, std::fs::Permissions::from_mode(0o700));
}

#[cfg(not(unix))]
fn narrow(dir: &Path) {
    // 실패는 삼킨다 — 기동이 상태 디렉터리를 따로 검증하고 그때 사유를 남긴다.
    let _ = super::acl::ensure_private_dir(dir);
}
