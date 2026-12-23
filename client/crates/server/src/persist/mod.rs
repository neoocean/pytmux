//! 저장과 재시작. 정본 `serverpersist.py`.
//!
//! | 파일 | 내용 | 누가 짓나 |
//! |---|---|---|
//! | `layout.json` | 세션·탭·분할(셸은 새로 뜬다) | `tree::Tree::export_layout` |
//! | `<base>.slots.json` | 이름 붙인 탭 배치 | `cmd::dispatch` |
//! | `<base>.opts.json` | 서버 옵션 | `cmd::Options::to_json` |
//! | `<base>.resume.json` | 살아 있는 셸까지(재시작이 한 번 읽고 지운다) | `core::restart` + [`resume`] |
//!
//! 네 파일 모두 파이썬 서버와 바꿔 읽는다. 그래서 글자까지 정본의 `json.dump` 와 같게 쓴다([`json`]).

pub mod json;
pub mod resume;

use std::io;
use std::path::Path;

use serde_json::Value;

use crate::ipc::publish::write_private_atomic;

/// 못 읽거나 JSON 이 아니면 `None`.
pub fn load(path: &Path) -> Option<Value> {
    json::parse(&std::fs::read(path).ok()?)
}

/// 나만 읽는 파일로, 통째로 바꿔 쓴다.
pub fn save(path: &Path, v: &Value) -> io::Result<()> {
    write_private_atomic(path, json::dumps(v).as_bytes())
}
