//! 어느 ConPTY 호스트를 쓰나, 그리고 숨은 콘솔.

use super::wide;
use std::io;
use std::os::windows::io::{AsRawHandle, OwnedHandle};
use std::path::{Path, PathBuf};
use std::sync::Once;
use windows_sys::Win32::Foundation::{FARPROC, HANDLE, HMODULE};
use windows_sys::Win32::System::Console::{
    AllocConsole, COORD, ClosePseudoConsole, CreatePseudoConsole, GetConsoleCP, GetConsoleWindow,
    HPCON, ResizePseudoConsole,
};
use windows_sys::Win32::System::LibraryLoader::{
    GetModuleHandleW, GetProcAddress, LOAD_LIBRARY_SEARCH_DEFAULT_DIRS,
    LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR, LoadLibraryExW,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{SW_HIDE, ShowWindow};

type CreateFn = unsafe extern "system" fn(COORD, HANDLE, HANDLE, u32, *mut HPCON) -> i32;
type ResizeFn = unsafe extern "system" fn(HPCON, COORD) -> i32;
type CloseFn = unsafe extern "system" fn(HPCON);

/// 의사 콘솔 함수 셋. HPCON 은 그것을 만든 DLL 의 내부 상태라 셋을 **같은 DLL** 에서 부른다.
#[derive(Clone, Copy)]
pub struct ConptyHost {
    create: CreateFn,
    resize: ResizeFn,
    close: CloseFn,
    bundled: bool,
}

impl ConptyHost {
    /// `PYTMUX_CONPTY_DLL=system|conhost` → 시스템. 아니면 `PYTMUX_CONPTY_DIR`, 이진 옆, 그 옆
    /// `conpty` 차례로 번들을 찾고, 없거나 못 읽으면 시스템.
    pub fn from_env() -> Self {
        let pref = std::env::var("PYTMUX_CONPTY_DLL").unwrap_or_default();
        if matches!(pref.trim().to_lowercase().as_str(), "system" | "conhost") {
            return Self::system();
        }
        let given = std::env::var_os("PYTMUX_CONPTY_DIR").filter(|d| !d.is_empty());
        let dirs = match given {
            Some(d) => vec![PathBuf::from(d)],
            None => std::env::current_exe()
                .ok()
                .and_then(|exe| Some(exe.parent()?.to_path_buf()))
                .map(|d| vec![d.clone(), d.join("conpty")])
                .unwrap_or_default(),
        };
        dirs.iter()
            .find_map(|d| Self::bundled(d))
            .unwrap_or_else(Self::system)
    }

    /// 시스템 conhost.
    pub fn system() -> Self {
        ConptyHost {
            create: CreatePseudoConsole,
            resize: ResizePseudoConsole,
            close: ClosePseudoConsole,
            bundled: false,
        }
    }

    /// `dir` 의 `conpty.dll`+`OpenConsole.exe`. 둘 중 하나라도 없거나 못 읽으면 `None`.
    pub fn bundled(dir: &Path) -> Option<Self> {
        let dir = std::path::absolute(dir).ok()?;
        let dll = dir.join("conpty.dll");
        if !dll.is_file() || !dir.join("OpenConsole.exe").is_file() {
            return None;
        }
        let name = wide(&dll);
        // SAFETY: 절대경로 하나를 그 디렉터리의 의존만 보며 읽는다. 내리지 않으므로 함수 포인터는
        // 프로세스가 끝날 때까지 유효하다(여러 번 읽으면 참조 수만 는다).
        let module = unsafe {
            LoadLibraryExW(
                name.as_ptr(),
                std::ptr::null_mut(),
                LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS,
            )
        };
        if module.is_null() {
            return None;
        }
        // 재배포본의 진짜 구현은 `Conpty` 접두 이름이다. 접두 없는 이름은 시스템으로 넘어간다.
        // SAFETY: 이름과 시그니처는 Microsoft.Windows.Console.ConPTY 의 헤더(conpty-static.h)다.
        unsafe {
            Some(ConptyHost {
                create: std::mem::transmute::<FARPROC, Option<CreateFn>>(symbol(
                    module,
                    b"ConptyCreatePseudoConsole\0",
                ))?,
                resize: std::mem::transmute::<FARPROC, Option<ResizeFn>>(symbol(
                    module,
                    b"ConptyResizePseudoConsole\0",
                ))?,
                close: std::mem::transmute::<FARPROC, Option<CloseFn>>(symbol(
                    module,
                    b"ConptyClosePseudoConsole\0",
                ))?,
                bundled: true,
            })
        }
    }

    pub fn is_bundled(&self) -> bool {
        self.bundled
    }

    pub(super) fn create(
        &self,
        size: COORD,
        input: &OwnedHandle,
        output: &OwnedHandle,
    ) -> io::Result<HPCON> {
        let mut hpc: HPCON = 0;
        // SAFETY: 두 핸들은 빌린 동안 살아 있고 받는 자리는 지역 변수다.
        let hr = unsafe {
            (self.create)(
                size,
                input.as_raw_handle(),
                output.as_raw_handle(),
                0,
                &mut hpc,
            )
        };
        if hr == 0 {
            Ok(hpc)
        } else {
            Err(io::Error::other(format!(
                "CreatePseudoConsole failed: hr=0x{hr:08x}"
            )))
        }
    }

    /// `hpc` 는 [`Self::create`] 가 준, 아직 안 닫은 값이어야 한다(부르는 쪽이 잠금으로 지킨다).
    pub(super) fn resize(&self, hpc: HPCON, size: COORD) -> bool {
        // SAFETY: 위 조건.
        unsafe { (self.resize)(hpc, size) >= 0 }
    }

    /// 한 번만 부른다. 출력이 다 빠질 때까지 막힐 수 있다.
    pub(super) fn close(&self, hpc: HPCON) {
        // SAFETY: 부르는 쪽이 값을 꺼내(take) 넘기므로 두 번 닫히지 않는다.
        unsafe { (self.close)(hpc) }
    }
}

/// # Safety
/// `module` 은 읽혀 있어야 하고 `name` 은 NUL 로 끝나야 한다.
unsafe fn symbol(module: HMODULE, name: &'static [u8]) -> FARPROC {
    debug_assert!(name.ends_with(b"\0"));
    // SAFETY: 위 조건.
    unsafe { GetProcAddress(module, name.as_ptr()) }
}

/// 콘솔 없는 데몬(DETACHED_PROCESS)에 보이지 않는 콘솔을 한 번 붙인다(정본 `_ensure_hidden_console`).
///
/// 콘솔은 프로세스에 하나뿐인 OS 상태라 여기만 `Once` 다. 이미 콘솔이 있으면 아무것도 안 한다.
/// 정본과 달리 표준 핸들은 안 바꾼다([`super`] 머리말).
pub(super) fn ensure_hidden_console() {
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        // SAFETY: 인자 없는 콘솔 API. 콘솔이 없으면 GetConsoleCP 는 0 이다.
        unsafe {
            if GetConsoleCP() != 0 || alloc_windowless() {
                return;
            }
            if AllocConsole() != 0 {
                let hwnd = GetConsoleWindow();
                if !hwnd.is_null() {
                    ShowWindow(hwnd, SW_HIDE);
                }
            }
        }
    });
}

/// Windows 11 24H2 의 `AllocConsoleWithOptions(NO_WINDOW)` — 창이 한 번도 안 뜬다. 없으면 `false`.
fn alloc_windowless() -> bool {
    #[repr(C)]
    struct Options {
        mode: i32,
        use_show_window: i32,
        show_window: u16,
    }
    type AllocFn = unsafe extern "system" fn(*const Options, *mut i32) -> i32;
    const NO_WINDOW: i32 = 2;
    // SAFETY: kernel32 는 늘 읽혀 있다. 시그니처는 consoleapi.h 다.
    unsafe {
        let k32 = GetModuleHandleW(wide("kernel32.dll").as_ptr());
        if k32.is_null() {
            return false;
        }
        let Some(alloc) = std::mem::transmute::<FARPROC, Option<AllocFn>>(symbol(
            k32,
            b"AllocConsoleWithOptions\0",
        )) else {
            return false;
        };
        let options = Options {
            mode: NO_WINDOW,
            use_show_window: 0,
            show_window: 0,
        };
        let mut result = 0;
        alloc(&options, &mut result) >= 0 && result != 0
    }
}
