//! 다중 창(`pytmux/pytmux-794` S2) — 창마다 서버 접속(`Link`) 하나, 마지막 창만 앱을 끝낸다.
//!
//! 판정(닫기 표 · 창 순번)은 `base::multi_window` 한 곳이고, 여기는 그 판정을 OS·상류에 잇는
//! 자리다. 정본 Textual 클라에는 짝이 없다 — 갈림 ⓒ(OS 창 통합 · 사용자 결정 2026-12-08 ·
//! DIVERGE(multi-window): 갈림 대장의 수명 줄).
//!
//! # 창 하나의 일생
//!
//! 1. **연다** — 첫 창은 `main` 이 세우고 [`adopt`] 로 등록한다. 둘째부터는 [`open_new`] 가
//!    같은 엔드포인트에 **새 접속**을 열고(서버는 다중 클라라 서버 변경 없음) 창을 세운 뒤,
//!    그 창이 hello 를 보내자마자 **같은 세션의 새 탭**을 연다(사용자 결정 —
//!    `SessionView::with_new_tab`).
//! 2. **닫기 요청** — Alt+F4·작업 표시줄 «창 닫기»·맥 신호등은 상류가 `on_should_close_window`
//!    로 묻고(`main::app_callbacks` → [`close_requested`]), 우리가 그린 × 는 꼬리에서
//!    [`close_from_view`] 로 온다. **둘 다 같은 [`decide`]** 를 지난다:
//!    마지막 창이면 `quit_now`(종전 그대로), 아니면 그 창만 닫는다.
//! 3. **닫힘** — 상류가 창을 놓으면 `on_window_will_close` → [`window_closed`] 가 등록부에서
//!    빼고 순번을 돌려준다. 그 콜백이 있어야 상류가 `handle_window_closed` 를 부른다
//!    (`main::app_callbacks` 문서 — 없으면 창이 **놓이지 않는다**). 놓인 창의 `SessionView` 가
//!    드롭되면서 그 링크도 드롭되고, 링크는 드롭될 때 소켓을 닫는다(`proto::link` 의
//!    `impl Drop for ServerLink`) — 서버에 유령 클라가 안 남는다.
//!
//! # ⛔ 유령 프로세스를 막는 줄 셋 (pytmux-163 재발 방지)
//!
//! - [`decide`] 는 남은 창을 **등록부 ∩ 상류의 살아 있는 창**으로 센다 — 닫힘 소식을 놓친 창을
//!   세면 마지막 창을 «창만 닫기» 로 접는다.
//! - 마지막 창은 상류의 비동기 닫기를 기다리지 않고 `quit_now` 로 끝낸다(종전 그대로).
//! - [`window_closed`] 가 등록부를 비웠는데 아직 살아 있으면(어느 길로든 마지막 창이 놓였다)
//!   그 자리에서 `quit_now` 다 — 창 없는 프로세스는 남기지 않는다.

use std::cell::RefCell;

use base::multi_window::{self as mw, CloseAction, Slots};
use warpui::{AppContext, WindowId};
use warpui_core::ClosedWindowData;
use warpui_core::platform::app::ApproveTerminateResult;

/// 프로세스의 창 등록부. UI 는 메인 스레드 하나라 스레드 지역으로 둔다.
#[derive(Default)]
struct Registry {
    /// 새 창이 붙을 곳 — 첫 창 링크의 `origin`(포트 미확정 이름 · 재접속과 같은 이름).
    /// 데모(링크 없음)면 `None` 이고 새 창을 열지 않는다.
    origin: Option<String>,
    /// 읽기 스레드 깨움(`main::install_wake`) — 새 창의 펌프도 같은 신호를 받는다.
    wake: Option<async_channel::Receiver<()>>,
    slots: Slots,
    /// 등록된 창과 그 순번.
    windows: Vec<(WindowId, u32)>,
}

thread_local! {
    static REG: RefCell<Registry> = RefCell::new(Registry::default());
}

/// 새 창이 붙을 곳과 깨움 신호를 적어 둔다(`main` 이 첫 창을 세우기 전에 한 번).
pub(crate) fn set_origin(origin: Option<String>, wake: async_channel::Receiver<()>) {
    REG.with(|r| {
        let mut r = r.borrow_mut();
        r.origin = origin;
        r.wake = Some(wake);
    });
}

/// 창을 등록부에 넣고 순번을 받는다(OS 호출 없음 — 시험이 이 문으로 들어온다).
pub(crate) fn register(window_id: WindowId) -> u32 {
    REG.with(|r| {
        let mut r = r.borrow_mut();
        if let Some(&(_, n)) = r.windows.iter().find(|(w, _)| *w == window_id) {
            return n;
        }
        let n = r.slots.claim();
        r.windows.push((window_id, n));
        n
    })
}

/// 갓 만든 창을 받아 둔다 — 등록하고, 그 순번의 자리 기억으로 옮긴다(pytmux-690).
pub(crate) fn adopt(ctx: &AppContext, window_id: WindowId) {
    let ordinal = register(window_id);
    crate::window_place::adopt(ctx, window_id, ordinal);
}

fn ordinal_of(window_id: WindowId) -> Option<u32> {
    REG.with(|r| r.borrow().windows.iter().find(|(w, _)| *w == window_id).map(|&(_, n)| n))
}

/// 등록된 창 수(시험).
#[cfg_attr(not(test), allow(dead_code))]
pub(crate) fn registered() -> usize {
    REG.with(|r| r.borrow().windows.len())
}

/// 이 창을 닫으면 무엇을 할까 — 판정은 `base` 의 표 한 곳이다.
///
/// 남은 창은 등록부와 **상류가 아는 살아 있는 창**의 교차로 센다(모듈 문서 ⛔ 첫 줄).
pub(crate) fn decide(window_id: WindowId, ctx: &AppContext) -> CloseAction {
    let alive: Vec<WindowId> = ctx.window_ids().collect();
    let registered: Vec<WindowId> = REG.with(|r| r.borrow().windows.iter().map(|&(w, _)| w).collect());
    mw::close_action(mw::others_alive(&registered, window_id, &alive))
}

/// OS 의 닫기 요청(`main` 의 `on_should_close_window` · 퀵 창이 아닐 때).
///
/// 마지막 창이면 앱을 끝낸다(돌아오지 않는다). 아니면 그 창의 자리를 적고 상류에게 닫으라고
/// 답한다 — 상류가 창을 놓으면 [`window_closed`] 가 뒤를 치운다.
pub(crate) fn close_requested(window_id: WindowId, ctx: &mut AppContext) -> ApproveTerminateResult {
    match decide(window_id, ctx) {
        CloseAction::QuitApp => crate::quit_now(),
        CloseAction::CloseWindow => {
            if let Some(n) = ordinal_of(window_id) {
                crate::window_place::save_one(n);
            }
            ApproveTerminateResult::Terminate
        }
    }
}

/// 우리가 그린 × (세션 뷰 꼬리) — [`close_requested`] 와 **같은 판정**이다.
///
/// 창만 닫을 때는 되묻지 않는 닫기(`ForceTerminate`)로 상류에게 넘긴다 — 판정은 방금 했고,
/// 되물으면 같은 표를 두 번 지난다. 마지막 창이면 `quit_now` 로 끝낸다(종전 그대로 — 상류의
/// 비동기 닫기를 기다리지 않는다. `session_view` 꼬리의 2026-07-30 실측 주석).
pub(crate) fn close_from_view(window_id: WindowId, ctx: &mut AppContext) {
    match decide(window_id, ctx) {
        CloseAction::QuitApp => crate::quit_now(),
        CloseAction::CloseWindow => {
            if let Some(n) = ordinal_of(window_id) {
                crate::window_place::save_one(n);
            }
            ctx.windows()
                .close_window(window_id, warpui_core::platform::TerminationMode::ForceTerminate);
        }
    }
}

/// 등록부에서 이미 사라진 창을 걷어낸다 — `(걷기 전 수, 걷은 뒤 수)`.
fn prune(ctx: &AppContext) -> (usize, usize) {
    let alive: Vec<WindowId> = ctx.window_ids().collect();
    REG.with(|r| {
        let mut r = r.borrow_mut();
        let had = r.windows.len();
        let gone: Vec<u32> =
            r.windows.iter().filter(|(w, _)| !alive.contains(w)).map(|&(_, n)| n).collect();
        r.windows.retain(|(w, _)| alive.contains(w));
        for n in gone {
            r.slots.release(n);
            crate::window_place::forget(n);
        }
        (had, r.windows.len())
    })
}

/// 상류가 창을 놓았다(`on_window_will_close`). 등록부를 맞추고 그 창의 뷰(와 링크)를 놓는다.
///
/// 이 콜백이 `Some` 이어야 상류가 `handle_window_closed` 를 부른다 — 그 함수가 창을 실제로
/// 떼어 내고, 여기서 `data` 를 드롭하면 그 창의 `SessionView` → `ServerLink` 가 드롭되면서
/// 소켓이 닫힌다(`proto::link` 의 Drop).
pub(crate) fn window_closed(data: Option<ClosedWindowData>, ctx: &mut AppContext) {
    let (had, now) = prune(ctx);
    drop(data);
    // 등록부가 이 닫힘으로 비었다 = 마지막 창이 `decide` 를 안 지나는 길로 놓였다. 창 없는
    // 프로세스를 남기지 않는다(pytmux-163). 처음부터 비어 있던 판(퀵 모드)은 건드리지 않는다.
    if had > 0 && now == 0 {
        crate::quit_now();
    }
}

/// 새 창을 연다 — 같은 엔드포인트에 **새 접속**, 그 창은 같은 세션의 **새 탭**을 연다.
///
/// 맥의 Dock «새 윈도우»(`on_new_window_requested`)가 부른다. 데모 창(링크 없음)이면 붙을
/// 곳이 없어 아무 일도 안 한다. 접속에 실패하면 로그에 남기고 창을 안 띄운다 — 빈 창이나
/// 데모 창을 띄우면 «붙었다» 로 읽힌다(`main` 의 `Plan::FindOrStart` 와 같은 규칙).
pub(crate) fn open_new(ctx: &mut AppContext) {
    let (origin, wake) = REG.with(|r| {
        let r = r.borrow();
        (r.origin.clone(), r.wake.clone())
    });
    let Some(origin) = origin else {
        log::info!("multi-window: 붙은 서버가 없다(데모) — 새 창을 열지 않는다");
        return;
    };
    let link = match proto::boot::connect_or_start_at(&origin) {
        Ok(link) => link,
        Err(e) => {
            log::warn!("multi-window: 새 창의 접속 실패 ({origin}): {e}");
            return;
        }
    };
    // 깨움 신호가 아직 없으면(있을 수 없지만) 타이머만 도는 수신자를 준다 — 펌프는 그래도 돈다.
    let wake = wake.unwrap_or_else(|| async_channel::bounded::<()>(1).1);
    let font_scale = base::Config::load().font_scale;
    let (window_id, _) = ctx.add_window(crate::window_options(), move |ctx| {
        crate::start_pump(ctx, wake);
        crate::session_view::SessionView::new(link, ctx).with_issue_focus().with_new_tab()
    });
    crate::tell_window_the_band(ctx, window_id, font_scale);
    adopt(ctx, window_id);
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::session_view::SessionView;
    use proto::ServerLink;
    use warpui::platform::WindowStyle;
    use warpui_core::platform::app::{AppCallbackDispatcher, AppCallbacks};

    /// 원문에서 시험 자리를 잘라낸 본문(자기 문자열을 찾아 통과하는 거짓 초록을 막는다).
    fn production(source: &str) -> String {
        source.split("#[cfg(test)]").next().expect("본문은 늘 한 토막 있다").to_owned()
    }

    /// 기록판 링크를 쥔 세션 뷰 창 하나. 돌려주는 `Sent` 는 링크와 나눠 쥔 Arc 라, 그 강한
    /// 참조 수가 «링크가 아직 살아 있나» 를 말한다(2 = 살아 있음 · 1 = 놓였다).
    fn window_with_link(app: &mut warpui::App) -> (WindowId, proto::link::Sent) {
        let (link, _tx, sent) = ServerLink::detached("/tmp/multi-window.sock");
        let (id, _) = app.add_window(WindowStyle::NotStealFocus, move |_| {
            SessionView::with_font(link, warpui::fonts::FamilyId(0))
        });
        (id, sent)
    }

    /// ★ 대조군 — 창이 하나면 닫기는 **앱 끝**이다(종전 거동). 이 줄이 무너지면 마지막 창을
    ///   닫아도 프로세스가 남는다(pytmux-163).
    #[test]
    fn a_single_window_still_quits_the_app() {
        warpui::App::test((), |mut app| async move {
            let (w, _sent) = window_with_link(&mut app);
            register(w);
            assert_eq!(app.read(|ctx| decide(w, ctx)), CloseAction::QuitApp);
        });
    }

    /// 창 둘이면 하나를 닫는 것은 **그 창만** 닫는 것이다. 그 창을 상류의 실제 닫기 길
    /// (`window_will_close` → `handle_window_closed` → 우리 콜백)로 닫으면 등록부에서 빠지고,
    /// 그 창의 링크가 놓이며(유령 접속 없음), 남은 창은 이제 마지막이라 다시 **앱 끝** 이다.
    #[test]
    fn closing_one_of_two_windows_releases_only_that_window_and_its_link() {
        warpui::App::test((), |mut app| async move {
            let (w1, sent1) = window_with_link(&mut app);
            let (w2, sent2) = window_with_link(&mut app);
            assert_eq!(register(w1), 0, "첫 창은 순번 0");
            assert_eq!(register(w2), 1);
            assert_eq!(app.read(|ctx| decide(w1, ctx)), CloseAction::CloseWindow);
            assert_eq!(app.read(|ctx| decide(w2, ctx)), CloseAction::CloseWindow);
            assert_eq!(std::sync::Arc::strong_count(&sent1), 2, "링크가 창 안에 살아 있다");

            // 상류가 창을 놓는 그 길 그대로 — 콜백이 `None` 이면 `handle_window_closed` 가
            // 안 불려 창이 놓이지 않는다(main 의 `app_callbacks` 문서).
            let mut dispatcher = AppCallbackDispatcher::new(
                AppCallbacks {
                    on_window_will_close: Some(Box::new(window_closed)),
                    ..Default::default()
                },
                app.clone(),
            );
            dispatcher.window_will_close(w1);

            assert_eq!(registered(), 1, "닫힌 창이 등록부에 남았다");
            assert_eq!(
                std::sync::Arc::strong_count(&sent1),
                1,
                "창을 닫았는데 그 창의 링크가 살아 있다 — 서버에 유령 클라가 남는다"
            );
            assert_eq!(std::sync::Arc::strong_count(&sent2), 2, "남은 창의 링크까지 놓였다");
            assert_eq!(
                app.read(|ctx| decide(w2, ctx)),
                CloseAction::QuitApp,
                "남은 창 하나는 이제 마지막 창이다"
            );
            // 돌려받은 순번은 다음 창이 다시 쓴다(자리 기억 파일이 이어진다).
            let (w3, _s3) = window_with_link(&mut app);
            assert_eq!(register(w3), 0);
        });
    }

    /// 등록부에만 있고 상류에는 없는 창(닫힘 소식을 놓쳤다)은 세지 않는다 — 세면 마지막 창을
    /// «창만 닫기» 로 접어 유령 프로세스가 된다.
    #[test]
    fn a_window_the_app_no_longer_knows_is_not_counted() {
        warpui::App::test((), |mut app| async move {
            let (w1, _s1) = window_with_link(&mut app);
            let (w2, _s2) = window_with_link(&mut app);
            register(w1);
            register(w2);
            // 상류에서 w2 가 사라졌는데 우리 콜백은 안 불렸다(콜백 없는 닫기 길).
            let mut silent = AppCallbackDispatcher::new(
                AppCallbacks { on_window_will_close: Some(Box::new(|_, _| {})), ..Default::default() },
                app.clone(),
            );
            silent.window_will_close(w2);
            assert_eq!(registered(), 2, "전제: 등록부는 아직 w2 를 쥐고 있다");
            assert_eq!(app.read(|ctx| decide(w1, ctx)), CloseAction::QuitApp);
        });
    }

    /// 판정을 부르는 쪽 원문 — 두 닫기 길이 **같은 `decide`** 를 지나고, `decide` 가 창 수를
    /// 본다. 뮤테이션(호출 제거 · 늘 `Terminate`)은 여기서 빨개진다.
    #[test]
    fn both_close_roads_consult_the_window_count() {
        let src = production(include_str!("multi_window.rs"));
        for needle in [
            "mw::close_action(mw::others_alive(&registered, window_id, &alive))",
            "let alive: Vec<WindowId> = ctx.window_ids().collect();",
            "pub(crate) fn close_requested(window_id: WindowId, ctx: &mut AppContext) -> ApproveTerminateResult {\n    match decide(window_id, ctx) {",
            "pub(crate) fn close_from_view(window_id: WindowId, ctx: &mut AppContext) {\n    match decide(window_id, ctx) {",
            "CloseAction::QuitApp => crate::quit_now(),",
            "if had > 0 && now == 0 {\n        crate::quit_now();",
            ".with_new_tab()",
        ] {
            let n = src.replace("\r\n", "\n").matches(needle).count();
            assert!(n >= 1, "배선이 빠졌다: `{needle}`");
        }
        assert_eq!(
            src.matches("CloseAction::QuitApp => crate::quit_now(),").count(),
            2,
            "두 닫기 길이 모두 마지막 창에서 앱을 끝내야 한다"
        );
    }
}
