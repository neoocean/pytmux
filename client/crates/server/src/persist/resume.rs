//! `<base>.resume.json` 의 패널 칸. 화면은 `vt` 가 쓰고 읽으며, 여기는 그 둘레의 칸이다.

use serde_json::{Map, Value, json};

/// 이 판의 형식. 다르면 되살리지 않는다.
pub const VERSION: i64 = 1;

/// 셸을 다시 찾는 길.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Identity {
    /// 호스트의 패널 번호.
    Host(i64),
    /// 제자리 재시작이 물려주는 PTY master 와 자식.
    Inherited { fd: i64, pid: i64 },
    /// 되찾을 길이 없다(이 프로세스와 함께 끝난다).
    None,
}

impl Identity {
    /// 활성 패널을 다시 찾는 열쇠(정본 `active_pid`).
    pub fn key(self) -> i64 {
        match self {
            Self::Host(id) => id,
            Self::Inherited { pid, .. } => pid,
            Self::None => -1,
        }
    }
}

/// `vt` 가 쓰고 읽는 칸과 [`Identity`] 의 칸. 나머지는 [`carried`] 가 그대로 나른다.
const OWN: &[&str] = &[
    "child_pid", "master_fd", "host_pane_id", "cols", "rows", "mouse_modes", "mouse_sgr", "kbd_main",
    "kbd_alt", "mok", "history", "viewport", "screen", "cursor", "alt_active", "alt_viewport",
    "alt_cursor", "title", "bracketed", "gfx", "mouse_owner_pgid",
];

/// 이 서버가 뜻을 모르는 칸(Claude 상태 등). 다음 재시작 때 그대로 돌려준다 — 파이썬 서버로 되돌아가도
/// 잃지 않게.
pub fn carried(pane: &Map<String, Value>) -> Map<String, Value> {
    pane.iter().filter(|(k, _)| !OWN.contains(&k.as_str())).map(|(k, v)| (k.clone(), v.clone())).collect()
}

/// `screen` 은 `vt::pane::PaneCore::export_state_with` 의 값이다.
pub fn pane_state(screen: Value, id: Identity, title: &str, carry: &Map<String, Value>) -> Value {
    let mut m = match screen {
        Value::Object(m) => m,
        _ => Map::new(),
    };
    let (fd, pid, host) = match id {
        Identity::Host(h) => (-1, -1, json!(h)),
        Identity::Inherited { fd, pid } => (fd, pid, Value::Null),
        Identity::None => (-1, -1, Value::Null),
    };
    let base = [
        ("mouse_owner_pgid", json!(0)),
        ("prompt_clear_queue", json!([])),
        ("plugin_state", json!({})),
        ("_claude_account", Value::Null),
        ("_claude_account_full", Value::Null),
        ("_pending_rename", Value::Null),
        ("pane_key", Value::Null),
        ("child_pid", json!(pid)),
        ("master_fd", json!(fd)),
        ("host_pane_id", host),
        ("title", json!(title)),
    ];
    m.extend(base.map(|(k, v)| (k.to_owned(), v)));
    m.extend(carry.iter().map(|(k, v)| (k.clone(), v.clone())));
    Value::Object(m)
}

/// 저장된 패널이 말하는 셸. 파일은 신뢰 경계다 — 쓸 수 없는 값이면 `None` 이다.
pub fn identity(pane: &Map<String, Value>) -> Identity {
    let int = |k: &str| pane.get(k).and_then(Value::as_i64);
    if pane.get("host_pane_id").is_some_and(|v| !v.is_null()) {
        return int("host_pane_id").map_or(Identity::None, Identity::Host);
    }
    match (int("master_fd"), int("child_pid")) {
        (Some(fd), Some(pid)) if fd >= 0 && pid > 0 => Identity::Inherited { fd, pid },
        _ => Identity::None,
    }
}
