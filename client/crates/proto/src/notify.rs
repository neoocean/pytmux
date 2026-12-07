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
//! 알림으로는 잡음이다. 앱이 알리고 싶으면 OSC 9/777 이 그 자리다.
//!
//! **둘째 재료는 서버의 `t:"alert"`** 다(2조각 · cap `alert`) — status 칸으로는 못 나르는
//! 것: 패널 앱의 OSC 9 / OSC 777 notify 와 **보고 있는 탭**의 벨(그 탭은 `bell` 칸이 안
//! 켜진다 — 사용자가 이미 본다는 뜻이라). 그것은 가장자리가 아니라 사건이라 [`Alert`] 가
//! 바로 알림 한 건이 된다. 뒷탭 벨은 서버가 안 보내므로 위 가장자리와 겹치지 않는다.
//!
//! 앱이 OSC 9 를 쏟으면 OS 알림이 쏟아진다 — [`RateLimit`] 가 그 앞에 선다.
//!
//! 가장자리 판정은 [`NotifyWatcher`] 가 직전 값을 들고 한다. 처음 본 탭은 기준선만 잡고
//! 알리지 않는다(붙자마자 이미 켜져 있던 벨로 알림이 쏟아지면 안 된다). **창이 앞에 있을 때
//! 안 띄우는 것·설정으로 끄는 것은 부르는 쪽 몫**이다 — 여기는 순수 판정이고, OS 호출은
//! [`Notifier`] 뒤에 있다(시험은 대역).

use std::collections::{HashMap, VecDeque};
use std::time::{Duration, Instant};

use crate::tabs::Tab;

/// 알림 한 건.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Notification {
    pub title: String,
    pub body: String,
}

/// OS 알림을 실제로 띄우는 자리. 구현은 플랫폼마다 다르다(macOS = 알림 센터 ·
/// Windows = 토스트 · 리눅스 = `notify-send`). Dock/작업표시줄 주의 요청은 창이 필요해
/// 여기가 아니라 뷰가 한다(`ViewContext::request_user_attention`).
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

/// 서버가 보낸 알릴 일 한 건(`t:"alert"`).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Alert {
    /// `bell` · `osc`.
    pub kind: String,
    /// 그 패널이 사는 탭 이름(팝업이면 빈 문자열).
    pub tab: String,
    pub title: String,
    pub body: String,
}

impl Alert {
    /// 알림 한 건으로 — 제목이 비면 탭 이름, 그것도 비면 `pytmux`. 본문이 빈 벨은 `Bell`
    /// (가장자리 벨과 같은 낱말). 쓸 글이 하나도 없으면 `None`.
    pub fn notification(&self) -> Option<Notification> {
        let body = if !self.body.is_empty() {
            self.body.clone()
        } else if self.kind == "bell" {
            "Bell".to_owned()
        } else {
            String::new()
        };
        let title = [&self.title, &self.tab]
            .into_iter()
            .find(|s| !s.is_empty())
            .cloned()
            .unwrap_or_else(|| "pytmux".to_owned());
        if body.is_empty() && self.title.is_empty() {
            return None;
        }
        Some(Notification { title, body })
    }
}

/// 폭주 막이 — 어느 `per` 구간에도 최대 `max` 건. 넘치는 것은 **버린다**(밀어 두면 앱이
/// 멎은 뒤에도 알림이 한참 흘러나온다).
#[derive(Debug, Clone)]
pub struct RateLimit {
    per: Duration,
    max: usize,
    sent: VecDeque<Instant>,
}

impl Default for RateLimit {
    fn default() -> Self {
        Self::new(3, Duration::from_secs(10))
    }
}

impl RateLimit {
    pub fn new(max: usize, per: Duration) -> Self {
        Self { per, max, sent: VecDeque::new() }
    }

    /// `now` 에 한 건 보내도 되나 — 되면 그 자리를 차지한다.
    pub fn allow(&mut self, now: Instant) -> bool {
        while let Some(&t) = self.sent.front() {
            if now.saturating_duration_since(t) >= self.per {
                self.sent.pop_front();
            } else {
                break;
            }
        }
        if self.sent.len() >= self.max {
            return false;
        }
        self.sent.push_back(now);
        true
    }
}

#[cfg(test)]
#[path = "notify_tests.rs"]
mod tests;
