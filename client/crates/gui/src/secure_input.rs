//! macOS 보안 키보드 입력(Secure Keyboard Entry · `pytmux/pytmux-794` S1).
//!
//! `EnableSecureEventInput()`/`DisableSecureEventInput()`(HIToolbox)은 **프로세스별 중첩
//! 카운터**다. 켜 둔 채 죽거나 **뒤로 물러나도 쥐고 있으면** 다른 앱의 핫키·텍스트 확장·
//! 일부 IME 가 막힌다. 그래서 두 층으로 나눈다:
//!
//! - [`Policy`](base::secure_input::Policy) — 순수 상태기계. 「설정이 켜졌고 · 앱이 앞에 있고 · 끝나는 중이 아니다」
//!   일 때만 쥐기를 원한다. 끝(`Terminate`)은 **걸쇠**라 그 뒤에는 무엇이 와도 다시 안 켠다
//!   (해제 뒤 틱이 한 번 더 돌아 도로 켜는 일을 막는다).
//! - [`Guard`](base::secure_input::Guard) — 원하는 상태와 쥔 상태를 맞춰 OS 를 부른다. 켜기는 **최대 한 번**이고
//!   켠 횟수와 끈 횟수가 **반드시 짝**이다(`base` 시험의 카운터 오라클).
//!
//! 사건은 넷이다: 설정 값(세션 뷰 틱 · [`apply`]) · 앱 활성/비활성(`main.rs`
//! 의 `on_become_active`/`on_resigned_active` · [`app_activated`]/[`app_resigned`]) · 종료
//! ([`release_all`] — `quit_now`·패닉 훅·`on_will_terminate`·`process::exit` 자리 전부.
//! `process::exit` 는 `Drop` 을 안 돈다 — 명시 호출이 필요하다). 다른 OS 에서는 백엔드가
//! 아무 일도 안 한다.
//!
//! 순수 층(정책·짝 맞추기·자물쇠 표식)은 `base::secure_input` 이다 — 여기는 OS 백엔드와
//! 프로세스 전역 한 벌, 그리고 그 한 벌에 사건을 먹이는 자리들의 **호출부 오라클**이다.

use std::sync::Mutex;

use base::secure_input::{Backend, Event, Guard};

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

/// 지금 우리가 쥐고 있나 — 상태줄 자물쇠가 읽는다(우리 몫만; 다른 앱이 쥔 것은 모른다).
pub fn is_held() -> bool {
    GLOBAL.lock().unwrap_or_else(std::sync::PoisonError::into_inner).is_held()
}

/// 이 OS 에 그 장치가 있나(macOS 만) — 없으면 자물쇠가 «막지 않는다»고 말한다.
pub const SUPPORTED: bool = cfg!(target_os = "macos");

#[cfg(test)]
mod tests {
    // 정책·짝 오라클(활성/비활성/종료 표 · 카운터 쌍 · 대조군)은 `base/src/secure_input_tests.rs`
    // 로 옮겼다 — 순수 층이 거기 산다.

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
