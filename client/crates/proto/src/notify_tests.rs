use super::*;

fn tab(wid: i64, bell: bool, claude: Option<&str>) -> Tab {
    Tab {
        index: wid as usize,
        name: format!("t{wid}"),
        wid: Some(wid),
        bell,
        claude: claude.map(str::to_owned),
        ..Tab::default()
    }
}

#[derive(Default)]
struct Fake(Vec<Notification>);
impl Notifier for Fake {
    fn notify(&mut self, n: &Notification) {
        self.0.push(n.clone());
    }
}

#[test]
fn first_sight_is_baseline_only() {
    let mut w = NotifyWatcher::default();
    assert!(w.saw_tabs(&[tab(1, true, Some("limit"))]).is_empty());
}

#[test]
fn bell_fires_on_rising_edge_only() {
    let mut w = NotifyWatcher::default();
    w.saw_tabs(&[tab(1, false, None)]);
    let got = w.saw_tabs(&[tab(1, true, None)]);
    assert_eq!(got, vec![Notification { title: "t1".into(), body: "Bell".into() }]);
    assert!(w.saw_tabs(&[tab(1, true, None)]).is_empty());
}

#[test]
fn claude_turn_end_interrupt_and_limit() {
    let mut w = NotifyWatcher::default();
    w.saw_tabs(&[tab(1, false, Some("busy"))]);
    let a = w.saw_tabs(&[tab(1, false, Some("idle"))]);
    assert_eq!(a[0].body, "Claude finished");
    w.saw_tabs(&[tab(1, false, Some("busy"))]);
    let b = w.saw_tabs(&[tab(1, false, Some("interrupted"))]);
    assert_eq!(b[0].body, "Claude interrupted");
    let c = w.saw_tabs(&[tab(1, false, Some("limit"))]);
    assert_eq!(c[0].body, "Claude usage limit reached");
    assert!(w.saw_tabs(&[tab(1, false, Some("limit"))]).is_empty());
    // idle -> busy 는 알리지 않는다.
    w.saw_tabs(&[tab(1, false, Some("idle"))]);
    assert!(w.saw_tabs(&[tab(1, false, Some("busy"))]).is_empty());
}

#[test]
fn fake_notifier_receives() {
    let mut f = Fake::default();
    f.notify(&Notification { title: "a".into(), body: "b".into() });
    assert_eq!(f.0.len(), 1);
}

fn alert(kind: &str, tab: &str, title: &str, body: &str) -> Alert {
    Alert { kind: kind.into(), tab: tab.into(), title: title.into(), body: body.into() }
}

#[test]
fn alert_bell_uses_the_tab_name_and_the_edge_word() {
    // 보고 있는 탭의 벨(서버 `t:"alert"`)도 가장자리 벨과 같은 모양으로 뜬다.
    assert_eq!(
        alert("bell", "T", "", "").notification(),
        Some(Notification { title: "T".into(), body: "Bell".into() })
    );
}

#[test]
fn alert_osc_keeps_the_apps_title_and_body() {
    // OSC 777 notify — 앱이 준 제목이 탭 이름을 이긴다.
    assert_eq!(
        alert("osc", "T", "build", "done").notification(),
        Some(Notification { title: "build".into(), body: "done".into() })
    );
    // OSC 9 — 제목이 없으면 탭 이름, 그것도 없으면(팝업) `pytmux`.
    assert_eq!(alert("osc", "T", "", "hi").notification().unwrap().title, "T");
    assert_eq!(alert("osc", "", "", "hi").notification().unwrap().title, "pytmux");
    // 쓸 글이 없으면 알림이 아니다.
    assert_eq!(alert("osc", "T", "", "").notification(), None);
}

#[test]
fn rate_limit_drops_the_flood_and_recovers() {
    let t0 = Instant::now();
    let mut r = RateLimit::new(3, Duration::from_secs(10));
    assert!(r.allow(t0));
    assert!(r.allow(t0));
    assert!(r.allow(t0 + Duration::from_secs(1)));
    assert!(!r.allow(t0 + Duration::from_secs(2)), "넷째는 막힌다");
    assert!(!r.allow(t0 + Duration::from_secs(9)));
    // 처음 둘이 구간을 벗어나면 다시 열린다.
    assert!(r.allow(t0 + Duration::from_secs(10)));
    assert!(r.allow(t0 + Duration::from_secs(10)));
    assert!(!r.allow(t0 + Duration::from_secs(10)));
}
