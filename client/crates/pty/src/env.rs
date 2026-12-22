//! 패널 셸에 줄 환경(정본 `serverpty._panel_env`·`merge_path`·`registry_path`).

use std::ffi::{OsStr, OsString};

/// 순서를 지키는 환경 표. Windows 에서는 이름의 대소문자를 가리지 않는다(OS 와 같다).
///
/// 의도한 차이: 정본의 `os.environ` 은 Windows 에서 이름을 전부 대문자로 바꾸지만 여기서는
/// 물려받은 표기(`Path`)를 지킨다. 찾는 결과는 같다.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Env {
    vars: Vec<(OsString, OsString)>,
}

fn same_name(a: &OsStr, b: &OsStr) -> bool {
    if cfg!(windows) {
        a.eq_ignore_ascii_case(b)
    } else {
        a == b
    }
}

impl Env {
    pub fn new() -> Self {
        Self::default()
    }

    /// 지금 프로세스의 환경.
    pub fn current() -> Self {
        // Windows 의 숨은 `=C:` 항목은 정본도 안 싣는다.
        std::env::vars_os()
            .filter(|(k, _)| !k.as_encoded_bytes().starts_with(b"="))
            .collect()
    }

    pub fn get(&self, name: &str) -> Option<&OsStr> {
        self.vars
            .iter()
            .find(|(k, _)| same_name(k, OsStr::new(name)))
            .map(|(_, v)| v.as_os_str())
    }

    /// 비어 있지 않은 값만.
    pub fn get_str(&self, name: &str) -> Option<String> {
        self.get(name)
            .map(|v| v.to_string_lossy().into_owned())
            .filter(|v| !v.is_empty())
    }

    pub fn set(&mut self, name: impl Into<OsString>, value: impl Into<OsString>) {
        let (name, value) = (name.into(), value.into());
        match self.vars.iter_mut().find(|(k, _)| same_name(k, &name)) {
            Some(slot) => slot.1 = value,
            None => self.vars.push((name, value)),
        }
    }

    pub fn remove(&mut self, name: &str) {
        self.vars.retain(|(k, _)| !same_name(k, OsStr::new(name)));
    }

    pub fn iter(&self) -> impl Iterator<Item = (&OsStr, &OsStr)> {
        self.vars
            .iter()
            .map(|(k, v)| (k.as_os_str(), v.as_os_str()))
    }
}

impl<K: Into<OsString>, V: Into<OsString>> FromIterator<(K, V)> for Env {
    fn from_iter<I: IntoIterator<Item = (K, V)>>(iter: I) -> Self {
        let mut env = Env::new();
        for (k, v) in iter {
            env.set(k, v);
        }
        env
    }
}

/// `cur` 뒤에 `extra` 의 항목 가운데 없는 것만 순서대로 붙인다(대소문자·끝 구분자 무시).
/// 서버가 사용자 PATH 없는 환경에서 떴어도 새 패널이 `claude` 를 찾게 한다(pytmux-964).
pub fn merge_path(cur: &str, extra: &str) -> String {
    let key = |p: &str| p.trim_end_matches(['\\', '/']).to_lowercase();
    let mut have: Vec<&str> = cur.split(';').filter(|p| !p.is_empty()).collect();
    let mut seen: Vec<String> = have.iter().map(|p| key(p)).collect();
    for p in extra.split(';').filter(|p| !p.is_empty()) {
        let k = key(p);
        if !seen.contains(&k) {
            seen.push(k);
            have.push(p);
        }
    }
    have.join(";")
}

/// 레지스트리의 현재 머신+사용자 PATH(확장함). 못 읽거나 Windows 가 아니면 빈 문자열.
pub fn registry_path() -> String {
    #[cfg(windows)]
    {
        crate::win::registry_path()
    }
    #[cfg(not(windows))]
    {
        String::new()
    }
}

/// 이슈 도우미가 «어느 기계의 어느 패널» 을 아는 값. 둘 다 있을 때만 싣는다.
#[derive(Clone, Copy, Debug)]
pub struct PaneIdentity<'a> {
    /// `PYTMUX_DEVICE_ID`
    pub device_id: &'a str,
    /// `PYTMUX_PANE_REF` — spawn 마다 새 무작위 16hex.
    pub pane_ref: &'a str,
    /// `PYTMUX_HOME` 절대경로(세워져 있을 때).
    pub home: Option<&'a OsStr>,
}

/// 패널 환경을 만든다. 순서는 정본과 같다:
/// 표준 표식 → 레지스트리 PATH → `contribute`(ssh 래퍼와 기능들이 더하는 것) → 패널 신원.
///
/// 신원 두 변수는 물려받은 값이 있으면 **먼저 지운다** — 패널 안에서 띄운 서버가 남의 패널
/// 신원을 자식에게 넘기지 않게.
pub fn panel_env(
    mut env: Env,
    endpoint: &str,
    registry_path: &str,
    contribute: impl FnOnce(&mut Env),
    identity: Option<PaneIdentity<'_>>,
) -> Env {
    env.set("TERM", "xterm-256color");
    env.set("COLORTERM", "truecolor");
    env.set("PYTMUX", endpoint);
    env.remove("LINES");
    env.remove("COLUMNS");
    if !registry_path.is_empty() {
        let cur = env.get("PATH").map(|v| v.to_string_lossy().into_owned());
        env.set("PATH", merge_path(&cur.unwrap_or_default(), registry_path));
    }
    contribute(&mut env);
    env.remove("PYTMUX_DEVICE_ID");
    env.remove("PYTMUX_PANE_REF");
    if let Some(id) = identity {
        env.set("PYTMUX_DEVICE_ID", id.device_id);
        env.set("PYTMUX_PANE_REF", id.pane_ref);
        if let Some(home) = id.home {
            env.set("PYTMUX_HOME", home);
        }
    }
    env
}
