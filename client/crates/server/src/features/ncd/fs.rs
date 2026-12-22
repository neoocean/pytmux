//! 디렉터리 화면이 파일시스템에서 읽는 것 전부. ncd 와 mdir 이 같이 쓴다.
//!
//! 트레이트인 까닭은 하나다 — Windows 의 판정(드라이브·대소문자)을 다른 OS 에서도 재려고 시험이
//! 가짜 나무를 끼운다(정본의 `server._pathmod`·`_drive_roots` 교체와 같은 관례).

use std::path::Path;

use super::pypath;

/// 디렉터리 안의 항목 하나.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Item {
    pub name: String,
    /// 정본 `DirEntry.path`.
    pub path: String,
    /// 디렉터리인가 — 심볼릭 링크는 아니다(정션은 디렉터리다).
    pub dir: bool,
    /// 링크를 따라가서 디렉터리인가.
    pub dir_followed: bool,
}

pub trait Fs {
    /// 이 파일시스템(= 패널 셸)의 OS 가 Windows 인가.
    fn nt(&self) -> bool;
    fn abspath(&self, path: &str) -> String;
    fn expanduser(&self, path: &str) -> String;
    fn is_dir(&self, path: &str) -> bool;
    /// `path` 안의 항목(OS 가 준 차례). 못 읽으면 `None`.
    fn scan(&self, path: &str) -> Option<Vec<Item>>;
    /// Windows 의 드라이브 뿌리들(정렬). 그 밖의 OS 는 빈 목록.
    fn drives(&self) -> Vec<String>;

    /// 뿌리(`/` · 지금 드라이브의 `\`).
    fn top(&self) -> String {
        self.abspath(&pypath::sep(self.nt()).to_string())
    }
}

/// 이 상자의 진짜 파일시스템.
#[derive(Clone, Copy, Debug, Default)]
pub struct RealFs;

impl Fs for RealFs {
    fn nt(&self) -> bool {
        pypath::HOST_NT
    }

    fn abspath(&self, path: &str) -> String {
        pypath::abspath(path)
    }

    fn expanduser(&self, path: &str) -> String {
        pypath::expanduser(path)
    }

    fn is_dir(&self, path: &str) -> bool {
        Path::new(path).is_dir()
    }

    fn scan(&self, path: &str) -> Option<Vec<Item>> {
        let mut out = Vec::new();
        for entry in std::fs::read_dir(path).ok()? {
            // 도중에 끊긴 목록은 정본에서도 통째로 «못 읽음» 이다.
            let entry = entry.ok()?;
            let name = entry.file_name().to_string_lossy().into_owned();
            let kind = entry.file_type().ok();
            let surrogate = kind.is_some_and(|k| k.is_symlink());
            let link = surrogate && is_symlink(&entry.path());
            let dir = !link && (surrogate || kind.is_some_and(|k| k.is_dir()));
            out.push(Item {
                path: pypath::scan_join(path, &name, pypath::HOST_NT),
                name,
                dir,
                dir_followed: dir || (link && entry.path().is_dir()),
            });
        }
        Some(out)
    }

    fn drives(&self) -> Vec<String> {
        drives()
    }
}

/// `os.path.islink` — 심볼릭 링크만이다. Rust 의 `is_symlink` 는 Windows 의 정션(마운트 지점)에도
/// 참이라, 그대로 쓰면 정본이 디렉터리로 다루는 정션을 링크로 다룬다.
pub fn is_symlink(path: &Path) -> bool {
    let surrogate = std::fs::symlink_metadata(path).is_ok_and(|m| m.file_type().is_symlink());
    surrogate && !is_junction(path)
}

#[cfg(not(windows))]
fn is_junction(_path: &Path) -> bool {
    false
}

/// 정션인가. 재분석 지점의 태그는 표준 라이브러리가 안 준다.
#[cfg(windows)]
fn is_junction(path: &Path) -> bool {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Foundation::INVALID_HANDLE_VALUE;
    use windows_sys::Win32::Storage::FileSystem::{FindClose, FindFirstFileW, WIN32_FIND_DATAW};
    const TAG_MOUNT_POINT: u32 = 0xA000_0003;

    let wide: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    // SAFETY: `wide` 는 NUL 로 끝나고 두 호출 동안 살아 있다. `data` 는 0 이 유효한 평범한 구조체다.
    unsafe {
        let mut data: WIN32_FIND_DATAW = std::mem::zeroed();
        let handle = FindFirstFileW(wide.as_ptr(), &mut data);
        if handle == INVALID_HANDLE_VALUE {
            return false;
        }
        FindClose(handle);
        data.dwReserved0 == TAG_MOUNT_POINT
    }
}

#[cfg(not(windows))]
fn drives() -> Vec<String> {
    Vec::new()
}

#[cfg(windows)]
fn drives() -> Vec<String> {
    use windows_sys::Win32::Storage::FileSystem::GetLogicalDriveStringsW;
    let mut buf = vec![0u16; 26 * 4 + 1];
    // SAFETY: 길이와 버퍼가 짝이다. 드라이브 26개 × `X:\<NUL>` + 끝 NUL 이 상한이다.
    let n = unsafe { GetLogicalDriveStringsW(buf.len() as u32, buf.as_mut_ptr()) } as usize;
    let mut out: Vec<String> = buf[..n.min(buf.len())]
        .split(|c| *c == 0)
        .filter(|d| !d.is_empty())
        .map(String::from_utf16_lossy)
        .collect();
    out.sort();
    out
}
