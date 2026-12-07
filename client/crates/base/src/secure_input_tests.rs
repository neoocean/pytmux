use super::*;
use crate::i18n::with_locale;
use std::cell::Cell;
use std::rc::Rc;

struct Fake(Rc<Cell<(u32, u32)>>);
impl Backend for Fake {
    fn enable(&mut self) {
        let (e, d) = self.0.get();
        self.0.set((e + 1, d));
    }
    fn disable(&mut self) {
        let (e, d) = self.0.get();
        self.0.set((e, d + 1));
    }
}

fn guard() -> (Guard<Fake>, Rc<Cell<(u32, u32)>>) {
    let calls = Rc::new(Cell::new((0, 0)));
    (Guard::new(Fake(calls.clone())), calls)
}

use Event::*;

/// 활성/비활성/종료 표 — (사건 차례, 끝난 뒤 (켠 횟수, 끈 횟수), 쥐고 있나).
#[test]
fn activation_and_termination_table() {
    let table: &[(&[Event], (u32, u32), bool)] = &[
        // 뒤에 있는 동안 설정을 켜도 안 쥔다(처음엔 비활성으로 본다).
        (&[Setting(true)], (0, 0), false),
        (&[Setting(true), Activated], (1, 0), true),
        (&[Activated, Setting(true)], (1, 0), true),
        // 뒤로 물러나면 놓고(§3 ①), 앞으로 오면 다시 쥔다.
        (&[Setting(true), Activated, Resigned], (1, 1), false),
        (&[Setting(true), Activated, Resigned, Activated], (2, 1), true),
        // 설정을 끄면 앞에 있어도 놓는다.
        (&[Setting(true), Activated, Setting(false)], (1, 1), false),
        // 종료는 놓고, 그 뒤의 틱·활성은 다시 안 켠다(걸쇠).
        (&[Setting(true), Activated, Terminate], (1, 1), false),
        (&[Setting(true), Activated, Terminate, Setting(true), Activated], (1, 1), false),
        // 쥐지 않은 채 끝나면 OS 를 안 부른다.
        (&[Activated, Terminate], (0, 0), false),
        (&[Terminate, Terminate], (0, 0), false),
    ];
    for (events, calls_want, held_want) in table {
        let (mut g, calls) = guard();
        for e in *events {
            g.on(*e);
        }
        assert_eq!(calls.get(), *calls_want, "{events:?}");
        assert_eq!(g.is_held(), *held_want, "{events:?}");
    }
}

/// 카운터 쌍 오라클 — 길이 6 까지의 **모든** 사건 차례에서: 켠 횟수 - 끈 횟수 는 언제나
/// 쥠(0/1)과 같고(중첩을 안 쌓는다), 종료 뒤에는 정확히 짝이 맞는다.
#[test]
fn enable_disable_counts_always_pair_up() {
    const ALL: [Event; 5] = [Setting(true), Setting(false), Activated, Resigned, Terminate];
    fn walk(prefix: &mut Vec<Event>, depth: usize) {
        let (mut g, calls) = guard();
        for e in prefix.iter() {
            g.on(*e);
            let (en, dis) = calls.get();
            assert!(en >= dis && en - dis == u32::from(g.is_held()), "{prefix:?}");
        }
        g.on(Terminate);
        let (en, dis) = calls.get();
        assert_eq!(en, dis, "종료 뒤 짝이 안 맞는다: {prefix:?}");
        if depth == 0 {
            return;
        }
        for e in ALL {
            prefix.push(e);
            walk(prefix, depth - 1);
            prefix.pop();
        }
    }
    walk(&mut Vec::new(), 6);
}

/// 대조군 — 설정이 한 번도 켜지지 않으면 어떤 활성/비활성/종료 차례에서도 한 번도 안 켠다.
#[test]
fn setting_off_never_enables() {
    let events = [Activated, Resigned, Activated, Setting(false), Activated, Terminate];
    let (mut g, calls) = guard();
    for e in events {
        g.on(e);
        assert_eq!(calls.get(), (0, 0), "{e:?}");
    }
}

/// 자물쇠 표 — 설정이 꺼지면 아무것도 없고, 켜지면 **실제로 막고 있을 때만** 강조한다.
#[test]
fn lock_badge_table() {
    use LockBadge::*;
    // (설정, 지원 OS, 쥠) → 표식
    let table = [
        ((false, true, false), None),
        ((false, true, true), None),
        ((false, false, false), None),
        ((true, true, true), Some(Held)),
        ((true, true, false), Some(Released)),
        ((true, false, false), Some(Unsupported)),
        // 지원 안 되는 OS 에서 쥠이 참일 수는 없지만, 와도 «막는다»고 말하지 않는다.
        ((true, false, true), Some(Unsupported)),
    ];
    for ((setting, supported, held), want) in table {
        assert_eq!(lock_badge(setting, supported, held), want, "{setting} {supported} {held}");
    }
    assert!(Held.protecting());
    assert!(!Released.protecting() && !Unsupported.protecting(), "막지 않는데 강조한다");
}

#[test]
fn lock_badge_labels_are_translated() {
    with_locale("ko", || {
        assert_eq!(LockBadge::Held.label(), "보안 입력");
        assert_eq!(LockBadge::Unsupported.label(), "보안 입력(macOS 전용)");
    });
    with_locale("en", || {
        assert_eq!(LockBadge::Held.label(), "Secure input");
        assert_eq!(LockBadge::Released.label(), "Secure input (paused)");
        assert_eq!(LockBadge::Unsupported.label(), "Secure input (macOS only)");
    });
}
