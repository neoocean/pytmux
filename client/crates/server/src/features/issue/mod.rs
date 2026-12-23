//! 이슈 트래커 연동. 정본 `issue_pane_context`·`issue_registration`·`issue_focus` 와
//! `claude/issue_lifecycle`.
//!
//! 패널 안의 도우미가 «나는 어느 기계의 어느 패널인가» 를 묻고(`issue-pane-context`), 이슈를 맡은
//! 실행을 등록하고(`issue-tab-lifecycle`), 트래커 화면의 「창으로 가기」가 그 패널을 앞으로 부른다
//! (`issue-focus`). 트래커의 주소는 서버가 갖지 않는다 — 등록하는 도우미가 보낸 값을 그대로 쓴다.
//!
//! 원격 지시를 길게 물어 받는 [`remote`] 만 주소를 안다. 사용자의 설정 파일에서 읽고, Windows 에서만 돈다.

pub mod focus;
pub mod key;
pub mod remote;
pub mod runs;
pub mod who;

use std::ffi::OsString;

use serde_json::{Map, Value};

use key::Key;
use runs::Runs;

/// 서버 하나의 이슈 신원과 등록.
pub struct Issue {
    pub key: Key,
    /// 설치마다 하나인 불투명한 기계 id. 패널 환경에 싣는다.
    pub device_id: String,
    /// 패널에 물려줄 `PYTMUX_HOME`(세워져 있을 때).
    pub home: Option<OsString>,
    pub runs: Runs,
}

pub const CONTEXT: &str = "issue-pane-context";
pub const LIFECYCLE: &str = "issue-tab-lifecycle";

/// 패널의 키(무작위 16hex)인가.
pub fn is_pane_ref(s: &str) -> bool {
    s.len() == 16 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

impl Issue {
    /// 설치 키를 가진 이 상자의 프로세스인가. 토큰은 ssh 너머로도 가지만 설치 키는 디스크에만 있다.
    pub fn authorized(&self, msg: &Map<String, Value>, local: bool) -> bool {
        let text = |k: &str| msg.get(k).and_then(Value::as_str);
        let (Some(token), Some(pane), Some(proof)) =
            (text("token"), text("pane_ref"), text("local_proof"))
        else {
            return false;
        };
        local && is_pane_ref(pane) && key::same(proof, &self.key.local_proof(token, pane))
    }
}
