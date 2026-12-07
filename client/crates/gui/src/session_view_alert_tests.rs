//! pytmux-788 2조각 — 서버의 `t:"alert"` 가 **OS 알리미 대역**까지 닿나.
//!
//! 관문의 GUI 절반이다(서버 절반 = `tests/test_desktop_alert.py` 의 격리 서버 시험). 링크는
//! 진짜(`ServerLink::detached`)이고 퍼올리기도 실제와 같은 길(`pump_headless`)이다 — 바꿔
//! 끼운 것은 OS 호출([`proto::notify::Notifier`]) 하나뿐이다.
//!
//! 되돌리면 실패해야 하는 오라클:
//!   · 가로채기 팔을 지우면(프레임이 `apply` 로 떨어져 버려진다) → `alert_bell_reaches_the_notifier`
//!   · `desktop-notify` 를 안 보면                              → `alert_is_silent_when_the_setting_is_off`
//!   · 창 포커스를 안 보면                                      → `alert_is_silent_while_the_window_is_in_front`
//!   · 폭주 막이를 빼면                                          → `an_osc_flood_is_capped`
//!   · Dock/작업표시줄 주의 요청 표시를 안 세우면                 → `alert_bell_reaches_the_notifier`

use super::*;
use proto::link::{LinkEvent, Sent};
use proto::message::ServerMessage;
use std::sync::{Arc, Mutex};

struct Rec(Arc<Mutex<Vec<String>>>);
impl proto::notify::Notifier for Rec {
    fn notify(&mut self, n: &proto::notify::Notification) {
        self.0.lock().unwrap().push(format!("{}:{}", n.title, n.body));
    }
}

/// 소켓 없는 뷰 + 가짜 알리미. 창은 **뒤에 있고** 설정은 `on` 이다(시험마다 바꾼다).
fn view() -> (SessionView, std::sync::mpsc::Sender<LinkEvent>, Arc<Mutex<Vec<String>>>) {
    base::config::redirect_writes(
        std::env::temp_dir().join(format!("pytmux-gui-test-config-{}", std::process::id())),
    );
    let (link, tx, sent): (_, _, Sent) = ServerLink::detached("/tmp/test.sock");
    std::mem::forget(tx.clone());
    std::mem::forget(sent);
    let mut view = SessionView::with_font(link, warpui::fonts::FamilyId(0));
    let log = Arc::new(Mutex::new(Vec::new()));
    view.notifier = Box::new(Rec(log.clone()));
    view.window_focus = Some(false);
    view.config.desktop_notify = true;
    let layout: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "layout", "cols": 80, "rows": 4, "active": 1,
        "panes": [{"id": 1, "x": 0, "y": 0, "w": 80, "h": 4, "title": "sh", "active": true}]
    }))
    .unwrap();
    tx.send(LinkEvent::Message(Box::new(layout))).unwrap();
    view.pump_headless();
    (view, tx, log)
}

fn alert(kind: &str, title: &str, body: &str) -> LinkEvent {
    let msg: ServerMessage = serde_json::from_value(serde_json::json!({
        "t": "alert", "pane": 1, "kind": kind, "wid": 1, "tab": "T", "title": title, "body": body
    }))
    .unwrap();
    LinkEvent::Message(Box::new(msg))
}

#[test]
fn alert_bell_reaches_the_notifier() {
    let (mut view, tx, log) = view();
    assert!(!view.attention_wanted);
    tx.send(alert("bell", "", "")).unwrap();
    view.pump_headless();
    assert_eq!(*log.lock().unwrap(), vec!["T:Bell".to_owned()]);
    // Dock 아이콘 튀기기 / 작업표시줄 깜빡임은 창이 있는 판(`pump`)이 이 표시를 보고 건다.
    assert!(view.attention_wanted, "알림을 띄웠는데 Dock/작업표시줄 주의 요청이 안 섰다");
}

#[test]
fn alert_osc_keeps_the_apps_title() {
    let (mut view, tx, log) = view();
    tx.send(alert("osc", "make", "done")).unwrap();
    tx.send(alert("osc", "", "hi")).unwrap();
    view.pump_headless();
    assert_eq!(*log.lock().unwrap(), vec!["make:done".to_owned(), "T:hi".to_owned()]);
}

#[test]
fn alert_is_silent_when_the_setting_is_off() {
    let (mut view, tx, log) = view();
    view.config.desktop_notify = false;
    tx.send(alert("bell", "", "")).unwrap();
    view.pump_headless();
    assert!(log.lock().unwrap().is_empty());
    assert!(!view.attention_wanted);
}

#[test]
fn alert_is_silent_while_the_window_is_in_front() {
    let (mut view, tx, log) = view();
    view.window_focus = Some(true);
    tx.send(alert("bell", "", "")).unwrap();
    view.pump_headless();
    assert!(log.lock().unwrap().is_empty());
}

#[test]
fn an_osc_flood_is_capped() {
    let (mut view, tx, log) = view();
    for i in 0..20 {
        tx.send(alert("osc", "", &format!("n{i}"))).unwrap();
    }
    view.pump_headless();
    // ⛔ 잠금을 한 번만 잡는다 — 실패 메시지에서 또 잡으면 실패가 교착으로 바뀐다(실측).
    let got = log.lock().unwrap().clone();
    assert_eq!(got.len(), 3, "{got:?}");
}
