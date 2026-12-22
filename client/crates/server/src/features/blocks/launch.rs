//! 패널 셸에 셸 통합을 자동으로 싣는다. 정본 `pytmuxlib/blocks/launch.py`.
//!
//! 사용자의 rc 를 고치지 않고 셸이 읽는 길목만 우리 shim 으로 돌린다. 통합 스크립트 파일은
//! 옮기지 않았다 — 두 서버가 정본 자리(`pytmuxlib/blocks/`)의 같은 파일을 쓴다([`Assets`]).

use std::path::{Path, PathBuf};

use crate::features::ncd::{pypath, pytext};

/// 끄는 환경 변수. `0`·`off`·`false`·`no` 면 옵션과 무관하게 안 싣는다.
pub const ENV_OFF: &str = "PYTMUX_SHELL_INTEGRATION";
/// `pytmuxlib` 디렉터리를 손으로 가리키는 환경 변수(이 이진이 저장소 밖에 있을 때).
pub const ENV_LIB_DIR: &str = "PYTMUX_LIB_DIR";

/// 이름은 bash 인데 WSL 로 가는 자리(소문자 경로 조각).
const WSL_BASH_DIRS: [&str; 3] = ["\\windows\\system32", "\\windows\\sysnative", "\\windowsapps"];

/// 통합 스크립트들의 경로.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Assets {
    pub script: String,
    pub ps1: String,
    pub zsh_dir: String,
    pub bash_rcfile: String,
    pub fish: String,
}

impl Assets {
    /// `blocks` 디렉터리(정본 `pytmuxlib/blocks`)에서 짓는다.
    pub fn in_dir(blocks_dir: &str, nt: bool) -> Self {
        let j = |a: &str, b: &str| pypath::join(a, b, nt);
        let shims = j(blocks_dir, "shellinteg");
        Self {
            script: j(blocks_dir, "shell-integration.sh"),
            ps1: j(blocks_dir, "shell-integration.ps1"),
            zsh_dir: j(&shims, "zsh"),
            bash_rcfile: j(&j(&shims, "bash"), "rcfile.sh"),
            fish: j(blocks_dir, "shell-integration.fish"),
        }
    }

    /// 정본 자리를 찾는다: [`ENV_LIB_DIR`] → 실행 파일의 조상마다 `pytmuxlib/blocks`.
    ///
    /// 못 찾으면 `None` 이고 그때 셸은 통합 없이 뜬다(블록이 안 생길 뿐이다).
    pub fn locate(lib_dir: Option<&str>, exe: &Path) -> Option<Self> {
        let given = lib_dir.filter(|d| !d.is_empty()).map(|d| PathBuf::from(d).join("blocks"));
        let near = exe.ancestors().skip(1).map(|a| a.join("pytmuxlib").join("blocks"));
        given
            .into_iter()
            .chain(near)
            .find(|d| d.join("shell-integration.sh").is_file())
            .map(|d| Self::in_dir(&d.to_string_lossy(), pypath::HOST_NT))
    }
}

/// 셸 기동을 어떻게 바꾸나. 바꿀 것이 없으면 `argv` 는 받은 그대로이고 나머지는 비었다.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Launch {
    pub argv: Vec<String>,
    pub set_env: Vec<(String, String)>,
    pub unset_env: Vec<String>,
}

/// 환경 변수가 셸 통합을 껐나.
pub fn env_disables(value: Option<&str>) -> bool {
    let v = pytext::strip(value.unwrap_or("")).to_lowercase();
    matches!(v.as_str(), "0" | "off" | "false" | "no")
}

fn shell_name(argv0: &str, nt: bool) -> String {
    let name = pypath::basename(argv0, nt).trim_start_matches('-').to_lowercase();
    match name.strip_suffix(".exe") {
        Some(stem) if nt => stem.to_owned(),
        _ => name,
    }
}

/// PowerShell `-Command` 한 줄. 파일이 아니라 스크립트 블록이라 실행 정책에 안 걸린다.
pub fn ps_command(script: &str) -> String {
    format!(". ([ScriptBlock]::Create([IO.File]::ReadAllText('{}')))", script.replace('\'', "''"))
}

/// fish `--init-command` 한 줄. 작은따옴표 안의 escape 는 백슬래시와 작은따옴표 둘뿐이다.
pub fn fish_command(script: &str) -> String {
    format!("source '{}'", script.replace('\\', "\\\\").replace('\'', "\\'"))
}

fn forward(path: &str) -> String {
    path.replace('\\', "/")
}

/// 맨 `bash` 는 CreateProcess 가 System32(WSL)를 먼저 고르므로 건드리지 않는다.
fn windows_bash_ok(argv0: &str) -> bool {
    let low = pypath::normcase(argv0, true);
    !pypath::dirname(argv0, true).is_empty() && !WSL_BASH_DIRS.iter().any(|d| low.contains(d))
}

/// 대화형 셸 하나(`argv` 길이 1)의 기동을 통합이 실린 모양으로.
///
/// `enabled` = 서버 옵션과 [`env_disables`] 를 합친 값. `zdotdir` = 패널 환경의 `ZDOTDIR`.
/// `is_file` 은 스크립트가 실제로 있는지 묻는다(시험이 갈아 끼운다).
pub fn shell_launch(
    argv: &[String],
    zdotdir: Option<&str>,
    enabled: bool,
    assets: &Assets,
    nt: bool,
    is_file: &dyn Fn(&str) -> bool,
) -> Launch {
    let mut out = Launch { argv: argv.to_vec(), ..Launch::default() };
    let [shell] = argv else { return out };
    if !enabled {
        return out;
    }
    let name = shell_name(shell, nt);
    let sh_env = "PYTMUX_SHELL_INTEGRATION_SH".to_owned();
    let bash_ready = is_file(&assets.bash_rcfile) && is_file(&assets.script);
    match name.as_str() {
        "powershell" | "pwsh" if nt && is_file(&assets.ps1) => {
            out.argv.extend(["-NoExit".into(), "-Command".into(), ps_command(&assets.ps1)]);
        }
        "bash" if nt && windows_bash_ok(shell) && bash_ready => {
            out.set_env.push((sh_env, forward(&assets.script)));
            out.argv.extend(["--rcfile".into(), forward(&assets.bash_rcfile)]);
        }
        "zsh"
            if !nt
                && is_file(&pypath::join(&assets.zsh_dir, ".zshenv", nt))
                && is_file(&assets.script) =>
        {
            match zdotdir {
                Some(z) => out.set_env.push(("PYTMUX_ORIG_ZDOTDIR".into(), z.to_owned())),
                None => out.unset_env.push("PYTMUX_ORIG_ZDOTDIR".into()),
            }
            out.set_env.push((sh_env, assets.script.clone()));
            out.set_env.push(("ZDOTDIR".into(), assets.zsh_dir.clone()));
        }
        "bash" if !nt && bash_ready => {
            out.set_env.push((sh_env, assets.script.clone()));
            out.argv.extend(["--rcfile".into(), assets.bash_rcfile.clone()]);
        }
        "fish" if !nt && is_file(&assets.fish) => {
            out.argv.extend(["--init-command".into(), fish_command(&assets.fish)]);
        }
        _ => {}
    }
    out
}
