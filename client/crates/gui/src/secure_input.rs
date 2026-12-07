//! macOS 보안 키보드 입력(Secure Keyboard Entry · `pytmux/pytmux-794` S1).
//!
//! `EnableSecureEventInput()`/`DisableSecureEventInput()`(HIToolbox)은 **프로세스별 중첩
//! 카운터**다. 켜 둔 채 죽거나 **뒤로 물러나도 쥐고 있으면** 다른 앱의 핫키·텍스트 확장·
//! 일부 IME 가 막힌다. 그래서 두 층으로 나눈다:
//!
//! - [`Policy`] — 순수 상태기계. 「설정이 켜졌고 · 앱이 앞에 있고 · 끝나는 중이 아니다」
//!   일 때만 쥐기를 원한다. 끝(`Terminate`)은 **걸쇠**라 그 뒤에는 무엇이 와도 다시 안 켠다
//!   (해제 뒤 틱이 한 번 더 돌아 도로 켜는 일을 막는다).
//! - [`Guard`] — 원하는 상태와 쥔 상태를 맞춰 OS 를 부른다. 켜기는 **최대 한 번**이고
//!   켠 횟수와 끈 횟수가 **반드시 짝**이다(아래 시험의 카운터 오라클).
//!
//! 사건은 넷이다: 설정 값(세션 뷰 틱 · [`apply`]) · 앱 활성/비활성(`main.rs`
//! 의 `on_become_active`/`on_resigned_active` · [`app_activated`]/[`app_resigned`]) · 종료
//! ([`release_all`] — `quit_now`·패닉 훅·`on_will_terminate`·`process::exit` 자리 전부.
//! `process::exit` 는 `Drop` 을 안 돈다 — 명시 호출이 필요하다). 다른 OS 에서는 백엔드가
//! 아무 일도 안 한다.
//!
//! ⚠ 순수 층은 `base` 에 두는 것이 계층 규칙에 더 맞는다 — S1 에서는 `base/src/lib.rs` 가
//! 다른 CL 에 열려 있어 여기 둔다(UI 의존은 없다).

use std::sync::Mutex;

/// 상태기계에 들어오는 사건.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Event {
    /// 설정 `secure-keyboard-entry` 의 지금 값.
    Setting(bool),
    /// 앱이 앞으로 왔다(`NSApplicationDidBecomeActive`).
    Activated,
    /// 앱이 뒤로 물러났다(`NSApplicationDidResignActive`).
    Resigned,
    /// 프로세스가 끝난다(종료·패닉) — 걸쇠.
    Terminate,
}

/// 순수 상태기계 — 「지금 쥐고 있어야 하나」만 답한다.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Policy {
    setting: bool,
    /// 처음엔 **뒤에 있다고 본다** — 활성 알림이 오기 전에는 안 켠다(뒤에서 쥐는 것이
    /// 바로 막으려는 사고다). 맥은 띄우자마자 앞으로 오면 그 알림이 곧 온다.
    active: bool,
    terminated: bool,
}

impl Policy {
    pub const fn new() -> Self {
        Self { setting: false, active: false, terminated: false }
    }

    pub fn on(&mut self, event: Event) {
        match event {
            Event::Setting(on) => self.setting = on,
            Event::Activated => self.active = true,
            Event::Resigned => self.active = false,
            Event::Terminate => self.terminated = true,
        }
    }

    pub fn wants_held(&self) -> bool {
        self.setting && self.active && !self.terminated
    }
}

impl Default for Policy {
    fn default() -> Self {
        Self::new()
    }
}

/// OS 호출 면 — 시험은 가짜로 갈아 끼운다.
pub trait Backend {
    fn enable(&mut self);
    fn disable(&mut self);
}

/// 정책이 원하는 상태에 맞춰 OS 를 부르고, 켜기/끄기를 짝짓는다.
pub struct Guard<B: Backend> {
    backend: B,
    policy: Policy,
    held: bool,
}

impl<B: Backend> Guard<B> {
    pub const fn new(backend: B) -> Self {
        Self { backend, policy: Policy::new(), held: false }
    }

    /// 사건 하나를 먹이고 맞춘다(되풀이해 불러도 안전 — 이미 그 상태면 OS 를 안 부른다).
    pub fn on(&mut self, event: Event) {
        self.policy.on(event);
        let want = self.policy.wants_held();
        if want && !self.held {
            self.backend.enable();
            self.held = true;
        } else if !want && self.held {
            self.backend.disable();
            self.held = false;
        }
    }

    #[cfg(test)]
    pub fn is_held(&self) -> bool {
        self.held
    }
}

struct OsBackend;

#[cfg(target_os = "macos")]
mod mac {
    #[link(name = "Carbon", kind = "framework")]
    unsafe extern "C" {
        pub fn EnableSecureEventInput() -> i32;
        pub fn DisableSecureEventInput() -> i32;
        /// `Boolean`(unsigned char) — 이 시스템 어딘가에서 켜져 있나(우리 것만이 아니다).
        pub fn IsSecureEventInputEnabled() -> u8;
    }
}

impl Backend for OsBackend {
    fn enable(&mut self) {
        #[cfg(target_os = "macos")]
        // SAFETY: 인자 없는 HIToolbox 호출 — 프로세스 전역 카운터만 만진다.
        unsafe {
            let status = mac::EnableSecureEventInput();
            log::info!(
                "secure input: enable status={status} system_enabled={}",
                mac::IsSecureEventInputEnabled() != 0
            );
        }
    }
    fn disable(&mut self) {
        #[cfg(target_os = "macos")]
        // SAFETY: 위와 같다.
        unsafe {
            let status = mac::DisableSecureEventInput();
            log::info!(
                "secure input: disable status={status} system_enabled={}",
                mac::IsSecureEventInputEnabled() != 0
            );
        }
    }
}

static GLOBAL: Mutex<Guard<OsBackend>> = Mutex::new(Guard::new(OsBackend));

fn feed(event: Event) {
    // 패닉 중에도 놓을 수 있도록 오염된 락도 연다.
    let mut guard = GLOBAL.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    guard.on(event);
}

/// 설정 값에 맞춘다(세션 뷰가 틱마다 불러도 된다 — 바뀔 때만 OS 를 부른다).
pub fn apply(want: bool) {
    feed(Event::Setting(want));
}

/// 앱이 앞으로 왔다 — 설정이 켜져 있으면 쥔다.
pub fn app_activated() {
    feed(Event::Activated);
}

/// 앱이 뒤로 물러났다 — 쥐고 있으면 놓는다(뒤에서 쥐면 다른 앱의 입력이 막힌다).
pub fn app_resigned() {
    feed(Event::Resigned);
}

/// 모든 종료 길에서 부른다 — 놓고, 다시는 안 켠다(걸쇠).
pub fn release_all() {
    feed(Event::Terminate);
}

#[cfg(test)]
mod tests {
    use super::*;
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
            // 뒤로 물러나면 놓고, 앞으로 오면 다시 쥔다.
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

    /// 호출부 오라클: 프로세스를 끝내는 모든 자리가 앞에서 해제한다(뮤테이션 = 한 자리의
    /// 해제 호출을 지우면 이 시험이 빨개진다).
    #[test]
    fn every_exit_path_releases_secure_input_first() {
        for (name, src) in [
            ("main.rs", include_str!("main.rs")),
            ("crash_hook.rs", include_str!("crash_hook.rs")),
        ] {
            let lines: Vec<&str> = src.lines().collect();
            let mut seen = 0;
            for (i, line) in lines.iter().enumerate() {
                let code = line.split("//").next().unwrap_or("");
                if !code.contains("process::exit(") {
                    continue;
                }
                seen += 1;
                let from = i.saturating_sub(40);
                let window = lines[from..i].join("\n");
                assert!(
                    window.contains("secure_input::release_all()"),
                    "{name}:{} — process::exit 앞에 해제 호출이 없다",
                    i + 1
                );
            }
            assert!(seen > 0, "{name}: exit 자리를 하나도 못 찾았다 — 오라클 고장");
        }
    }

    /// 호출부 오라클: 앱 콜백 한 벌이 활성·비활성·종료 알림을 이 모듈에 잇는다(뮤테이션 =
    /// 한 줄을 지우면 빨개진다). 부정 단언이 아니라 **그 줄이 실제로 있는지**를 잰다.
    #[test]
    fn app_callbacks_wire_activation_and_termination() {
        let src = include_str!("main.rs");
        let start = src.find("fn app_callbacks()").expect("app_callbacks 를 못 찾았다");
        let body = &src[start..];
        let body = &body[..body.find("\n}").expect("app_callbacks 끝")];
        let code: String = body
            .lines()
            .map(|l| l.split("//").next().unwrap_or(""))
            .collect::<Vec<_>>()
            .join("\n");
        for (hook, call) in [
            ("on_become_active", "secure_input::app_activated()"),
            ("on_resigned_active", "secure_input::app_resigned()"),
            ("on_will_terminate", "secure_input::release_all()"),
        ] {
            let at = code.find(hook).unwrap_or_else(|| panic!("{hook} 가 등록되지 않았다"));
            let line_end = code[at..].find('\n').map_or(code.len(), |n| at + n);
            assert!(
                code[at..line_end].contains(call),
                "{hook} 가 {call} 를 부르지 않는다"
            );
        }
    }
}
