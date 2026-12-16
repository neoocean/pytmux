//! 다중 창(`pytmux/pytmux-794` S2) — 창마다 서버 접속(`Link`) 하나, 마지막 창만 앱을 끝낸다.
//!
//! 판정(닫기 표 · 창 순번)은 `base::multi_window` 한 곳이고, 여기는 그 판정을 OS·상류에 잇는
//! 자리다. 정본 Textual 클라에는 짝이 없다 — 갈림 ⓒ(OS 창 통합 · 사용자 결정 2026-12-08 ·
//! DIVERGE(multi-window): 갈림 대장의 수명 줄).
//!
//! # 창 하나의 일생
//!
//! 1. **연다** — 첫 창은 `main` 이 세우고 [`adopt`] 로 등록한다. 둘째부터는 [`open_new`] 가
//!    같은 엔드포인트에 **새 접속**을 열고(서버는 다중 클라라 서버 변경 없음 · 접속은 UI 스레드
//!    밖에서 — S5) 붙은 뒤에 창을 세우고,
//!    그 창이 hello 를 보내자마자 **같은 세션의 새 탭**을 연다(사용자 결정 —
//!    `SessionView::with_new_tab`). 입구는 넷이다(S4): 맥 Dock «새 윈도우» · 팔레트
//!    `new-os-window` · 메뉴 «pytmux» 막대 `new_os_window` · 맥 `Cmd+N`/모든 OS `Ctrl+Shift+N`
//!    (뒤의 셋은 `Action::NewOsWindow` → 세션 뷰의 창 문맥 자리에서 [`open_new_from`] — 제 창 id 로).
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
use proto::ServerLink;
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
        CloseAction::QuitApp if proto::boot::restart_cold_pending() => ApproveTerminateResult::Cancel,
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
        CloseAction::QuitApp if proto::boot::restart_cold_pending() => (),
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

/// 새 창의 접속자 — 이름 하나로 붙는다. 기본은 [`connect_default`]이고 시험이 바꿔 끼운다
/// (`proto::supervise::Connector` 와 같은 모양의 주입 — 시험이 지나는 길과 창이 지나는 길이 같다).
pub(crate) type Connect = Box<dyn FnOnce(&str) -> Result<ServerLink, String> + Send>;

/// 붙은 링크로 창을 세우고 그 창의 id 를 돌려준다. 기본은 [`build_window`] — 시험은 글꼴 없이
/// 서는 뷰(`SessionView::with_font`)로 바꿔 끼운다(`SessionView::new` 는 실 글꼴 캐시를 부른다).
pub(crate) type Build = fn(&mut AppContext, ServerLink) -> WindowId;

/// 접속 스레드가 결과 없이 끝났을 때의 사유(패닉 · 스레드를 못 세웠다).
const NO_RESULT: &str = "접속 스레드가 결과 없이 끝났다";

/// 기본 접속 — 첫 창과 같은 함수다(없으면 그 자리에 띄우고 붙는다 · pytmux-586 G2).
///
/// 새 창 접속은 **한 줄로 선다**(S5). 종전에는 UI 스레드에서 돌아 저절로 하나씩이었는데 스레드로
/// 옮기면 겹칠 수 있다 — 서버가 죽은 뒤 새 창을 연달아 청하면 둘이 **같은 자리에 서버를 동시에
/// 띄우려 든다**(정본 `start-server` 둘이 겹친다 — 어느 쪽이 남는지가 겹친 차례에 달린다). 하나씩이면 둘째는 첫째가 띄운 서버에 그냥 붙는다.
/// 기다림은 접속 스레드끼리의 일이라 창은 안 멎는다.
fn connect_default(origin: &str) -> Result<ServerLink, String> {
    static ONE_AT_A_TIME: std::sync::Mutex<()> = std::sync::Mutex::new(());
    let _turn = ONE_AT_A_TIME.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    proto::boot::connect_or_start_at(origin).map_err(|e| e.to_string())
}

/// 새 창을 연다 — 같은 엔드포인트에 **새 접속**, 그 창은 같은 세션의 **새 탭**을 연다.
///
/// 맥의 Dock «새 윈도우»(`on_new_window_requested`)와 `Action::NewOsWindow`(팔레트·메뉴·조합키 —
/// 세션 뷰의 창 문맥 자리 · S4)가 부른다. 데모 창(링크 없음)이면 붙을 곳이 없어 아무 일도 안 한다.
///
/// # ⛔ 접속은 UI 스레드 밖에서 (S5)
///
/// 접속은 **스레드에서** 돌고 이 함수는 곧장 돌아온다. 종전에는 여기서 동기로 붙어, 서버가
/// 느리거나 대답이 없으면(좀비 판정 `list` 왕복 · 서버 기동 대기 최대 30초) 그동안 **모든 창**이
/// 멎었다 — 이벤트 루프가 하나라서다. 재접속(`proto::supervise` 의 `spawn`)이 이미 같은 이유로
/// 스레드에서 붙는다. 결과는 채널로 이 루프에 돌아오고([`arrived`]), 무엇을 할지는 `base` 의 표
/// ([`mw::on_arrival`]) 하나다: 붙었으면 창을 세우고, 못 붙었으면 창 없이 **새 창을 청한 창의 바닥
/// 줄**에 첫 창과 같은 글([`mw::attach_failed`])을 띄운다.
///
/// # 링크가 새지 않는다
///
/// 결과를 받을 쪽이 사라졌으면(앱이 끝나는 중 · 받는 작업이 드롭됐다) 스레드의 `send` 가
/// 실패하며 결과를 돌려주고, 그 링크는 스레드에서 드롭된다 — `ServerLink` 의 Drop 이 소켓을
/// 닫는다(`proto::link`). 서버에 유령 클라가 안 남는다.
pub(crate) fn open_new(ctx: &mut AppContext) {
    // 청한 창을 모르는 입구(맥 Dock «새 윈도우») — 앞에 있는 창을 청한 창으로 본다. 앞 창이
    // 없으면(앱이 비활성) 실패 글은 콘솔·로그로만 간다(`Arrival::TellConsole`).
    let requester = ctx.windows().active_window();
    open_new_with(ctx, requester, Box::new(connect_default), build_window);
}

/// 청한 창을 **아는** 입구 — `Action::NewOsWindow`(팔레트·메뉴·조합키)는 세션 뷰의 창 문맥
/// 자리에서 온다. 그 창 id 를 그대로 넘긴다: «앞 창» 을 OS 에 되물으면 펌프가 한 박자 늦게
/// 도는 사이에 앞 창이 바뀌었거나(다른 창을 눌렀다) 앱이 비활성이라 `None` 이면 실패 글이
/// 엉뚱한 창으로 가거나 아무 데도 안 보인다.
pub(crate) fn open_new_from(ctx: &mut AppContext, requester: WindowId) {
    open_new_with(ctx, Some(requester), Box::new(connect_default), build_window);
}

/// [`open_new`] 의 주입판 — 청한 창·접속자·창 세우기를 바꿔 끼운다(시험 — 시험 창 관리자는
/// 앞 창을 모른다).
pub(crate) fn open_new_with(
    ctx: &mut AppContext,
    requester: Option<WindowId>,
    connect: Connect,
    build: Build,
) {
    let origin = REG.with(|r| r.borrow().origin.clone());
    let Some(origin) = origin else {
        log::info!("multi-window: 붙은 서버가 없다(데모) — 새 창을 열지 않는다");
        return;
    };
    let rx = spawn_connect(origin.clone(), connect);
    let weak = ctx.weak_app();
    ctx.foreground_executor()
        .spawn(async move {
            // 보낸 쪽이 결과 없이 사라졌다(접속 스레드 패닉 · 스레드를 못 세웠다) — 그것도
            // 실패다. 조용히 끝내면 사용자에게는 «눌렀는데 아무 일도 안 일어났다» 다.
            let result = rx
                .recv()
                .await
                .unwrap_or_else(|_| Err(NO_RESULT.to_owned()));
            // 앱이 이미 없다 — 결과(링크)는 여기서 드롭되고 Drop 이 소켓을 닫는다.
            let Some(mut app) = weak.upgrade() else { return };
            app.update(move |ctx| arrived(ctx, &origin, requester, result, build));
        })
        .detach();
}

/// 접속을 스레드에서 한다 — 결과는 돌려주는 채널로 한 번 온다.
///
/// 받는 쪽이 이미 사라졌으면 `send_blocking` 이 결과를 돌려주며 실패하고, 그 결과(링크)는 이
/// 스레드에서 드롭된다 — 소켓이 닫힌다([`open_new`] 문서 «링크가 새지 않는다»).
pub(crate) fn spawn_connect(
    origin: String,
    connect: Connect,
) -> async_channel::Receiver<Result<ServerLink, String>> {
    let (tx, rx) = async_channel::bounded(1);
    let spawned = std::thread::Builder::new().name("pytmux-new-window".to_owned()).spawn(move || {
        let result = connect(&origin);
        // 실패 = 받는 쪽이 없다. 돌려받은 결과는 이 줄 끝에서 드롭된다(링크면 소켓이 닫힌다).
        let _ = tx.send_blocking(result);
    });
    if let Err(e) = spawned {
        // 스레드를 못 세웠다 — 보낸 쪽(`tx`)은 클로저와 함께 이미 드롭됐다. 받는 쪽은 결과 없이
        // 끝나고([`open_new_with`] 의 `recv` 가 `Err` → 실패로 청한 창에 뜬다), 여기 사유를 남긴다.
        log::warn!("multi-window: 새 창의 접속 스레드를 못 세웠다: {e}");
    }
    rx
}

/// 접속 결과가 이 루프에 돌아왔다 — 판정은 `base` 의 표([`mw::on_arrival`]) 하나다.
fn arrived(
    ctx: &mut AppContext,
    origin: &str,
    requester: Option<WindowId>,
    result: Result<ServerLink, String>,
    build: Build,
) {
    let view = requester.and_then(|w| ctx.root_view::<crate::session_view::SessionView>(w));
    let verdict = mw::on_arrival(result.is_ok(), view.is_some());
    let why = match result {
        Ok(link) => {
            // 표는 성공에 늘 `OpenWindow` 를 준다(`base` 시험이 잰다).
            debug_assert_eq!(verdict, mw::Arrival::OpenWindow);
            let window_id = build(ctx, link);
            adopt(ctx, window_id);
            return;
        }
        Err(why) => why,
    };
    let line = mw::attach_failed(origin, &why);
    log::warn!("multi-window: {line}");
    match (verdict, view) {
        (mw::Arrival::TellRequester, Some(view)) => view.update(ctx, |view, ctx| {
            view.note_error_line(line);
            ctx.notify();
        }),
        // `TellConsole` — 청한 창이 없다(맥 Dock · 그 사이 닫혔다). 콘솔 없이 띄웠으면 로그뿐이다.
        _ => crate::console::say(&format!("{line}\n"), true),
    }
}

/// 붙은 링크로 새 창을 세운다 — 첫 창(`main`)과 같은 깨움·펌프, 그리고 같은 세션의 **새 탭**.
fn build_window(ctx: &mut AppContext, link: ServerLink) -> WindowId {
    // 이 창만의 깨움(S3) — 첫 창과 같은 함수다(`main::wake_for`).
    let wake = crate::wake_for(&link);
    let font_scale = base::Config::load().font_scale;
    let (window_id, _) = ctx.add_window(crate::window_options(), move |ctx| {
        crate::start_pump(ctx, wake);
        crate::session_view::SessionView::new(link, ctx).with_issue_focus().with_new_tab()
    });
    crate::tell_window_the_band(ctx, window_id, font_scale);
    window_id
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::session_view::SessionView;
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
            "CloseAction::QuitApp if proto::boot::restart_cold_pending() => ApproveTerminateResult::Cancel,",
            "CloseAction::QuitApp if proto::boot::restart_cold_pending() => (),",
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

    /// 시험 창 세우기 — 글꼴 없이 서는 뷰(`SessionView::new` 는 실 글꼴 캐시를 부른다). 나머지는
    /// 본 [`build_window`] 와 같다: 창을 세우고 그 id 를 돌려준다(등록은 [`arrived`] 가 한다).
    fn build_for_test(ctx: &mut AppContext, link: ServerLink) -> WindowId {
        let (id, _) = ctx.add_window(crate::window_options(), move |_| {
            SessionView::with_font(link, warpui::fonts::FamilyId(0))
        });
        id
    }

    /// 조건이 설 때까지 이 루프를 돌린다(앞의 작업 — 접속 결과를 받는 작업 — 이 그동안 돈다).
    async fn until(app: &warpui::App, limit: std::time::Duration, cond: impl Fn(&AppContext) -> bool) -> bool {
        let deadline = std::time::Instant::now() + limit;
        loop {
            if app.read(|ctx| cond(ctx)) {
                return true;
            }
            if std::time::Instant::now() >= deadline {
                return false;
            }
            warpui::r#async::Timer::after(std::time::Duration::from_millis(5)).await;
        }
    }

    /// ★ S5 — 서버가 대답을 안 하는 동안에도 **새 창 열기는 곧장 돌아온다**, 그리고 나중에 붙으면
    ///   **그 창이 선다**(같은 링크를 쥔 세션 뷰).
    ///
    /// 접속자는 시험이 문을 열 때까지 막혀 있다(응답 없는 서버). 동기 접속으로 되돌리면 첫 단언이
    /// 영영 안 돌아오거나(문을 열 사람이 이 스레드다) 시한을 넘는다 — 그래서 문은 **시한 뒤에도**
    /// 스스로 열린다(2초): 되돌린 판은 «2초 걸렸다» 로 빨개진다. 결과 반영 호출(`arrived` 의
    /// `build`·`adopt`)을 지우면 둘째 단언이 빨개진다.
    #[test]
    fn a_new_window_does_not_freeze_the_loop_while_the_server_is_silent() {
        warpui::App::test((), |mut app| async move {
            let (w1, _s1) = window_with_link(&mut app);
            register(w1);
            set_origin(Some("/tmp/slow.sock".to_owned()));
            let (gate_tx, gate_rx) = std::sync::mpsc::channel::<()>();
            let (link, _tx, sent) = ServerLink::detached("/tmp/slow.sock");
            let connect: Connect = Box::new(move |origin| {
                assert_eq!(origin, "/tmp/slow.sock", "새 창은 첫 창의 origin 으로 붙는다");
                // 응답 없는 서버 — 시험이 문을 열거나 2초가 지날 때까지.
                let _ = gate_rx.recv_timeout(std::time::Duration::from_secs(2));
                Ok(link)
            });

            let started = std::time::Instant::now();
            app.update(|ctx| open_new_with(ctx, Some(w1), connect, build_for_test));
            let took = started.elapsed();
            assert!(
                took < std::time::Duration::from_millis(200),
                "새 창 열기가 접속을 기다렸다({took:?}) — 그동안 모든 창의 이벤트 루프가 멎는다"
            );
            assert_eq!(registered(), 1, "접속이 끝나기 전에 창이 섰다");
            assert_eq!(std::sync::Arc::strong_count(&sent), 2, "링크는 아직 접속 스레드에 있다");

            gate_tx.send(()).unwrap();
            assert!(
                until(&app, std::time::Duration::from_secs(5), |_| registered() == 2).await,
                "접속이 끝났는데 새 창이 안 섰다 — 결과가 루프에 반영되지 않았다"
            );
            let w2 = app.read(|ctx| ctx.window_ids().find(|w| *w != w1)).expect("새 창");
            assert!(
                app.read(|ctx| ctx.root_view::<SessionView>(w2).is_some()),
                "새 창이 세션 뷰를 안 그린다"
            );
            assert_eq!(
                std::sync::Arc::strong_count(&sent),
                2,
                "붙은 링크가 새 창 안에 살아 있지 않다(드롭됐거나 새었다)"
            );
            // 새 창은 등록부에 들어가 닫기 판정의 셈에 든다 — 이제 어느 창을 닫아도 그 창만 닫힌다.
            assert_eq!(app.read(|ctx| decide(w1, ctx)), CloseAction::CloseWindow);
            assert_eq!(app.read(|ctx| decide(w2, ctx)), CloseAction::CloseWindow);
        });
    }

    /// S5 — 못 붙으면 창을 **안 세우고**, 새 창을 청한 창의 바닥 줄에 첫 창과 같은 글이 뜬다.
    #[test]
    fn a_failed_new_window_tells_the_requesting_window_and_opens_nothing() {
        warpui::App::test((), |mut app| async move {
            let (w1, _s1) = window_with_link(&mut app);
            register(w1);
            set_origin(Some("/tmp/gone.sock".to_owned()));
            let connect: Connect = Box::new(|_| Err("연결 거부".to_owned()));
            app.update(|ctx| open_new_with(ctx, Some(w1), connect, build_for_test));
            let want = mw::attach_failed("/tmp/gone.sock", "연결 거부");
            // 바닥 줄의 한 마디 — 글과 등급.
            let shown = |ctx: &AppContext| {
                ctx.root_view::<SessionView>(w1)
                    .and_then(|v| v.read(ctx, |v, _| v.live_flash_line_for_test()))
            };
            assert!(
                until(&app, std::time::Duration::from_secs(5), |ctx| shown(ctx).is_some()).await,
                "접속 실패가 청한 창에 안 보인다 — 사용자에게는 «아무 일도 안 일어났다» 다"
            );
            assert_eq!(
                app.read(shown),
                Some((want, proto::session::Severity::Error)),
                "첫 창과 같은 글이 오류 등급으로 떠야 한다"
            );
            assert_eq!(registered(), 1, "못 붙었는데 창이 섰다 — 빈 창은 «붙었다» 로 읽힌다");
            assert_eq!(app.read(|ctx| ctx.window_ids().count()), 1);
        });
    }

    /// S5 — 접속 스레드가 **결과 없이** 죽어도(패닉) 실패로 청한 창에 뜬다. 조용히 끝내면
    /// 사용자에게는 «눌렀는데 아무 일도 안 일어났다» 다.
    #[test]
    fn a_connect_thread_that_dies_is_still_reported() {
        warpui::App::test((), |mut app| async move {
            let (w1, _s1) = window_with_link(&mut app);
            register(w1);
            set_origin(Some("/tmp/panic.sock".to_owned()));
            let connect: Connect = Box::new(|_| panic!("시험: 접속 스레드가 죽는다"));
            app.update(|ctx| open_new_with(ctx, Some(w1), connect, build_for_test));
            let shown = |ctx: &AppContext| {
                ctx.root_view::<SessionView>(w1)
                    .and_then(|v| v.read(ctx, |v, _| v.live_flash_line_for_test()))
            };
            assert!(
                until(&app, std::time::Duration::from_secs(5), |ctx| shown(ctx).is_some()).await,
                "접속 스레드가 죽었는데 청한 창에 아무것도 안 뜬다"
            );
            assert_eq!(
                app.read(shown),
                Some((mw::attach_failed("/tmp/panic.sock", NO_RESULT), proto::session::Severity::Error))
            );
            assert_eq!(registered(), 1, "결과 없이 창이 섰다");
        });
    }

    /// S5 — 청한 창이 없으면(맥 Dock · 그 사이 닫혔다) 실패는 콘솔·로그로만 간다: 창도 안 서고,
    /// **청하지 않은 창**의 바닥 줄에도 안 뜬다(엉뚱한 창의 글은 그 창의 일로 읽힌다).
    #[test]
    fn a_failed_new_window_without_a_requester_touches_no_window() {
        warpui::App::test((), |mut app| async move {
            let (w1, _s1) = window_with_link(&mut app);
            register(w1);
            set_origin(Some("/tmp/gone.sock".to_owned()));
            let (done_tx, done_rx) = std::sync::mpsc::channel::<()>();
            let connect: Connect = Box::new(move |_| {
                let _ = done_tx.send(());
                Err("연결 거부".to_owned())
            });
            app.update(|ctx| open_new_with(ctx, None, connect, build_for_test));
            done_rx.recv_timeout(std::time::Duration::from_secs(5)).expect("접속자가 안 불렸다");
            // 결과가 루프에 닿을 틈을 준다 — 닿아도 아무 창도 안 바뀌어야 한다.
            let _ = until(&app, std::time::Duration::from_millis(200), |_| false).await;
            assert_eq!(
                app.read(|ctx| ctx
                    .root_view::<SessionView>(w1)
                    .and_then(|v| v.read(ctx, |v, _| v.live_flash_line_for_test()))),
                None,
                "청하지 않은 창에 실패 글이 떴다"
            );
            assert_eq!(registered(), 1);
            assert_eq!(app.read(|ctx| ctx.window_ids().count()), 1);
        });
    }

    /// S5 — 결과를 받을 쪽이 사라졌으면(앱이 끝나는 중) 붙은 링크는 접속 스레드에서 **놓인다**
    /// — 서버에 유령 클라가 안 남는다(`ServerLink` 의 Drop 이 소켓을 닫는다 · `tests/link_drop.rs`).
    #[test]
    fn a_link_that_arrives_after_the_receiver_is_gone_is_dropped() {
        let (link, _tx, sent) = ServerLink::detached("/tmp/late.sock");
        let (gate_tx, gate_rx) = std::sync::mpsc::channel::<()>();
        let rx = spawn_connect(
            "/tmp/late.sock".to_owned(),
            Box::new(move |_| {
                let _ = gate_rx.recv();
                Ok(link)
            }),
        );
        drop(rx); // 받는 쪽이 사라졌다
        gate_tx.send(()).unwrap();
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        while std::sync::Arc::strong_count(&sent) > 1 && std::time::Instant::now() < deadline {
            std::thread::yield_now();
        }
        assert_eq!(
            std::sync::Arc::strong_count(&sent),
            1,
            "받을 쪽이 없는데 링크가 살아 있다 — 그 소켓이 서버에 유령 클라로 남는다"
        );
    }

    /// S5 배선 원문 — 본 [`open_new`] 가 **앞 창을 청한 창으로** 넘기고, 기본 접속자·창 세우기가
    /// 첫 창과 같은 함수이며, 첫 창의 실패 글이 [`mw::attach_failed`] 와 같은 모양이다.
    #[test]
    fn the_real_open_new_wires_the_requester_and_the_first_window_wording() {
        let mine = production(include_str!("multi_window.rs")).replace("\r\n", "\n");
        for needle in [
            "let requester = ctx.windows().active_window();\n    open_new_with(ctx, requester, Box::new(connect_default), build_window);",
            "open_new_with(ctx, Some(requester), Box::new(connect_default), build_window);",
            ".unwrap_or_else(|_| Err(NO_RESULT.to_owned()));",
            "proto::boot::connect_or_start_at(origin)",
            // 접속이 겹치면 서버를 둘이 동시에 띄운다 — 줄을 세운다.
            "let _turn = ONE_AT_A_TIME.lock().unwrap_or_else(|poisoned| poisoned.into_inner());\n    proto::boot::connect_or_start_at(origin)",
            "app.update(move |ctx| arrived(ctx, &origin, requester, result, build));",
            "let _ = tx.send_blocking(result);",
        ] {
            assert!(mine.contains(needle), "새 창 배선이 빠졌다: `{needle}`");
        }
        // 첫 창(`main` 의 `Plan::AttachTo`)의 글 — 새 창의 글과 같은 모양이어야 한다.
        let main = production(include_str!("main.rs"));
        assert!(main.contains("format!(\"pytmux-gui: {spec} 에 붙지 못했습니다: {e}\")"));
        assert_eq!(mw::attach_failed("{spec}", "{e}"), "pytmux-gui: {spec} 에 붙지 못했습니다: {e}");
    }

    /// S4 배선 원문 — `Action::NewOsWindow` 가 세션 뷰의 창 문맥 자리에서 **실제로 [`open_new_from`]**
    /// 을 **제 창 id 로** 부르고(S5), 창 조합키가 `base` 의 판정 한 곳을 지난다(맥 여부는 컴파일 대상이 정한다).
    #[test]
    fn the_new_window_action_really_opens_a_window() {
        // 세션 뷰는 본문 중간에도 `#[cfg(test)]` 손잡이가 있어 `production` 으로 자르면 짧아진다 —
        // 원문 전체를 본다(바늘은 이 파일에만 있으므로 자기 문자열을 찾는 거짓 초록은 없다).
        let view = include_str!("session_view.rs").replace("\r\n", "\n");
        for needle in [
            "Action::NewOsWindow => {\n                match base::quick_terminal::new_window_verdict(self.close_hides) {",
            "base::quick_terminal::NewWindowVerdict::Open => self.new_window_requested = true,",
            "if std::mem::take(&mut self.new_window_requested) {\n            let requester = ctx.window_id();\n            crate::multi_window::open_new_from(ctx, requester);",
            "base::multi_window::is_new_window_chord(",
            // 맥 여부는 `keydown_action_on` 의 인자로 들어온다(pytmux-918) — 본 빌드는 컴파일 대상을 싣는다.
            "mac,\n        ) {\n            return Some(ViewAction::Act(base::Action::NewOsWindow));",
            "Self::keydown_action_on(keystroke, chars, cfg!(target_os = \"macos\"))",
        ] {
            assert!(view.contains(needle), "새 창 배선이 빠졌다: `{needle}`");
        }
    }
}
