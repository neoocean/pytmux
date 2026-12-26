//! 와이어 action 표. 정본 `servercmd._CMD_TABLE`.

/// 핸들러가 끝난 뒤 요청 클라에 전체 재동기를 보내는가.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Disposition {
    /// 보낸다.
    Full,
    /// 안 보낸다. 핸들러가 회신을 끝냈다.
    Handled,
    /// 핸들러가 정한다.
    Dynamic,
}

impl Disposition {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Full => "full",
            Self::Handled => "handled",
            Self::Dynamic => "dynamic",
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Row {
    pub action: &'static str,
    pub disposition: Disposition,
    /// 핸들러가 읽는 칸(이름순).
    pub keys: &'static [&'static str],
}

pub fn find(action: &str) -> Option<&'static Row> {
    TABLE.iter().find(|r| r.action == action)
}

const fn row(
    action: &'static str,
    disposition: Disposition,
    keys: &'static [&'static str],
) -> Row {
    Row { action, disposition, keys }
}

use Disposition::{Dynamic as D, Full as F, Handled as H};

/// 등록 순서대로.
#[rustfmt::skip]
pub const TABLE: &[Row] = &[
    row("open_content", F, &["args", "kind"]),
    row("request_content", H, &["_req_token", "pane"]),
    row("ime-fix", H, &["_req_token", "check_left", "check_prompt", "expect", "fallback", "id", "pane", "replace", "then", "wait_ms"]),
    row("split", F, &["orient", "path"]),
    row("kill_pane", D, &["_req_token", "ask"]),
    row("select_pane", F, &["dir"]),
    row("select_pane_id", F, &["id"]),
    row("cycle_pane", F, &[]),
    row("last_pane", F, &[]),
    row("set_sync", F, &["value"]),
    row("set_pane_title", F, &["title"]),
    row("set_border_status", F, &["value"]),
    row("respawn_pane", F, &[]),
    row("search", F, &["direction", "query", "y0", "y1"]),
    row("search_all", H, &["_req_token", "hops", "limit", "query"]),
    row("search_goto", F, &["line", "pane", "query", "route", "wid", "win"]),
    row("debug_stats", H, &[]),
    row("set_buffer", H, &["text"]),
    row("paste_buffer", H, &["index"]),
    row("paste", H, &["pane", "text"]),
    row("claude_exact", H, &["expect", "op", "pane", "req", "text"]),
    row("request_buffers", H, &["_req_token"]),
    row("plugin_overlay", H, &["name", "on", "pane"]),
    row("client_fact", H, &["name", "value"]),
    row("plugin_overlay_action", H, &["do", "name", "pane"]),
    row("plugin_cmd", D, &["args", "name"]),
    row("plugin_open", H, &["args", "name"]),
    row("set_capture", F, &[]),
    row("plugin_action", H, &["do", "id", "input", "row"]),
    row("fold", H, &["folded", "op", "pane", "start"]),
    row("clear_history", H, &[]),
    row("capture_pane", H, &["full"]),
    row("copy_range", H, &["_req_token", "pane", "x0", "x1", "y0", "y1"]),
    row("prompt_sel", H, &["_req_token", "cell", "fallback", "from", "motion", "pane"]),
    row("prompt_edit_op", H, &["_req_token", "fallback", "op", "pane", "text"]),
    row("pipe_pane", H, &["cmd"]),
    row("popup_open", H, &["cmd", "h", "title", "w"]),
    row("popup_close", H, &[]),
    row("save_layout", H, &[]),
    row("restore_layout", H, &[]),
    row("list_layouts", H, &[]),
    row("save_tab_layout", H, &["name"]),
    row("load_tab_layout", H, &["name", "new"]),
    row("tab_preview", H, &["on", "wid"]),
    row("request_tree", H, &[]),
    row("request_redraw", H, &["scope"]),
    row("request_version", H, &[]),
    row("request_restart_check", H, &[]),
    row("resize", F, &["ratio", "split_id"]),
    row("resize_dir", F, &["cells", "dir"]),
    row("new_window", F, &["cmd", "path"]),
    row("next_window", F, &["redraw"]),
    row("prev_window", F, &["redraw"]),
    row("select_window", F, &["index", "redraw", "wid"]),
    row("last_window", F, &["redraw"]),
    row("move_window", F, &["index"]),
    row("swap_window", F, &["index"]),
    row("move_tab", F, &["index", "to"]),
    row("move_current_tab", F, &["where"]),
    row("set_pinned", F, &["index", "value"]),
    row("zoom", F, &[]),
    row("select_layout", F, &["preset"]),
    row("cycle_layout", F, &[]),
    row("rotate", F, &["forward"]),
    row("swap_pane", F, &["forward"]),
    row("swap_pane_to", F, &["id", "to_id"]),
    row("break_pane", F, &[]),
    row("join_pane", F, &["orient", "src"]),
    row("move_pane_to_tab", F, &["id", "to"]),
    row("rename_window", F, &["name"]),
    row("set_auto_rename", F, &["value"]),
    row("set_monitor", F, &["value", "which"]),
    row("set_single_border", F, &["value"]),
    row("set_window_size", F, &["value"]),
    row("set_win_mouse_motion", F, &["value"]),
    row("set_coalesce", F, &["value"]),
    row("set_nest_auto_attach", F, &["value"]),
    row("set_exit_empty", F, &["value"]),
    row("set_exit_bang", F, &["value"]),
    row("set_prompt_history_bar", F, &["value"]),
    // 은퇴한 이름 동기화(pytmux-1056) — 옛 클라의 action. 은퇴 안내로 답하고 아무 칸도 안 읽는다.
    row("set_namesync_auto", F, &[]),
    row("set_claude_restore", F, &["value"]),
    row("set_history_limit", F, &["value"]),
    row("set_vt_parser", F, &["value"]),
    row("kill_window", H, &[]),
    row("close_window", H, &[]),
    row("rename_session", F, &["name"]),
    row("new_session", H, &["name"]),
    row("switch_session", H, &["name"]),
    row("detach_others", H, &[]),
    row("kill_session", H, &["name"]),
    row("kill_server", H, &[]),
    row("restart_server", H, &[]),
    row("set_claude_perm_mode", H, &["id", "target"]),
    row("set_claude_auto_redraw", F, &["value"]),
    row("set_claude_auto_yes", F, &["value"]),
    row("refresh_usage", F, &[]),
    row("jump_prompt", F, &["direction"]),
    row("set_prompt_clear", F, &["value"]),
    row("set_prompt_clear_message", H, &["msg"]),
    row("pc_queue_add", F, &["cmd"]),
    row("pc_queue_clear", F, &[]),
    row("set_ph_max_lines", F, &["n"]),
    row("ph_scroll_to", D, &["index", "pane"]),
    row("set_ime_indicator", F, &["value"]),
    row("set_ime_autoswitch", F, &["value"]),
    row("set_ime_autoswitch_mode", F, &["value"]),
    row("set_shell_integration", F, &["value"]),
    row("namesync_get", H, &[]),
    row("namesync_set", H, &[]),
    row("claude_list_sessions", H, &[]),
    row("claude_resume_session", H, &["cwd", "session_id"]),
    // 은퇴한 파일 관리자의 옛 요청(pytmux-1057) — 안내로만 답한다. 칸을 읽지 않는다.
    row("request_mdir_list", H, &[]),
    row("request_mdir_op", H, &[]),
    row("request_mdir_view", H, &[]),
    row("request_mdir_arc", H, &[]),
    row("request_nc_list", H, &["path"]),
    row("request_nc_find", H, &["query", "root"]),
    row("request_p4_changes", H, &["change", "count"]),
    row("request_p4_describe", H, &["change", "count"]),
];
