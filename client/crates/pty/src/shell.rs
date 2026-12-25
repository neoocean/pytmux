//! 기본 셸, `/c`·`-c` 꼴, 시작 디렉터리(정본 `serverpty._shell_argv_env`·`proc.shell_argv`·
//! `servertree._resolve_start_cwd`). OS 를 인자로 받는 함수는 어느 상자에서나 잰다.

use crate::env::Env;
use std::path::PathBuf;

/// 패널의 기본 셸. Windows `PYTMUX_SHELL` → `COMSPEC` → `cmd.exe`, POSIX `SHELL` → `/bin/sh`.
pub fn default_shell(env: &Env, windows: bool) -> String {
    if windows {
        env.get_str("PYTMUX_SHELL")
            .or_else(|| env.get_str("COMSPEC"))
            .unwrap_or_else(|| "cmd.exe".into())
    } else {
        env.get_str("SHELL").unwrap_or_else(|| "/bin/sh".into())
    }
}

/// 패널 argv. `cmd` 가 없거나 비면 대화형 셸이다.
///
/// `keep_shell` 은 명령이 끝난 자리에 셸을 남긴다. Windows 는 **`/k` 플래그**로 낸다 —
/// `<명령> & "<셸>"` 한 줄은 안쪽 따옴표가 `\"` 로 바뀌어 cmd.exe 가 못 읽는다(정본 실측).
pub fn pane_argv(shell: &str, cmd: Option<&str>, keep_shell: bool, windows: bool) -> Vec<String> {
    let Some(cmd) = cmd.filter(|c| !c.is_empty()) else {
        return vec![shell.into()];
    };
    if windows {
        let flag = if keep_shell { "/k" } else { "/c" };
        if is_cmd_exe(shell) {
            // pytmux-1077 — 정본 `_shell_argv_env` 와 같은 꼴 `[셸, "/s", 플래그, "\"<명령>\""]`.
            // `cmdline::join` 이 이 꼴만 날것으로 잇는다(`"<셸>" /s /k "<명령>"`). cmd.exe 가 아닌
            // 셸(pwsh 등)은 종전 그대로다.
            vec![shell.into(), "/s".into(), flag.into(), format!("\"{cmd}\"")]
        } else {
            vec![shell.into(), flag.into(), cmd.into()]
        }
    } else if keep_shell {
        let line = format!("{cmd}; exec {}", posix_quote(shell));
        vec![shell.into(), "-c".into(), line]
    } else {
        vec![shell.into(), "-c".into(), cmd.into()]
    }
}

/// 셸 경로의 파일 이름이 `cmd.exe` 인가(경로 구분은 `\\`·`/` 둘 다, 대소문자 무시).
pub fn is_cmd_exe(shell: &str) -> bool {
    shell.rsplit(['\\', '/']).next().is_some_and(|b| b.eq_ignore_ascii_case("cmd.exe"))
}

/// 사용자 명령 한 줄을 OS 기본 셸로 돌리는 argv(pipe-pane · run-shell). 패널 셸이 아니다.
///
/// ⛔ Windows 에서는 `argv[1..]` 을 **`raw_arg` 로** 넘겨야 한다 — cmd.exe 는 C 런타임의 따옴표
/// 규약을 모른다. 꼴은 `/s /c "<명령>"` 이다(정본 `proc.shell_argv` · pytmux-1072): `/s` 는 바깥
/// 따옴표 한 쌍만 떼고 나머지를 친 그대로 돌린다. `/s` 없는 `/c <명령>` 은 따옴표가 셋 이상이면
/// 맨 앞·맨 뒤 따옴표를 떼어 `"C:\…\python.exe" -u x` 같은 줄을 깨뜨렸다(alienware 실측).
pub fn command_argv(cmd: &str) -> Vec<String> {
    let shell = std::env::var("COMSPEC").unwrap_or_else(|_| "cmd.exe".into());
    command_argv_for(cmd, cfg!(windows), &shell)
}

/// [`command_argv`] 의 OS 를 인자로 받는 판(어느 상자에서나 잰다). `comspec` 은 Windows 에서만 쓴다.
pub fn command_argv_for(cmd: &str, windows: bool, comspec: &str) -> Vec<String> {
    if windows {
        vec![comspec.into(), "/s".into(), "/c".into(), format!("\"{cmd}\"")]
    } else {
        vec!["/bin/sh".into(), "-c".into(), cmd.into()]
    }
}

/// `shlex.quote`.
pub fn posix_quote(s: &str) -> String {
    let safe = |c: char| c.is_ascii_alphanumeric() || "_@%+=:,./-".contains(c);
    if !s.is_empty() && s.chars().all(safe) {
        s.into()
    } else {
        format!("'{}'", s.replace('\'', "'\"'\"'"))
    }
}

/// 새 패널의 시작 디렉터리(`default-path`). `None` 이면 서버의 cwd 에서 시작한다.
///
/// `current`(기본)·빈 값·`pane_current_path` = 활성 패널의 cwd, `home` = 홈, 그 밖은 경로.
pub fn start_dir(
    setting: Option<&str>,
    active_pane_cwd: impl FnOnce() -> Option<PathBuf>,
    home: Option<PathBuf>,
) -> Option<PathBuf> {
    let val = setting
        .filter(|v| !v.is_empty())
        .unwrap_or("current")
        .trim();
    match val.to_lowercase().as_str() {
        "" | "current" | "pane_current_path" => active_pane_cwd(),
        "home" => home,
        _ => Some(expand_user(val, home)),
    }
}

fn expand_user(path: &str, home: Option<PathBuf>) -> PathBuf {
    let (Some(rest), Some(home)) = (path.strip_prefix('~'), home) else {
        return path.into();
    };
    if rest.is_empty() {
        home
    } else if rest.starts_with('/') || (cfg!(windows) && rest.starts_with('\\')) {
        home.join(rest.trim_start_matches(['/', '\\']))
    } else {
        path.into() // `~남의이름` 은 풀지 않는다
    }
}

/// 셸로 볼 전경 이름(정본 `proc.SHELL_FG_NAMES`).
pub const SHELL_NAMES: [&str; 18] = [
    "zsh",
    "bash",
    "sh",
    "fish",
    "dash",
    "ksh",
    "tcsh",
    "csh",
    "ash",
    "pwsh",
    "nu",
    "nushell",
    "xonsh",
    "elvish",
    "oil",
    "osh",
    "powershell",
    "cmd",
];

/// 전경 명령 이름이 셸인가 = 프롬프트에 있나. 경로와 대소문자는 떼고 본다.
pub fn is_shell_name(name: &str) -> bool {
    let base = base_name(name).to_lowercase();
    SHELL_NAMES.contains(&base.as_str())
}

pub(crate) fn base_name(path: &str) -> &str {
    let cut = |c: char| c == '/' || (cfg!(windows) && (c == '\\' || c == ':'));
    path.rsplit(cut).next().unwrap_or(path)
}

#[cfg(test)]
mod command_tests {
    use super::*;

    #[test]
    fn a_windows_command_line_keeps_the_users_quotes_as_typed() {
        // pytmux-1072 — 정본 `proc.shell_argv` 와 같은 줄(`"<cmd.exe>" /s /c "<명령>"`)이 된다.
        let q = r#""C:\Program Files\x.exe" -u "a b""#;
        let argv = command_argv_for(q, true, r"C:\Windows\System32\cmd.exe");
        assert_eq!(argv, [r"C:\Windows\System32\cmd.exe", "/s", "/c", &format!("\"{q}\"")]);
        assert_eq!(command_argv_for("echo hi", false, "x"), ["/bin/sh", "-c", "echo hi"]);
    }

    /// pytmux-1077 — 패널 줄: `"<셸>" /s /k|/c "<명령>"` 날것(정본 `_shell_argv_env` + `proc.win_cmdline`).
    #[test]
    fn a_windows_pane_line_is_raw_slash_s_for_cmd() {
        let sh = r"C:\Windows\System32\cmd.exe";
        for cmd in ["echo hi", r#""C:\Program Files\x.exe" -u "a b""#, r#"echo "a b"> "C:\t\b.txt""#] {
            for (keep, flag) in [(true, "/k"), (false, "/c")] {
                let argv = pane_argv(sh, Some(cmd), keep, true);
                assert_eq!(crate::cmdline::join(&argv), format!("\"{sh}\" /s {flag} \"{cmd}\""));
            }
        }
        // cmd.exe 가 아닌 셸 · 명령 없음 · POSIX 는 종전 그대로.
        let pw = pane_argv(r"C:\W\pwsh.exe", Some(r#"echo "a""#), false, true);
        assert_eq!(pw, [r"C:\W\pwsh.exe", "/c", r#"echo "a""#]);
        assert_eq!(pane_argv(sh, None, false, true), [sh]);
        assert_eq!(pane_argv("/bin/zsh", Some("ls"), false, false), ["/bin/zsh", "-c", "ls"]);
    }

    /// 실 cmd.exe 로 — 따옴표로 시작하는 명령이 돈다(종전 `/c` 꼴은 못 띄웠다 · 실기 실측).
    #[cfg(windows)]
    #[test]
    fn cmd_runs_a_command_that_starts_with_a_quote() {
        use std::os::windows::process::CommandExt;
        let dir = std::env::temp_dir().join(format!("pt1072-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let out = dir.join("a b.txt");
        let line = format!(r#""%COMSPEC%" /c echo ok> "{}""#, out.display());
        let argv = command_argv(&line);
        let mut c = std::process::Command::new(&argv[0]);
        for a in &argv[1..] {
            c.raw_arg(a);
        }
        let st = c.status().unwrap();
        assert!(st.success(), "{line}");
        assert_eq!(std::fs::read_to_string(&out).unwrap().trim(), "ok");
    }

    /// pytmux-1077 — 실 cmd.exe 로: 패널 줄의 꼬리를 그대로 넘기면 안쪽 따옴표가 산다.
    #[cfg(windows)]
    #[test]
    fn cmd_runs_the_pane_line_with_inner_quotes() {
        use std::os::windows::process::CommandExt;
        let dir = std::env::temp_dir().join(format!("pt1077-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let out = dir.join("a b.txt");
        let sh = std::env::var("COMSPEC").unwrap_or_else(|_| "cmd.exe".into());
        let cmd = format!(r#"echo "a b"> "{}""#, out.display());
        let line = crate::cmdline::join(&pane_argv(&sh, Some(&cmd), false, true));
        let tail = line.strip_prefix(&format!("\"{sh}\"")).unwrap().to_string();
        let st = std::process::Command::new(&sh).raw_arg(tail.trim_start()).status().unwrap();
        assert!(st.success(), "{line}");
        assert_eq!(std::fs::read_to_string(&out).unwrap().trim(), "\"a b\"");
    }
}
