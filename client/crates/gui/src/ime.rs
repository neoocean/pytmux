//! 입력기(IME) 상태 배지 — 지금 한글 조합인가 영문인가.
//!
//! # 왜 필요한가
//!
//! 정본은 상태줄에 `[한]`/`[EN]` 을 **늘 보인다**(대조 문서 §1 — 우리에겐 그 자리가
//! 없었다). 없으면 사용자는 자기가 친 글자가 왜 한글로 들어갔는지 화면으로 알 수 없다.
//! 이 저장소도 그 함정을 실제로 밟았다: 정본 스크린샷을 찍는 하네스가 `claude` 를
//! 패널에 넣으려다 `치명ㄷ` 을 넣었고, 원인이 입력기라는 것을 한참 뒤에 알았다.
//!
//! # 왜 OS 에 물어보나
//!
//! winit 의 IME 이벤트로는 **조합 중**만 알 수 있다(`Ime::Preedit`). "지금 영문이다"는
//! 조합이 없을 때의 상태라 이벤트로는 안 온다 — 그래서 아무것도 안 치고 있을 때의
//! 배지를 못 만든다. 정본은 OS 상태를 읽는 기능으로 그걸 해결한다(사용자 결정
//! 2026-07-31: 같은 방식으로 간다).
//!
//! # 범위 (pytmux-590 · 사람 결정 2026-11-12: 맥과 리눅스도 낸다)
//!
//! - **Windows** — 전경 창의 IMM **열림 상태 + 변환 모드**(`IME_CMODE_NATIVE`). 판정은
//!   `base::ime_source::windows_is_hangul`(정본 `oskbd.win32_source_id` 와 답지로 맞댄다).
//!   ☠ NATIVE 비트만 보면 틀린다 — 아래 `imm_status` 주석(pytmux-837).
//! - **macOS** — 현재 입력 소스(TIS `kTISPropertyInputSourceID`) — 정본 `oskbd._current_darwin`
//!   과 같은 호출. 판정은 `base::ime_source::is_korean`(정본 `is_korean` 과 답지로 맞댄다).
//!   ⚠ **메인 스레드에서만** 부른다(macOS 14+ 의 HIToolbox 는 다른 스레드에서 부르면 단언으로
//!   죽을 수 있다) — `tick_ime` 은 UI(=메인) 스레드다. 정본이 따로 감시 자식을 두는 「장수명
//!   프로세스 freeze」는 CFRunLoop 을 안 도는 프로세스의 일이고, GUI 는 NSApplication 런루프가
//!   돌아 입력 소스 변경 알림이 배달된다.
//! - **Linux** — 입력기 CLI 를 묻는다: `fcitx5-remote -n` → `ibus engine`(정본 `oskbd` 의 같은
//!   차례 · 같은 파서). 프로세스라 **배경 스레드**가 300ms 마다 묻고 `tick_ime` 은 캐시만 읽는다.
//!   ⚠ 한계: ibus-hangul 은 엔진 **안에서** 한/영을 바꿔(엔진 이름 `hangul` 그대로) 그 안의 영문
//!   모드는 못 가른다 — 「한글 엔진이 걸려 있다」까지만 안다(Fcitx5 는 입력기 자체가 바뀌어 정확).
//! - 그 밖 / 못 읽으면 `None` — 배지는 아예 안 뜬다. 모르는 것을 "영문"이라고 단정하지 않는다.

/// 지금 한글 조합 모드인가. 못 알아내면 `None`(배지를 안 그린다).
#[cfg(target_os = "windows")]
pub fn hangul_mode() -> Option<bool> {
    imm_status().map(|(open, conversion)| base::ime_source::windows_is_hangul(open, conversion))
}

/// 전경 창(우리 창 · 우리 스레드일 때만)의 IMM `(열림, 변환 모드)`. 못 읽으면 `None`.
///
/// # 왜 열림 상태까지 읽나 (pytmux-837 · 실측 2026-12-08)
///
/// 종전에는 변환 모드의 NATIVE 비트만 봤다. 그런데 입력기가 **닫히면**(open 0) 변환 모드는
/// NATIVE 를 쥔 채 남고 자판은 영문으로 들어간다 — Alt+Tab 으로 우리 창에 돌아온 직후에
/// `열림 0 · 변환 0x9` 가 됐고, 배지는 `[한]` 인데 패널에는 `r` 이 찍혔다(실 VK 입력 · 새
/// Microsoft 한국어 IME). 같은 순간 아래 세 질의가 **모두 같은 값**을 돌려줬다:
///
/// | 질의 | 그 순간의 값 |
/// |---|---|
/// | (a) `ImmGetContext(fg)` → `ImmGetConversionStatus`/`ImmGetOpenStatus` | `0x9` · 닫힘 |
/// | (b) `ImmGetDefaultIMEWnd` 에 `WM_IME_CONTROL`(`IMC_GETCONVERSIONMODE`/`IMC_GETOPENSTATUS`) | `0x9` · 닫힘 |
/// | (c) TSF 스레드 구획 `GUID_COMPARTMENT_KEYBOARD_INPUTMODE_CONVERSION`/`…_OPENCLOSE` | `0xfbb` · 닫힘 |
///
/// 즉 질의 방법이 낡은 값을 준 것이 아니라 **판정이 열림을 빠뜨린 것**이다(시나리오 25회 중
/// (a)≡(b) 가 매번 같았다). 그래서 방법은 (a) 그대로 두고 열림을 함께 읽는다.
///
/// # 왜 정본처럼 (b) 로 안 가나
///
/// 정본은 콘솔 앱이라 전경 창이 **남의 프로세스**(터미널)다 — 남의 스레드의 HIMC 는
/// `ImmGetContext` 로 못 읽으니 IME 창에 메시지로 묻는 수밖에 없다. 우리는 전경 창이 우리
/// 스레드일 때만 읽고, 그때 기본 IME 창도 **우리 스레드 소유**다(실측) — `SendMessageW` 는
/// 창 프로시저를 그 자리에서 직접 부르는 재진입 호출이 되고 `SendMessageTimeoutW` 의 시한도
/// 안 먹는다. 같은 값을 그 재진입 없이 읽는 것이 (a) 다.
/// (pytmux-665 의 «응답 없음»이 처음 여기를 의심해 (a) 로 옮겼으나, 실측으로 범인은 wgpu-hal
/// WGL 스레드였다 — CL 89289. (a) 는 그와 무관하게 더 싼 길이라 그대로 둔다.)
#[cfg(target_os = "windows")]
fn imm_status() -> Option<(bool, u32)> {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::System::Threading::GetCurrentThreadId;
    use windows::Win32::UI::Input::Ime::{
        ImmGetContext, ImmGetConversionStatus, ImmGetOpenStatus, ImmReleaseContext,
        IME_CONVERSION_MODE,
    };
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowThreadProcessId};

    // 전경 창을 쓰는 이유: 입력기 상태는 **지금 키를 받는 창**의 것이다. 우리 창이
    // 앞에 없으면 그 값은 우리 것이 아니므로 배지를 안 그린다(아래 `is_ours`).
    let fg = unsafe { GetForegroundWindow() };
    if fg == HWND::default() {
        return None;
    }
    // ★ `is_ours` — 주석만 있고 검사가 없었다(pytmux-392 캡처 중 발견 · 2026-10-16).
    //   그래서 우리 창이 뒤에 있으면 배지가 **남의 전경 앱**의 한/영을 보였고, 그 앱이
    //   UIPI 로 질의를 거부하면(ACCESS_DENIED) 사라졌다 — 어느 쪽도 우리 창의 상태가 아니다.
    let mut owner = 0u32;
    let thread = unsafe { GetWindowThreadProcessId(fg, Some(&mut owner)) };
    if !is_ours(owner, std::process::id()) || thread != unsafe { GetCurrentThreadId() } {
        return None;
    }

    // ★ 같은 큐의 `SendMessageTimeoutW` 는 창 프로시저를 직접 불러 타임아웃이 안 먹는다.
    //   그래서 호출 스레드의 전경 창에서 IMM 컨텍스트로 읽는다(위 문서).
    let ctx = unsafe { ImmGetContext(fg) };
    if ctx.0.is_null() {
        return None;
    }
    let mut mode = IME_CONVERSION_MODE::default();
    let (ok, open) = unsafe {
        let ok = ImmGetConversionStatus(ctx, Some(&mut mode), None);
        let open = ImmGetOpenStatus(ctx);
        let _ = ImmReleaseContext(fg, ctx);
        (ok, open)
    };
    ok.as_bool().then_some((open.as_bool(), mode.0))
}

/// 전경 창의 소유 프로세스가 우리인가 — 아니면 그 입력기 상태는 우리 것이 아니다.
/// 0(못 읽음)은 우리 것이 아니다.
#[cfg_attr(not(target_os = "windows"), allow(dead_code))]
fn is_ours(owner_pid: u32, my_pid: u32) -> bool {
    owner_pid != 0 && owner_pid == my_pid
}

#[cfg(test)]
mod tests {
    use super::{choose_source, is_ours};

    /// 맥 OS 모드 전환이 고르는 소스(pytmux-873). 두벌식을 쓰던 사람은 두벌식으로, 영문은
    /// ASCII 자판으로 — 한국어 입력기의 영문 모드나 고를 수 없는 소스로 가지 않는다.
    #[test]
    fn the_mac_mode_switch_picks_the_source_the_user_was_using() {
        let s = |id: &str, ascii: bool| (id.to_owned(), ascii);
        let sources = [
            s("com.apple.keylayout.ABC", true),
            s("com.apple.inputmethod.Korean.3SetKorean", false),
            s("com.apple.inputmethod.Korean.2SetKorean", false),
            s("com.apple.keylayout.Dvorak", true),
        ];
        let two = "com.apple.inputmethod.Korean.2SetKorean";
        assert_eq!(choose_source(&sources, true, Some(two)), Some(two), "쓰던 한국어 자판");
        assert_eq!(
            choose_source(&sources, true, None),
            Some("com.apple.inputmethod.Korean.3SetKorean"),
            "모르면 첫 한국어 소스"
        );
        assert_eq!(
            choose_source(&sources, true, Some("com.apple.keylayout.ABC")),
            Some("com.apple.inputmethod.Korean.3SetKorean"),
            "방향이 안 맞는 선호는 버린다"
        );
        assert_eq!(choose_source(&sources, false, Some("com.apple.keylayout.Dvorak")), Some("com.apple.keylayout.Dvorak"));
        assert_eq!(choose_source(&sources, false, None), Some("com.apple.keylayout.ABC"));
        assert_eq!(choose_source(&sources, false, Some(two)), Some("com.apple.keylayout.ABC"));
        let no_ascii = [s("com.apple.inputmethod.Korean.2SetKorean", false), s("com.apple.keylayout.Weird", false)];
        assert_eq!(choose_source(&no_ascii, false, None), None, "ASCII 를 못 치는 것은 영문이 아니다");
        assert_eq!(choose_source(&[s("com.apple.keylayout.ABC", true)], true, None), None, "한국어 소스가 없으면 못 바꾼다");
    }

    /// 맥 `select_mode` 의 원문 오라클 — 바꾼 뒤 **다시 읽어 확인**하고, 이미 그 상태면 쓰지 않으며,
    /// 메인 스레드에서만 TIS 를 부른다. 그 셋은 OS 를 타야 해서 값으로 못 재므로 원문으로 잰다.
    #[test]
    fn the_mac_mode_switch_verifies_after_writing() {
        let src = include_str!("ime.rs").replace("\r\n", "\n");
        // rfind — 이 시험 자신의 글(위)이 아니라 운영 코드(아래 mac 모듈)를 집는다.
        let start = src.rfind("    pub fn select(target_korean: bool) -> bool {").expect("mac select");
        let end = src[start..].find("\n    }\n}").expect("mac select 끝") + start;
        let body = &src[start..end];
        let main = body.find("pthread_main_np()").expect("메인 스레드 확인");
        let already = body.find("== target_korean {\n            return true;").expect("이미 그 상태면 쓰지 않는다");
        let write = body.find("TISSelectInputSource(*src)").expect("TIS 쓰기");
        let verify = body.rfind("source_id().is_some_and(").expect("다시 읽어 확인");
        assert!(main < already && already < write && write < verify, "확인 → 쓰기 → 다시 읽기 차례가 깨졌다");
        assert!(body.contains("status == Some(0)"), "TIS 가 실패를 돌려주면 성공이 아니다");
        assert!(body.contains("super::choose_source("), "고르는 규칙은 한 자리다");
    }

    #[test]
    fn the_badge_only_reads_our_own_foreground_window() {
        assert!(is_ours(4242, 4242));
        assert!(!is_ours(1111, 4242), "남의 전경 창의 한/영을 우리 배지로 그리면 안 된다");
        assert!(!is_ours(0, 4242), "소유자를 못 읽으면 우리 것이 아니다");
    }

    /// 윈도 질의 자리의 원문 오라클(pytmux-837) — 판정은 `base` 의 시험이 재지만, 그 판정에
    /// **열림 상태를 실제로 넘기는지**는 OS 를 타야 해서 시험이 값을 정할 수 없다. 그래서
    /// 호출부를 원문으로 잰다(운영 코드 구간만 — 이 시험 자신의 글은 빼고).
    #[test]
    fn the_windows_query_reads_the_open_status_and_decides_in_base() {
        let src = include_str!("ime.rs").replace("\r\n", "\n");
        let start = src.find("pub fn hangul_mode() -> Option<bool> {\n    imm_status()").expect("윈도 hangul_mode");
        let end = src[start..].find("\nfn is_ours(").expect("is_ours") + start;
        let body = &src[start..end];
        let code: String = body.lines().filter(|l| !l.trim_start().starts_with("//")).collect::<Vec<_>>().join("\n");
        for needle in [
            "ImmGetContext(fg)",
            "ImmGetConversionStatus(ctx",
            "ImmGetOpenStatus(ctx)",
            "then_some((open.as_bool(), mode.0))",
            "base::ime_source::windows_is_hangul(open, conversion)",
            "is_ours(owner, std::process::id())",
            "thread != unsafe { GetCurrentThreadId() }",
        ] {
            assert!(code.contains(needle), "윈도 질의에서 `{needle}` 이 빠졌다");
        }
        assert!(
            !code.contains("IME_CMODE_NATIVE"),
            "NATIVE 비트를 여기서 직접 읽으면 열림 상태가 빠진다 — 판정은 base 한 자리다"
        );
    }
}

/// 지금 한글 조합 모드인가(macOS · 리눅스 — 입력 소스 ID 를 읽어 `is_korean`).
#[cfg(any(target_os = "macos", target_os = "linux"))]
pub fn hangul_mode() -> Option<bool> {
    source_id().map(|id| base::ime_source::is_korean(Some(&id)))
}

/// 그 밖의 OS 는 언제나 `None` — 배지가 없다.
#[cfg(not(any(target_os = "windows", target_os = "macos", target_os = "linux")))]
pub fn hangul_mode() -> Option<bool> {
    None
}

/// 지금 입력 소스 ID — 정본 `oskbd.current_source_id()` 와 **같은 말**(맥은 실 ID, 윈도는 합성
/// `windows.ime.hangul`/`latin`, 리눅스는 합성 `fcitx5:<입력기>`/`ibus:<엔진>`). `--ime-probe` 가
/// 정본과 맞대는 값이다.
#[cfg(target_os = "windows")]
pub fn source_id() -> Option<String> {
    imm_status().map(|(open, conversion)| base::ime_source::windows_source_id(open, conversion).to_owned())
}

/// macOS — HIToolbox `TISCopyCurrentKeyboardInputSource` 의 `kTISPropertyInputSourceID`.
/// ⚠ 메인 스레드에서만(모듈 머리말).
#[cfg(target_os = "macos")]
pub fn source_id() -> Option<String> {
    mac::source_id()
}

/// 리눅스 — 배경 스레드가 마지막으로 읽은 값(첫 호출이 그 스레드를 띄운다).
#[cfg(target_os = "linux")]
pub fn source_id() -> Option<String> {
    linux::source_id()
}

#[cfg(not(any(target_os = "windows", target_os = "macos", target_os = "linux")))]
pub fn source_id() -> Option<String> {
    None
}

#[cfg(target_os = "macos")]
mod mac {
    use std::ffi::{c_char, c_void, CStr};

    // 새 크레이트 없이 프레임워크를 직접 부른다(라이선스 게이트 무변 · 정본 ctypes 와 같은 호출).
    #[link(name = "Carbon", kind = "framework")]
    unsafe extern "C" {
        fn TISCopyCurrentKeyboardInputSource() -> *const c_void;
        fn TISCopyCurrentASCIICapableKeyboardInputSource() -> *const c_void;
        fn TISCreateInputSourceList(properties: *const c_void, include_all_installed: u8) -> *const c_void;
        fn TISSelectInputSource(source: *const c_void) -> i32;
        fn TISGetInputSourceProperty(source: *const c_void, key: *const c_void) -> *const c_void;
        static kTISPropertyInputSourceID: *const c_void;
        static kTISPropertyInputSourceCategory: *const c_void;
        static kTISPropertyInputSourceIsSelectCapable: *const c_void;
        static kTISPropertyInputSourceIsASCIICapable: *const c_void;
        static kTISCategoryKeyboardInputSource: *const c_void;
    }

    #[link(name = "CoreFoundation", kind = "framework")]
    unsafe extern "C" {
        fn CFStringGetCString(s: *const c_void, buf: *mut c_char, size: isize, encoding: u32) -> u8;
        fn CFRelease(p: *const c_void);
        fn CFArrayGetCount(array: *const c_void) -> isize;
        fn CFArrayGetValueAtIndex(array: *const c_void, index: isize) -> *const c_void;
        fn CFBooleanGetValue(boolean: *const c_void) -> u8;
        fn CFEqual(a: *const c_void, b: *const c_void) -> u8;
    }

    /// 앱이 마지막으로 본 한국어 소스 ID — 한글로 되돌릴 때 사용자가 쓰던 자판(두벌식·세벌식)을
    /// 고르려고 둔다. `source_id` 가 읽을 때마다 갱신한다(배지 틱이 늘 부른다).
    static LAST_KOREAN: std::sync::Mutex<Option<String>> = std::sync::Mutex::new(None);

    unsafe extern "C" {
        /// libSystem — 지금 스레드가 메인 스레드인가(1 이면 그렇다).
        fn pthread_main_np() -> i32;
    }

    const UTF8: u32 = 0x0800_0100; // kCFStringEncodingUTF8

    pub fn source_id() -> Option<String> {
        // ★ 메인 스레드가 아니면 **묻지 않는다**(실측 2026-11-13: 시험 스레드에서 부르자 시험
        //   이진이 SIGABRT 로 통째 죽었다 — HIToolbox 의 메인 큐 단언). 모르면 None(배지 없음)이
        //   규칙이므로 이것이 안전한 쪽이다.
        // SAFETY: 인자 없는 libSystem 함수.
        if unsafe { pthread_main_np() } != 1 {
            return None;
        }
        // SAFETY: Copy 규칙 — 받은 소스는 우리가 `CFRelease` 한다. 속성은 Get 규칙(빌린 것)이라
        // 놓지 않는다. 버퍼 크기는 정본과 같은 256.
        let id = unsafe { copied_id(TISCopyCurrentKeyboardInputSource()) };
        if let Some(id) = id.as_deref().filter(|id| base::ime_source::is_korean(Some(id))) {
            if let Ok(mut last) = LAST_KOREAN.lock() {
                *last = Some(id.to_owned());
            }
        }
        id
    }

    /// Copy 규칙으로 받은 소스의 ID 를 읽고 그 소스를 놓는다. null 이면 None.
    unsafe fn copied_id(src: *const c_void) -> Option<String> {
        if src.is_null() {
            return None;
        }
        // SAFETY: 받은 소스는 우리 것이라 다 읽은 뒤 놓는다.
        unsafe {
            let id = id_of(src);
            CFRelease(src);
            id
        }
    }

    /// 소스의 ID(Get 규칙 — 빌린 값이라 놓지 않는다). 버퍼 크기는 정본과 같은 256.
    unsafe fn id_of(src: *const c_void) -> Option<String> {
        // SAFETY: `src` 는 살아 있는 TIS 소스다(호출부가 보장).
        unsafe {
            let id = TISGetInputSourceProperty(src, kTISPropertyInputSourceID);
            let mut buf = [0 as c_char; 256];
            let ok = !id.is_null()
                && CFStringGetCString(id, buf.as_mut_ptr(), buf.len() as isize, UTF8) != 0;
            if !ok {
                return None;
            }
            let text = CStr::from_ptr(buf.as_ptr()).to_string_lossy().into_owned();
            (!text.is_empty()).then_some(text)
        }
    }

    /// CFBoolean 속성이 참인가(없으면 거짓).
    unsafe fn flag(src: *const c_void, key: *const c_void) -> bool {
        // SAFETY: Get 규칙 — 빌린 값.
        unsafe {
            let value = TISGetInputSourceProperty(src, key);
            !value.is_null() && CFBooleanGetValue(value) != 0
        }
    }

    /// 한글(`true`)·영문(`false`) 쪽 입력 소스로 바꾸고, 바뀐 것을 다시 읽어 확인한다.
    pub fn select(target_korean: bool) -> bool {
        // SAFETY: 인자 없는 libSystem 함수. 메인 스레드가 아니면 TIS 를 안 부른다(`source_id` 와 같은 규칙).
        if unsafe { pthread_main_np() } != 1 {
            return false;
        }
        let now = source_id();
        if now.is_none() {
            return false;
        }
        if base::ime_source::is_korean(now.as_deref()) == target_korean {
            return true; // 사용자가 이미 손으로 바꿨다 — 바라던 상태다(윈도 판과 같은 규칙)
        }
        let preferred = if target_korean {
            LAST_KOREAN.lock().ok().and_then(|last| last.clone())
        } else {
            // SAFETY: Copy 규칙 — `copied_id` 가 놓는다.
            unsafe { copied_id(TISCopyCurrentASCIICapableKeyboardInputSource()) }
        };
        // SAFETY: 목록은 Create 규칙이라 다 쓴 뒤 놓는다. 그 안의 소스는 목록이 쥐고 있어 놓기 전까지 산다.
        let status = unsafe {
            let list = TISCreateInputSourceList(std::ptr::null(), 0);
            if list.is_null() {
                return false;
            }
            let mut found = Vec::new();
            for i in 0..CFArrayGetCount(list) {
                let src = CFArrayGetValueAtIndex(list, i);
                if src.is_null() || !flag(src, kTISPropertyInputSourceIsSelectCapable) {
                    continue;
                }
                let category = TISGetInputSourceProperty(src, kTISPropertyInputSourceCategory);
                if category.is_null() || CFEqual(category, kTISCategoryKeyboardInputSource) == 0 {
                    continue;
                }
                if let Some(id) = id_of(src) {
                    found.push((id, flag(src, kTISPropertyInputSourceIsASCIICapable), src));
                }
            }
            let pairs: Vec<(String, bool)> = found.iter().map(|(id, ascii, _)| (id.clone(), *ascii)).collect();
            let status = super::choose_source(&pairs, target_korean, preferred.as_deref())
                .and_then(|want| found.iter().find(|(id, _, _)| id == want))
                .map(|(_, _, src)| TISSelectInputSource(*src));
            CFRelease(list);
            status
        };
        status == Some(0)
            && source_id().is_some_and(|id| base::ime_source::is_korean(Some(&id)) == target_korean)
    }
}

#[cfg(target_os = "linux")]
mod linux {
    use std::io::Read;
    use std::process::{Command, Stdio};
    use std::sync::{Mutex, Once};
    use std::time::{Duration, Instant};

    /// 묻는 간격·명령 하나의 상한 — 정본 `_LINUX_MIN_GAP`·`_LINUX_TIMEOUT` 과 같은 값.
    const GAP: Duration = Duration::from_millis(300);
    const TIMEOUT: Duration = Duration::from_millis(300);

    static LATEST: Mutex<Option<String>> = Mutex::new(None);
    static START: Once = Once::new();

    pub fn source_id() -> Option<String> {
        START.call_once(|| {
            // 프로세스 수명의 스레드다(앱이 끝나면 함께 끝난다). 띄우기 실패면 배지가 없을 뿐이다.
            let _ = std::thread::Builder::new().name("ime-poll".into()).spawn(|| loop {
                let id = query();
                if let Ok(mut slot) = LATEST.lock() {
                    *slot = id;
                }
                std::thread::sleep(GAP);
            });
        });
        LATEST.lock().ok().and_then(|s| s.clone())
    }

    /// Fcitx5 → IBus 차례(정본 `_current_linux`).
    fn query() -> Option<String> {
        run("fcitx5-remote", &["-n"])
            .and_then(|out| base::ime_source::parse_fcitx5(&out))
            .or_else(|| run("ibus", &["engine"]).and_then(|out| base::ime_source::parse_ibus(&out)))
    }

    /// 명령 하나 — 상한 안에 rc 0 으로 끝나야 그 출력이다. 없거나 멎으면 `None`.
    fn run(cmd: &str, args: &[&str]) -> Option<String> {
        // 프로그램 이름 규칙은 `clip::system_tool` 한 자리다(리눅스에서는 이름 그대로 — 입력기
        // CLI 는 사용자의 PATH 에 산다 · 시스템 도구 게이트 `system_tool_gate.rs`).
        let mut child = Command::new(clip::system_tool(cmd)?)
            .args(args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .ok()?;
        let started = Instant::now();
        loop {
            match child.try_wait() {
                Ok(Some(status)) => {
                    if !status.success() {
                        return None;
                    }
                    let mut out = String::new();
                    child.stdout.take()?.read_to_string(&mut out).ok()?;
                    return Some(out);
                }
                Ok(None) if started.elapsed() < TIMEOUT => {
                    std::thread::sleep(Duration::from_millis(10));
                }
                _ => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
            }
        }
    }
}

/// 배지에 적을 낱말. 상태를 모르면 `None`.
///
/// 낱말은 **번역하지 않는다** — 정본과 같은 `[한]`/`[EN]` 이고, 이 배지는 눈으로 훑는
/// 표식이라 로케일마다 폭이 달라지면 상태줄이 흔들린다.
pub fn badge() -> Option<&'static str> {
    hangul_mode().map(|on| if on { "한" } else { "EN" })
}

// DIVERGE(ime-autoswitch-mode): the GUI observes its own preedit. Terminal
// clients need the host's cooperation.
#[cfg(target_os = "windows")]
pub fn select_mode(mode: &str, window: &dyn warpui::platform::Window) -> bool {
    use windows::Win32::Foundation::HWND;
    use windows::Win32::System::Threading::GetCurrentThreadId;
    use windows::Win32::UI::Input::Ime::{
        ImmGetCompositionStringW, ImmGetContext, ImmGetConversionStatus, ImmGetOpenStatus,
        ImmIsIME, ImmReleaseContext, ImmSetConversionStatus, ImmSetOpenStatus, GCS_COMPSTR,
        IMM_ERROR_NODATA, IME_CMODE_NATIVE, IME_CONVERSION_MODE, IME_SENTENCE_MODE,
    };
    use windows::Win32::UI::Input::KeyboardAndMouse::{GetFocus, GetKeyboardLayout};
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, GetWindowThreadProcessId};

    let target = match mode {
        "ko" => true,
        "en" => false,
        _ => return false,
    };
    let Some(raw) = warpui::windowing::winit::windows::native_hwnd(window) else {
        return false;
    };
    let hwnd = HWND(raw as *mut _);
    let mut owner = 0;
    let thread = unsafe { GetWindowThreadProcessId(hwnd, Some(&mut owner)) };
    if !is_ours(owner, std::process::id()) || thread != unsafe { GetCurrentThreadId() } {
        return false;
    }

    // GetKeyboardLayout's low word is the language ID (0x0412 is Korean).
    let layout = unsafe { GetKeyboardLayout(thread) };
    let same_input_target = || unsafe {
        GetForegroundWindow() == hwnd && GetFocus() == hwnd && GetKeyboardLayout(thread) == layout
    };
    if !same_input_target() || layout.0 as u16 != 0x0412 || !unsafe { ImmIsIME(layout) }.as_bool() {
        return false;
    }

    let ctx = unsafe { ImmGetContext(hwnd) };
    if ctx.0.is_null() {
        return false;
    }
    let (already, attempted) = unsafe {
        let mut conversion = IME_CONVERSION_MODE::default();
        let mut sentence = IME_SENTENCE_MODE::default();
        let read = ImmGetConversionStatus(ctx, Some(&mut conversion), Some(&mut sentence));
        let open = ImmGetOpenStatus(ctx).as_bool();
        // The caller already checks winit preedit. Check the native context too,
        // including a composition whose event has yet to reach the view.
        let composition = ImmGetCompositionStringW(ctx, GCS_COMPSTR, None, 0);
        let idle = matches!(composition, 0 | IMM_ERROR_NODATA);
        let was_hangul = base::ime_source::windows_is_hangul(open, conversion.0);
        let ready = read.as_bool() && idle && same_input_target();
        // The user may have switched by hand before the reply arrived. That is
        // the wanted state, so report success without writing.
        let already = ready && was_hangul == target;
        let attempted = if !ready || already {
            false
        } else if open {
            let native = if target { IME_CMODE_NATIVE.0 } else { 0 };
            let requested = IME_CONVERSION_MODE((conversion.0 & !IME_CMODE_NATIVE.0) | native);
            let _ = ImmSetConversionStatus(ctx, requested, sentence);
            true
        } else if conversion.0 & IME_CMODE_NATIVE.0 != 0 {
            // A closed IME can enter Hangul with one write if it retained NATIVE.
            let _ = ImmSetOpenStatus(ctx, true);
            true
        } else {
            // Opening and setting NATIVE would require two writes.
            false
        };
        let _ = ImmReleaseContext(hwnd, ctx);
        (already, attempted)
    };
    if already {
        return true;
    }

    // Verify the mode after every write while the same input target is active.
    if !attempted || !same_input_target() {
        return false;
    }
    let current = unsafe { ImmGetContext(hwnd) };
    if current.0.is_null() {
        return false;
    }
    let verified = unsafe {
        let mut conversion = IME_CONVERSION_MODE::default();
        let read = ImmGetConversionStatus(current, Some(&mut conversion), None);
        let open = ImmGetOpenStatus(current).as_bool();
        let _ = ImmReleaseContext(hwnd, current);
        current == ctx
            && read.as_bool()
            && base::ime_source::windows_is_hangul(open, conversion.0) == target
    };
    verified && same_input_target()
}

/// macOS — 교정 뒤 OS 입력 소스를 바꾼다(pytmux-873). 고르는 규칙은 `choose_source` 한 자리이고,
/// 바꾼 뒤 **다시 읽어** 실제로 바뀌었을 때만 성공이다(못 바꾸면 호출부가 `한!`/`EN!` 을 띄운다).
/// 조합 중·창이 앞이 아닐 때는 호출부(`tick_ime_mode_change`)가 부르지 않는다.
#[cfg(target_os = "macos")]
pub fn select_mode(mode: &str, _window: &dyn warpui::platform::Window) -> bool {
    match mode {
        "ko" => mac::select(true),
        "en" => mac::select(false),
        _ => false,
    }
}

#[cfg(not(any(target_os = "windows", target_os = "macos")))]
pub fn select_mode(_mode: &str, _window: &dyn warpui::platform::Window) -> bool {
    false
}

/// 맥 `select_mode` 가 고를 입력 소스(순수 함수 — 시험이 OS 없이 잰다).
///
/// `sources` 는 켜져 있고 고를 수 있는 키보드 입력 소스의 `(ID, ASCII 를 치는가)` 차례다.
/// `preferred` 는 그 방향에서 사용자가 마지막으로 쓴 소스다 — 한글이면 앱이 마지막으로 본
/// 한국어 소스(두벌식·세벌식 중 쓰던 것), 영문이면 OS 가 아는 마지막 ASCII 자판이다. 그것이
/// 목록에 있고 방향이 맞으면 그것을, 아니면 방향이 맞는 첫 소스를 고른다. 영문 쪽은 ASCII 를
/// 치는 자판만 고른다(한국어 입력기의 영문 모드 따위로 가지 않는다).
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
fn choose_source<'a>(
    sources: &'a [(String, bool)],
    target_korean: bool,
    preferred: Option<&str>,
) -> Option<&'a str> {
    let fits = |(id, ascii): &(String, bool)| {
        let korean = base::ime_source::is_korean(Some(id));
        if target_korean { korean } else { *ascii && !korean }
    };
    preferred
        .and_then(|want| sources.iter().find(|s| s.0 == want && fits(s)))
        .or_else(|| sources.iter().find(|s| fits(s)))
        .map(|(id, _)| id.as_str())
}
