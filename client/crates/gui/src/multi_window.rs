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
//!    `SessionView::with_new_tab`). 입구는 넷이다(S4): 맥 Dock «새 윈도우» · 팔레트
//!    `new-os-window` · 메뉴 «pytmux» 막대 `new_os_window` · 맥 `Cmd+N`/모든 OS `Ctrl+Shift+N`
//!    (뒤의 셋은 `Action::NewOsWindow` → 세션 뷰의 창 문맥 자리에서 [`open_new`]).
//! 2. **깨움** — 창마다 **제 채널**을 제 링크에 건다(`main::wake_for` · S3). 서버가 그 창의
//!    링크에 보낸 프레임은 그 창만 깨운다 — 한 채널을 나눠 쥐면 신호 하나가 창 하나만 깨운다.
//! 3. **닫기 요청** — Alt+F4·작업 표시줄 «창 닫기»·맥 신호등은 상류가 `on_should_close_window`
//!    로 묻고(`main::app_callbacks` → [`close_requested`]), 우리가 그린 × 는 꼬리에서
//!    [`close_from_view`] 로 온다. **둘 다 같은 [`decide`]** 를 지난다:
//!    마지막 창이면 `quit_now`(종전 그대로), 아니면 그 창만 닫는다.
//! 4. **닫힘** — 상류가 창을 놓으면 `on_window_will_close` → [`window_closed`] 가 등록부에서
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
    slots: Slots,
    /// 등록된 창과 그 순번.
    windows: Vec<(WindowId, u32)>,
}

thread_local! {
    static REG: RefCell<Registry> = RefCell::new(Registry::default());
}

/// 새 창이 붙을 곳을 적어 둔다(`main` 이 첫 창을 세우기 전에 한 번).
///
/// 깨움은 여기 없다 — 창마다 제 링크에 제 채널을 건다(`main::wake_for` · S3). 종전에는 첫 창의
/// 수신자를 여기 두고 새 창이 **복제해** 쥐었는데, 그러면 신호 하나가 두 창 중 하나만 깨웠다.
pub(crate) fn set_origin(origin: Option<String>) {
    REG.with(|r| r.borrow_mut().origin = origin);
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
/// 맥의 Dock «새 윈도우»(`on_new_window_requested`)와 `Action::NewOsWindow`(팔레트·메뉴·조합키 —
/// 세션 뷰의 창 문맥 자리 · S4)가 부른다. 데모 창(링크 없음)이면 붙을
/// 곳이 없어 아무 일도 안 한다. 접속에 실패하면 로그에 남기고 창을 안 띄운다 — 빈 창이나
/// 데모 창을 띄우면 «붙었다» 로 읽힌다(`main` 의 `Plan::FindOrStart` 와 같은 규칙).
pub(crate) fn open_new(ctx: &mut AppContext) {
    let origin = REG.with(|r| r.borrow().origin.clone());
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
    // 이 창만의 깨움(S3) — 첫 창과 같은 함수다(`main::wake_for`).
    let wake = crate::wake_for(&link);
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

    /// ★ S3 — 창 둘을 한 프로세스에 세우고 **각자 제 링크의 메시지에만 깬다**를 잰다.
    ///
    /// 기록판 링크에는 읽기 스레드가 없어, 그 스레드가 메시지를 넣은 직후 부르는 **같은 깨움**
    /// (`ServerLink::waker`)으로 «이 링크에 메시지가 왔다» 를 낸다. 종전 모양(프로세스 한 채널을
    /// 창마다 복제해 쥔다)으로 되돌리면: A 의 신호를 B 가 가져가거나, 둘이 함께 오면 용량 1 이라
    /// 하나가 버려져 **한 창만** 깬다 — 둘 다 여기서 빨개진다.
    #[test]
    fn each_window_is_woken_by_its_own_link_only() {
        warpui::App::test((), |mut app| async move {
            let (link_a, _ta, _sa) = ServerLink::detached("/tmp/wake-a.sock");
            let (link_b, _tb, _sb) = ServerLink::detached("/tmp/wake-b.sock");
            let rx_a = crate::wake_for(&link_a);
            let rx_b = crate::wake_for(&link_b);
            let (fire_a, fire_b) = (link_a.waker(), link_b.waker());
            let (wa, _) = app.add_window(WindowStyle::NotStealFocus, move |_| {
                SessionView::with_font(link_a, warpui::fonts::FamilyId(0))
            });
            let (wb, _) = app.add_window(WindowStyle::NotStealFocus, move |_| {
                SessionView::with_font(link_b, warpui::fonts::FamilyId(0))
            });
            assert_ne!(wa, wb, "전제: 창이 둘이다");

            // A 의 링크에 메시지가 왔다 — B 를 **먼저** 본다(나눠 쥔 채널이면 B 가 그 신호를 가져간다).
            fire_a.wake();
            assert!(rx_b.try_recv().is_err(), "A 의 메시지가 B 창을 깨웠다");
            assert!(rx_a.try_recv().is_ok(), "A 의 메시지가 A 창을 안 깨웠다");
            fire_b.wake();
            assert!(rx_a.try_recv().is_err(), "B 의 메시지가 A 창을 깨웠다");
            assert!(rx_b.try_recv().is_ok(), "B 의 메시지가 B 창을 안 깨웠다");
            // 둘이 한꺼번에 — 둘 다 깬다(한 채널 · 용량 1 이면 두 번째가 버려져 한 창이 33ms 를 기다린다).
            fire_a.wake();
            fire_b.wake();
            assert!(rx_a.try_recv().is_ok(), "함께 온 메시지에 A 창이 안 깼다");
            assert!(rx_b.try_recv().is_ok(), "함께 온 메시지에 B 창이 안 깼다");
            // 연달아 온 메시지는 한 신호로 합친다(반쪽 프레임 방지 — 종전 계약 그대로).
            fire_a.wake();
            fire_a.wake();
            assert!(rx_a.try_recv().is_ok());
            assert!(rx_a.try_recv().is_err(), "연달아 온 메시지가 신호 둘이 됐다");
        });
    }

    /// S3 배선 원문 — 첫 창(`main`)과 새 창(`open_new`)이 **제 링크로** 깨움을 받아 펌프에 넘기고,
    /// 본 모드는 더는 프로세스 한 채널(`install_wake`)을 안 부른다(퀵 창만 쓴다).
    #[test]
    fn every_window_pumps_on_its_own_wake_channel() {
        let main = production(include_str!("main.rs")).replace("\r\n", "\n");
        let mine = production(include_str!("multi_window.rs")).replace("\r\n", "\n");
        for (src, needle) in [
            (&main, "let wake_rx = wake_for(&link);"),
            (&main, "start_pump(ctx, wake_rx.clone());"),
            (&main, "link.set_wake_hook(Some(std::sync::Arc::new(move || {\n        let _ = wake_tx.try_send(());"),
            (&mine, "let wake = crate::wake_for(&link);"),
            (&mine, "crate::start_pump(ctx, wake);"),
        ] {
            assert!(src.contains(needle), "배선이 빠졌다: `{needle}`");
        }
        assert_eq!(
            main.matches("install_wake()").count(),
            1,
            "본 모드가 프로세스 한 채널(`install_wake`)을 다시 부른다 — 창 하나만 깬다(정의 한 번만 있어야 한다)"
        );
    }

    /// S4 배선 원문 — `Action::NewOsWindow` 가 세션 뷰의 창 문맥 자리에서 **실제로 [`open_new`]** 를
    /// 부르고, 창 조합키가 `base` 의 판정 한 곳을 지난다(맥 여부는 컴파일 대상이 정한다).
    #[test]
    fn the_new_window_action_really_opens_a_window() {
        // 세션 뷰는 본문 중간에도 `#[cfg(test)]` 손잡이가 있어 `production` 으로 자르면 짧아진다 —
        // 원문 전체를 본다(바늘은 이 파일에만 있으므로 자기 문자열을 찾는 거짓 초록은 없다).
        let view = include_str!("session_view.rs").replace("\r\n", "\n");
        for needle in [
            "Action::NewOsWindow => {\n                self.new_window_requested = true;\n                return true;",
            "if std::mem::take(&mut self.new_window_requested) {\n            crate::multi_window::open_new(ctx);",
            "base::multi_window::is_new_window_chord(",
            "cfg!(target_os = \"macos\"),\n        ) {\n            return Some(ViewAction::Act(base::Action::NewOsWindow));",
        ] {
            assert!(view.contains(needle), "새 창 배선이 빠졌다: `{needle}`");
        }
    }
}
