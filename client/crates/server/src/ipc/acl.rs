//! Windows 상태 디렉터리의 DACL 을 소유자 전용으로 조이고 확인한다 — 정본 `_set_private_dacl`·
//! `_harden_win_acl`·`verify_private_dir`·`ensure_private_state_dir`.
//!
//! **의도한 차이**: 정본의 「이미 조였다」 표식 파일(`%LOCALAPPDATA%\pytmux\acl\*.ok`)을 읽지도 쓰지도
//! 않는다. 표식은 `icacls` 를 띄우는 값(1초)을 아끼려던 것인데 여기는 Win32 로 직접 묻고(1ms 미만)
//! 전용이 아닐 때만 고친다. 표식이 있는 디렉터리의 ACL 이 나중에 느슨해진 경우도 잡는다.
//!
//! 사용자는 이름이 아니라 **SID** 로 지목한다 — 컴퓨터 이름과 사용자 이름이 같으면 이름 해석이
//! 컴퓨터 쪽으로 가서 자기 디렉터리에서 잠긴다(CL 62845).

use std::path::Path;

/// 전용인지 보고, 아니면 조인 뒤 다시 본다. `Err` 는 끝내 전용이 아닌 사유다. Unix 는 언제나 `Ok`.
pub fn ensure_private_dir(dir: &Path) -> Result<(), String> {
    if verify_private_dir(dir).is_ok() {
        return Ok(());
    }
    let hardened = harden(dir, true);
    verify_private_dir(dir).map_err(|why| match hardened {
        Ok(()) => why,
        Err(e) => format!("{why} (hardening failed: {e})"),
    })
}

#[cfg(not(windows))]
pub fn verify_private_dir(_dir: &Path) -> Result<(), String> {
    Ok(())
}

#[cfg(not(windows))]
pub fn harden(_path: &Path, _is_dir: bool) -> Result<(), String> {
    Ok(())
}

#[cfg(windows)]
pub use win::{harden, verify_private_dir};

#[cfg(windows)]
mod win {
    use std::ffi::c_void;
    use std::os::windows::ffi::OsStrExt;
    use std::path::Path;
    use std::ptr::{null, null_mut};
    use std::time::{Duration, Instant};

    use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, HANDLE, LocalFree};
    use windows_sys::Win32::Security::Authorization::{
        ConvertSidToStringSidW, GetNamedSecurityInfoW, SE_FILE_OBJECT, SetNamedSecurityInfoW,
    };
    use windows_sys::Win32::Security::{
        ACE_HEADER, ACL, ACL_REVISION, AddAccessAllowedAceEx, AddAce, DACL_SECURITY_INFORMATION,
        EqualSid, GetAce, GetSecurityDescriptorControl, GetTokenInformation, InitializeAcl,
        PROTECTED_DACL_SECURITY_INFORMATION, PSECURITY_DESCRIPTOR, PSID, SE_DACL_PROTECTED,
        TOKEN_QUERY, TOKEN_USER, TokenUser,
    };
    use windows_sys::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};

    const OBJECT_INHERIT: u8 = 0x01;
    const OI_CI: u8 = 0x03;
    const INHERITED: u8 = 0x10;
    const FILE_ALL_ACCESS: u32 = 0x001F_01FF;
    const ALLOWED: u8 = 0;
    const DENIED: u8 = 1;
    const ALLOWED_CALLBACK: u8 = 9;
    /// 거부 ACE 들: 보통 · object · callback · callback object.
    const DENY_KINDS: [u8; 4] = [1, 6, 10, 12];
    /// ACCESS_ALLOWED_ACE 에서 SID 가 시작하는 자리(머리 4 + 마스크 4).
    const SID_OFFSET: usize = 8;
    /// 나 말고 허용하는 SID: SYSTEM · Administrators · OWNER RIGHTS(파이썬 3.12.4+ 의 `mkdir(0o700)`
    /// 이 넣는다 · pytmux-773).
    const TRUSTED: [&str; 3] = ["S-1-5-18", "S-1-5-32-544", "S-1-3-4"];

    fn wide(path: &Path) -> Result<Vec<u16>, String> {
        let abs = std::path::absolute(path).map_err(|e| e.to_string())?;
        Ok(abs.as_os_str().encode_wide().chain([0]).collect())
    }

    fn last_error(what: &str) -> String {
        // SAFETY: 인자 없는 조회다.
        format!("{what} failed (WinError {})", unsafe { GetLastError() })
    }

    /// `LocalFree` 로 돌려줘야 하는 포인터.
    struct Local(*mut c_void);
    impl Drop for Local {
        fn drop(&mut self) {
            // SAFETY: Win32 가 LocalAlloc 으로 준 포인터이고 여기서 한 번만 푼다(null 은 무해하다).
            unsafe { LocalFree(self.0) };
        }
    }

    struct Handle(HANDLE);
    impl Drop for Handle {
        fn drop(&mut self) {
            // SAFETY: OpenProcessToken 이 준 핸들을 한 번만 닫는다.
            unsafe { CloseHandle(self.0) };
        }
    }

    /// 지금 토큰의 사용자. SID 는 `buf` 안을 가리키므로 함께 들고 다닌다.
    struct CurrentUser {
        buf: Vec<u64>,
    }

    impl CurrentUser {
        fn get() -> Result<Self, String> {
            let mut token: HANDLE = null_mut();
            // SAFETY: 가짜 핸들(GetCurrentProcess)과 유효한 출력 포인터를 준다.
            if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 {
                return Err(last_error("OpenProcessToken"));
            }
            let token = Handle(token);
            let mut size = 0u32;
            // SAFETY: 크기만 묻는 호출이라 버퍼가 null 이어도 된다.
            unsafe { GetTokenInformation(token.0, TokenUser, null_mut(), 0, &mut size) };
            let bytes = (size as usize).max(size_of::<TOKEN_USER>());
            // u64 로 잡아 TOKEN_USER 의 정렬(포인터)을 지킨다.
            let mut buf = vec![0u64; bytes.div_ceil(8)];
            let cap = (buf.len() * 8) as u32;
            // SAFETY: `buf` 는 `cap` 바이트이고 정렬이 맞는다.
            let ok = unsafe {
                GetTokenInformation(
                    token.0,
                    TokenUser,
                    buf.as_mut_ptr().cast(),
                    cap,
                    &mut size,
                )
            };
            if ok == 0 {
                return Err(last_error("GetTokenInformation"));
            }
            Ok(Self { buf })
        }

        fn sid(&self) -> PSID {
            // SAFETY: `get` 이 이 버퍼를 TOKEN_USER 로 채웠다.
            unsafe { (*self.buf.as_ptr().cast::<TOKEN_USER>()).User.Sid }
        }
    }

    fn sid_string(sid: PSID) -> Result<String, String> {
        let mut out: *mut u16 = null_mut();
        // SAFETY: `sid` 는 부르는 쪽이 든 유효한 SID 이고 출력 포인터도 유효하다.
        if unsafe { ConvertSidToStringSidW(sid, &mut out) } == 0 {
            return Err(last_error("ConvertSidToStringSidW"));
        }
        let _free = Local(out.cast());
        let mut len = 0;
        // SAFETY: 성공하면 NUL 로 끝나는 UTF-16 글이다.
        while unsafe { *out.add(len) } != 0 {
            len += 1;
        }
        // SAFETY: 위에서 센 길이만큼만 읽는다.
        Ok(String::from_utf16_lossy(unsafe {
            std::slice::from_raw_parts(out, len)
        }))
    }

    /// 경로의 DACL. `dacl` 은 `descriptor` 안을 가리킨다(null 일 수 있다).
    struct Dacl {
        dacl: *mut ACL,
        descriptor: Local,
    }

    impl Dacl {
        fn read(path: &[u16]) -> Result<Self, String> {
            let mut dacl: *mut ACL = null_mut();
            let mut sd: PSECURITY_DESCRIPTOR = null_mut();
            // SAFETY: `path` 는 NUL 로 끝나고 출력 포인터는 유효하다. 안 받는 칸은 null 이다.
            let status = unsafe {
                GetNamedSecurityInfoW(
                    path.as_ptr(),
                    SE_FILE_OBJECT,
                    DACL_SECURITY_INFORMATION,
                    null_mut(),
                    null_mut(),
                    &mut dacl,
                    null_mut(),
                    &mut sd,
                )
            };
            if status != 0 {
                return Err(format!("GetNamedSecurityInfoW failed (WinError {status})"));
            }
            Ok(Self {
                dacl,
                descriptor: Local(sd),
            })
        }

        fn protected(&self) -> Result<bool, String> {
            let (mut control, mut revision) = (0u16, 0u32);
            // SAFETY: descriptor 는 살아 있고 출력 포인터는 유효하다.
            let ok = unsafe {
                GetSecurityDescriptorControl(self.descriptor.0, &mut control, &mut revision)
            };
            if ok == 0 {
                return Err(last_error("GetSecurityDescriptorControl"));
            }
            Ok(control & SE_DACL_PROTECTED != 0)
        }

        /// ACE 들의 (포인터, 머리).
        fn aces(&self) -> Result<Vec<(*const u8, ACE_HEADER)>, String> {
            if self.dacl.is_null() {
                return Ok(Vec::new());
            }
            // SAFETY: null 이 아니면 GetNamedSecurityInfoW 가 준 유효한 ACL 이다.
            let count = unsafe { (*self.dacl).AceCount };
            let mut out = Vec::with_capacity(count.into());
            for i in 0..u32::from(count) {
                let mut ace: *mut c_void = null_mut();
                // SAFETY: 개수 안의 번호와 유효한 출력 포인터다.
                if unsafe { GetAce(self.dacl, i, &mut ace) } == 0 {
                    return Err(last_error(&format!("GetAce({i})")));
                }
                // SAFETY: 성공한 GetAce 는 ACE 머리를 가리킨다.
                let head = unsafe { ace.cast::<ACE_HEADER>().read_unaligned() };
                out.push((ace.cast_const().cast(), head));
            }
            Ok(out)
        }
    }

    /// 허용 ACE 의 SID. ALLOWED·ALLOWED_CALLBACK 에만 부른다.
    fn ace_sid(ace: *const u8) -> PSID {
        // SAFETY: 두 종류 모두 SID 가 이 자리에서 시작한다.
        unsafe { ace.add(SID_OFFSET).cast_mut().cast() }
    }

    /// 상속을 끊은 DACL 이 나와 믿는 SID 만 허용하고, 새 파일도 그것을 물려받는가.
    pub fn verify_private_dir(dir: &Path) -> Result<(), String> {
        if !dir.is_dir() {
            return Err("ACL target is not a directory".into());
        }
        let me = sid_string(CurrentUser::get()?.sid())?;
        let acl = Dacl::read(&wide(dir)?)?;
        if acl.dacl.is_null() {
            return Err("Directory has a missing or NULL DACL".into());
        }
        if !acl.protected()? {
            return Err("Directory DACL inheritance is enabled".into());
        }
        let mut inheritable = false;
        for (ace, head) in acl.aces()? {
            if DENY_KINDS.contains(&head.AceType) {
                continue;
            }
            if head.AceType != ALLOWED && head.AceType != ALLOWED_CALLBACK {
                return Err(format!(
                    "Unsupported directory DACL ACE type {}",
                    head.AceType
                ));
            }
            let sid = sid_string(ace_sid(ace))?;
            if sid != me && !TRUSTED.contains(&sid.as_str()) {
                return Err(format!("Directory DACL allows unexpected SID {sid}"));
            }
            inheritable |= head.AceFlags & OBJECT_INHERIT != 0;
        }
        // 물려줄 허용 ACE 가 없으면 새 토큰 파일이 프로세스 기본 DACL 로 만들어진다.
        if !inheritable {
            return Err("Directory DACL has no allow ACE for newly created files".into());
        }
        Ok(())
    }

    /// 상속을 끊고 나에게 전체 권한을 준다. Win32 가 못 하면(특수 ACE 등) `icacls` 로 다시 한다.
    pub fn harden(path: &Path, is_dir: bool) -> Result<(), String> {
        let user = CurrentUser::get()?;
        set_private_dacl(path, is_dir, user.sid())
            .or_else(|first| icacls(path, is_dir, user.sid()).map_err(|e| format!("{first}; {e}")))
    }

    fn set_private_dacl(path: &Path, is_dir: bool, me: PSID) -> Result<(), String> {
        let name = wide(path)?;
        let old = Dacl::read(&name)?;
        // ACL 크기는 WORD 이고 DWORD 정렬이다 — 최대 65532 바이트.
        let mut buf = vec![0u32; 65532 / 4];
        let new: *mut ACL = buf.as_mut_ptr().cast();
        // SAFETY: `new` 는 65532 바이트짜리 정렬된 버퍼다.
        if unsafe { InitializeAcl(new, 65532, ACL_REVISION) } == 0 {
            return Err(last_error("InitializeAcl"));
        }
        let inherit = if is_dir { OI_CI } else { 0 };
        let grant = || {
            // SAFETY: 초기화한 ACL 과 살아 있는 SID 다.
            match unsafe {
                AddAccessAllowedAceEx(new, ACL_REVISION, inherit.into(), FILE_ALL_ACCESS, me)
            } {
                0 => Err(last_error("AddAccessAllowedAceEx")),
                _ => Ok(()),
            }
        };
        let mut granted = false;
        for (ace, head) in old.aces()? {
            if head.AceFlags & INHERITED != 0 {
                continue;
            }
            if head.AceType != ALLOWED && head.AceType != DENIED {
                return Err("Unsupported explicit ACE".into());
            }
            // SAFETY: 둘 다 유효한 SID 다.
            let mine = head.AceType == ALLOWED
                && head.AceFlags == inherit
                && unsafe { EqualSid(ace_sid(ace), me) } != 0;
            if mine {
                if !granted {
                    grant()?;
                    granted = true;
                }
                continue;
            }
            // SAFETY: `ace` 는 `AceSize` 바이트짜리 ACE 를 가리킨다.
            let ok =
                unsafe { AddAce(new, ACL_REVISION, u32::MAX, ace.cast(), head.AceSize.into()) };
            if ok == 0 {
                return Err(last_error("AddAce"));
            }
        }
        if !granted {
            grant()?;
        }
        // SAFETY: 이름은 NUL 로 끝나고 `new` 는 완성된 ACL 이다. 안 바꾸는 칸은 null 이다.
        let status = unsafe {
            SetNamedSecurityInfoW(
                name.as_ptr(),
                SE_FILE_OBJECT,
                DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION,
                null_mut(),
                null_mut(),
                new,
                null(),
            )
        };
        if status != 0 {
            return Err(format!("SetNamedSecurityInfoW failed (WinError {status})"));
        }
        Ok(())
    }

    fn icacls(path: &Path, is_dir: bool, me: PSID) -> Result<(), String> {
        use std::os::windows::process::CommandExt;
        use std::process::{Command, Stdio};
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let scope = if is_dir { "(OI)(CI)F" } else { "F" };
        let root = std::env::var_os("SystemRoot").unwrap_or_else(|| "C:\\Windows".into());
        let mut child = Command::new(Path::new(&root).join("System32").join("icacls.exe"))
            .arg(path)
            .args(["/inheritance:r", "/grant:r"])
            .arg(format!("*{}:{scope}", sid_string(me)?))
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("icacls: {e}"))?;
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            match child.try_wait() {
                Ok(Some(status)) if status.success() => return Ok(()),
                Ok(Some(status)) => return Err(format!("icacls: {status}")),
                Ok(None) if Instant::now() < deadline => {
                    std::thread::sleep(Duration::from_millis(20));
                }
                _ => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err("icacls timed out".into());
                }
            }
        }
    }
}
