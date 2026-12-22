//! 남의 프로세스 묻기 — 살아 있나, cwd, 명령줄, 신원, 프로세스 표(정본 `proc._win_*`).

use super::child::from_wide;
use super::{wait_handle, wide};
use crate::proc::{ProcessIdentity, ProcessTable};
use std::io;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::PathBuf;
use std::time::Duration;
use windows_sys::Wdk::System::Threading::{NtQueryInformationProcess, ProcessBasicInformation};
use windows_sys::Win32::Foundation::{ERROR_INVALID_PARAMETER, FILETIME, INVALID_HANDLE_VALUE};
use windows_sys::Win32::Storage::FileSystem::GetLongPathNameW;
use windows_sys::Win32::System::Diagnostics::Debug::ReadProcessMemory;
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::Threading::{
    GetProcessTimes, OpenProcess, PROCESS_BASIC_INFORMATION, PROCESS_QUERY_INFORMATION,
    PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE, PROCESS_TERMINATE, PROCESS_VM_READ,
    QueryFullProcessImageNameW, TerminateProcess,
};

fn open(pid: u32, access: u32) -> io::Result<OwnedHandle> {
    // SAFETY: 실패하면 널이 온다.
    let h = unsafe { OpenProcess(access, 0, pid) };
    if h.is_null() {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: 방금 받은 유효 핸들의 유일한 주인이 된다.
    Ok(unsafe { OwnedHandle::from_raw_handle(h) })
}

fn no_such_process(e: &io::Error) -> bool {
    e.raw_os_error() == Some(ERROR_INVALID_PARAMETER as i32)
}

/// 살아 있나. 권한이 없어 모르면 `None`.
pub(crate) fn query_alive(pid: u32) -> Option<bool> {
    if pid == 0 {
        return Some(false);
    }
    match open(pid, PROCESS_SYNCHRONIZE) {
        // 종료 코드 259 와 «아직 산다» 를 헷갈리지 않게 핸들로 판정한다.
        Ok(h) => Some(!wait_handle(h.as_raw_handle(), Duration::ZERO)),
        Err(e) if no_such_process(&e) => Some(false),
        Err(_) => None,
    }
}

pub(crate) fn spawned_alive(pid: u32) -> Option<bool> {
    query_alive(pid)
}

/// 종료 감시 손잡이. `Ok(None)` 은 이미 없는 프로세스다.
pub(crate) fn open_exit_handle(pid: u32) -> io::Result<Option<OwnedHandle>> {
    if pid == 0 {
        return Ok(None);
    }
    match open(pid, PROCESS_SYNCHRONIZE) {
        Ok(h) => Ok(Some(h)),
        Err(e) if no_such_process(&e) => Ok(None),
        Err(e) => Err(e),
    }
}

pub(crate) fn handle_exited(h: &OwnedHandle, timeout: Duration) -> bool {
    wait_handle(h.as_raw_handle(), timeout)
}

fn identity_of(h: &OwnedHandle) -> Option<ProcessIdentity> {
    let mut image = vec![0u16; 32768];
    let mut len = image.len() as u32;
    let zero = FILETIME {
        dwLowDateTime: 0,
        dwHighDateTime: 0,
    };
    let mut times = [zero; 4];
    let [created, exited, kernel, user] = &mut times;
    // SAFETY: 버퍼와 길이를 함께 주고, 나머지는 지역 변수다.
    let ok = unsafe {
        QueryFullProcessImageNameW(h.as_raw_handle(), 0, image.as_mut_ptr(), &mut len) != 0
            && GetProcessTimes(h.as_raw_handle(), created, exited, kernel, user) != 0
    };
    ok.then(|| ProcessIdentity {
        image: String::from_utf16_lossy(&image[..(len as usize).min(image.len())]),
        started: (u64::from(times[0].dwHighDateTime) << 32) | u64::from(times[0].dwLowDateTime),
    })
}

pub(crate) fn identity(pid: u32) -> Option<ProcessIdentity> {
    identity_of(&open(pid, PROCESS_QUERY_LIMITED_INFORMATION).ok()?)
}

/// 신원이 그대로일 때만 끝낸다. 비교와 종료에 **같은 핸들**을 쓴다.
pub(crate) fn terminate_matching(pid: u32, expected: &ProcessIdentity) -> bool {
    if pid == 0 || pid == std::process::id() {
        return false;
    }
    let Ok(h) = open(pid, PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE) else {
        return false;
    };
    if identity_of(&h).as_ref() != Some(expected) {
        return false;
    }
    // SAFETY: 방금 신원을 확인한 그 핸들이다.
    unsafe { TerminateProcess(h.as_raw_handle(), 1) != 0 }
}

/// 8.3 단축 표기를 디스크의 이름으로 편다. 실패하면 받은 그대로다(존재를 판정하지 않는다).
pub(crate) fn long_path(path: &str) -> String {
    let src = wide(path);
    // SAFETY: 크기를 먼저 묻고 그만큼 잡아 다시 부른다.
    unsafe {
        let need = GetLongPathNameW(src.as_ptr(), std::ptr::null_mut(), 0);
        if need == 0 {
            return path.into();
        }
        let mut buf = vec![0u16; need as usize];
        let n = GetLongPathNameW(src.as_ptr(), buf.as_mut_ptr(), need) as usize;
        match buf.get(..n) {
            Some(s) if n > 0 => String::from_utf16_lossy(s),
            _ => path.into(),
        }
    }
}

/// PEB → `RTL_USER_PROCESS_PARAMETERS` 안의 UNICODE_STRING 하나.
///
/// 오프셋은 우리 프로세스의 비트수를 따른다(셸 자식은 같은 비트수가 정상이고, 64비트에서 본 WOW64
/// 자식도 64비트 PEB 를 갖는다).
fn peb_string(pid: u32, offset: usize) -> Option<String> {
    #[cfg(target_pointer_width = "64")]
    const PARAMS: usize = 0x20;
    #[cfg(not(target_pointer_width = "64"))]
    const PARAMS: usize = 0x10;
    let h = open(pid, PROCESS_QUERY_INFORMATION | PROCESS_VM_READ).ok()?;
    let read = |addr: usize, buf: &mut [u8]| -> Option<()> {
        let mut n = 0usize;
        // SAFETY: 주소는 **그 프로세스의** 것이고 OS 가 검사한다. 받는 쪽은 우리 버퍼다.
        let ok = unsafe {
            ReadProcessMemory(
                h.as_raw_handle(),
                addr as *const _,
                buf.as_mut_ptr().cast(),
                buf.len(),
                &mut n,
            )
        };
        (ok != 0 && n == buf.len()).then_some(())
    };
    let read_ptr = |addr: usize| -> Option<usize> {
        let mut raw = [0u8; size_of::<usize>()];
        read(addr, &mut raw)?;
        Some(usize::from_ne_bytes(raw)).filter(|&p| p != 0)
    };
    // SAFETY: 받는 구조체와 그 크기를 함께 준다.
    let peb = unsafe {
        let mut info: PROCESS_BASIC_INFORMATION = std::mem::zeroed();
        let mut got = 0u32;
        let status = NtQueryInformationProcess(
            h.as_raw_handle(),
            ProcessBasicInformation,
            (&raw mut info).cast(),
            size_of_val(&info) as u32,
            &mut got,
        );
        (status == 0).then_some(info.PebBaseAddress as usize)?
    };
    if peb == 0 {
        return None;
    }
    let field = read_ptr(peb.checked_add(PARAMS)?)?.checked_add(offset)?;
    let mut len = [0u8; 2];
    read(field, &mut len)?;
    let len = usize::from(u16::from_ne_bytes(len)) & !1;
    if len == 0 {
        return None;
    }
    let mut raw = vec![0u8; len];
    read(read_ptr(field + size_of::<usize>())?, &mut raw)?;
    let units: Vec<u16> = raw
        .chunks_exact(2)
        .map(|c| u16::from_ne_bytes([c[0], c[1]]))
        .collect();
    let s = String::from_utf16_lossy(&units);
    let s = s.trim_end_matches('\0');
    (!s.is_empty()).then(|| s.into())
}

pub(crate) fn process_cwd(pid: u32) -> Option<PathBuf> {
    #[cfg(target_pointer_width = "64")]
    const CURRENT_DIRECTORY: usize = 0x38;
    #[cfg(not(target_pointer_width = "64"))]
    const CURRENT_DIRECTORY: usize = 0x24;
    let raw = peb_string(pid, CURRENT_DIRECTORY)?;
    Some(long_path(trim_dir(&raw)).into())
}

/// 끝의 `\` 를 뗀다. 루트(`C:\` · `\\서버\공유\`)는 그대로 둔다.
fn trim_dir(path: &str) -> &str {
    let trimmed = path.trim_end_matches('\\');
    let unc_root = path.starts_with(r"\\") && trimmed.matches('\\').count() <= 3;
    if trimmed.ends_with(':') || trimmed.is_empty() || unc_root {
        path
    } else {
        trimmed
    }
}

pub(crate) fn process_command_line(pid: u32) -> Option<String> {
    #[cfg(target_pointer_width = "64")]
    const COMMAND_LINE: usize = 0x70;
    #[cfg(not(target_pointer_width = "64"))]
    const COMMAND_LINE: usize = 0x40;
    peb_string(pid, COMMAND_LINE)
}

/// ToolHelp 스냅샷 한 번.
pub(crate) fn process_table() -> Option<ProcessTable> {
    // SAFETY: 실패하면 INVALID_HANDLE_VALUE 가 온다.
    let snap = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    if snap == INVALID_HANDLE_VALUE || snap.is_null() {
        return None;
    }
    // SAFETY: 방금 받은 유효 핸들의 유일한 주인이 된다.
    let snap = unsafe { OwnedHandle::from_raw_handle(snap) };
    let mut table = ProcessTable::default();
    // SAFETY: 크기 칸을 채운 지역 구조체에 받는다.
    unsafe {
        let mut entry: PROCESSENTRY32W = std::mem::zeroed();
        entry.dwSize = size_of_val(&entry) as u32;
        let mut ok = Process32FirstW(snap.as_raw_handle(), &mut entry);
        while ok != 0 {
            table.insert(
                entry.th32ProcessID,
                entry.th32ParentProcessID,
                from_wide(&entry.szExeFile),
            );
            ok = Process32NextW(snap.as_raw_handle(), &mut entry);
        }
    }
    Some(table)
}

#[cfg(test)]
mod tests {
    use super::trim_dir;

    #[test]
    fn trailing_separator_goes_but_roots_stay() {
        assert_eq!(trim_dir(r"C:\a\b\"), r"C:\a\b");
        assert_eq!(trim_dir(r"C:\a"), r"C:\a");
        assert_eq!(trim_dir(r"C:\"), r"C:\");
        assert_eq!(trim_dir(r"\\srv\share\"), r"\\srv\share\");
        assert_eq!(trim_dir(r"\\srv\share\a\"), r"\\srv\share\a");
    }
}
