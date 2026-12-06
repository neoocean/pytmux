//! **OS 알림** 재료 — 서버가 이미 보내는 사건에서 «알릴 일»을 가장자리로 뽑는다(pytmux-788).
//!
//! 새 와이어 사건은 없다. 재료는 `status.windows[]` 가 이미 싣는 칸이다:
//!
//! | 알림 | 재료(탭 단위) |
//! |---|---|
//! | 벨 | `bell` 이 꺼짐→켜짐 |
//! | Claude 턴 끝 | `claude` 집계 `busy` → `idle` |
//! | Claude 중단 | `busy` → `interrupted`(pytmux-714) |
//! | Claude 한도 | → `limit` |
//!
//! `monitor-activity`(`activity`)는 일부러 안 보낸다 — 출력이 조금만 있어도 켜지는 칸이라
//! 알림으로는 잡음이다. 필요하면 OSC 9/777(앱이 직접 요청)이 그 자리다(다음 조각).
//!
//! 가장자리 판정은 [`NotifyWatcher`] 가 직전 값을 들고 한다. 처음 본 탭은 기준선만 잡고
//! 알리지 않는다(붙자마자 이미 켜져 있던 벨로 알림이 쏟아지면 안 된다). **창이 앞에 있을 때
//! 안 띄우는 것·설정으로 끄는 것은 부르는 쪽 몫**이다 — 여기는 순수 판정이고, OS 호출은
//! [`Notifier`] 뒤에 있다(시험은 대역).

use std::collections::HashMap;

use crate::tabs::Tab;

/// 알림 한 건.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Notification {
    pub title: String,
    pub body: String,
}

/// OS 알림을 실제로 띄우는 자리. 구현은 플랫폼마다 다르다(macOS = 알림 센터).
pub trait Notifier {
    fn notify(&mut self, n: &Notification);
}

#[derive(Debug, Clone, Default)]
struct Prev {
    bell: bool,
    claude: Option<String>,
}

/// 탭별 직전 값을 들고 전이를 재는 자.
#[derive(Debug, Clone, Default)]
pub struct NotifyWatcher {
    prev: HashMap<String, Prev>,
}

impl NotifyWatcher {
    /// status 하나의 탭 목록을 본다. 새로 생긴 «알릴 일»을 순서대로 돌려준다.
    pub fn saw_tabs(&mut self, tabs: &[Tab]) -> Vec<Notification> {
        let mut out = Vec::new();
        let mut next: HashMap<String, Prev> = HashMap::new();
        for tab in tabs {
            let key = match tab.wid {
                Some(w) => format!("w{w}"),
                None => format!("i{}", tab.index),
            };
            let cur = Prev { bell: tab.bell, claude: tab.claude.clone() };
            if let Some(prev) = self.prev.get(&key) {
                let name = tab.name.as_str();
                if cur.bell && !prev.bell {
                    out.push(Notification { title: name.to_owned(), body: "Bell".to_owned() });
                }
                let (was, now) = (prev.claude.as_deref(), cur.claude.as_deref());
                let body = match (was, now) {
                    (Some("busy"), Some("idle")) => Some("Claude finished"),
                    (Some("busy"), Some("interrupted")) => Some("Claude interrupted"),
                    (w, Some("limit")) if w != Some("limit") => Some("Claude usage limit reached"),
                    _ => None,
                };
                if let Some(body) = body {
                    out.push(Notification { title: name.to_owned(), body: body.to_owned() });
                }
            }
            next.insert(key, cur);
        }
        self.prev = next;
        out
    }
}

#[cfg(test)]
#[path = "notify_tests.rs"]
mod tests;
