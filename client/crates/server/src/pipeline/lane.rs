//! 키 입력의 빠른 길: 연결 스레드가 코어를 거치지 않고 활성 패널의 PTY 에 바로 쓴다.
//!
//! 순서를 지키려고, 그 클라가 먼저 보낸 메시지를 코어가 다 처리했을 때만 이 길로 간다 —
//! «패널을 바꾸고 친 키» 가 앞 패널로 새지 않는다.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD;
use serde_json::{Map, Value};

use super::lock;
use super::pane::PaneIo;

/// 빠른 길로 쓴 입력. 코어가 뒤따라 스크롤을 풀고 조작 시각을 적는다.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Typed {
    pub pane: i64,
    pub mouse: bool,
    /// 마우스 추적을 켠 앱이 사라져 보고를 버리고 추적을 껐다. 코어가 배치를 다시 보낸다.
    pub reaped: bool,
    /// 쓴 키 바이트(마우스면 비운다). 코어가 느린 길과 같은 기록을 남긴다 — 프롬프트 추적 ·
    /// `exit!` 감시 · 정확 채널의 Ctrl+G 흔적(pytmux-1066). PTY 에 쓰는 일은 이미 끝났다.
    pub keys: Vec<u8>,
}

/// 클라 하나의 길.
#[derive(Default)]
pub struct Lane {
    /// 코어에 넘겼고 아직 처리가 안 끝난 메시지 수.
    pending: AtomicUsize,
    /// 지금 키를 받을 패널. 입력 동기화·콘텐츠·세션 없음이면 비운다.
    target: Mutex<Option<Arc<PaneIo>>>,
}

impl Lane {
    /// 메시지를 코어로 보내기 **전에** 부른다.
    pub fn enqueue(&self) {
        self.pending.fetch_add(1, Ordering::AcqRel);
    }

    /// 코어가 그 메시지를 처리하고 [`set_target`](Self::set_target) 까지 마쳤다.
    pub fn done(&self) {
        self.pending.fetch_sub(1, Ordering::AcqRel);
    }

    pub fn set_target(&self, io: Option<&Arc<PaneIo>>) {
        let mut t = lock(&self.target);
        if t.as_ref().map(Arc::as_ptr) != io.map(Arc::as_ptr) {
            *t = io.cloned();
        }
    }

    /// `input` 하나를 바로 쓴다. 빠른 길로 못 가면 `None` — 코어로 보낸다.
    pub fn try_input(&self, msg: &Map<String, Value>, now: f64) -> Option<Typed> {
        if self.pending.load(Ordering::Acquire) != 0 || msg.contains_key("kbd_release") {
            return None;
        }
        let io = lock(&self.target).clone()?;
        if msg.get("pane").is_some_and(|p| !p.is_null() && p.as_i64() != Some(io.id)) {
            return None;
        }
        let data = decode(msg.get("data"))?;
        let mouse = msg.get("mouse").is_some_and(crate::cmd::args::truthy);
        let mut reaped = false;
        let mut keys = Vec::new();
        if !mouse {
            io.type_keys(&data, now);
            keys = data;
        } else {
            reaped = io.pass_mouse(&data);
        }
        Some(Typed { pane: io.id, mouse, reaped, keys })
    }
}

/// 파이썬 `base64.b64decode` 처럼 읽는다: 알파벳 밖의 글자는 버리고, 채움이 틀리면 실패다.
pub fn decode(v: Option<&Value>) -> Option<Vec<u8>> {
    let s = match v {
        None => return Some(Vec::new()),
        Some(v) => v.as_str()?,
    };
    if let Ok(d) = STANDARD.decode(s) {
        return Some(d);
    }
    let kept: String =
        s.chars().filter(|c| c.is_ascii_alphanumeric() || "+/=".contains(*c)).collect();
    STANDARD.decode(kept).ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn base64_is_read_as_leniently_as_the_original() {
        assert_eq!(decode(Some(&json!("aGk="))).unwrap(), b"hi");
        assert_eq!(decode(Some(&json!("aG\nk="))).unwrap(), b"hi");
        assert_eq!(decode(None).unwrap(), b"");
        assert!(decode(Some(&json!("aGk"))).is_none());
        assert!(decode(Some(&json!(5))).is_none());
    }
}