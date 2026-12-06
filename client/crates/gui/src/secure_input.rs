//! macOS 보안 키보드 입력(Secure Keyboard Entry · `pytmux/pytmux-794` 첫 슬라이스).
//!
//! `EnableSecureEventInput()`/`DisableSecureEventInput()`(HIToolbox)은 **프로세스별 중첩
//! 카운터**다. 켜 둔 채 죽으면 그 프로세스가 사라질 때까지 다른 앱의 핫키·텍스트 확장이
//! 막히므로, **켠 횟수와 끈 횟수가 반드시 짝이 맞아야** 한다 — 그래서 우리는 최대 한 번만
//! 켜고([`Guard::held`]), 모든 종료 길(`quit_now`·패닉 훅·`process::exit` 자리)이
//! [`release_all`] 을 부른다(`process::exit` 는 `Drop` 을 안 돈다 — 명시 호출이 필요하다).
//! 짝은 아래 시험의 가짜 백엔드가 센다. 다른 OS 에서는 백엔드가 아무 일도 안 한다.

use std::sync::Mutex;

/// OS 호출 면 — 시험은 가짜로 갈아 끼운다.
pub trait Backend {
    fn enable(&mut self);
    fn disable(&mut self);
}

/// 켠 상태를 기억해 켜기/끄기를 짝짓는다.
pub struct Guard<B: Backend> {
    backend: B,
    held: bool,
}

impl<B: Backend> Guard<B> {
    pub const fn new(backend: B) -> Self {
        Self { backend, held: false }
    }

    /// 원하는 상태에 맞춘다(되풀이해 불러도 안전 — 이미 그 상태면 아무것도 안 한다).
    pub fn apply(&mut self, want: bool) {
        if want && !self.held {
            self.backend.enable();
            self.held = true;
        } else if !want && self.held {
            self.backend.disable();
            self.held = false;
        }
    }

    /// 종료 길 — 쥐고 있으면 놓는다.
    pub fn release(&mut self) {
        self.apply(false);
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
    }
}

impl Backend for OsBackend {
    fn enable(&mut self) {
        #[cfg(target_os = "macos")]
        // SAFETY: 인자 없는 HIToolbox 호출 — 프로세스 전역 카운터만 만진다.
        unsafe {
            mac::EnableSecureEventInput();
        }
    }
    fn disable(&mut self) {
        #[cfg(target_os = "macos")]
        // SAFETY: 위와 같다.
        unsafe {
            mac::DisableSecureEventInput();
        }
    }
}

static GLOBAL: Mutex<Guard<OsBackend>> = Mutex::new(Guard::new(OsBackend));

/// 설정 값에 맞춘다(세션 뷰가 틱마다 불러도 된다 — 바뀔 때만 OS 를 부른다).
pub fn apply(want: bool) {
    if let Ok(mut guard) = GLOBAL.lock() {
        guard.apply(want);
    }
}

/// 모든 종료 길에서 부른다 — 패닉 중에도 안전하도록 락이 오염돼도 놓는다.
pub fn release_all() {
    let mut guard = GLOBAL.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    guard.release();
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

    #[test]
    fn enable_and_disable_pair_up_and_repeats_are_idempotent() {
        let (mut g, calls) = guard();
        g.apply(false);
        assert_eq!(calls.get(), (0, 0), "꺼진 채 끄기는 OS 를 안 부른다");
        g.apply(true);
        g.apply(true);
        assert_eq!(calls.get(), (1, 0), "두 번 켜도 한 번만(중첩 카운터를 안 쌓는다)");
        g.apply(false);
        g.apply(false);
        assert_eq!(calls.get(), (1, 1));
        assert!(!g.is_held());
    }

    #[test]
    fn release_lets_go_only_when_held() {
        let (mut g, calls) = guard();
        g.release();
        assert_eq!(calls.get(), (0, 0));
        g.apply(true);
        g.release();
        assert_eq!(calls.get(), (1, 1), "종료 길의 해제가 짝을 맞춘다");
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
}
