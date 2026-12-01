pub mod clipboard;
mod network;
mod registry;
mod system_caption_buttons;
mod window_attribute;
mod window_ext;

pub use clipboard::*;
pub use network::*;
pub use registry::*;
pub use system_caption_buttons::*;
pub use window_attribute::*;
pub use window_ext::WindowExt;

/// pytmux 추가(PROVENANCE §1 · pytmux-690) — 앱이 쥔 플랫폼 창에서 네이티브 HWND 를
/// 정수로 꺼낸다. 이 백엔드의 창이 아니거나 핸들이 아직 없으면 `None`.
///
/// 창 배치를 OS 에 직접 묻고 되돌리는 데 쓴다(`GetWindowPlacement`/`SetWindowPlacement`) —
/// 상류의 `window_bounds` 는 논리 **클라이언트** 원점과 **외곽** 원점을 섞어 써서 그대로
/// 왕복하면 자리가 밀린다.
pub fn native_hwnd(window: &dyn crate::platform::Window) -> Option<isize> {
    window
        .as_any()
        .downcast_ref::<super::window::Window>()
        .and_then(|w| w.raw_hwnd())
}
