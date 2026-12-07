//! pytmux 클라이언트의 **백엔드 중립 계층**.
//!
//! # 이 크레이트의 존재 이유
//!
//! 클라이언트는 두 가지 모습으로 돈다 — 네이티브 창(GUI)과 터미널(TUI). 두 백엔드는
//! 엘리먼트 라이브러리가 서로 다르므로 **뷰 코드는 두 벌**이 될 수밖에 없다. 하지만
//! 상태·명령·키바인딩까지 두 벌이 되면 두 클라이언트가 조용히 갈라진다.
//!
//! 그래서 이 크레이트는 **UI 의존이 하나도 없다.** `warpui` 도 `warpui_core` 도 쓰지
//! 않는다(`Cargo.toml` 을 보면 UI 의존이 아예 없다). 백엔드 타입이 상태 계층으로 새어
//! 들어오는 것을 문서가 아니라 **컴파일로** 막는다:
//!
//! ```sh
//! cargo check -p base   # UI 크레이트 없이 이것만으로 빌드된다
//! ```
//!
//! # 담는 것 / 담지 않는 것
//!
//! - 담는다: 화면에 무엇이 있는지(상태), 무슨 일이 일어날 수 있는지(액션), 어떤 키가
//!   무슨 액션인지(키맵), 액션이 상태를 어떻게 바꾸는지(전이).
//! - 담지 않는다: 어떻게 그리는지. 색·여백·글꼴은 각 뷰의 몫이다.

pub mod announce;
pub mod atomicfile;
pub mod block;
pub mod build;
pub mod chrome;
pub mod color_theme;
pub mod cmdline;
pub mod config;
pub mod crash;
pub mod diag;
pub mod editor;
pub mod edge_scroll;
pub mod hooks;
pub mod i18n;
pub mod ime_badge;
pub mod ime_source;
pub mod keymap;
pub mod lifecycle;
pub mod options;
pub mod feature_surface;
pub mod promptargs;
pub mod keys;
pub mod restart;
pub mod screens;
pub mod scrollbar;
pub mod session_edit;
pub mod spans;
pub mod tint;

pub use block::{Block, BlockList, BlockState};
pub use chrome::{Badge, Chrome, ChromeCtx, ChromeFocus, ChromeKey, TabSpot};
pub use config::Config;
pub use hooks::{HookEvent, HookRun, HookWatcher, Hooks, SetHook};
pub use options::{COMMAND_OPTIONS, CommandOptions, Choice, OptionPick, OptionSpec};
pub use feature_surface::{FeatureCommand, FeatureMenuItem, FeatureSetting, FeatureSurface,
    SettingRef, SettingsRow};
// ⚠ 옛 이름(플러그인 개념 제거 S15a · pytmux-814) — `proto/tests/**` 가 아직 이 이름으로
// 부른다(그 트리는 픽스처·대장과 함께 S15 후속 CL 이 옮긴다). 옮긴 뒤 이 줄들을 지운다.
#[doc(hidden)]
pub use feature_surface as plugins;
#[doc(hidden)]
pub use feature_surface::{PluginCommand, PluginMenuItem, PluginSetting, PluginSurface};
pub use keymap::{
    Action, BINDINGS, BLOCK_BINDINGS, Binding, COMMAND_ALIASES, Dir, MENU, MENU_GROUPS,
    MENU_GROUP_LABELS,
    MENU_TOGGLES,
    MOUSE_GESTURES, MenuToggles, menu_toggle_mark,
    MENU_TOPLEVEL, MenuEntry, MenuRow, MenuTop, PALETTE, PALETTE_CATS, PREFIX_BINDINGS,
    PALETTE_CAT_ALL, PaletteEntry, EnumOpt, LAYOUT_PRESETS, ServerOpt, TabMove, menu_entry,
    menu_group_label, menu_is_toggle, menu_rows, palette_cat_label, palette_matches,
    palette_matches_in, palette_matches_with, palette_tab_cat, palette_tab_counts,
    palette_tab_counts_with, palette_tab_labels,
    resolve_command_name,
    palette_tab_with_results,
};
pub use screens::{PanelTarget, Prompt, Screen, ScreenKey, Screens, TabFacts};
pub use session_edit::{SessionEdit, SessionEditKey};
pub use keys::{
    InputMode, Key, KeyOutcome, Mods, SCROLL_BINDINGS, ScrollAmount, ScrollBinding, encode,
    interpret,
};
