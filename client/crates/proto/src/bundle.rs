//! 내장 서버 런타임 — pytmux 가 없는 상자에서도 GUI 가 서버를 띄운다(pytmux-739).
//!
//! # 무엇인가
//!
//! 서버는 파이썬(정본 `pytmuxlib`)이다. 그래서 종전 GUI 는 그 상자에 pytmux 설치본·트리·
//! 파이썬 중 하나가 있어야만 섰다 — 없으면 [`crate::boot::Missing`] 으로 끝났다. 릴리스
//! 빌드는 이제 **파이썬 런타임 + `pytmux.py`·`pytmuxlib` + 서버 의존(wcwidth · Windows 는
//! pywinpty)** 을 한 덩어리로 묶어 이진에 싣는다(`client/scripts/build_runtime.py` 가 굽고
//! `gui/build.rs` 가 `include_bytes!` 할 자리에 놓는다). 덩어리가 실린 이진은 다른 런처가
//! 없을 때 그것을 **한 번** 사용자 데이터 자리에 풀고, 그 파이썬으로 정본 `start-server`
//! 를 부른다 — 기동 레시피는 여전히 정본 한 벌이다([`crate::boot`] 머리말).
//!
//! # 덩어리의 모양
//!
//! ```text
//! PYTMUXRT1\n
//! <id>\n            풀 자리의 이름 — 내용의 해시(같은 내용이면 같은 자리를 다시 쓴다)
//! <python>\n        풀린 뿌리 기준 인터프리터 상대경로 (예: python/python.exe)
//! <script>\n        풀린 뿌리 기준 진입점 상대경로   (예: pytmux/pytmux.py)
//! <raw deflate>     항목의 연속: kind u8 · mode u32 · path_len u16 · path · len u64 · data
//! ```
//!
//! zip·tar 크레이트를 들이지 않은 이유: 고지·라이선스 게이트에 새 크레이트가 늘고, 우리가
//! 쓰는 것은 «우리가 구운 것을 우리가 푸는» 한 길뿐이다. 압축은 이미 이진에 들어 있는
//! `flate2` 다(`png` 가 쓴다).
//!
//! # 풀기는 원자적이다
//!
//! 임시 자리에 다 풀고 `.complete` 를 쓴 **뒤에** 최종 이름으로 옮긴다. GUI 두 개가 동시에
//! 떠도, 풀다가 죽어도, 남는 것은 반쯤 풀린 최종 자리가 아니라 버려진 임시 자리다.

use std::io::Read;
use std::path::{Component, Path, PathBuf};
use std::sync::OnceLock;

use crate::boot::Launcher;

const MAGIC: &[u8] = b"PYTMUXRT1\n";
/// 다 풀렸다는 표식. 이것이 없는 자리는 쓰지 않는다.
const COMPLETE: &str = ".complete";

const KIND_FILE: u8 = 0;
const KIND_DIR: u8 = 1;
const KIND_SYMLINK: u8 = 2;

static PAYLOAD: OnceLock<&'static [u8]> = OnceLock::new();

/// 이진에 실린 덩어리를 알린다. 빈 조각이면(개발 빌드 — 덩어리 없이 구웠다) 아무 일도 없다.
pub fn register(bytes: &'static [u8]) {
    if !bytes.is_empty() {
        let _ = PAYLOAD.set(bytes);
    }
}

/// 이 이진에 내장 런타임이 실렸나.
pub fn available() -> bool {
    PAYLOAD.get().is_some()
}

/// 덩어리의 머리.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Header<'a> {
    pub id: &'a str,
    pub python: &'a str,
    pub script: &'a str,
    pub body: &'a [u8],
}

/// 머리를 읽는다.
pub fn parse_header(bytes: &[u8]) -> Result<Header<'_>, String> {
    let rest = bytes
        .strip_prefix(MAGIC)
        .ok_or_else(|| "내장 런타임의 머리가 맞지 않습니다".to_owned())?;
    let mut lines = [""; 3];
    let mut at = 0;
    for slot in &mut lines {
        let end = rest[at..]
            .iter()
            .position(|&b| b == b'\n')
            .ok_or_else(|| "내장 런타임의 머리가 잘렸습니다".to_owned())?;
        *slot = std::str::from_utf8(&rest[at..at + end])
            .map_err(|_| "내장 런타임의 머리가 UTF-8 이 아닙니다".to_owned())?;
        at += end + 1;
    }
    let [id, python, script] = lines;
    // id 는 디렉터리 이름이 된다 — 경로를 만들 수 있는 글자는 받지 않는다.
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_') {
        return Err(format!("내장 런타임 id 가 이상합니다: {id:?}"));
    }
    safe_rel(python)?;
    safe_rel(script)?;
    Ok(Header {
        id,
        python,
        script,
        body: &rest[at..],
    })
}

/// 덩어리 안의 상대경로가 **풀 자리 밖으로 못 나가는지**.
fn safe_rel(path: &str) -> Result<PathBuf, String> {
    let bad = || format!("내장 런타임에 이상한 경로가 있습니다: {path:?}");
    if path.is_empty() || path.contains('\\') || path.contains('\0') {
        return Err(bad());
    }
    let rel = PathBuf::from(path);
    if rel
        .components()
        .any(|c| !matches!(c, Component::Normal(_)))
    {
        return Err(bad());
    }
    Ok(rel)
}

/// 풀 자리의 뿌리.
///
/// `$PYTMUX_RUNTIME_DIR` > `$PYTMUX_HOME/runtime`(격리 시험이 라이브 자리를 안 건드린다) >
/// OS 의 사용자 데이터 자리. ⛔ `/tmp` 는 쓰지 않는다 — macOS `tmp_cleaner` 가 며칠 지난
/// 파일을 지운다(pytmux-543: 서버 토큰이 그렇게 사라졌다). 풀린 인터프리터가 반쯤 지워지면
/// 떠 있는 서버의 `restart-server` 가 죽는다.
pub fn root_dir_in(
    windows: bool,
    macos: bool,
    lookup: impl Fn(&str) -> Option<std::ffi::OsString>,
) -> Option<PathBuf> {
    let var = |name: &str| lookup(name).filter(|v| !v.is_empty()).map(PathBuf::from);
    if let Some(dir) = var("PYTMUX_RUNTIME_DIR") {
        return Some(dir);
    }
    if let Some(home) = var("PYTMUX_HOME") {
        return Some(home.join("runtime"));
    }
    let home = var("HOME").or_else(|| var("USERPROFILE"));
    if windows {
        return var("LOCALAPPDATA")
            .or(home)
            .map(|b| b.join("pytmux").join("runtime"));
    }
    if macos {
        return home.map(|h| {
            h.join("Library")
                .join("Application Support")
                .join("pytmux")
                .join("runtime")
        });
    }
    var("XDG_DATA_HOME")
        .or_else(|| home.map(|h| h.join(".local").join("share")))
        .map(|b| b.join("pytmux").join("runtime"))
}

/// 지금 이 프로세스의 환경에서 [`root_dir_in`].
pub fn root_dir() -> Option<PathBuf> {
    root_dir_in(cfg!(windows), cfg!(target_os = "macos"), |n| {
        std::env::var_os(n)
    })
}

/// 풀린 런타임의 두 자리.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Unpacked {
    /// 풀린 뿌리(`<root>/<id>`).
    pub dir: PathBuf,
    pub python: PathBuf,
    pub script: PathBuf,
}

/// 덩어리를 `root/<id>` 에 풀어 둔다(이미 다 풀려 있으면 그대로 쓴다).
pub fn ensure(payload: &[u8], root: &Path) -> Result<Unpacked, String> {
    let header = parse_header(payload)?;
    let dir = root.join(header.id);
    let done = |dir: &Path| Unpacked {
        dir: dir.to_path_buf(),
        python: dir.join(header.python),
        script: dir.join(header.script),
    };
    if dir.join(COMPLETE).is_file() {
        return Ok(done(&dir));
    }
    std::fs::create_dir_all(root)
        .map_err(|e| format!("내장 런타임 자리를 못 만들었습니다 ({}): {e}", root.display()))?;
    let nonce = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp = root.join(format!(".{}.tmp-{}-{nonce}", header.id, std::process::id()));
    let result = unpack(header.body, &tmp)
        .and_then(|()| {
            std::fs::write(tmp.join(COMPLETE), header.id)
                .map_err(|e| format!("내장 런타임 표식을 못 썼습니다: {e}"))
        })
        .and_then(|()| publish(&tmp, &dir));
    if result.is_err() {
        let _ = std::fs::remove_dir_all(&tmp);
    }
    result?;
    Ok(done(&dir))
}

/// 다 풀린 임시 자리를 최종 이름으로 옮긴다. 그새 누가 먼저 옮겼으면 그것을 쓴다.
fn publish(tmp: &Path, dir: &Path) -> Result<(), String> {
    if std::fs::rename(tmp, dir).is_ok() {
        return Ok(());
    }
    if dir.join(COMPLETE).is_file() {
        // 다른 GUI 가 먼저 풀었다 — 같은 id 라 같은 내용이다.
        let _ = std::fs::remove_dir_all(tmp);
        return Ok(());
    }
    // 표식 없는 최종 자리(손으로 지우다 만 것 등) — 치우고 한 번 더.
    let _ = std::fs::remove_dir_all(dir);
    std::fs::rename(tmp, dir).map_err(|e| {
        format!(
            "내장 런타임을 자리에 놓지 못했습니다 ({}): {e}",
            dir.display()
        )
    })
}

/// 본문(raw deflate)을 `dest` 아래에 푼다.
pub fn unpack(body: &[u8], dest: &Path) -> Result<(), String> {
    let mut input = flate2::read::DeflateDecoder::new(body);
    std::fs::create_dir_all(dest)
        .map_err(|e| format!("내장 런타임 자리를 못 만들었습니다 ({}): {e}", dest.display()))?;
    let broken = |what: &str| format!("내장 런타임이 깨졌습니다({what})");
    loop {
        let mut kind = [0u8; 1];
        match input.read(&mut kind) {
            Ok(0) => return Ok(()),
            Ok(_) => {}
            Err(e) => return Err(format!("{}: {e}", broken("압축"))),
        }
        let mut fixed = [0u8; 6];
        input.read_exact(&mut fixed).map_err(|_| broken("항목 머리"))?;
        let mode = u32::from_le_bytes([fixed[0], fixed[1], fixed[2], fixed[3]]);
        let path_len = u16::from_le_bytes([fixed[4], fixed[5]]) as usize;
        let mut path = vec![0u8; path_len];
        input.read_exact(&mut path).map_err(|_| broken("경로"))?;
        let path = String::from_utf8(path).map_err(|_| broken("경로 글자"))?;
        let mut len = [0u8; 8];
        input.read_exact(&mut len).map_err(|_| broken("길이"))?;
        let len = u64::from_le_bytes(len);
        let rel = safe_rel(&path)?;
        let target = dest.join(&rel);
        let io = |e: std::io::Error| format!("내장 런타임을 풀지 못했습니다 ({}): {e}", target.display());
        match kind[0] {
            KIND_DIR => {
                std::fs::create_dir_all(&target).map_err(io)?;
            }
            KIND_FILE => {
                if let Some(parent) = target.parent() {
                    std::fs::create_dir_all(parent).map_err(io)?;
                }
                let mut file = std::fs::File::create(&target).map_err(io)?;
                let copied = std::io::copy(&mut (&mut input).take(len), &mut file).map_err(io)?;
                if copied != len {
                    return Err(broken("파일 본문"));
                }
                set_mode(&target, mode).map_err(io)?;
            }
            KIND_SYMLINK => {
                let mut link = vec![0u8; usize::try_from(len).map_err(|_| broken("링크"))?];
                input.read_exact(&mut link).map_err(|_| broken("링크"))?;
                let link = String::from_utf8(link).map_err(|_| broken("링크 글자"))?;
                // 링크는 **상대**만 — 그리고 풀 자리 밖을 가리키면 안 된다.
                let resolved = rel.parent().unwrap_or(Path::new("")).join(&link);
                if Path::new(&link).is_absolute() || !stays_inside(&resolved) {
                    return Err(format!("내장 런타임에 바깥을 가리키는 링크가 있습니다: {path} -> {link}"));
                }
                if let Some(parent) = target.parent() {
                    std::fs::create_dir_all(parent).map_err(io)?;
                }
                make_symlink(&link, &target).map_err(io)?;
            }
            other => return Err(broken(&format!("항목 종류 {other}"))),
        }
    }
}

/// `a/b/../c` 꼴 상대경로가 뿌리 위로 올라가지 않는지.
fn stays_inside(rel: &Path) -> bool {
    let mut depth: i32 = 0;
    for c in rel.components() {
        match c {
            Component::Normal(_) => depth += 1,
            Component::CurDir => {}
            Component::ParentDir => {
                depth -= 1;
                if depth < 0 {
                    return false;
                }
            }
            _ => return false,
        }
    }
    true
}

#[cfg(unix)]
fn set_mode(path: &Path, mode: u32) -> std::io::Result<()> {
    use std::os::unix::fs::PermissionsExt;
    // 남·그룹 쓰기는 버린다 — 이 자리의 파일을 남이 바꾸면 그것이 서버로 돈다.
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode & 0o755))
}

#[cfg(not(unix))]
fn set_mode(_path: &Path, _mode: u32) -> std::io::Result<()> {
    Ok(())
}

#[cfg(unix)]
fn make_symlink(link: &str, target: &Path) -> std::io::Result<()> {
    std::os::unix::fs::symlink(link, target)
}

/// Windows 덩어리에는 링크가 없다(굽는 쪽이 넣지 않는다). 있으면 실패로 알린다.
#[cfg(not(unix))]
fn make_symlink(_link: &str, _target: &Path) -> std::io::Result<()> {
    Err(std::io::Error::other("이 OS 에서는 런타임의 심볼릭 링크를 풀지 않습니다"))
}

/// 덩어리 안의 Rust 서버 자리(E1 · pytmux-1080) — 풀린 뿌리 기준. **`pytmux/` 아래**인 까닭: 그
/// 자리가 `pytmuxlib/` 의 부모라 서버 이진이 조상 탐색만으로 블록 셸 통합·변경 피드를 찾는다.
pub const SERVER_REL_DIR: &str = "pytmux/server";

/// 서버 이진의 파일 이름(OS 마다 다르다).
pub fn server_exe_name(windows: bool) -> &'static str {
    if windows { "pytmux-server.exe" } else { "pytmux-server" }
}

/// 풀린 뿌리에서 서버 이진을 찾는다. 덩어리에 `server/` 가 없으면 `None`.
pub fn server_in(unpacked_dir: &Path, windows: bool) -> Option<PathBuf> {
    let exe = unpacked_dir.join(SERVER_REL_DIR).join(server_exe_name(windows));
    exe.is_file().then_some(exe)
}

/// 내장된 Rust 서버 이진의 경로 — 필요하면 그 자리에서 푼다. 덩어리가 없거나 서버가 안 실렸으면
/// `Ok(None)`(그때는 종전대로 파이썬 런처다).
pub fn server_exe() -> Result<Option<PathBuf>, String> {
    let Some(payload) = PAYLOAD.get() else { return Ok(None) };
    let root = root_dir().ok_or_else(|| "내장 런타임을 풀 자리를 정하지 못했습니다".to_owned())?;
    let unpacked = ensure(payload, &root)?;
    Ok(server_in(&unpacked.dir, cfg!(windows)))
}

/// 내장 런타임으로 정본 런처를 부르는 argv — 필요하면 그 자리에서 푼다.
pub fn launcher() -> Result<Launcher, String> {
    let payload = PAYLOAD
        .get()
        .ok_or_else(|| "이 이진에는 내장 런타임이 없습니다".to_owned())?;
    let root = root_dir().ok_or_else(|| "내장 런타임을 풀 자리를 정하지 못했습니다".to_owned())?;
    let unpacked = ensure(payload, &root)?;
    Ok(Launcher(vec![
        unpacked.python.display().to_string(),
        unpacked.script.display().to_string(),
    ]))
}

#[cfg(test)]
#[path = "bundle_tests.rs"]
mod tests;
