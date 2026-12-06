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
