//! 패널 셸에 심는 중첩 표식과 ssh 래퍼 — 정본 `sshwrap.py`.
//!
//! 표식은 ssh 가 원격 셸로 넘겨 원격 pytmux 가 중첩을 알아챈다. 래퍼는 표식을 `SendEnv` 로 끼우고
//! 목적지를 이 서버에 알린다. Windows 에는 래퍼가 없다. `.cmd` 가 인자를 다시 해석해 로컬에서 명령이
//! 돌았기 때문이다(pytmux-34 #8).

use std::ffi::{OsStr, OsString};
use std::io::Write;
use std::path::{Path, PathBuf};

use super::nest::SshDest;

/// 원격으로 넘어가는 표식.
pub const MARKER_ENV: &str = "LC_PYTMUX";
/// 이 기계 안에서만 쓰는 토큰. 원격으로 보내지 않는다.
pub const TOKEN_ENV: &str = "PYTMUX_SSHWRAP_TOK";

const TOKEN_FILE: &str = "sshwrap.tok";
const WRAPPED: [&str; 2] = ["ssh", "autossh"];

/// 값을 갖는 ssh 의 한 글자 옵션.
const VALUE_OPTS: &str = "BbcDEeFIiJLlmOopQRSWw";

/// 래퍼 본문. 정본 `_WRAPPER_SH` 와 바이트까지 같아야 두 서버가 서로의 파일을 다시 쓰지 않는다.
///
/// 정본의 본문에는 제어 문자가 글자 그대로 들어 있다. 여기서는 따로 떼어 적는다. 소스의 CRLF 는
/// 컴파일러가 LF 로 접는다.
pub const WRAPPER_SH: &str = concat!(
    r#"#!/bin/sh
# pytmux ssh 래퍼: 원격 pytmux 중첩 거부용 표식(LC_PYTMUX)을 SendEnv 로 전파.
cmd=$(basename "$0")
d=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
# 우리 래퍼 디렉터리를 PATH 에서 빼 진짜 바이너리를 찾는다(무한 재귀 방지).
PATH=$(printf '%s' "$PATH" | awk -v RS=: -v d="$d"   '$0!=d{printf "%s%s",(n++?":":""),$0}')
export PATH
real=$(command -v "$cmd" 2>/dev/null)
if [ -z "$real" ]; then
  echo "pytmux: $cmd 을(를) PATH 에서 찾지 못했습니다" >&2
  exit 127
fi
# 패널 ssh 목적지 in-band 기록(NESTED_ATTACH §4 NEST_DEST): provenance 토큰(머리줄,
# 서버가 패널 env 로 심은 PYTMUX_SSHWRAP_TOK)에 이어 argv 전체를 줄단위 b64 로 실어 DCS 로
# 바깥 서버에 알린다(목적지 파싱은 서버 파이썬 parse_dest — 래퍼는 ssh 옵션 문법을
# 모른다). argv 의 첫 칸은 프로그램 이름($cmd)이다 — 받는 쪽은 첫 칸을 건너뛰고
# 읽으므로, 빼고 보내면 인자가 한 칸씩 밀려 목적지가 틀린다(pytmux-1045).
# 토큰은 서버가 자기 것과 일치할 때만 기록을 받아들이므로(NEW-1) `cat`·
# 스크롤백 등 패널 env 를 못 읽는 위조 출력은 무시된다. stdout 파이프/리다이렉트를
# 오염하지 않게 /dev/tty 로만 쓴다 — 실패/부재 시 조용히 생략(기록이 없으면 중첩 자동
# 승격만 비활성, 거부 폴백은 그대로). 줄단위라 개행 포함 인자는 못 싣는다(병적 — 무시).
if [ -w /dev/tty ]; then
  _b64=$(printf '%s
' "$PYTMUX_SSHWRAP_TOK" "$cmd" "$@" | base64 2>/dev/null | tr -d '"#,
    "\r",
    r#"
')
  if [ -n "$_b64" ]; then
    printf '"#,
    "\x1b",
    r#"P>|pytmux-ssh;%s"#,
    "\x1b",
    r#"\' "$_b64" > /dev/tty 2>/dev/null || :
  fi
fi
exec "$real" -o SendEnv=LC_PYTMUX "$@"
"#
);

/// 상태 디렉터리에 래퍼들을 깔고 그 디렉터리를 돌려준다. 못 깔거나 Windows 면 `None`.
pub fn ensure_wrapper_dir(state_dir: &Path) -> Option<PathBuf> {
    let dir = state_dir.join("sshwrap");
    if cfg!(windows) {
        // 떠 있는 패널의 PATH 가 아직 이 디렉터리를 앞에 두고 있어, 옛 래퍼를 남기면 계속 불린다.
        for name in WRAPPED {
            let _ = std::fs::remove_file(dir.join(format!("{name}.cmd")));
        }
        return None;
    }
    std::fs::create_dir_all(&dir).ok()?;
    for name in WRAPPED {
        let path = dir.join(name);
        let body = WRAPPER_SH.as_bytes();
        if std::fs::read(&path).is_ok_and(|have| have == body) {
            continue;
        }
        std::fs::write(&path, body).ok()?;
        make_executable(&path).ok()?;
    }
    Some(dir)
}

#[cfg(unix)]
fn make_executable(path: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o755))
}

#[cfg(not(unix))]
fn make_executable(_: &Path) -> std::io::Result<()> {
    Ok(())
}

/// 래퍼의 토큰. 없으면 만든다. 파일로 남겨 서버가 다시 떠도 떠 있는 패널의 값이 맞는다. 못 읽고 못
/// 만들면 빈 문자열이고, 그때는 자동 승격만 꺼진다.
pub fn load_or_create_token(state_dir: &Path) -> String {
    let path = state_dir.join(TOKEN_FILE);
    let read = || {
        std::fs::read_to_string(&path)
            .map(|t| t.trim().to_owned())
            .unwrap_or_default()
    };
    let have = read();
    if !have.is_empty() {
        return have;
    }
    let Some(token) = random_token() else {
        return String::new();
    };
    let _ = std::fs::create_dir_all(state_dir);
    let mut open = std::fs::OpenOptions::new();
    open.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        open.mode(0o600);
    }
    match open.open(&path) {
        Ok(mut f) => match f.write_all(token.as_bytes()) {
            Ok(()) => token,
            Err(_) => String::new(),
        },
        // 다른 서버가 먼저 만들었다. 그 값을 쓴다.
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => read(),
        Err(_) => String::new(),
    }
}

fn random_token() -> Option<String> {
    let mut raw = [0u8; 16];
    getrandom::getrandom(&mut raw).ok()?;
    Some(raw.iter().map(|b| format!("{b:02x}")).collect())
}

/// 패널 셸에 더할 환경 변수. `path` 는 그 셸이 받을 `PATH` 다.
pub fn panel_env(state_dir: &Path, path: Option<&OsStr>) -> Vec<(&'static str, OsString)> {
    let mut out = vec![(MARKER_ENV, OsString::from("1"))];
    let token = load_or_create_token(state_dir);
    if !token.is_empty() {
        out.push((TOKEN_ENV, token.into()));
    }
    if let Some(dir) = ensure_wrapper_dir(state_dir) {
        let mut value = dir.into_os_string();
        if let Some(old) = path.filter(|p| !p.is_empty()) {
            value.push(if cfg!(windows) { ";" } else { ":" });
            value.push(old);
        }
        out.push(("PATH", value));
    }
    out
}

/// 래퍼 기록(토큰 줄 뒤)의 줄들을 [`parse_dest_jump`] 가 읽는 argv 로 만든다 — 정본 `report_argv`.
///
/// 래퍼는 자기 이름(`ssh`·`autossh`)을 첫 줄로 싣는다. 옛 래퍼는 인자만 실었고, 그것을 그대로 읽으면
/// 첫 인자가 프로그램 이름으로 건너뛰어져 목적지가 틀린다(pytmux-1045). 래퍼 파일은 패널을 새로 띄울
/// 때만 다시 쓰이므로 떠 있는 패널은 옛 파일을 계속 부른다. 그래서 첫 줄이 래퍼 이름이 아니면 `ssh` 를
/// 앞에 세운다. 옛 래퍼에서 첫 인자가 글자 그대로 `ssh`·`autossh` 인 것은 못 가른다(종전과 같은 결과다).
pub fn report_argv<'a>(lines: impl Iterator<Item = &'a str>) -> Vec<&'a str> {
    let mut argv: Vec<&str> = lines.filter(|l| !l.is_empty()).collect();
    if !argv.first().is_some_and(|a| WRAPPED.contains(a)) {
        argv.insert(0, WRAPPED[0]);
    }
    argv
}

/// ssh 명령줄에서 목적지와 `-J` 값을 뽑는다. 목적지는 첫 비옵션 인자이고, 사용자가 친 글 그대로다.
/// 없으면 `dest` 가 빈 문자열이다.
///
/// `-J` 는 떨어뜨리지 않는다. 떨어뜨리면 우리 ssh 가 중간 상자를 건너뛰고 바로 붙으려다 실패한다.
/// `-oProxyJump=` 꼴은 읽지 않는다(정본과 같다).
pub fn parse_dest_jump(argv: &[impl AsRef<str>]) -> SshDest {
    let mut found = SshDest::default();
    let Some(program) = argv.first() else {
        return found;
    };
    let is_sep = |c: char| c == '/' || (cfg!(windows) && c == '\\');
    let program = program.as_ref().rsplit(is_sep).next().unwrap_or("");
    let autossh = program.starts_with("autossh");
    let takes_value = |c: char| VALUE_OPTS.contains(c) || (autossh && c == 'M');

    let mut args = argv[1..].iter().map(AsRef::as_ref);
    while let Some(arg) = args.next() {
        if arg == "--" {
            found.dest = args.next().unwrap_or("").to_owned();
            return found;
        }
        let Some(flags) = arg.strip_prefix('-').filter(|f| !f.is_empty()) else {
            found.dest = arg.to_owned();
            return found;
        };
        // 묶음(`-4J`) 안의 값 옵션: 뒤에 글자가 남았으면 그것이 값이고, 마지막이면 다음 인자가 값이다.
        let Some((i, opt)) = flags.char_indices().find(|(_, c)| takes_value(*c)) else {
            continue;
        };
        let glued = &flags[i + opt.len_utf8()..];
        let value = if glued.is_empty() {
            args.next()
        } else {
            Some(glued)
        };
        if opt == 'J'
            && let Some(v) = value
        {
            found.jump = Some(v.to_owned()).filter(|v| !v.is_empty());
        }
    }
    found
}
