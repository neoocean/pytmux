//! macOS 화면 낭독기 **텍스트 영역** 배선(pytmux-795 S3) — 활성 패널의 보이는 글을
//! 호스트 뷰(`warpui` 의 `host_view.m`)가 NSAccessibility 텍스트 영역 프로토콜로 내놓게 한다.
//!
//! # 모양
//!
//! - 모형은 순수 함수 [`base::a11y_text::TextArea`] 가 짓는다(행 → 글 · 줄 ↔ 위치 · 커서 →
//!   삽입점, 전부 UTF-16). 여기는 그 모형을 **한 벌 쥐고**(스레드 지역 — 아래) C 함수
//!   다섯으로 내놓는 자리다.
//! - 세션 뷰가 pump 마다 [`publish`] 로 갈아 끼운다(판이 떠 있거나 활성 패널 화면이 없으면
//!   `None` — 그때 호스트 뷰는 상류 그대로 군다).
//! - 호스트 뷰는 처음 [`publish`] 때 한 번 등록되는 함수 포인터(`pytmux_set_a11y_text_area`)로
//!   이 함수들을 부른다. **상류 수정은 `host_view.m` 의 접근성 절 한 곳**이고
//!   `client/PROVENANCE.md` §1 에 적혀 있다. 재임포트가 그 훅을 조용히 떨어뜨리지 않게
//!   아래 시험(`host_view_keeps_the_pytmux_text_area_hook`)이 그 파일을 읽어 잰다.
//!
//! # 왜 스레드 지역인가
//!
//! AppKit 의 접근성 질의와 warpui 의 앱 루프(= 세션 뷰 pump)는 둘 다 **메인 스레드**다.
//! 그래서 모형을 메인 스레드 지역에 두면 잠금 없이 같은 값을 보고, 질의 도중에 모형이 바뀔
//! 일이 없다(같은 스레드에서 차례로 돈다). 다른 스레드에서 묻는 일이 생기면 그 스레드에는
//! 모형이 없으니 `NULL` → 호스트 뷰는 상류 동작으로 물러난다(틀린 값을 내지 않는다).
//!
//! # 창이 여럿이면
//!
//! 등록은 프로세스에 한 벌이다. 퀵 터미널처럼 세션 뷰가 둘이면 **키 창의 것**만 내놓는다
//! ([`should_publish`]) — VoiceOver 가 읽는 것은 키 창의 포커스 요소다.
//!
//! ⚠ 이 상자(Windows)에서는 ObjC 쪽을 컴파일도 실행도 못 한다. 맥 빌드는 GitHub CI
//! (`rust.yml` 의 `macos-latest` · `cargo build --workspace`)가 하고, VoiceOver 로 실제로
//! 듣는 것은 사람 몫이다. 다른 OS 에서는 모형만 갱신되고 아무 데도 안 이어진다.

use std::cell::RefCell;

use base::a11y_text::TextArea;

thread_local! {
    static CURRENT: RefCell<Option<TextArea>> = const { RefCell::new(None) };
}

/// 상류 `host_view.m` 에 우리가 더한 등록 함수의 C 원형 — 아래 `extern` 선언과 **같은
/// 모양**이어야 한다. 시험이 그 파일에 이 글이 그대로 있는지 잰다.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
pub(crate) const HOOK_PROTOTYPE: &str = "void pytmux_set_a11y_text_area(\
const unichar *(*text)(NSUInteger *), \
NSUInteger (*insertion)(void), \
NSUInteger (*lineForIndex)(NSUInteger), \
NSRange (*rangeForLine)(NSUInteger), \
const unichar *(*stringForRange)(NSUInteger, NSUInteger, NSUInteger *))";

/// `NSRange` 와 같은 배치(`NSUInteger location, length`).
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
#[repr(C)]
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct NsRange {
    pub location: usize,
    pub length: usize,
}

/// `NSNotFound`(= `NSIntegerMax`).
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
pub(crate) const NS_NOT_FOUND: usize = isize::MAX as usize;

#[cfg(target_os = "macos")]
unsafe extern "C" {
    fn pytmux_set_a11y_text_area(
        text: extern "C" fn(*mut usize) -> *const u16,
        insertion: extern "C" fn() -> usize,
        line_for_index: extern "C" fn(usize) -> usize,
        range_for_line: extern "C" fn(usize) -> NsRange,
        string_for_range: extern "C" fn(usize, usize, *mut usize) -> *const u16,
    );
}

/// 이 창의 세션 뷰가 모형을 내놓아도 되나 — 키 창이거나, 앱에 키 창이 없을 때(앱이 뒤에
/// 있을 때는 누가 내놓아도 읽히지 않는다 — 다시 앞으로 오면 키 창이 덮어쓴다).
pub(crate) fn should_publish<W: PartialEq>(active: Option<W>, mine: W) -> bool {
    match active {
        Some(active) => active == mine,
        None => true,
    }
}

/// 지금 텍스트 영역 모형을 갈아 끼운다. 첫 호출에서 (macOS 면) 호스트 뷰에 등록한다.
pub(crate) fn publish(area: Option<TextArea>) {
    register_once();
    CURRENT.with(|c| {
        if let Ok(mut slot) = c.try_borrow_mut() {
            *slot = area;
        }
    });
}

fn register_once() {
    #[cfg(target_os = "macos")]
    {
        static ONCE: std::sync::Once = std::sync::Once::new();
        ONCE.call_once(|| {
            // SAFETY: `host_view.m` 의 등록 함수는 포인터 다섯을 정적 변수에 적기만 한다.
            // 넘기는 함수들은 'static 이고 C ABI 이며 패닉하지 않는다.
            unsafe {
                pytmux_set_a11y_text_area(
                    ffi_text,
                    ffi_insertion,
                    ffi_line_for_index,
                    ffi_range_for_line,
                    ffi_string_for_range,
                );
            }
        });
    }
}

/// 지금 모형을 빌려 `f` 를 돌린다. 모형이 없거나 빌릴 수 없으면 `None`.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
fn with_current<R>(f: impl FnOnce(&TextArea) -> R) -> Option<R> {
    CURRENT.with(|c| c.try_borrow().ok().and_then(|slot| slot.as_ref().map(f)))
}

/// 글 전체 — 없으면 `NULL`(호스트 뷰는 상류 동작으로 물러난다).
///
/// 돌려주는 포인터는 모형의 버퍼를 가리키고 **다음 [`publish`] 까지** 유효하다. 호스트 뷰는
/// 받자마자 `NSString` 으로 복사하고, 그 사이에 같은 (메인) 스레드의 pump 가 끼어들 수 없다.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_text(length: *mut usize) -> *const u16 {
    with_current(|a| {
        if !length.is_null() {
            // SAFETY: 호출자(`host_view.m`)가 지역 변수의 주소를 준다.
            unsafe { *length = a.len() };
        }
        a.utf16().as_ptr()
    })
    .unwrap_or(std::ptr::null())
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_insertion() -> usize {
    with_current(TextArea::insertion).unwrap_or(0)
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_line_for_index(index: usize) -> usize {
    with_current(|a| a.line_for_index(index)).unwrap_or(0)
}

#[cfg_attr(not(target_os = "macos"), allow(dead_code))] // 맥만 C 로 잇는다 — 다른 OS 는 시험만 부른다
extern "C" fn ffi_range_for_line(line: usize) -> NsRange {
    with_current(|a| a.range_for_line(line))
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
extern "C" fn ffi_string_for_range(location: usize, length: usize, out_length: *mut usize) -> *const u16 {
    with_current(|a| {
        a.slice(location, length).map(|s| {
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

/// 시험용 — 지금 내놓은 글.
#[cfg(test)]
pub(crate) fn current_text() -> Option<String> {
    with_current(TextArea::text)
}

/// 시험용 — 지금 내놓은 삽입점(UTF-16).
#[cfg(test)]
pub(crate) fn current_insertion() -> Option<usize> {
    with_current(TextArea::insertion)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn area(rows: &[&str], cursor: Option<(usize, usize)>) -> TextArea {
        let rows: Vec<String> = rows.iter().map(|r| (*r).to_owned()).collect();
        TextArea::from_rows(&rows, cursor, proto::compose::char_cells)
    }

    fn read(ptr: *const u16, len: usize) -> String {
        assert!(!ptr.is_null());
        // SAFETY: 시험 스레드의 모형 버퍼 — 다음 publish 전이다.
        String::from_utf16_lossy(unsafe { std::slice::from_raw_parts(ptr, len) })
    }

    /// C 함수 다섯이 모형을 그대로 내놓고, 모형이 없으면 «상류로 물러나라»(`NULL`·`NSNotFound`)를 준다.
    /// 뮤테이션: `ffi_range_for_line` 이 `NSNotFound` 대신 (0,0) 을 주면 · `ffi_string_for_range` 가
    /// 범위 검사 없이 자르면 떨어진다.
    #[test]
    fn ffi_functions_answer_from_the_published_model() {
        publish(Some(area(&["$ ls", "한글", "$ "], Some((2, 2)))));
        let mut len = 0usize;
        let ptr = ffi_text(&mut len);
        assert_eq!(read(ptr, len), "$ ls\n한글\n$");
        assert_eq!(ffi_insertion(), 9, "커서(2칸, 행 2)는 '$' 뒤 = 글 끝");
        assert_eq!(ffi_line_for_index(ffi_insertion()), 2);
        assert_eq!(ffi_line_for_index(5), 1);
        assert_eq!(ffi_range_for_line(1), NsRange { location: 5, length: 3 });
        assert_eq!(ffi_range_for_line(3), NsRange { location: NS_NOT_FOUND, length: 0 });
        let mut out = 0usize;
        let s = ffi_string_for_range(5, 2, &mut out);
        assert_eq!(read(s, out), "한글");
        assert!(ffi_string_for_range(8, 5, &mut out).is_null(), "글 밖 범위가 NULL 이 아니다");
        assert!(ffi_string_for_range(usize::MAX, 2, &mut out).is_null());

        publish(None);
        assert!(ffi_text(&mut len).is_null(), "모형이 없는데 글을 내놓았다");
        assert_eq!(ffi_range_for_line(0).location, NS_NOT_FOUND);
        assert!(ffi_string_for_range(0, 0, &mut out).is_null());
    }

    /// 창이 여럿이면 키 창의 것만 — 앱이 뒤면 아무나(앞으로 오면 키 창이 덮는다).
    #[test]
    fn only_the_key_window_publishes() {
        let table = [(Some(1), 1, true), (Some(2), 1, false), (None, 1, true)];
        for (active, mine, want) in table {
            assert_eq!(should_publish(active, mine), want, "키 창 {active:?} · 내 창 {mine}");
        }
    }

    /// ★ 재임포트 오라클 — 상류 `host_view.m` 에 더한 훅이 그대로 있나(PROVENANCE §1).
    /// 상류를 다시 가져오면 이 파일이 덮이고, 그러면 ObjC 쪽 접근성은 조용히 «빈 텍스트
    /// 영역» 으로 돌아간다(맥에서 링크가 깨지는 것은 `pytmux_set_a11y_text_area` 가 사라질
    /// 때뿐이다 — 메서드 위임이 빠지면 아무것도 안 깨진다). 그래서 등록 원형과 위임하는
    /// 메서드들을 글로 잰다.
    #[test]
    fn host_view_keeps_the_pytmux_text_area_hook() {
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../warpui/src/platform/mac/objc/host_view.m"
        );
        let src = std::fs::read_to_string(path).expect("host_view.m 을 못 읽었다");
        let src = src.replace("\r\n", "\n");
        let flat: String = src.split_whitespace().collect::<Vec<_>>().join(" ");
        let proto: String = HOOK_PROTOTYPE.split_whitespace().collect::<Vec<_>>().join(" ");
        assert!(
            flat.contains(&proto),
            "host_view.m 에 등록 함수 원형이 없거나 Rust 쪽 선언과 다르다 — PROVENANCE §1 pytmux-795 S3 를 다시 적용할 것\n기대: {proto}"
        );
        assert!(src.contains("pytmux-795 S3"), "훅 표식(주석)이 사라졌다");
        // 위임하는 메서드 — 하나라도 빠지면 그 질의는 상류 기본값(빈 글)으로 돌아간다.
        for (method, delegate) in [
            ("- (id)accessibilityValue", "pytmux_a11y_string()"),
            ("- (NSString *)accessibilityLabel", "pytmux_a11y_has_text()"),
            ("- (NSInteger)accessibilityNumberOfCharacters", "pytmuxA11yText("),
            ("- (NSRange)accessibilityVisibleCharacterRange", "accessibilityNumberOfCharacters"),
            ("- (NSInteger)accessibilityInsertionPointLineNumber", "pytmuxA11yLineForIndex(pytmuxA11yInsertion())"),
            ("- (NSRange)accessibilitySelectedTextRange", "pytmuxA11yInsertion()"),
            ("- (NSInteger)accessibilityLineForIndex:(NSInteger)index", "pytmuxA11yLineForIndex("),
            ("- (NSRange)accessibilityRangeForLine:(NSInteger)line", "pytmuxA11yRangeForLine("),
            ("- (NSString *)accessibilityStringForRange:(NSRange)range", "pytmuxA11yStringForRange("),
            ("- (NSAttributedString *)accessibilityAttributedStringForRange:(NSRange)range", "accessibilityStringForRange:range"),
        ] {
            let at = src
                .find(method)
                .unwrap_or_else(|| panic!("host_view.m 에 `{method}` 가 없다 — 훅이 빠졌다"));
            // 그 메서드 몸(다음 `\n}` 까지)에 위임이 있어야 한다.
            let body_end = src[at..].find("\n}").map(|e| at + e).unwrap_or(src.len());
            assert!(
                src[at..body_end].contains(delegate),
                "`{method}` 가 우리 모형에 위임하지 않는다(`{delegate}` 없음)"
            );
        }
    }
}
