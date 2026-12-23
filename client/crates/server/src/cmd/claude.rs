//! 코어가 직접 하는 명령의 이름과 그 인자. 하는 일은 `core::claude*` 와 `core::search` 에 있다.

use serde_json::{Map, Value};

type Msg = Map<String, Value>;

/// 화면·스레드·클라 상태가 있어야 해서 `Host::feature_cmd` 로 넘기는 action.
pub const CORE_ACTIONS: [&str; 16] = [
    "search",
    "search_all",
    "search_goto",
    "claude_exact",
    "fold",
    "prompt_sel",
    "prompt_edit_op",
    "set_claude_perm_mode",
    "refresh_usage",
    "jump_prompt",
    "pc_queue_add",
    "pc_queue_clear",
    "ph_scroll_to",
    "namesync_get",
    "claude_list_sessions",
    "claude_resume_session",
];

pub fn echo(msg: &Msg, mut reply: Value) -> Value {
    if let Some(token) = msg.get("_req_token").filter(|t| !t.is_null()) {
        reply["_req_token"] = token.clone();
    }
    reply
}

/// 클라가 실어 보낸 종전 키(base64).
pub fn fallback(msg: &Msg) -> &str {
    msg.get("fallback").and_then(Value::as_str).unwrap_or_default()
}
