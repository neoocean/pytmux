//! 보안 키보드 입력(Secure Keyboard Entry · `pytmux/pytmux-794`)의 **순수 층** — 언제 쥐나 ·
//! 켜기/끄기 짝 · 상태줄 자물쇠 표식.
//!
//! OS 호출(`EnableSecureEventInput`/`DisableSecureEventInput` · HIToolbox)은 뷰 크레이트
//! (`gui/src/secure_input.rs`)가 [`Backend`] 를 구현해 건다. 여기는 UI·OS 의존이 없다(계층
//! 게이트) — S1 에서는 `lib.rs` 가 다른 CL 에 열려 있어 gui 에 두었던 것을 옮겨 왔다.
//!
//! 그 API 는 **프로세스별 중첩 카운터**라, 켜 둔 채 죽거나 **뒤로 물러나도 쥐고 있으면**
//! 다른 앱의 핫키·텍스트 확장·일부 IME 가 막힌다. 그래서:
//!
//! - [`Policy`] — 「설정이 켜졌고 · 앱이 앞에 있고 · 끝나는 중이 아니다」일 때만 쥐기를
//!   원한다. 끝(`Terminate`)은 **걸쇠**라 그 뒤에는 무엇이 와도 다시 안 켠다.
//! - [`Guard`] — 원하는 상태와 쥔 상태를 맞춰 OS 를 부른다. 켜기는 **최대 한 번**이고
//!   켠 횟수와 끈 횟수가 **반드시 짝**이다(시험의 카운터 오라클).
//! - [`lock_badge`] — 상태줄 자물쇠가 무엇을 말할지(설정 · 지금 쥐었나 · 이 OS 가 되나).

use crate::i18n::t;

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

    /// 지금 OS 에 켜 둔 상태인가(우리 몫만 — 다른 앱이 쥔 것은 모른다).
    pub fn is_held(&self) -> bool {
        self.held
    }
}

/// 상태줄 자물쇠가 말하는 것.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LockBadge {
    /// 쥐고 있다 — 이 창에 치는 키를 다른 프로세스가 못 엿본다.
    Held,
    /// 켜 두었지만 지금은 놓았다(앱이 뒤에 있다 — 앞으로 오면 다시 쥔다).
    Released,
    /// 켜 두었지만 이 OS 에는 그 장치가 없다(macOS 만) — 아무것도 안 막는다.
    Unsupported,
}

impl LockBadge {
    /// 자물쇠 옆 글자(한국어 원문이 키 — 영어 짝은 `i18n/en_core.rs`).
    pub fn label(self) -> &'static str {
        match self {
            LockBadge::Held => t("보안 입력"),
            LockBadge::Released => t("보안 입력(대기)"),
            LockBadge::Unsupported => t("보안 입력(macOS 전용)"),
        }
    }

    /// 실제로 막고 있나 — 뷰가 강조색과 흐린 색을 가른다. 막지 않는 상태를 막는 것처럼
    /// 그리면 그것이 곧 거짓 안심이다.
    pub fn protecting(self) -> bool {
        matches!(self, LockBadge::Held)
    }
}

/// 상태줄 자물쇠 — 설정이 꺼져 있으면 아무것도 안 그린다. `supported` 는 이 OS 에 그
/// 장치가 있나(macOS), `held` 는 지금 쥐었나([`Guard::is_held`]).
pub fn lock_badge(setting: bool, supported: bool, held: bool) -> Option<LockBadge> {
    if !setting {
        return None;
    }
    Some(if !supported {
        LockBadge::Unsupported
    } else if held {
        LockBadge::Held
    } else {
        LockBadge::Released
    })
}

#[cfg(test)]
#[path = "secure_input_tests.rs"]
mod tests;
