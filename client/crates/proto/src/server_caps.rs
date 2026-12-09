//! 서버 능력 광고(`server_caps` · pytmux/pytmux-865) — 서버가 **아는** action·능력 낱말.
//!
//! 와이어 계약의 정본은 `pytmuxlib/protocol.py` 의 «서버 능력 광고» 주석이다. 줄이면:
//!
//! - 서버는 hello 를 받은 **직후, 다른 어떤 프레임보다 먼저** 한 번
//!   `{"t":"server_caps","actions":[…],"caps":[…]}` 를 보낸다. `actions` 는 서버 명령표
//!   (`servercmd._CMD_TABLE`)와 표 앞에서 직접 받는 것(`serverio._DIRECT_ACTIONS`)에서 뽑는다.
//! - 이 프레임을 안 보내는 옛 서버는 **새것을 하나도 모른다** — [`crate::SessionState::server_knows`]
//!   는 그때 모든 이름에 `false` 다. 새 action 을 보내는 조작은 먼저 묻고, 모르면 종전 거동으로
//!   떨어진다(옛 서버는 모르는 action 을 조용히 버린다 — 그냥 보내면 사용자의 키가 사라진다).
//! - **연결의 첫 프레임일 때만** 믿는다. 판이 옛 중간 서버(페더레이션)는 상류의 이 프레임을
//!   모르는 종류로 보고 그대로 흘릴 수 있는데, 그걸 받으면 우리 서버의 능력이 상류의 것으로 바뀐다.
//! - 재접속마다 버리고 다시 듣는다(재시작한 서버는 다른 판일 수 있다).

use std::collections::BTreeSet;

use serde::Deserialize;

/// 받아들이는 낱말 수의 상한 — 정본 `protocol.SERVER_CAPS_MAX` 와 같다. 정상 서버는 백수십 개다.
pub const SERVER_CAPS_MAX: usize = 4096;

/// 서버가 아는 이름들(`actions` ∪ `caps` — 한 이름공간이다).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ServerCaps {
    names: BTreeSet<String>,
}

impl ServerCaps {
    /// 그 이름(action 또는 능력 낱말)을 아는가.
    pub fn knows(&self, name: &str) -> bool {
        self.names.contains(name)
    }

    /// 아는 이름 수(진단·시험).
    pub fn len(&self) -> usize {
        self.names.len()
    }

    pub fn is_empty(&self) -> bool {
        self.names.is_empty()
    }

    /// 프레임 본문(JSON 객체)에서 짓는다 — 정본 `protocol.parse_server_caps` 와 같은 규칙이다:
    /// 목록이 아닌 칸은 비고, 문자열이 아닌 항목은 버리고, 상한을 넘는 꼬리는 자른다.
    /// **실패하지 않는다** — 상대가 준 값이라 모양을 믿지 않되, 한 항목이 틀렸다고 광고 전체를
    /// 버리면 «옛 서버» 로 오독한다.
    pub fn from_value(value: &serde_json::Value) -> Self {
        let mut names = BTreeSet::new();
        for key in ["actions", "caps"] {
            if let Some(items) = value.get(key).and_then(serde_json::Value::as_array) {
                for item in items.iter().take(SERVER_CAPS_MAX) {
                    if let Some(name) = item.as_str() {
                        names.insert(name.to_owned());
                    }
                }
            }
        }
        Self { names }
    }
}

impl<'de> Deserialize<'de> for ServerCaps {
    fn deserialize<D>(d: D) -> Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        let value = serde_json::Value::deserialize(d)?;
        Ok(Self::from_value(&value))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::message::ServerMessage;

    fn parse(json: &str) -> ServerMessage {
        serde_json::from_str(json).expect("server_caps 를 못 읽었다")
    }

    #[test]
    fn the_wire_frame_becomes_a_server_caps_message() {
        let msg = parse(r#"{"t":"server_caps","actions":["split","kill_pane"],"caps":["x-cap"]}"#);
        let ServerMessage::ServerCaps(caps) = msg else { panic!("변형이 아니다: {msg:?}") };
        assert!(caps.knows("split") && caps.knows("kill_pane") && caps.knows("x-cap"));
        assert!(!caps.knows("ime-fix"));
        assert_eq!(caps.len(), 3);
    }

    #[test]
    fn a_malformed_advert_keeps_what_it_can_and_never_fails() {
        // 문자열 아닌 항목 · 목록 아닌 칸 · 빠진 칸 — 실패하지 않고 읽을 수 있는 것만 남긴다.
        let msg = parse(r#"{"t":"server_caps","actions":["split",7,null,{"a":1}],"caps":"nope"}"#);
        let ServerMessage::ServerCaps(caps) = msg else { panic!("변형이 아니다: {msg:?}") };
        assert!(caps.knows("split"));
        assert_eq!(caps.len(), 1);
        let ServerMessage::ServerCaps(empty) = parse(r#"{"t":"server_caps"}"#) else { panic!() };
        assert!(empty.is_empty());
    }

    #[test]
    fn an_oversized_advert_is_capped() {
        let names: Vec<String> = (0..SERVER_CAPS_MAX + 10).map(|i| format!("a{i}")).collect();
        let value = serde_json::json!({"t": "server_caps", "actions": names});
        assert_eq!(ServerCaps::from_value(&value).len(), SERVER_CAPS_MAX);
    }
}
