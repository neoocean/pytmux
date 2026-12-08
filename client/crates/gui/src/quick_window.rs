//! 퀵 터미널 창 — 전역 핫키로 화면 위에서 내려오는 창(pytmux-790 S1 · 형태 A′).
//!
//! `pytmux-gui --quick` 으로 띄운 프로세스는 **창 없이 상주**하다가 설정
//! `quick-terminal-hotkey` 의 조합이 눌리면 화면 위 가장자리에 항상-위(`WindowStyle::Pin`)
//! 창을 내린다. 다시 누르면 숨긴다. 창 안은 기존 [`SessionView`] 그대로다(자기 접속 하나 ·
//! 서버는 원래 다중 클라라 와이어 변경 없음).
//!
//! # 판정은 `base`, OS 호출은 여기
//!
//! 핫키 글 풀이·토글 상태 기계·닫기 판정은 UI 의존이 없어 `base::quick_terminal` 에
//! 순수 함수로 있다. 이 모듈은 그 답대로 상류를 부르기만 한다 — 상류 재료는 전부 이미
//! 있었다(설계 문서 `pytmux/quick_terminal_design_2026-12-07` §1):
//! `register_global_shortcut` · `add_global_action` · `WindowStyle::Pin` · `hide_window` ·
//! `show_window_and_focus_app` · `on_active_window_changed`.
//!
//! # 지키는 것
//!
//! - **창은 첫 핫키에서 만든다.** 상류에는 «숨긴 채 만든다» 칸이 없다 — 기동 때 만들고 곧장
//!   숨기면 한 프레임 번쩍인다. 접속도 그때 연다: 서버는 hello 를 10초 안에 안 받으면 연결을
//!   끊는다(`protocol.HANDSHAKE_TIMEOUT`). 기동 때는 서버가 있는지(없으면 띄워서)만 확인한다.
//! - **닫기는 숨김이다**(Alt+F4 → `main.rs` 의 `on_should_close_window` → [`close_requested`]).
//!   퀵 창이 아닌 창은 종전대로 `quit_now`(pytmux-163).
//! - **창 자리 기억(`window_place::adopt`)을 안 한다.** 자리는 설정이 정하고, 그 칸은 프로세스에
//!   한 자리라 붙이면 본 창 자리를 덮어쓴다.
//! - **이슈 포커스 손잡이(`with_issue_focus`)를 안 단다.** 서버가 «이 창을 앞으로» 를 청하는
//!   길이라, 핫키로만 보여야 할 창이 서버 쪽 사정으로 튀어나오면 안 된다.
//! - 전역 핫키 등록 실패(다른 앱이 이미 쥔 조합)는 **기동 실패로 보인다** — 상류가 그 `Result`
//!   를 버리던 것을 고쳤다(`client/PROVENANCE.md` §1).

use std::cell::RefCell;

use base::quick_terminal::{
    self as qt, CloseVerdict, Hotkey, QuickEffect, QuickEvent, QuickSettings, QuickState,
};
use warpui::{AppContext, WindowId};

use crate::session_view::SessionView;

/// 퀵 창 제목 — 창에는 안 보이지만 하네스(`winlib.ps1`)가 같은 pid 의 다른 최상위 창
/// (숨은 global-hotkey 창·winit 표적 창)과 이것으로 가른다.
pub(crate) const TITLE: &str = "pytmux quick";

/// 전역 핫키가 부르는 액션 이름.
const TOGGLE_ACTION: &str = "pytmux:quick_toggle";

/// 퀵 모드의 상태. 퀵 모드가 아니면 `None` 이다 — 그러면 아래 콜백은 전부 무동작이고
/// 닫기는 종전대로 종료다.
struct Quick {
    state: QuickState,
    window: Option<WindowId>,
    /// 다시 붙을 곳(포트 미확정 이름 — `ServerLink::origin`).
    origin: String,
    settings: QuickSettings,
    wake_rx: async_channel::Receiver<()>,
    font_scale: f32,
    has_console: bool,
}

thread_local! {
    // 이벤트 루프(메인) 스레드 한 자리 — 상류 콜백이 전부 그 스레드에서 온다.
    static QUICK: RefCell<Option<Quick>> = const { RefCell::new(None) };
}

/// 우리 핫키 → 상류 `Keystroke`. Meta 는 `base` 가 이미 Alt 로 접었다.
fn keystroke(hotkey: &Hotkey) -> warpui::keymap::Keystroke {
    warpui::keymap::Keystroke {
        ctrl: hotkey.ctrl,
        alt: hotkey.alt,
        shift: hotkey.shift,
        cmd: hotkey.cmd,
        meta: false,
        key: hotkey.key.clone(),
    }
}

/// 퀵 창 하나의 창 선택지 — 항상 위 · 우리 크롬 · 화면 위 가장자리.
fn window_options(bounds: (f32, f32, f32, f32)) -> warpui::AddWindowOptions {
    use warpui::geometry::rect::RectF;
    use warpui::geometry::vector::vec2f;
    let (x, y, w, h) = bounds;
    warpui::AddWindowOptions {
        title_bar: warpui::TitleBar::Hidden,
        title: Some(TITLE.to_owned()),
        window_style: warpui_core::platform::WindowStyle::Pin,
        window_bounds: warpui_core::platform::WindowBounds::ExactPosition(RectF::new(
            vec2f(x, y),
            vec2f(w, h),
        )),
        ..Default::default()
    }
}

/// `pytmux-gui --quick` 의 몸(`main` 이 부른다). 돌아오지 않거나 실패로 끝난다.
pub(crate) fn run(spec: Option<String>, has_console: bool) -> anyhow::Result<()> {
    let settings = QuickSettings::load();
    let hotkey = match qt::parse_hotkey(&settings.hotkey) {
        Ok(Some(hotkey)) => hotkey,
        Ok(None) => crate::fatal(
            has_console,
            &format!(
                "pytmux-gui --quick: 설정 `{key}` 가 비어 있어 퀵 터미널이 꺼져 있습니다 \
                 (기본은 꺼짐). 설정 파일에 `set {key} ctrl+backtick` 처럼 적어 켭니다",
                key = qt::KEY_HOTKEY
            ),
            2,
        ),
        Err(why) => crate::fatal(
            has_console,
            &format!("pytmux-gui --quick: 설정 `{}` — {why}", qt::KEY_HOTKEY),
            2,
        ),
    };
    // 서버가 있는지 **지금** 확인한다(없으면 띄운다) — 그 실패는 첫 핫키가 아니라 기동 때
    // 보여야 한다. 접속은 닫는다: hello 없이 쥐고 있으면 서버가 10초 뒤 끊는다.
    let probe = match &spec {
        Some(spec) => proto::boot::connect_or_start_at(spec),
        None => proto::boot::connect_or_start(),
    };
    let mut probe = match probe {
        Ok(link) => link,
        Err(e) => crate::fatal(has_console, &format!("pytmux-gui --quick: {e}"), 1),
    };
    let origin = probe.origin().to_owned();
    crate::crash_hook::set_endpoint(&proto::endpoint::parse(probe.socket()));
    crate::init_locale(Some(probe.socket()));
    probe.close();
    drop(probe);

    let font_scale = base::Config::load().font_scale;
    let app_builder = warpui::platform::AppBuilder::new(
        crate::app_callbacks(),
        Box::new(crate::NoAssets),
        None,
    );
    let wake_rx = crate::install_wake();
    let label = hotkey.label();
    let _ = app_builder.run(move |ctx| {
        crate::session_view::set_os_dark(
            ctx.system_theme() == warpui::platform::SystemTheme::Dark,
        );
        crate::root_view::init(ctx);
        QUICK.with(|q| {
            *q.borrow_mut() = Some(Quick {
                state: QuickState::Absent,
                window: None,
                origin,
                settings,
                wake_rx,
                font_scale,
                has_console,
            })
        });
        ctx.add_global_action(TOGGLE_ACTION, |_: &(), ctx| toggle(ctx));
        if let Err(why) = ctx.register_global_shortcut(keystroke(&hotkey), TOGGLE_ACTION, ()) {
            crate::fatal(
                has_console,
                &format!(
                    "pytmux-gui --quick: 전역 핫키 `{label}` 를 등록하지 못했습니다 — 다른 앱이 이미 \
                     그 조합을 쓰고 있을 수 있습니다. 설정 `{}` 를 바꿔 다시 띄웁니다 ({why:#})",
                    qt::KEY_HOTKEY
                ),
                1,
            );
        }
        log::info!("quick: 전역 핫키 `{label}` 등록 — 창은 첫 핫키에서 선다");
        crate::console::say(&format!("pytmux-gui --quick: `{label}` 로 퀵 창을 엽니다\n"), false);
    });
    Ok(())
}

/// 전역 핫키 → 한 걸음.
fn toggle(ctx: &mut AppContext) {
    let window = QUICK.with(|q| q.borrow().as_ref().and_then(|q| q.window));
    let focused = window.is_some() && ctx.windows().active_window() == window;
    apply(ctx, QuickEvent::Hotkey { focused });
}

/// 상태 기계를 한 걸음 돌리고 그 답대로 OS 를 부른다.
///
/// ⚠ 상태를 빌린 채로 상류를 부르지 않는다 — 창을 보이거나 숨기는 순간 상류가 활성 창 콜백을
/// 같은 스레드에서 다시 부를 수 있다(그때 `RefCell` 이 두 번 빌려져 패닉한다).
fn apply(ctx: &mut AppContext, event: QuickEvent) {
    let decided = QUICK.with(|q| {
        let mut q = q.borrow_mut();
        let q = q.as_mut()?;
        let (next, effect) = qt::step(q.state, event);
        q.state = next;
        Some((effect, q.window))
    });
    let Some((effect, window)) = decided else { return };
    match (effect, window) {
        (QuickEffect::Create, _) => create(ctx),
        (QuickEffect::Show, Some(id)) => ctx.windows().show_window_and_focus_app(id),
        (QuickEffect::Hide, Some(id)) => ctx.windows().hide_window(id),
        _ => {}
    }
}

/// 첫 핫키 — 서버에 붙고 창을 세운다.
fn create(ctx: &mut AppContext) {
    let Some((origin, height, wake_rx, font_scale, has_console)) = QUICK.with(|q| {
        q.borrow().as_ref().map(|q| {
            (q.origin.clone(), q.settings.height_pct, q.wake_rx.clone(), q.font_scale, q.has_console)
        })
    }) else {
        return;
    };
    let link = match proto::boot::connect_or_start_at(&origin) {
        Ok(link) => link,
        Err(e) => {
            // 상주는 계속한다 — 다음 핫키가 다시 붙어 본다.
            QUICK.with(|q| {
                if let Some(q) = q.borrow_mut().as_mut() {
                    q.state = QuickState::Absent;
                }
            });
            log::warn!("quick: {origin} 에 붙지 못했다: {e}");
            if !has_console {
                crate::console::show_fatal(&format!("pytmux-gui --quick: {origin} 에 붙지 못했습니다: {e}"));
            } else {
                crate::console::say(&format!("pytmux-gui --quick: {origin} 에 붙지 못했습니다: {e}\n"), true);
            }
            return;
        }
    };
    let display = ctx.windows().active_display_bounds();
    let bounds = qt::bounds(
        (display.origin_x(), display.origin_y(), display.width(), display.height()),
        height,
    );
    let (window_id, _) = ctx.add_window(window_options(bounds), move |ctx| {
        crate::start_pump(ctx, wake_rx);
        SessionView::new(link, ctx).with_close_hides()
    });
    crate::tell_window_the_band(ctx, window_id, font_scale);
    QUICK.with(|q| {
        if let Some(q) = q.borrow_mut().as_mut() {
            q.window = Some(window_id);
        }
    });
}

/// OS 의 닫기 요청(`main.rs` 의 `on_should_close_window`) — 퀵 창이면 숨기고 `Hide` 를,
/// 아니면 `Quit` 을 돌려준다(판정은 `base` 의 `close_verdict` 한 곳).
pub(crate) fn close_requested(window_id: WindowId, ctx: &mut AppContext) -> CloseVerdict {
    let is_quick = QUICK.with(|q| q.borrow().as_ref().is_some_and(|q| q.window == Some(window_id)));
    let verdict = qt::close_verdict(is_quick);
    if verdict == CloseVerdict::Hide {
        apply(ctx, QuickEvent::CloseRequested);
    }
    verdict
}

/// 활성 창이 바뀌었다(`main.rs` 의 `on_active_window_changed`) — 퀵 창이 앞에서 밀려났으면
/// 자동 숨김 설정대로 한다. 퀵 모드가 아니면 아무 일도 없다.
pub(crate) fn active_window_changed(ctx: &mut AppContext) {
    let Some((window, autohide)) =
        QUICK.with(|q| q.borrow().as_ref().and_then(|q| q.window.map(|w| (w, q.settings.autohide))))
    else {
        return;
    };
    if ctx.windows().active_window() != Some(window) {
        apply(ctx, QuickEvent::FocusLost { autohide });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 원문에서 시험 자리를 잘라낸 본문 — 자기 문자열을 찾아 통과하는 거짓 초록을 막는다
    /// (`main.rs` 의 `the_app_is_built_with_our_callbacks` 와 같은 방법).
    fn production(source: &str) -> String {
        source
            .split("#[cfg(test)]")
            .next()
            .expect("본문은 늘 한 토막 있다")
            .to_owned()
    }

    #[test]
    fn the_quick_window_is_a_pinned_top_edge_window_with_our_chrome() {
        let options = window_options((0., 0., 1000., 400.));
        assert_eq!(options.window_style, warpui_core::platform::WindowStyle::Pin, "항상 위가 아니다");
        assert_eq!(options.title_bar, warpui::TitleBar::Hidden);
        assert_eq!(options.title.as_deref(), Some(TITLE), "하네스가 제목으로 가른다");
        match options.window_bounds {
            warpui_core::platform::WindowBounds::ExactPosition(rect) => {
                assert_eq!((rect.origin_x(), rect.origin_y(), rect.width(), rect.height()), (0., 0., 1000., 400.));
            }
            other => panic!("자리를 정하지 않았다: {other:?}"),
        }
    }

    #[test]
    fn the_keystroke_carries_every_modifier_and_never_meta() {
        let hotkey = qt::parse_hotkey("ctrl+alt+shift+super+f19").unwrap().unwrap();
        let ks = keystroke(&hotkey);
        assert!(ks.ctrl && ks.alt && ks.shift && ks.cmd && !ks.meta);
        assert_eq!(ks.key, "f19");
        let ks = keystroke(&qt::parse_hotkey("meta+q").unwrap().unwrap());
        assert!(ks.alt && !ks.meta, "상류가 Meta 를 Alt 로 접는다 — 미리 접어 둔다");
    }

    #[test]
    fn outside_quick_mode_every_callback_is_inert() {
        // 퀵 모드가 아닌 프로세스(본 창)에서 이 모듈은 아무 상태도 없다 → 닫기는 종전대로 종료.
        assert!(QUICK.with(|q| q.borrow().is_none()));
    }

    /// ★ 호출부 단언(루트 CLAUDE.md «표시 기능은 호출부까지»). 앱을 안 띄우고는 이 배선을 잴
    /// 하네스가 없으니 원문으로 잰다. 뮤테이션: 아래 줄 하나를 지우면 이 시험이 운다.
    #[test]
    fn the_os_calls_are_actually_made() {
        let src = production(include_str!("quick_window.rs"));
        for needle in [
            "ctx.register_global_shortcut(keystroke(&hotkey), TOGGLE_ACTION, ())",
            "ctx.add_global_action(TOGGLE_ACTION",
            "ctx.windows().show_window_and_focus_app(id)",
            "ctx.windows().hide_window(id)",
            "window_style: warpui_core::platform::WindowStyle::Pin",
            "apply(ctx, QuickEvent::CloseRequested)",
            "apply(ctx, QuickEvent::FocusLost { autohide })",
            "crate::start_pump(ctx, wake_rx)",
            ".with_close_hides()",
            "crate::tell_window_the_band(ctx, window_id, font_scale)",
        ] {
            assert!(src.contains(needle), "배선이 빠졌다: `{needle}`");
        }
        // 창 자리 기억은 프로세스 한 칸이라 퀵 창이 쓰면 본 창 자리를 덮는다.
        assert!(!src.contains("window_place::adopt("),"퀵 창이 창 자리 기억을 가져갔다");
        // 이슈 포커스 손잡이를 달면 서버가 숨은 퀵 창을 앞으로 끌어낼 수 있다.
        assert!(!src.contains(".with_issue_focus()"), "퀵 창에 이슈 포커스 손잡이가 붙었다");
    }

    /// `main.rs` 쪽 배선 — 닫기 콜백이 판정을 묻고, 퀵이 아니면 **다중 창 판정**으로 간다
    /// (pytmux-794 S2 — 마지막 창이면 거기서 `quit_now` · pytmux-163 대조군은
    /// `multi_window::tests::a_single_window_still_quits_the_app`). `--quick` 이 실제로 이 모듈로 간다.
    #[test]
    fn main_routes_close_and_focus_through_this_module_and_still_quits_otherwise() {
        let main = production(include_str!("main.rs"));
        for needle in [
            "match quick_window::close_requested(window_id, ctx)",
            "CloseVerdict::Hide => {",
            "ApproveTerminateResult::Cancel",
            "multi_window::close_requested(window_id, ctx)",
            "on_active_window_changed: Some(Box::new(quick_window::active_window_changed))",
            "Plan::Quick(spec) => return quick_window::run(spec, has_console)",
            "\"--quick\" => quick = true",
        ] {
            assert!(main.contains(needle), "main.rs 배선이 빠졌다: `{needle}`");
        }
    }

    /// `session_view.rs` 쪽 배선 — 우리가 그린 × 가 퀵 창에서는 꼬리에서 이 모듈의 판정으로,
    /// 보통 창에서는 다중 창 판정(pytmux-794 S2)으로 간다. 뷰 시험
    /// (`the_quick_window_close_button_hides_instead_of_quitting`)은 표식까지만 재므로, 꼬리의
    /// 호출을 지우는 뮤테이션은 여기서 잡는다.
    #[test]
    fn the_drawn_close_button_reaches_this_module() {
        // `production()` 을 쓰지 않는다 — 이 파일은 머리 쪽에 이미 `#[cfg(test)]` 항목이 있어
        // 거기서 자르면 본문 대부분이 빠진다. 시험 본문은 `session_view_tests.rs` 라 섞이지 않는다.
        let view = include_str!("session_view.rs");
        for needle in [
            "if self.close_hides {",
            "crate::quick_window::close_requested(id, ctx);",
            "crate::multi_window::close_from_view(id, ctx);",
        ] {
            assert!(view.contains(needle), "session_view.rs 배선이 빠졌다: `{needle}`");
        }
    }
}
