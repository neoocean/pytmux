//! macOS 화면 낭독기 **텍스트 영역** 배선(pytmux-795 S3·S4) — 활성 패널의 보이는 글을
//! 호스트 뷰(`warpui` 의 `host_view.m`)가 NSAccessibility 텍스트 영역 프로토콜로 내놓게 한다.
//!
//! # 모양
//!
//! - 모형은 순수 함수 [`base::a11y_text::TextArea`] 가 짓는다(행 → 글 · 줄 ↔ 위치 · 커서 →
//!   삽입점 · 범위 → 칸 사각형, 전부 UTF-16). 여기는 그 모형을 **창마다 한 벌** 쥐고(스레드
//!   지역 — 아래) C 함수 여섯으로 내놓는 자리다.
//! - 세션 뷰가 pump 마다 [`publish_window`] 로 제 창의 모형을 갈아 끼운다(판이 떠 있거나 활성
//!   패널 화면이 없으면 `None` — 그때 호스트 뷰는 상류 그대로 군다). 칸 크기와 패널 첫 칸의
//!   자리([`base::a11y_text::CellGeometry`])도 함께 받는다 — `accessibilityFrameForRange:`(VoiceOver
//!   커서 테두리)가 그것으로 답한다(S4).
//! - 호스트 뷰는 처음 publish 때 한 번 등록되는 함수 포인터(`pytmux_set_a11y_text_area`)로
//!   이 함수들을 부른다. **상류 수정은 `host_view.m` 의 접근성 절 한 곳**이고
//!   `client/PROVENANCE.md` §1 에 적혀 있다. 재임포트가 그 훅을 조용히 떨어뜨리지 않게
//!   아래 시험(`host_view_keeps_the_pytmux_text_area_hook`)이 그 파일을 읽어 잰다.
//!
//! # 창마다 (S4)
//!
//! 호스트 뷰는 부를 때마다 **제 창(`self.window`)** 을 불투명한 열쇠로 넘긴다. 이쪽은 창마다
//! 항목(`WindowId` · 그 창의 `NSWindow` 주소 · 모형 · 통지 박자)을 쥐고, 열쇠가 맞는 항목으로만
//! 답한다 — 창이 여럿이어도(pytmux-794 다중 창 · 퀵 터미널) 각 창은 **제 패널 글**을 읽힌다.
//!
//! `WindowId` ↔ `NSWindow` 짝은 **그 창이 키 창일 때** 적는다: 그 순간 `active_window()` 가 내
//! 창이면 AppKit 의 키 창이 곧 내 `NSWindow` 다(둘 다 같은 메인 스레드에서 같은 순간에 묻는다).
//! 한 번도 키 창이 된 적 없는 창은 짝이 없어 `NULL` — 호스트 뷰는 상류 동작으로 물러난다(틀린
//! 창의 글을 내지 않는다). 닫힌 창의 항목은 다음 publish 가 살아 있는 창 목록으로 거둔다 —
//! 놓인 창의 주소를 새 창이 받는 경우도 짝을 새로 적을 때 옛 항목에서 떼어 낸다.
//!
//! # 통지 (S4)
//!
//! 낭독기는 값이 바뀐 것을 스스로 모른다. publish 가 앞 모형과 견줘([`Change::between`]) 글이
//! 바뀌었으면 `NSAccessibilityValueChangedNotification`, 삽입점이 움직였으면
//! `…SelectedTextChangedNotification` 을 호스트 뷰에 보낸다(`pytmux_a11y_text_area_changed`).
//! **키 창만**(앱에 키 창이 없을 때는 각 창이 — [`should_publish`] 와 같은 판정) 보내고, 같은
//! 모형이면 아무것도 안 보내며, 박자([`NotifyThrottle`] · 250ms)에 한 번으로 모은다. pump 는 메인 스레드라 통지도 메인 스레드에서 나간다(ObjC 쪽은 아니면 메인
//! 큐로 다시 보낸다).
//!
//! # 왜 스레드 지역인가
//!
//! AppKit 의 접근성 질의와 warpui 의 앱 루프(= 세션 뷰 pump)는 둘 다 **메인 스레드**다.
//! 그래서 모형을 메인 스레드 지역에 두면 잠금 없이 같은 값을 보고, 질의 도중에 모형이 바뀔
//! 일이 없다(같은 스레드에서 차례로 돈다). 다른 스레드에서 묻는 일이 생기면 그 스레드에는
//! 모형이 없으니 `NULL` → 호스트 뷰는 상류 동작으로 물러난다(틀린 값을 내지 않는다).
//!
//! ⚠ 이 상자(Windows)에서는 ObjC 쪽을 컴파일도 실행도 못 한다. 맥 빌드는 GitHub CI
//! (`rust.yml` 의 `macos-latest` · `cargo build --workspace`)가 하고, VoiceOver 로 실제로
//! 듣는 것은 사람 몫이다. 다른 OS 에서는 모형만 갱신되고 아무 데도 안 이어진다.

use std::cell::RefCell;
use std::ffi::c_void;

use base::a11y_text::{CellGeometry, Change, NotifyThrottle, TextArea};
use warpui::WindowId;

/// 창 하나가 내놓는 것 — 글 모형과 (잴 수 있었으면) 칸 자리.
#[derive(Debug, Clone)]
pub(crate) struct Published {
    pub area: TextArea,
    /// 패널 첫 칸의 뷰 안 자리와 칸 크기. 첫 프레임 전이라 못 쟀으면 `None` —
    /// 그때 `accessibilityFrameForRange:` 는 빈 사각형이다(짐작하지 않는다).
    pub geometry: Option<CellGeometry>,
}

/// 창 하나의 항목.
struct Entry {
    window: WindowId,
    /// 그 창의 `NSWindow` 주소(호스트 뷰가 넘기는 열쇠). 0 = 아직 모른다.
    native: usize,
    current: Option<Published>,
    throttle: NotifyThrottle,
}

thread_local! {
    static WINDOWS: RefCell<Vec<Entry>> = const { RefCell::new(Vec::new()) };
}

#[cfg(test)]
thread_local! {
    /// 마지막으로 내놓은 창 — 시험 도우미(`current_text` 등)가 읽는다.
    static LAST: std::cell::Cell<Option<WindowId>> = const { std::cell::Cell::new(None) };
    /// 보낸 통지 — 호출부 오라클이 읽는다.
    static POSTED: RefCell<Vec<(WindowId, Change)>> = const { RefCell::new(Vec::new()) };
}

/// 상류 `host_view.m` 에 우리가 더한 등록 함수의 C 원형 — 아래 `extern` 선언과 **같은
/// 모양**이어야 한다. 시험이 그 파일에 이 글이 그대로 있는지 잰다.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
pub(crate) const HOOK_PROTOTYPE: &str = "void pytmux_set_a11y_text_area(\
const unichar *(*text)(const void *, NSUInteger *), \
NSUInteger (*insertion)(const void *), \
NSUInteger (*lineForIndex)(const void *, NSUInteger), \
NSRange (*rangeForLine)(const void *, NSUInteger), \
const unichar *(*stringForRange)(const void *, NSUInteger, NSUInteger, NSUInteger *), \
NSRect (*frameForRange)(const void *, NSUInteger, NSUInteger))";

/// 통지 함수의 C 원형(`changes` 비트 = [`Change::bits`]) — 같은 이유로 글로 잰다.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
pub(crate) const CHANGED_PROTOTYPE: &str =
    "void pytmux_a11y_text_area_changed(const void *window, NSUInteger changes)";

/// `NSRange` 와 같은 배치(`NSUInteger location, length`).
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct NsRange {
    pub location: usize,
    pub length: usize,
}

/// `NSRect`(`CGRect` — `{{x, y}, {width, height}}`, 64비트에서 `double` 넷)와 같은 배치.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct NsRect {
    pub x: f64,
    pub y: f64,
    pub width: f64,
    pub height: f64,
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
const NS_ZERO_RECT: NsRect = NsRect {
    x: 0.0,
    y: 0.0,
    width: 0.0,
    height: 0.0,
};

/// `NSNotFound`(= `NSIntegerMax`).
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
pub(crate) const NS_NOT_FOUND: usize = isize::MAX as usize;

#[cfg(target_os = "macos")]
unsafe extern "C" {
    fn pytmux_set_a11y_text_area(
        text: extern "C" fn(*const c_void, *mut usize) -> *const u16,
        insertion: extern "C" fn(*const c_void) -> usize,
        line_for_index: extern "C" fn(*const c_void, usize) -> usize,
        range_for_line: extern "C" fn(*const c_void, usize) -> NsRange,
        string_for_range: extern "C" fn(*const c_void, usize, usize, *mut usize) -> *const u16,
        frame_for_range: extern "C" fn(*const c_void, usize, usize) -> NsRect,
    );
    #[cfg_attr(test, allow(dead_code))] // 시험 이진은 AppKit 에 통지하지 않는다(`post`)
    fn pytmux_a11y_text_area_changed(window: *const c_void, changes: usize);
}

/// 창 `window` 의 모형을 갈아 끼우고, 바뀌었으면([`should_publish`] · 박자에 한 번) 낭독기에
/// 알린다. 세션 뷰 pump 가 부른다 — `active` 는 `ctx.windows().active_window()`, `alive` 는
/// 살아 있는 창 전부(닫힌 창의 항목을 거둔다).
pub(crate) fn publish_window(
    window: WindowId,
    active: Option<WindowId>,
    alive: &[WindowId],
    model: Option<Published>,
    now_ms: u64,
) {
    register_once();
    // 내 창이 키 창인 이 순간에만 AppKit 의 키 창이 곧 내 `NSWindow` 다.
    let native = if active == Some(window) {
        key_native_window()
    } else {
        None
    };
    let notify = should_publish(active, window);
    if let Some((native, change)) = update(window, notify, native, Some(alive), model, now_ms) {
        post(window, native, change);
    }
}

/// [`publish_window`] 의 OS 없는 절반 — 항목을 갈아 끼우고, 지금 알릴 것이 있으면
/// `(NSWindow 주소, 변화)` 를 돌려준다. `native` 는 이 창의 `NSWindow` 주소를 새로 알았을 때만.
fn update(
    window: WindowId,
    notify: bool,
    native: Option<usize>,
    alive: Option<&[WindowId]>,
    model: Option<Published>,
    now_ms: u64,
) -> Option<(usize, Change)> {
    #[cfg(test)]
    LAST.with(|l| l.set(Some(window)));
    WINDOWS.with(|w| {
        let Ok(mut list) = w.try_borrow_mut() else {
            return None;
        };
        if let Some(alive) = alive {
            list.retain(|e| e.window == window || alive.contains(&e.window));
        }
        let native = native.filter(|&n| n != 0);
        if let Some(n) = native {
            // 놓인 창의 주소를 새 창이 받았으면 옛 항목의 짝을 뗀다 — 남의 글을 내지 않게.
            for e in list.iter_mut().filter(|e| e.window != window && e.native == n) {
                e.native = 0;
            }
        }
        let at = match list.iter().position(|e| e.window == window) {
            Some(at) => at,
            None => {
                list.push(Entry {
                    window,
                    native: 0,
                    current: None,
                    throttle: NotifyThrottle::new(NotifyThrottle::DEFAULT_INTERVAL_MS),
                });
                list.len() - 1
            }
        };
        let entry = &mut list[at];
        if let Some(n) = native {
            entry.native = n;
        }
        let change = Change::between(
            entry.current.as_ref().map(|p| &p.area),
            model.as_ref().map(|p| &p.area),
        );
        entry.current = model;
        if !notify {
            return None; // 남의 창이 키 창이면 알리지 않는다 — 낭독기는 키 창의 요소를 읽는다
        }
        let due = entry.throttle.offer(change, now_ms);
        (!due.is_empty()).then_some((entry.native, due))
    })
}

/// 호스트 뷰에 통지를 보낸다(맥 · 시험 이진 밖). 주소를 아직 모르면 보낼 곳이 없다.
fn post(window: WindowId, native: usize, change: Change) {
    #[cfg(test)]
    POSTED.with(|p| p.borrow_mut().push((window, change)));
    #[cfg(all(target_os = "macos", not(test)))]
    {
        if native != 0 {
            // SAFETY: `native` 는 이 메인 스레드에서 (이 창이 키 창일 때) 읽은 살아 있는 창의
            // `NSWindow` 주소다 — 닫힌 창의 항목은 `update` 가 살아 있는 창 목록으로 거둔다.
            // ObjC 쪽은 그 창의 내용 뷰가 호스트 뷰일 때만 통지한다.
            unsafe { pytmux_a11y_text_area_changed(native as *const c_void, change.bits()) };
        }
    }
    let _ = (window, native, change);
}

/// 지금 AppKit 의 키 창 주소(맥 · 시험 이진 밖). 시험 이진은 AppKit 을 안 건드린다 —
/// 시험 스레드는 메인 스레드가 아니다.
#[cfg(all(target_os = "macos", not(test)))]
fn key_native_window() -> Option<usize> {
    let window = warpui::platform::mac::Window::key_window()?;
    let ptr: *const _ = &*window;
    Some(ptr as usize)
}

#[cfg(not(all(target_os = "macos", not(test))))]
fn key_native_window() -> Option<usize> {
    None
}

/// 이 창이 낭독기에 알려도 되나 — 키 창이거나, 앱에 키 창이 없을 때(앱이 뒤에 있을 때는
/// 누가 알려도 읽히지 않는다 — 다시 앞으로 오면 키 창만 알린다). S3 에서는 «내놓아도 되나»
/// 였고(그때는 자리가 하나였다), S4 부터 모형은 창마다 늘 내놓고 이 판정은 통지에만 쓴다.
pub(crate) fn should_publish<W: PartialEq>(active: Option<W>, mine: W) -> bool {
    match active {
        Some(active) => active == mine,
        None => true,
    }
}

/// ⚠ S3 모양 호환 — 세션 뷰가 S4 의 [`publish_window`] 로 옮겨 갈 때까지 빌드를 지킨다
/// (그 줄을 가진 `session_view.rs` 를 이 CL 이 쥐지 못했다 — 옮겨 간 뒤에는 부르는 곳이 없어
/// 지워도 된다). 창을 모르는 publish: 키 창의 주소로 짝짓고 통지는 하지 않는다(S3 동작 그대로
/// + 창별 열쇠).
#[allow(dead_code)]
pub(crate) fn publish(area: Option<TextArea>) {
    register_once();
    let model = area.map(|area| Published { area, geometry: None });
    update(legacy_window(), false, key_native_window(), None, model, 0);
}

/// [`publish`](S3 호환)가 쓰는 자리 — 실제 창 번호와 겹치지 않는다(번호는 0 부터 올라간다).
#[allow(dead_code)]
fn legacy_window() -> WindowId {
    WindowId::from_usize(usize::MAX)
}

fn register_once() {
    #[cfg(target_os = "macos")]
    {
        static ONCE: std::sync::Once = std::sync::Once::new();
        ONCE.call_once(|| {
            // SAFETY: `host_view.m` 의 등록 함수는 포인터 여섯을 정적 변수에 적기만 한다.
            // 넘기는 함수들은 'static 이고 C ABI 이며 패닉하지 않는다.
            unsafe {
                pytmux_set_a11y_text_area(
                    ffi_text,
                    ffi_insertion,
                    ffi_line_for_index,
                    ffi_range_for_line,
                    ffi_string_for_range,
                    ffi_frame_for_range,
                );
            }
        });
    }
}

/// 열쇠(`NSWindow` 주소)가 맞는 창의 모형을 빌려 `f` 를 돌린다. 열쇠가 `NULL` 이거나, 그 창의
/// 모형이 없거나, 빌릴 수 없으면 `None`.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
fn with_window<R>(key: *const c_void, f: impl FnOnce(&Published) -> R) -> Option<R> {
    if key.is_null() {
        return None;
    }
    let key = key as usize;
    WINDOWS.with(|w| {
        let list = w.try_borrow().ok()?;
        let entry = list.iter().find(|e| e.native != 0 && e.native == key)?;
        entry.current.as_ref().map(f)
    })
}

/// 글 전체 — 없으면 `NULL`(호스트 뷰는 상류 동작으로 물러난다).
///
/// 돌려주는 포인터는 모형의 버퍼를 가리키고 **다음 publish 까지** 유효하다. 호스트 뷰는
/// 받자마자 `NSString` 으로 복사하고, 그 사이에 같은 (메인) 스레드의 pump 가 끼어들 수 없다.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_text(window: *const c_void, length: *mut usize) -> *const u16 {
    with_window(window, |p| {
        if !length.is_null() {
            // SAFETY: 호출자(`host_view.m`)가 지역 변수의 주소를 준다.
            unsafe { *length = p.area.len() };
        }
        p.area.utf16().as_ptr()
    })
    .unwrap_or(std::ptr::null())
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_insertion(window: *const c_void) -> usize {
    with_window(window, |p| p.area.insertion()).unwrap_or(0)
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_line_for_index(window: *const c_void, index: usize) -> usize {
    with_window(window, |p| p.area.line_for_index(index)).unwrap_or(0)
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_range_for_line(window: *const c_void, line: usize) -> NsRange {
    with_window(window, |p| p.area.range_for_line(line))
        .flatten()
        .map(|(location, length)| NsRange { location, length })
        .unwrap_or(NsRange {
            location: NS_NOT_FOUND,
            length: 0,
        })
}

/// 범위의 글 — 범위가 글 밖이면 `NULL`(AppKit 의 `substringWithRange:` 라면 예외다).
/// 포인터 수명은 [`ffi_text`] 와 같다.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_string_for_range(
    window: *const c_void,
    location: usize,
    length: usize,
    out_length: *mut usize,
) -> *const u16 {
    with_window(window, |p| {
        p.area.slice(location, length).map(|s| {
            if !out_length.is_null() {
                // SAFETY: 위와 같다.
                unsafe { *out_length = s.len() };
            }
            s.as_ptr()
        })
    })
    .flatten()
    .unwrap_or(std::ptr::null())
}

/// 범위의 **뷰 좌표** 사각형(왼쪽 위 원점 · y 는 아래로 · 논리 점) — 화면 좌표로 옮기는 것은
/// 호스트 뷰의 몫이다. 모형·칸 자리가 없거나 범위가 글 밖이면 빈 사각형(`NSZeroRect`).
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_frame_for_range(window: *const c_void, location: usize, length: usize) -> NsRect {
    with_window(window, |p| {
        let geometry = p.geometry?;
        p.area.frame_for_range(location, length, &geometry)
    })
    .flatten()
    .map(|f| NsRect {
        x: f.x,
        y: f.y,
        width: f.width,
        height: f.height,
    })
    .unwrap_or(NS_ZERO_RECT)
}

/// 시험용 — 마지막으로 내놓은 창의 글.
#[cfg(test)]
pub(crate) fn current_text() -> Option<String> {
    with_last(|p| p.area.text())
}

/// 시험용 — 마지막으로 내놓은 창의 삽입점(UTF-16).
#[cfg(test)]
pub(crate) fn current_insertion() -> Option<usize> {
    with_last(|p| p.area.insertion())
}

/// 시험용 — 마지막으로 내놓은 창의 칸 자리.
#[cfg(test)]
pub(crate) fn current_geometry() -> Option<CellGeometry> {
    with_last(|p| p.geometry).flatten()
}

#[cfg(test)]
fn with_last<R>(f: impl FnOnce(&Published) -> R) -> Option<R> {
    let window = LAST.with(std::cell::Cell::get)?;
    WINDOWS.with(|w| {
        let list = w.borrow();
        list.iter().find(|e| e.window == window)?.current.as_ref().map(f)
    })
}

/// 시험용 — 보낸 통지를 꺼낸다(꺼내면 비워진다).
#[cfg(test)]
pub(crate) fn take_posted() -> Vec<(WindowId, Change)> {
    POSTED.with(|p| std::mem::take(&mut *p.borrow_mut()))
}

/// 시험용 — 이 스레드의 항목·통지 기록을 비운다.
#[cfg(test)]
pub(crate) fn clear_for_test() {
    WINDOWS.with(|w| w.borrow_mut().clear());
    LAST.with(|l| l.set(None));
    POSTED.with(|p| p.borrow_mut().clear());
}

#[cfg(test)]
mod tests {
    use super::*;

    fn area(rows: &[&str], cursor: Option<(usize, usize)>) -> TextArea {
        let rows: Vec<String> = rows.iter().map(|r| (*r).to_owned()).collect();
        TextArea::from_rows(&rows, cursor, proto::compose::char_cells)
    }

    fn model(rows: &[&str], cursor: Option<(usize, usize)>) -> Option<Published> {
        Some(Published {
            area: area(rows, cursor),
            geometry: None,
        })
    }

    fn key(n: usize) -> *const c_void {
        n as *const c_void
    }

    fn read(ptr: *const u16, len: usize) -> String {
        assert!(!ptr.is_null());
        // SAFETY: 시험 스레드의 모형 버퍼 — 다음 publish 전이다.
        String::from_utf16_lossy(unsafe { std::slice::from_raw_parts(ptr, len) })
    }

    fn text_of(k: usize) -> Option<String> {
        let mut len = 0usize;
        let ptr = ffi_text(key(k), &mut len);
        (!ptr.is_null()).then(|| read(ptr, len))
    }

    const A: usize = 0x1000;
    const B: usize = 0x2000;

    /// C 함수 여섯이 열쇠가 맞는 창의 모형을 그대로 내놓고, 모형이 없거나 열쇠가 틀리면
    /// «상류로 물러나라»(`NULL`·`NSNotFound`·`NSZeroRect`)를 준다.
    /// 뮤테이션: `ffi_range_for_line` 이 `NSNotFound` 대신 (0,0) 을 주면 · `ffi_string_for_range` 가
    /// 범위 검사 없이 자르면 · `with_window` 가 열쇠를 안 보면 떨어진다.
    #[test]
    fn ffi_functions_answer_from_the_published_model() {
        clear_for_test();
        let w = WindowId::from_usize(1);
        update(w, true, Some(A), None, model(&["$ ls", "한글", "$ "], Some((2, 2))), 0);
        let k = key(A);
        assert_eq!(text_of(A).as_deref(), Some("$ ls\n한글\n$"));
        assert_eq!(ffi_insertion(k), 9, "커서(2칸, 행 2)는 '$' 뒤 = 글 끝");
        assert_eq!(ffi_line_for_index(k, ffi_insertion(k)), 2);
        assert_eq!(ffi_line_for_index(k, 5), 1);
        assert_eq!(ffi_range_for_line(k, 1), NsRange { location: 5, length: 3 });
        assert_eq!(ffi_range_for_line(k, 3), NsRange { location: NS_NOT_FOUND, length: 0 });
        let mut out = 0usize;
        let s = ffi_string_for_range(k, 5, 2, &mut out);
        assert_eq!(read(s, out), "한글");
        assert!(ffi_string_for_range(k, 8, 5, &mut out).is_null(), "글 밖 범위가 NULL 이 아니다");
        assert!(ffi_string_for_range(k, usize::MAX, 2, &mut out).is_null());

        // 열쇠가 없거나 남의 것이면 아무것도 안 내놓는다.
        assert_eq!(text_of(0), None, "NULL 열쇠에 글을 내놓았다");
        assert_eq!(text_of(B), None, "모르는 창에 글을 내놓았다");
        assert_eq!(ffi_range_for_line(key(B), 0).location, NS_NOT_FOUND);
        assert_eq!(ffi_insertion(key(B)), 0);

        update(w, true, None, None, None, 0);
        assert_eq!(text_of(A), None, "모형이 없는데 글을 내놓았다");
        assert_eq!(ffi_range_for_line(k, 0).location, NS_NOT_FOUND);
        assert!(ffi_string_for_range(k, 0, 0, &mut out).is_null());
    }

    /// `accessibilityFrameForRange:` 의 Rust 절반 — 범위 → 칸 합집합 → 뷰 좌표. 칸 자리를 못
    /// 쟀거나 범위가 글 밖이면 `NSZeroRect`.
    /// 뮤테이션: 칸 자리(`geometry`)를 안 쓰면 · 범위를 줄 단위로만 재면 떨어진다.
    #[test]
    fn frame_for_range_is_the_cell_union_in_view_points() {
        clear_for_test();
        let w = WindowId::from_usize(1);
        let geometry = CellGeometry {
            left: 4.0,
            top: 30.0,
            cell_w: 8.0,
            cell_h: 16.0,
        };
        let published = Published {
            area: area(&["$ ls", "한글x"], Some((0, 1))),
            geometry: Some(geometry),
        };
        update(w, true, Some(A), None, Some(published), 0);
        let k = key(A);
        // "한글" = 유닛 5..7 = 줄 1 · 칸 0..4
        assert_eq!(
            ffi_frame_for_range(k, 5, 2),
            NsRect { x: 4.0, y: 46.0, width: 32.0, height: 16.0 }
        );
        // 두 줄: 줄 0 칸 2..4 ∪ 줄 1 칸 0..2 → 칸 0..4 × 두 줄
        assert_eq!(
            ffi_frame_for_range(k, 2, 4),
            NsRect { x: 4.0, y: 30.0, width: 32.0, height: 32.0 }
        );
        // 삽입점(빈 범위) = 한 칸
        assert_eq!(
            ffi_frame_for_range(k, 5, 0),
            NsRect { x: 4.0, y: 46.0, width: 8.0, height: 16.0 }
        );
        assert_eq!(ffi_frame_for_range(k, 99, 1), NS_ZERO_RECT, "글 밖 범위");
        assert_eq!(ffi_frame_for_range(key(B), 0, 1), NS_ZERO_RECT, "모르는 창");
        // 칸 자리를 못 쟀으면 짐작하지 않는다.
        update(w, true, None, None, model(&["$ ls"], None), 0);
        assert_eq!(ffi_frame_for_range(k, 0, 1), NS_ZERO_RECT, "칸 자리 없이 사각형을 지어냈다");
    }

    /// ★ 창마다 제 모형 — 창 둘이 다른 글을 내놓으면 각 호스트 뷰는 제 창의 글을 읽힌다.
    /// 키 창이 아닌 창도 제 모형을 갱신하고(짝은 키 창이었을 때 적은 것), 닫힌 창은 거둬지며,
    /// 놓인 주소를 새 창이 받으면 옛 창의 짝은 떨어진다.
    /// 뮤테이션: 항목을 창 하나로 되돌리면(마지막 publish 가 이기면) · 살아 있는 창으로 안
    /// 거두면 · 주소 재사용 때 옛 짝을 안 떼면 떨어진다.
    #[test]
    fn each_window_answers_from_its_own_model() {
        clear_for_test();
        let (w1, w2, w3) = (WindowId::from_usize(1), WindowId::from_usize(2), WindowId::from_usize(3));
        let all = [w1, w2, w3];
        // w1 이 키 창일 때 짝(A)을 적고, w2 가 키 창일 때 짝(B)을 적는다.
        update(w1, true, Some(A), Some(&all), model(&["one"], None), 0);
        update(w2, true, Some(B), Some(&all), model(&["two"], None), 0);
        assert_eq!(text_of(A).as_deref(), Some("one"), "창 1 의 호스트 뷰가 남의 글을 읽힌다");
        assert_eq!(text_of(B).as_deref(), Some("two"));
        // w1 은 이제 키 창이 아니다 — 그래도 제 글을 갱신한다(짝은 그대로).
        update(w1, false, None, Some(&all), model(&["one more"], None), 10);
        assert_eq!(text_of(A).as_deref(), Some("one more"));
        assert_eq!(text_of(B).as_deref(), Some("two"), "다른 창의 publish 가 창 2 를 덮었다");
        // 한 번도 키 창이 아니었던 창은 짝이 없다 — 아무 열쇠로도 안 읽힌다.
        update(w3, false, None, Some(&all), model(&["three"], None), 10);
        assert_eq!(text_of(A).as_deref(), Some("one more"));
        // 창 2 가 닫혔다 — 다음 publish 가 거둔다.
        update(w1, false, None, Some(&[w1, w3]), model(&["one more"], None), 20);
        assert_eq!(text_of(B), None, "닫힌 창의 글을 아직 내놓는다");
        // 창 1 의 주소를 창 3 이 받았다(놓인 창 주소 재사용 꼴) — 이제 A 는 창 3 의 글이다.
        update(w3, true, Some(A), Some(&[w1, w3]), model(&["three"], None), 30);
        assert_eq!(text_of(A).as_deref(), Some("three"), "주소를 새로 받은 창의 글이 아니다");
    }

    /// ★ 호출부 오라클(publish_window) — 키 창의 글이 바뀌면 값 통지, 삽입점이 움직이면 선택
    /// 통지, **같은 모형이면 아무것도** 안 보낸다. 박자 안의 변화는 모였다가 박자 뒤 한 번에,
    /// 키 창이 아니면 보내지 않는다.
    /// 뮤테이션: `publish_window` 의 `post` 호출을 지우면 · 변화 비교를 빼고 늘 보내면 ·
    /// 박자를 빼면 · 키 창 판정을 빼면 떨어진다.
    #[test]
    fn publish_window_posts_only_on_change() {
        clear_for_test();
        let (w, other) = (WindowId::from_usize(7), WindowId::from_usize(8));
        let alive = [w, other];
        let c = |value, selection| Change { value, selection };
        publish_window(w, Some(w), &alive, model(&["$ l"], Some((3, 0))), 0);
        assert_eq!(take_posted(), vec![(w, c(true, true))], "첫 모형을 알리지 않았다");
        publish_window(w, Some(w), &alive, model(&["$ l"], Some((3, 0))), 1000);
        assert_eq!(take_posted(), vec![], "같은 모형인데 또 알렸다");
        publish_window(w, Some(w), &alive, model(&["$ ls"], Some((4, 0))), 2000);
        assert_eq!(take_posted(), vec![(w, c(true, true))], "글이 바뀌었는데 안 알렸다");
        publish_window(w, Some(w), &alive, model(&["$ ls"], Some((1, 0))), 3000);
        assert_eq!(take_posted(), vec![(w, c(false, true))], "삽입점만 움직였는데 값까지 알렸다");
        // 박자 안: 모았다가 박자 뒤 첫 publish 에서 한 번.
        publish_window(w, Some(w), &alive, model(&["$ ls x"], Some((1, 0))), 3100);
        publish_window(w, Some(w), &alive, model(&["$ ls x"], Some((2, 0))), 3200);
        assert_eq!(take_posted(), vec![], "박자 안에 알렸다");
        publish_window(w, Some(w), &alive, model(&["$ ls x"], Some((2, 0))), 3300);
        assert_eq!(take_posted(), vec![(w, c(true, true))], "모아 둔 변화가 박자 뒤에 안 나갔다");
        // 남의 창이 키 창이면 알리지 않는다 — 모형은 갱신한다.
        publish_window(w, Some(other), &alive, model(&["changed"], None), 5000);
        assert_eq!(take_posted(), vec![], "키 창이 아닌데 알렸다");
        assert_eq!(current_text().as_deref(), Some("changed"), "키 창이 아니어도 모형은 갱신한다");
        // 앱에 키 창이 없으면(앱이 뒤) 각 창이 제 것을 알린다 — `should_publish` 와 같은 판정.
        publish_window(w, None, &alive, model(&["changed again"], None), 6000);
        assert_eq!(take_posted(), vec![(w, c(true, true))], "키 창이 없을 때 알리지 않았다");
    }

    /// 알려도 되나 — 키 창이면 · 앱에 키 창이 없으면. 남의 창이 키 창이면 아니다.
    #[test]
    fn only_the_key_window_notifies() {
        let table = [(Some(1), 1, true), (Some(2), 1, false), (None, 1, true)];
        for (active, mine, want) in table {
            assert_eq!(should_publish(active, mine), want, "키 창 {active:?} · 내 창 {mine}");
        }
    }

    /// S3 호환 문(`publish`)이 세션 뷰가 옮겨 가기 전까지 S3 처럼 군다(통지 없음).
    #[test]
    fn legacy_publish_keeps_the_s3_shape() {
        clear_for_test();
        publish(Some(area(&["x"], None)));
        assert_eq!(current_text().as_deref(), Some("x"));
        assert_eq!(take_posted(), vec![], "호환 문은 통지하지 않는다");
        publish(None);
        assert_eq!(current_text(), None);
    }

    fn flat(s: &str) -> String {
        s.split_whitespace().collect::<Vec<_>>().join(" ")
    }

    /// `src` 에서 `head` 로 시작하는 정의의 몸(다음 줄머리 `}` 까지).
    fn body<'a>(src: &'a str, head: &str) -> &'a str {
        let at = src
            .find(head)
            .unwrap_or_else(|| panic!("host_view.m 에 `{head}` 가 없다 — 훅이 빠졌다"));
        let end = src[at..].find("\n}").map(|e| at + e).unwrap_or(src.len());
        &src[at..end]
    }

    /// ★ 재임포트 오라클 — 상류 `host_view.m` 에 더한 훅이 그대로 있나(PROVENANCE §1).
    /// 상류를 다시 가져오면 이 파일이 덮이고, 그러면 ObjC 쪽 접근성은 조용히 «빈 텍스트
    /// 영역» 으로 돌아간다(맥에서 링크가 깨지는 것은 `pytmux_set_a11y_text_area`·
    /// `pytmux_a11y_text_area_changed` 가 사라질 때뿐이다 — 메서드 위임이 빠지면 아무것도 안
    /// 깨진다). 그래서 등록·통지 원형과, 메서드마다 **제 창 열쇠로** 위임하는지를 글로 잰다.
    #[test]
    fn host_view_keeps_the_pytmux_text_area_hook() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../warpui/src/platform/mac/objc/host_view.m"
        );
        let src = std::fs::read_to_string(path).expect("host_view.m 을 못 읽었다");
        let src = src.replace("\r\n", "\n");
        let all = flat(&src);
        for proto in [HOOK_PROTOTYPE, CHANGED_PROTOTYPE] {
            assert!(
                all.contains(&flat(proto)),
                "host_view.m 에 원형이 없거나 Rust 쪽 선언과 다르다 — PROVENANCE §1 pytmux-795 S3·S4 를 다시 적용할 것\n기대: {proto}"
            );
        }
        assert!(src.contains("pytmux-795 S3"), "훅 표식(주석)이 사라졌다");
        // 열쇠 = 이 뷰의 창(S4) — 창마다 제 모형을 읽힌다.
        assert!(
            body(&src, "static const void *pytmux_a11y_key(").contains("[view window]"),
            "열쇠가 뷰의 창이 아니다 — 창이 여럿이면 남의 글을 읽힌다"
        );
        // 위임하는 메서드 — 하나라도 빠지면 그 질의는 상류 기본값(빈 글)으로 돌아간다.
        for (method, delegate) in [
            ("- (id)accessibilityValue", "pytmux_a11y_string(pytmux_a11y_key(self))"),
            ("- (NSString *)accessibilityLabel", "pytmux_a11y_has_text(pytmux_a11y_key(self))"),
            ("- (NSInteger)accessibilityNumberOfCharacters", "pytmuxA11yText(pytmux_a11y_key(self),"),
            ("- (NSRange)accessibilityVisibleCharacterRange", "accessibilityNumberOfCharacters"),
            ("- (NSInteger)accessibilityInsertionPointLineNumber", "pytmuxA11yLineForIndex(key, pytmuxA11yInsertion(key))"),
            ("- (NSRange)accessibilitySelectedTextRange", "pytmuxA11yInsertion(key)"),
            ("- (NSInteger)accessibilityLineForIndex:(NSInteger)index", "pytmuxA11yLineForIndex(key,"),
            ("- (NSRange)accessibilityRangeForLine:(NSInteger)line", "pytmuxA11yRangeForLine(key,"),
            ("- (NSString *)accessibilityStringForRange:(NSRange)range", "pytmuxA11yStringForRange(key,"),
            ("- (NSAttributedString *)accessibilityAttributedStringForRange:(NSRange)range", "accessibilityStringForRange:range"),
            ("- (NSRect)accessibilityFrameForRange:(NSRange)range", "pytmuxA11yFrameForRange(key,"),
        ] {
            assert!(
                body(&src, method).contains(delegate),
                "`{method}` 가 우리 모형에 위임하지 않는다(`{delegate}` 없음)"
            );
        }
        // 사각형: 모형은 왼쪽 위 원점(y 아래로) → 뒤집히지 않은 뷰 → 창 → 화면(S4).
        let frame = body(&src, "- (NSRect)accessibilityFrameForRange:(NSRange)range");
        for step in [
            "NSHeight(self.bounds) - NSMaxY(rect)",
            "[self convertRect:rect toView:nil]",
            "[self.window convertRectToScreen:",
        ] {
            assert!(frame.contains(step), "`accessibilityFrameForRange:` 에 `{step}` 가 없다");
        }
        // 통지: 값·삽입점 둘 다, 메인 스레드에서(S4).
        let changed = body(&src, "void pytmux_a11y_text_area_changed(");
        for need in ["[NSThread isMainThread]", "dispatch_get_main_queue()"] {
            assert!(changed.contains(need), "통지가 메인 스레드를 지키지 않는다(`{need}` 없음)");
        }
        let post = body(&src, "static void pytmux_a11y_post_changes(");
        for need in [
            "NSAccessibilityValueChangedNotification",
            "NSAccessibilitySelectedTextChangedNotification",
        ] {
            assert!(post.contains(need), "통지 `{need}` 를 보내지 않는다");
        }
    }

    /// 호출부 오라클(맥 배선 글) — 시험 이진은 AppKit 에 통지하지 않으므로(`post` 의
    /// `cfg(not(test))`) 맥 경로의 호출이 남아 있는지를 글로 잰다.
    /// 뮤테이션: `post` 에서 `pytmux_a11y_text_area_changed` 호출을 지우면 · `publish_window` 가
    /// 키 창 주소를 안 읽으면 떨어진다.
    #[test]
    fn mac_path_still_calls_into_the_host_view() {
        let src = include_str!("a11y_text_area.rs").replace("\r\n", "\n");
        let code = |head: &str| -> String {
            let at = src.find(head).unwrap_or_else(|| panic!("`{head}` 가 없다"));
            let end = src[at..].find("\n}\n").map(|e| at + e).unwrap_or(src.len());
            src[at..end]
                .lines()
                .filter(|l| !l.trim_start().starts_with("//"))
                .collect::<Vec<_>>()
                .join("\n")
        };
        assert!(
            code("fn post(").contains("pytmux_a11y_text_area_changed(native as *const c_void, change.bits())"),
            "`post` 가 호스트 뷰에 통지하지 않는다"
        );
        assert!(
            code("fn key_native_window() -> Option<usize> {\n    let window").contains("Window::key_window()"),
            "키 창 주소를 AppKit 에서 읽지 않는다"
        );
        assert!(
            code("pub(crate) fn publish_window(").contains("key_native_window()"),
            "`publish_window` 가 창 짝을 적지 않는다"
        );
    }
}
