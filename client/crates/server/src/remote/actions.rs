//! 원격 보기 중 어느 명령이 상류로 가는가 — 정본 `serverremote.py` 의 action 집합과 `upstream_knows`.

use std::collections::BTreeSet;

use proto::server_caps::ServerCaps;

/// 능력 광고가 생기기 전부터 중계하던 action. 광고를 안 하는 옛 상류도 이것들은 안다고 본다.
/// **늘리지 않는다.** 새 중계 action 은 [`RELAY_ADDED`] 에 더한다. 여기 더하면 옛 상류가 그 action 을
/// 조용히 버려 사용자의 키가 사라진다.
pub const RELAY_BEFORE_CAPS: &[&str] = &[
    "select_pane_id",
    "select_pane",
    "zoom",
    "next_window",
    "prev_window",
    "resize",
    "resize_dir",
    "split",
    "kill_pane",
    "cycle_pane",
    "last_pane",
    "rotate",
    "swap_pane",
    "swap_pane_to",
    "select_layout",
    "cycle_layout",
    "set_sync",
    "set_pane_title",
    "respawn_pane",
    "rename_window",
    "set_prompt_clear",
    "jump_prompt",
    "request_nc_list",
    "request_nc_find",
    "paste",
    "paste_buffer",
    "request_buffers",
    "request_redraw",
    "copy_range",
    "fold",
    "request_content",
];

/// 광고 뒤에 더한 중계 action. 광고로 안다고 밝힌 상류에게만 간다.
pub const RELAY_ADDED: &[&str] = &[IME_FIX, "close_window", "plugin_overlay", "plugin_overlay_action"];

/// 한/영 교정. 사용자의 스페이스를 싣고 있어서, 못 보내면 알림이 아니라 거절 바이트로 떨어진다.
pub const IME_FIX: &str = "ime-fix";

/// `ime-fix` 의 선택 검사 칸과 그 능력 이름.
pub(super) const IME_CHECKS: [(&str, &str); 2] = [
    ("check_left", "ime-fix-check-left"),
    ("check_prompt", "ime-fix-check-prompt"),
];

/// 회신을 **요청한 클라에게만** 보내야 하는 action. `_req_token` 을 실어 보낸다.
/// `kill_pane`·`close_window` 의 회신은 확인 판이다(앱이 돌 때) — 다른 뷰어에 뜨면 안 된다.
pub const REQ_TOKEN: &[&str] =
    &["request_buffers", "copy_range", "request_content", IME_FIX, "kill_pane", "close_window"];

/// 원격 보기 중 거부하는 명령. 탭 경계를 넘거나 로컬 트리를 고친다.
pub const BLOCK: &[&str] = &[
    "break_pane",
    "join_pane",
    "move_pane_to_tab",
    "kill_window",
    "move_tab",
    "move_window",
    "swap_window",
    "move_current_tab",
];

pub fn is_relayed(action: &str) -> bool {
    RELAY_BEFORE_CAPS.contains(&action) || RELAY_ADDED.contains(&action)
}

/// 상류가 이 이름을 아는가. 광고를 못 들었으면(`None`) 옛 상류다. 광고가 있으면 광고가 전부다.
pub fn upstream_knows(caps: Option<&ServerCaps>, name: &str) -> bool {
    match caps {
        None => RELAY_BEFORE_CAPS.contains(&name),
        Some(caps) => caps.knows(name),
    }
}

/// 이 상류를 보는 클라에게 「지금 빠진 action」. `upstream` 은 상류가 제 위로 못 보내는 것이다.
pub fn relay_lacks(caps: Option<&ServerCaps>, upstream: &BTreeSet<String>) -> BTreeSet<String> {
    let checks = IME_CHECKS.iter().map(|(_, cap)| *cap);
    RELAY_BEFORE_CAPS
        .iter()
        .chain(RELAY_ADDED)
        .copied()
        .chain(checks)
        .filter(|name| !upstream_knows(caps, name))
        .map(str::to_owned)
        .chain(upstream.iter().cloned())
        .collect()
}
