//! 코어가 기능을 부르는 접점. 정본 `featurecalls_life`·`featurecalls_io`·`featurecalls_screens`.
//!
//! 여기는 부르는 곳이 아니라 **대조표**다. 코어는 기능을 직접 부르고(정본도 그렇다), 이 표는 정본의
//! 접점 하나하나가 이 트리의 어디로 갔는지를 적는다. `tests/feat_api.rs` 가 정본에서 뽑은 목록과
//! 맞대고, [`Link::Core`] 가 가리키는 함수가 소스에 정말 있는지 본다.

use std::sync::LazyLock;

use serde_json::Value;

/// 접점 하나에서 기능 하나로 가는 길.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Link {
    /// 이어졌다. `src/` 아래의 `파일::함수`.
    Core(&'static str),
}

/// 정본의 접점 함수 하나.
#[derive(Clone, Copy, Debug)]
pub struct Contact {
    /// `life` · `io` · `screens`
    pub module: &'static str,
    pub hook: &'static str,
    /// 정본이 부르는 차례대로.
    pub links: &'static [(&'static str, Link)],
}

use Link::Core;

const fn row(
    module: &'static str,
    hook: &'static str,
    links: &'static [(&'static str, Link)],
) -> Contact {
    Contact {
        module,
        hook,
        links,
    }
}

const LOAD: Link = Core("cmd/options.rs::load");
const SAVE: Link = Core("cmd/options.rs::to_json");
const PARSER: Link = Core("pipeline/pane.rs::settle");
const BLOCKS: Link = Core("core/view.rs::flush_pane");
const REQUEST: Link = Core("core/feat.rs::request");
const SCREEN: Link = Core("core/feat.rs::screen");
const CELLS: Link = Core("core/view.rs::cells");

pub const CONTACTS: [Contact; 54] = [
    // ── life
    row(
        "life",
        "server_opts_init",
        &[
            ("blocks", LOAD),
            ("claude", LOAD),
            ("ime", LOAD),
            ("claude.namesync", LOAD),
            ("claude.prompthistory", LOAD),
        ],
    ),
    row(
        "life",
        "server_opts_serialize",
        &[
            ("blocks", SAVE),
            ("claude", SAVE),
            ("ime", SAVE),
            ("claude.namesync", SAVE),
            ("claude.prompthistory", SAVE),
        ],
    ),
    row("life", "server_init", &[("claude", Core("core/claude.rs::new"))]),
    row("life", "server_background", &[("claude", Core("core/claude.rs::ask_usage"))]),
    row(
        "life",
        "pane_init",
        &[
            ("claude", Core("core/claude.rs::claude_pass")),
            ("claude.exitbang", Core("core/claude.rs::claude_pass")),
            ("claude.prompthistory", Core("core/claude.rs::claude_pass")),
        ],
    ),
    row(
        "life",
        "pane_reset",
        &[
            ("claude", Core("core/claude.rs::respawned")),
            ("claude.exitbang", Core("core/claude.rs::respawned")),
            ("claude.namesync", Core("core/claude.rs::respawned")),
            ("claude.prompthistory", Core("core/claude.rs::respawned")),
        ],
    ),
    row(
        "life",
        "pane_serialize",
        &[
            ("claude", Core("core/claude.rs::save_into")),
            ("claude.namesync", Core("core/claude.rs::save_into")),
            ("claude.prompthistory", Core("core/claude.rs::save_into")),
        ],
    ),
    row(
        "life",
        "pane_restore",
        &[
            ("claude", Core("core/claude.rs::restored")),
            ("claude.namesync", Core("core/claude.rs::restored")),
            ("claude.prompthistory", Core("core/claude.rs::restored")),
        ],
    ),
    row("life", "pane_env", &[("claude", Core("core/claude_exact.rs::plant_exact"))]),
    row(
        "life",
        "shell_launch",
        &[("blocks", Core("core/hub.rs::spec"))],
    ),
    row(
        "life",
        "pane_osc",
        &[("blocks", PARSER), ("claude", Core("features/claude/namesync.rs::titled"))],
    ),
    row("life", "pane_erased", &[("blocks", PARSER)]),
    row("life", "pane_scrollback_dropped", &[("blocks", PARSER)]),
    row("life", "pane_cwd", &[("blocks", BLOCKS)]),
    row(
        "life",
        "upstream_caps",
        &[
            ("blocks", Core("remote/session.rs::connect")),
            ("claude", Core("remote/session.rs::connect")),
        ],
    ),
    // ── io
    row(
        "io",
        "server_scan",
        &[
            ("claude", Core("core/claude.rs::scanned")),
            ("claude.exitbang", Core("core/claude.rs::claude_pass")),
            ("claude.namesync", Core("core/claude.rs::sync_name")),
        ],
    ),
    row("io", "server_wants_tick", &[("claude", Core("core/claude.rs::deadline"))]),
    row(
        "io",
        "server_status",
        &[
            ("blocks", Core("core/view.rs::local_status")),
            ("claude", Core("core/claude.rs::claude_status")),
            ("ime", Core("core/view.rs::local_status")),
            ("claude.prompthistory", Core("core/claude.rs::claude_status")),
        ],
    ),
    row("io", "server_pane_overview", &[("claude", Core("core/hub.rs::overview"))]),
    row("io", "server_input_filter", &[("claude.exitbang", Core("core/claude_edit.rs::type_in"))]),
    row(
        "io",
        "server_input",
        &[
            ("claude", Core("core/claude_edit.rs::type_in")),
            ("claude.exitbang", Core("core/claude_edit.rs::type_in")),
            ("claude.prompthistory", Core("core/claude_edit.rs::type_in")),
        ],
    ),
    row(
        "io",
        "server_paste",
        &[
            ("claude", Core("core/claude_edit.rs::user_paste")),
            ("claude.exitbang", Core("core/claude_edit.rs::user_paste")),
            ("claude.prompthistory", Core("core/claude_edit.rs::user_paste")),
        ],
    ),
    row("io", "server_prompt_sel", &[("claude.promptsel", Core("core/claude_edit.rs::prompt_sel"))]),
    row("io", "server_prompt_edit", &[("claude.promptedit", Core("core/claude_edit.rs::prompt_edit"))]),
    row("io", "server_paste_held", &[("claude.promptedit", Core("core/claude_edit.rs::paste_held"))]),
    row(
        "io",
        "server_input_held",
        &[("claude.promptedit", Core("core/claude_edit.rs::type_in")), ("claude.promptvim", Core("core/claude_edit.rs::type_in"))],
    ),
    row(
        "io",
        "server_layout_pane",
        &[("claude.promptsel", Core("core/view.rs::layout")), ("claude.promptedit", Core("core/view.rs::layout"))],
    ),
    row("io", "pane_claude_tail", &[("claude", Core("core/claude.rs::on_anchor"))]),
    row(
        "io",
        "pane_blocks",
        &[("blocks", BLOCKS), ("claude", Core("core/claude.rs::pane_blocks"))],
    ),
    row(
        "io",
        "pane_blocks_changed",
        &[("blocks", BLOCKS), ("claude", Core("core/claude.rs::on_blocks"))],
    ),
    row(
        "io",
        "server_control",
        &[
            ("blocks", Core("cmd/control.rs::handle_control")),
            ("claude", Core("cmd/control.rs::handle_control")),
        ],
    ),
    row(
        "io",
        "plugin_command_action",
        &[
            ("claude", Core("cmd/dispatch.rs::name_as_command")),
            ("ime", Core("cmd/dispatch.rs::name_as_command")),
            ("claude.prompthistory", Core("cmd/dispatch.rs::name_as_command")),
        ],
    ),
    row("io", "retired_command", &[("claude.cmdmap", Core("cmd/dispatch.rs::name_as_command"))]),
    row("io", "claude_command", &[("claude", Core("core/claude_ask.rs::core_cmd"))]),
    row(
        "io",
        "blocks_command",
        &[("blocks", Core("cmd/dispatch.rs::shared_option"))],
    ),
    row(
        "io",
        "prompthistory_command",
        &[("claude.prompthistory", Core("core/claude_ask.rs::core_cmd"))],
    ),
    row(
        "io",
        "ime_command",
        &[("ime", Core("cmd/dispatch.rs::shared_option"))],
    ),
    row("io", "namesync_request", &[("claude.namesync", Core("core/claude_ask.rs::core_cmd"))]),
    row("io", "resume_request", &[("claude.resume", Core("core/claude_ask.rs::core_cmd"))]),
    row("io", "mdir_request", &[("mdir", REQUEST)]),
    row("io", "ncd_request", &[("ncd", REQUEST)]),
    row("io", "p4changes_request", &[("p4changes", REQUEST)]),
    row("io", "claude_exact", &[("claude.exactedit", Core("core/claude_exact.rs::claude_exact"))]),
    row("io", "claude_exact_armed", &[("claude.exactedit", Core("core/view.rs::layout"))]),
    row(
        "io",
        "claude_exact_request",
        &[("claude.exactedit", Core("core/claude_exact.rs::exact_request"))],
    ),
    row("io", "claude_exact_forget", &[("claude.exactedit", Core("features/claude/exactedit.rs::forget_client"))]),
    // ── screens
    row(
        "screens",
        "plugin_screen",
        &[
            ("claude", Core("core/claude_ask.rs::claude_screen")),
            ("claude.namesync", Core("core/claude_ask.rs::claude_screen")),
            ("claude.prompthistory", Core("core/claude_ask.rs::claude_screen")),
            ("claude.resume", Core("core/claude_ask.rs::claude_screen")),
            ("mdir", SCREEN),
            ("ncd", SCREEN),
            ("p4changes", SCREEN),
        ],
    ),
    row("screens", "plugin_screen_closed", &[("mdir", SCREEN)]),
    row(
        "screens",
        "plugin_cells",
        &[
            ("overlays.calendar", CELLS),
            ("overlays.clock", CELLS),
            ("ime", Core("core/featwire.rs::ime_run")),
        ],
    ),
    row(
        "screens",
        "plugin_dim_panes",
        &[("overlays.calendar", CELLS), ("overlays.clock", CELLS)],
    ),
    row(
        "screens",
        "plugin_native",
        &[("overlays.calendar", CELLS), ("overlays.clock", CELLS)],
    ),
    row(
        "screens",
        "plugin_triggers",
        &[("overlays.calendar", CELLS), ("claude", Core("core/claude.rs::claude_zones"))],
    ),
    row(
        "screens",
        "plugin_overlay_action",
        &[("overlays.calendar", Core("core/feat.rs::overlay_step"))],
    ),
    row("screens", "plugin_badges", &[("claude", Core("core/featwire.rs::feature_status"))]),
];

/// 상류에 붙을 때 이 서버가 광고하는 기능 능력(정본 `featurecalls_life.upstream_caps`).
pub const UPSTREAM_CAPS: [&str; 3] = ["blocks", "claude", "cwd"];

/// 클라의 명령·설정 판에 보탤 기능의 표면(`status` 의 `plugin_surface`). 정본의 표에서 뽑았다 —
/// 정본이 바뀌면 `tests/feat_api.rs` 가 떨어지고, 픽스처의 `surface` 를 `surface.json` 에 옮긴다.
pub fn surface() -> &'static Value {
    static SURFACE: LazyLock<Value> =
        LazyLock::new(|| serde_json::from_str(include_str!("surface.json")).unwrap_or_default());
    &SURFACE
}
