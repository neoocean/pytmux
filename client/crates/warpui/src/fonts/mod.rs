#[cfg(native)]
#[cfg_attr(not(macos), allow(dead_code))]
pub mod font_kit;

#[cfg(test)]
#[path = "text_layout_tests.rs"]
mod text_layout_tests;

#[cfg(all(test, target_os = "macos"))]
pub(crate) use text_layout_tests::collect_line_caret_position_starts;
#[cfg(test)]
pub(crate) use text_layout_tests::{collect_glyph_indices, init_fonts};
pub use warpui_core::fonts::*;

/// pytmux: names of the font families installed on this machine (unsorted, may repeat).
///
/// Asks the platform font source for family *names* only — unlike
/// `load_all_system_fonts` it does not open every font file. Used by the GUI's font-name
/// completion. Empty when the source is unavailable.
#[cfg(native)]
pub fn system_family_names() -> Vec<String> {
    use ::font_kit::source::SystemSource;
    SystemSource::new().all_families().unwrap_or_default()
}

/// pytmux: no system font source on wasm.
#[cfg(not(native))]
pub fn system_family_names() -> Vec<String> {
    Vec::new()
}
