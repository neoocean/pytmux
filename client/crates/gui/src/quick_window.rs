//! 퀵 터미널 창 — 전역 핫키로 화면 가장자리에서 내려오는 창(pytmux-790 S1·S3 · 형태 A′).
//!
//! `pytmux-gui --quick` 으로 띄운 프로세스는 **창 없이 상주**하다가 설정
//! `quick-terminal-hotkey` 의 조합이 눌리면 설정 `quick-terminal-position` 의 가장자리
//! (기본 위)에 `quick-terminal-size`% 크기의 항상-위(`WindowStyle::Pin`) 창을 내린다. 다시
//! 누르면 숨긴다. 창 안은 기존 [`SessionView`] 그대로다(자기 접속 하나 ·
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
//! - **자리는 `base::quick_terminal::bounds` 한 곳이 정한다**([`placement`]). 창을 만들 때와
//!   **보일 때마다** 설정 파일을 다시 읽어 그 답대로 놓는다 — 설정 판에서 가장자리·크기·자동
//!   숨김을 바꾸면 다음 핫키부터 먹고(핫키만은 기동 때 한 번 등록이라 다시 띄워야 한다), 창은
//!   그때 활성 화면을 따라간다.
//! - **화면은 작업 영역이다**(S4 · [`active_area`]). 모니터 전체에 놓으면 Windows 작업 표시줄 ·
//!   macOS 메뉴바·Dock 과 겹친다. 상류 `active_display_work_area`(우리가 더한 칸 —
//!   `client/PROVENANCE.md` §1)가 같은 화면의 작업 영역을 주고, 못 믿을 답(없다 · 비었다 ·
//!   모니터 밖)이면 `base::quick_terminal::usable_area` 가 모니터 전체로 떨어뜨린다.
//! - **작업 표시줄·Dock 에 안 나온다**(S3). 맥은 이 프로세스를 Dock 아이콘 없는 액세서리 앱으로
//!   돌리고(`set_dock_icon_visible(false)` — 상류 그대로), Windows 는 상류 winit 판이 `Pin` 창을
//!   작업 표시줄에서 뺀다(`client/PROVENANCE.md` §1 · `with_skip_taskbar`). X11 은 아직 나온다.
//! - **창은 첫 핫키에서 만든다.** 상류에는 «숨긴 채 만든다» 칸이 없다 — 기동 때 만들고 곧장
//!   숨기면 한 프레임 번쩍인다. 접속도 그때 연다: 서버는 hello 를 10초 안에 안 받으면 연결을
//!   끊는다(`protocol.HANDSHAKE_TIMEOUT`). 기동 때는 서버가 있는지(없으면 띄워서)만 확인한다.
//! - **닫기는 숨김이다**(Alt+F4 → `main.rs` 의 `on_should_close_window` → [`close_requested`]).
//!   퀵 창이 아닌 창은 종전대로 `quit_now`(pytmux-163).
//! - **창 자리 기억(`window_place::adopt`)을 안 한다.** 자리는 설정이 정하고, 그 칸은 프로세스에
//!   한 자리라 붙이면 본 창 자리를 덮어쓴다.
//! - **이슈 포커스 손잡이(`with_issue_focus`)를 안 단다.** 서버가 «이 창을 앞으로» 를 청하는
//!   길이라, 핫키로만 보여야 할 창이 서버 쪽 사정으로 튀어나오면 안 된다.
//! - **새 OS 창은 안 연다**(맥 `Cmd+N` 등 — `base::quick_terminal::new_window_verdict`). 이
//!   프로세스는 창이 퀵 창 하나뿐이라, 보통 창을 열었다 닫으면 마지막 창 규칙이 상주까지 끝낸다.
//!   그래서 [`run`] 은 `multi_window::set_origin` 을 부르지 않고, 세션 뷰가 까닭을 바닥 줄에 띄운다.
//! - 맥은 **보일 때마다** 앱을 활성화한다(상류 `show_window_and_focus_app` · PROVENANCE §1 ·
//!   `tests::the_upstream_activates_the_app_on_every_show`) — 퀵 창은 비활성 패널이라 키 창이
//!   되는 순간 `[NSApp isActive]` 가 YES 로 서서, 상류의 `!isActive` 조건으로는 둘째 표시부터
//!   활성 앱이 안 바뀌었다(키는 패널로 갔지만 활성 앱·메뉴바는 앞 앱에 남았다 · 자동 숨김은 키
//!   창이 바뀌는 신호라 그 상태에서도 섰다 — 2026-12-09 실측).
//! - 전역 핫키 등록 실패(다른 앱이 이미 쥔 조합)는 **기동 실패로 보인다** — 상류가 그 `Result`
//!   를 버리던 것을 고쳤다(`client/PROVENANCE.md` §1).

use std::cell::RefCell;

use base::quick_terminal::{
    self as qt, CloseVerdict, Hotkey, QuickEffect, QuickEvent, QuickSettings, QuickState,
};
use warpui::geometry::rect::RectF;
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
    static COLD_HOTKEY: RefCell<Option<(warpui::keymap::Keystroke, std::time::Instant)>> =
        const { RefCell::new(None) };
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

/// 설정 + 화면 → 퀵 창 자리. 판정은 `base` 의 [`qt::bounds`] 한 곳이다 — 여기서는 상류
/// 사각형으로 옮기기만 한다(창을 만들 때와 보일 때 둘 다 이것을 지난다).
fn placement(settings: &QuickSettings, display: RectF) -> RectF {
    use warpui::geometry::vector::vec2f;
    let (x, y, w, h) = qt::bounds(
        (display.origin_x(), display.origin_y(), display.width(), display.height()),
        settings.position,
        settings.size_pct,
    );
    RectF::new(vec2f(x, y), vec2f(w, h))
}

/// 퀵 창 하나의 창 선택지 — 항상 위 · 우리 크롬 · 설정이 정한 가장자리.
fn window_options(bounds: RectF) -> warpui::AddWindowOptions {
    warpui::AddWindowOptions {
        title_bar: warpui::TitleBar::Hidden,
        title: Some(TITLE.to_owned()),
        window_style: warpui_core::platform::WindowStyle::Pin,
        window_bounds: warpui_core::platform::WindowBounds::ExactPosition(bounds),
        ..Default::default()
    }
}

/// 설정 파일을 다시 읽어 퀵 칸을 고친다 — **핫키만은 기동 때 것**을 남긴다(이미 OS 에 등록한
/// 조합이라 글만 바꾸면 알림 문구와 실제가 갈린다). 고친 설정을 돌려준다.
fn refresh_settings() -> Option<QuickSettings> {
    let fresh = QuickSettings::load();
    QUICK.with(|q| {
        let mut q = q.borrow_mut();
        let q = q.as_mut()?;
        q.settings = QuickSettings { hotkey: std::mem::take(&mut q.settings.hotkey), ..fresh };
        Some(q.settings.clone())
    })
}

/// 상류 사각형 → `base` 의 `(x, y, 폭, 높이)`.
fn rect_tuple(r: RectF) -> (f32, f32, f32, f32) {
    (r.origin_x(), r.origin_y(), r.width(), r.height())
}

/// 모니터 전체 + OS 가 말한 작업 영역 → 퀵 창이 쓸 화면(S4). 판정(못 믿으면 모니터 전체)은
/// `base` 의 [`qt::usable_area`] 한 곳이다 — 여기서는 상류 사각형으로 옮기기만 한다.
fn usable(display: RectF, work: Option<RectF>) -> RectF {
    use warpui::geometry::vector::vec2f;
    let (x, y, w, h) = qt::usable_area(rect_tuple(display), work.map(rect_tuple));
    RectF::new(vec2f(x, y), vec2f(w, h))
}

/// 지금 활성 화면에서 퀵 창이 쓸 사각형 — 작업 표시줄·메뉴바·Dock 을 뺀 작업 영역(S4 ·
/// 상류 `active_display_work_area` · `client/PROVENANCE.md` §1), 모르면 모니터 전체.
fn active_area(ctx: &AppContext) -> RectF {
    let windows = ctx.windows();
    usable(windows.active_display_bounds(), windows.active_display_work_area())
}

/// 보이기 직전 — 지금 설정·지금 활성 화면으로 자리를 다시 놓는다.
fn place(ctx: &mut AppContext, id: WindowId) {
    let Some(settings) = refresh_settings() else { return };
    let display = active_area(ctx);
    ctx.windows().set_window_bounds(id, placement(&settings, display));
}

/// `pytmux-gui --quick` 의 몸(`main` 이 부른다). 돌아오지 않거나 실패로 끝난다.
pub(crate) fn run(spec: Option<String>, has_console: bool, cold_first: bool) -> anyhow::Result<()> {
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
        Some(spec) if cold_first => proto::ServerLink::connect_to(spec).map_err(proto::boot::BootError::from),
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
    let first_link = if cold_first {
        Some(probe)
    } else {
        probe.close();
        None
    };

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
        // 퀵 전용 프로세스라 Dock 아이콘이 없어도 된다(맥 — 다른 OS 에서는 상류가 무동작).
        // 창은 상류 `Pin`(NSPanel) 이 스스로 앞으로 오므로 액세서리 앱이어도 키를 받는다.
        ctx.set_dock_icon_visible(false);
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
        if let Some(link) = first_link {
            // The old quick process owns the chord until it sees our ready signal.
            COLD_HOTKEY.set(Some((keystroke(&hotkey), std::time::Instant::now())));
            apply(ctx, QuickEvent::Hotkey { focused: false }, Some(link));
            return;
        }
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

pub(crate) fn cold_hotkey_pending() -> bool {
    COLD_HOTKEY.with(|hotkey| hotkey.borrow().is_some())
}

pub(crate) fn finish_cold_hotkey(ctx: &mut AppContext) {
    let Some((key, started)) = COLD_HOTKEY.take() else { return };
    if let Err(error) = ctx.register_global_shortcut(key.clone(), TOGGLE_ACTION, ()) {
        if started.elapsed() < std::time::Duration::from_secs(25) {
            COLD_HOTKEY.set(Some((key, started)));
        } else {
            log::error!("{error:#}");
        }
    }
}

/// 전역 핫키 → 한 걸음.
fn toggle(ctx: &mut AppContext) {
    let window = QUICK.with(|q| q.borrow().as_ref().and_then(|q| q.window));
    let focused = window.is_some() && ctx.windows().active_window() == window;
    apply(ctx, QuickEvent::Hotkey { focused }, None);
}

/// 상태 기계를 한 걸음 돌리고 그 답대로 OS 를 부른다.
///
/// ⚠ 상태를 빌린 채로 상류를 부르지 않는다 — 창을 보이거나 숨기는 순간 상류가 활성 창 콜백을
/// 같은 스레드에서 다시 부를 수 있다(그때 `RefCell` 이 두 번 빌려져 패닉한다).
fn apply(ctx: &mut AppContext, event: QuickEvent, initial_link: Option<proto::ServerLink>) {
    let decided = QUICK.with(|q| {
        let mut q = q.borrow_mut();
        let q = q.as_mut()?;
        let (next, effect) = qt::step(q.state, event);
        q.state = next;
        Some((effect, q.window))
    });
    let Some((effect, window)) = decided else { return };
    match (effect, window) {
        (QuickEffect::Create, _) => create(ctx, initial_link),
        (QuickEffect::Show, Some(id)) => {
            place(ctx, id);
            ctx.windows().show_window_and_focus_app(id)
        }
        (QuickEffect::Hide, Some(id)) => ctx.windows().hide_window(id),
        _ => {}
    }
}

/// 첫 핫키 — 서버에 붙고 창을 세운다.
fn create(ctx: &mut AppContext, initial_link: Option<proto::ServerLink>) {
    let Some((origin, wake_rx, font_scale, has_console)) = QUICK.with(|q| {
        q.borrow()
            .as_ref()
            .map(|q| (q.origin.clone(), q.wake_rx.clone(), q.font_scale, q.has_console))
    }) else {
        return;
    };
    let link = match initial_link.map(Ok).unwrap_or_else(|| proto::boot::connect_or_start_at(&origin)) {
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
    let Some(settings) = refresh_settings() else { return };
    let display = active_area(ctx);
    let (window_id, _) = ctx.add_window(window_options(placement(&settings, display)), move |ctx| {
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
    if verdict == CloseVerdict::Hide && !proto::boot::restart_cold_pending() {
        apply(ctx, QuickEvent::CloseRequested, None);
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
        apply(ctx, QuickEvent::FocusLost { autohide }, None);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 원문에서 시험 자리를 잘라낸 본문 — 자기 문자열을 찾아 통과하는 거짓 초록을 막는다
    /// (`main.rs` 의 `the_app_is_built_with_our_callbacks` 와 같은 방법).
    ///
    /// 줄끝은 **LF 로 접는다** — 바늘에 `\n` 이 든 것이 있는데, CRLF 체크아웃(git
    /// `core.autocrlf=true` · CI windows-latest · p4 워크스페이스)의 `include_str!` 원문은 `\r\n`
    /// 이라 접지 않으면 배선이 멀쩡해도 «빠졌다» 로 운다(2026-12-08 rust-client Windows 실측).
    fn production(source: &str) -> String {
        source
            .replace("\r\n", "\n")
            .split("#[cfg(test)]")
            .next()
            .expect("본문은 늘 한 토막 있다")
            .to_owned()
    }

    /// 대조군 — CRLF 원문에서도 여러 줄 바늘을 찾는다(위 접기를 지우면 여기서 운다).
    #[test]
    fn production_folds_crlf_so_multiline_needles_match_on_any_checkout() {
        let crlf = "fn a() {\r\n    place(ctx, id);\r\n    show(id)\r\n}\r\n#[cfg(test)]\r\nmod tests {}\r\n";
        let body = production(crlf);
        assert!(body.contains("place(ctx, id);\n    show(id)"), "CRLF 원문에서 여러 줄 바늘을 못 찾았다");
        assert!(!body.contains('\r'), "CR 이 남았다");
        assert!(!body.contains("mod tests"), "시험 자리를 잘라내지 않았다");
        // 이 파일 자체가 어느 줄끝으로 체크아웃됐든 접힌 본문에는 CR 이 없다.
        assert!(!production(include_str!("quick_window.rs")).contains('\r'));
    }

    fn rect(x: f32, y: f32, w: f32, h: f32) -> RectF {
        RectF::new(warpui::geometry::vector::vec2f(x, y), warpui::geometry::vector::vec2f(w, h))
    }

    fn xywh(r: RectF) -> (f32, f32, f32, f32) {
        (r.origin_x(), r.origin_y(), r.width(), r.height())
    }

    #[test]
    fn the_quick_window_is_a_pinned_window_with_our_chrome() {
        let options = window_options(rect(0., 0., 1000., 400.));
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

    /// 설정의 가장자리·크기가 상류 사각형까지 그대로 간다 — 가장자리 넷 모두 다른 답이라
    /// `placement` 가 가장자리를 버리거나(늘 위) 바꿔 끼우면(위↔아래) 여기서 운다.
    #[test]
    fn placement_follows_the_configured_edge_and_size() {
        let display = rect(-1920., 0., 1920., 1080.);
        let at = |position, size_pct| {
            xywh(placement(&QuickSettings { position, size_pct, ..Default::default() }, display))
        };
        assert_eq!(at(qt::Edge::Top, 40), (-1920., 0., 1920., 432.));
        assert_eq!(at(qt::Edge::Bottom, 40), (-1920., 648., 1920., 432.));
        assert_eq!(at(qt::Edge::Left, 25), (-1920., 0., 480., 1080.));
        assert_eq!(at(qt::Edge::Right, 25), (-480., 0., 480., 1080.));
        // 기본 설정 = 위 가장자리 40%(S1 과 같은 자리 — 설정을 안 고친 사람의 화면이 안 바뀐다).
        assert_eq!(xywh(placement(&QuickSettings::default(), display)), at(qt::Edge::Top, 40));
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
            "apply(ctx, QuickEvent::CloseRequested, None)",
            "apply(ctx, QuickEvent::FocusLost { autohide }, None)",
            "crate::start_pump(ctx, wake_rx)",
            ".with_close_hides()",
            "crate::tell_window_the_band(ctx, window_id, font_scale)",
            // S3 — 자리는 설정·활성 화면으로, 만들 때와 보일 때 **둘 다** 같은 함수로 정한다.
            "ctx.add_window(window_options(placement(&settings, display))",
            "ctx.windows().set_window_bounds(id, placement(&settings, display))",
            "place(ctx, id);\n            ctx.windows().show_window_and_focus_app(id)",
            // S4 — 그 «화면» 은 작업 영역이다(만들 때·보일 때 둘 다 `active_area` 를 지난다).
            "usable(windows.active_display_bounds(), windows.active_display_work_area())",
            // 자동 숨김 값은 설정에서 온다(박은 `true`/`false` 가 아니다).
            "q.window.map(|w| (w, q.settings.autohide))",
            // 퀵 전용 프로세스는 Dock 에 안 나온다(맥).
            "ctx.set_dock_icon_visible(false);",
        ] {
            assert!(src.contains(needle), "배선이 빠졌다: `{needle}`");
        }
        // 창 자리 기억은 프로세스 한 칸이라 퀵 창이 쓰면 본 창 자리를 덮는다.
        assert!(!src.contains("window_place::adopt("),"퀵 창이 창 자리 기억을 가져갔다");
        // 이슈 포커스 손잡이를 달면 서버가 숨은 퀵 창을 앞으로 끌어낼 수 있다.
        assert!(!src.contains(".with_issue_focus()"), "퀵 창에 이슈 포커스 손잡이가 붙었다");
        // 자리 계산을 여기서 따로 하면 `base` 의 기하 표가 재는 것과 실제 창이 갈린다.
        assert_eq!(src.matches("qt::bounds(").count(), 1, "자리 계산이 `placement` 밖에 또 있다");
        // S4 — 화면을 모니터 전체로 직접 받는 자리가 남으면 그 창은 작업 표시줄과 겹친다.
        // 모니터 전체는 `active_area` 안에서 작업 영역과 **함께** 한 번만 묻는다.
        assert_eq!(
            src.matches("active_display_bounds()").count(),
            1,
            "작업 영역을 거치지 않고 모니터 전체를 쓰는 자리가 있다"
        );
        assert_eq!(src.matches("let display = active_area(ctx);").count(), 2, "만들 때·보일 때 둘 다");
    }

    /// S4 — 상류가 준 작업 영역이 창 자리까지 간다. 작업 표시줄이 아래에 있으면 아래 가장자리
    /// 퀵 창은 그 위에 붙고, 위 가장자리 창은 모니터 꼭대기 그대로다. 못 믿을 답은 모니터 전체.
    #[test]
    fn the_work_area_reaches_the_placement_and_bad_answers_fall_back() {
        let monitor = rect(-1920., 0., 1920., 1080.);
        let work = rect(-1920., 0., 1920., 1032.); // 작업 표시줄 48 아래
        let area = usable(monitor, Some(work));
        assert_eq!(xywh(area), xywh(work));
        let at = |position| {
            xywh(placement(&QuickSettings { position, size_pct: 50, ..Default::default() }, area))
        };
        assert_eq!(at(qt::Edge::Bottom), (-1920., 516., 1920., 516.), "작업 표시줄 위에 붙어야 한다");
        assert_eq!(at(qt::Edge::Top), (-1920., 0., 1920., 516.));
        assert_eq!(at(qt::Edge::Left), (-1920., 0., 960., 1032.), "옆 가장자리도 작업 표시줄까지만");
        // 모른다 · 다른 모니터의 답 → 모니터 전체(S3 와 같은 자리).
        assert_eq!(xywh(usable(monitor, None)), xywh(monitor));
        assert_eq!(xywh(usable(monitor, Some(rect(0., 0., 1920., 1032.)))), xywh(monitor));
    }

    /// 상류 winit 판이 `Pin` 창(= 퀵 창)을 Windows 작업 표시줄에서 뺀다(S3 · PROVENANCE §1).
    /// 상류 쪽 줄이 사라지면 퀵 창이 작업 표시줄에 다시 나오는데, 그것을 잴 하네스가 없어 원문으로 잰다.
    #[test]
    fn the_upstream_keeps_pinned_windows_off_the_taskbar() {
        let up = include_str!("../../warpui/src/windowing/winit/window.rs").replace("\r\n", "\n");
        assert!(
            up.contains(
                "if window_options.style == WindowStyle::Pin {\n            window_attributes = window_attributes.with_skip_taskbar(true);"
            ),
            "상류 winit 판에서 `Pin` 창의 작업 표시줄 빼기가 사라졌다"
        );
    }

    /// 상류의 작업 영역 칸(S4 · PROVENANCE §1)이 실제로 OS 에 묻는다 — 트레이트 기본값(`None`)만
    /// 남으면 퀵 창은 조용히 모니터 전체로 돌아가 작업 표시줄과 다시 겹친다. 그것을 잴 하네스가
    /// 없어(맥은 이 상자에서 컴파일도 안 된다) 원문으로 잰다.
    #[test]
    fn the_upstream_asks_the_os_for_the_work_area() {
        let fold = |s: &str| s.replace("\r\n", "\n");
        let winit = fold(include_str!("../../warpui/src/windowing/winit/window.rs"));
        assert!(
            winit.contains("self.get_active_monitor_logical_work_area()"),
            "winit 판이 Windows 작업 영역을 안 묻는다"
        );
        assert!(
            winit.contains(
                "fn active_display_work_area(&self) -> Option<geometry::rect::RectF> {\n        self.window_manager.active_display_work_area()"
            ),
            "통합 시험 창 관리자가 작업 영역을 안 넘긴다"
        );
        let wm = fold(include_str!("../../warpui/src/windowing/winit/window/windows_wm.rs"));
        for needle in [
            "let active_monitor = self.get_active_monitor()?;\n        let mut info = MONITORINFO",
            "GetMonitorInfoW(hmonitor, &mut info)",
            "let work = info.rcWork;",
            ".to_logical::<f32>(scale_factor)",
        ] {
            assert!(wm.contains(needle), "windows_wm.rs 에서 빠졌다: `{needle}`");
        }
        let mac = fold(include_str!("../../warpui/src/platform/mac/window.rs"));
        for needle in [
            "let rect = NSScreen::mainScreen(mtm)?.visibleFrame();",
            "fn active_display_work_area(&self) -> Option<RectF> {\n        self.window_manager.active_display_work_area()",
        ] {
            assert!(mac.contains(needle), "맥 판에서 빠졌다: `{needle}`");
        }
        // 맥은 `active_display_bounds` 와 **같은 뒤집기**로 넘겨야 한 좌표계가 된다.
        let after = mac.split("fn active_display_work_area(&self) -> Option<RectF> {\n        // SAFETY").nth(1);
        assert!(
            after.is_some_and(|body| body
                .split("fn active_display_id")
                .next()
                .is_some_and(|b| b.contains("transform_origin_from_frame_coord_to_rect_coord(point, size)"))),
            "맥 작업 영역이 화면 사각형과 같은 식으로 뒤집히지 않는다"
        );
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
            "Plan::Quick(spec) => return quick_window::run(spec, has_console, cold_first)",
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

    /// 맥 판이 퀵 창을 숨길 때 «앞 앱이 우리인가» 를 **프로세스 id** 로 묻는다(PROVENANCE §1 ·
    /// 2026-12-08 맥 실기 확인). 상류는 번들 id 를 견줬는데, 번들 없는 낱 이진은 그것이 `nil` 이라
    /// `[nil isEqualToString:nil]` = NO — 숨겨도 원래 앱에 포커스가 안 돌아가 키가 허공으로 갔다
    /// (실측: Finder → 보이기 → 숨기기 뒤에도 frontmost 가 `pytmux-gui`). 앞 앱을 재는 하네스가 시험에는
    /// 없어 원문으로 잰다. 뮤테이션: `hide_window` 의 조건을 상류 줄로 되돌리면 운다.
    #[test]
    fn the_upstream_hands_focus_back_by_process_id() {
        let m = include_str!("../../warpui/src/platform/mac/objc/window.m").replace("\r\n", "\n");
        for needle in [
            "static BOOL pytmux_is_current_app(NSRunningApplication *app) {\n    return app != nil && app.processIdentifier == [[NSProcessInfo processInfo] processIdentifier];",
            "if (runningApp == nil || pytmux_is_current_app(runningApp)) {\n        return nil;",
            "if (pytmux_is_current_app(runningApp) && ![activeWindow isModalPanel]) {\n        [PreviousStateHelper activatePreviousState:previouslyActiveAppPID];",
        ] {
            assert!(m.contains(needle), "window.m 에서 빠졌다: `{needle}`");
        }
        assert!(
            !m.contains("isEqualToString:[[NSBundle mainBundle] bundleIdentifier]"),
            "번들 id 비교가 돌아왔다 — 번들 없는 이진에서 퀵 창을 숨겨도 포커스가 안 돌아간다"
        );
    }

    /// 맥 판이 퀵 창을 **보일 때마다** 앱을 활성화한다(PROVENANCE §1 · 2026-12-09 맥 실기). 퀵 창은
    /// `NSWindowStyleMaskNonactivatingPanel` 이라 `makeKeyAndOrderFront` 가 `[NSApp isActive]` 를
    /// YES 로 세우면서도 앞 앱은 그대로 둔다(실측: 0 → 1 · frontmost pid 그대로). 상류는 `!isActive`
    /// 일 때만 활성화해, 첫 표시(`positionPinnedPanel` 이 무조건 활성화)만 퀵 앱이 앞 앱이 되고 둘째
    /// 부터는 키만 패널로 가고 활성 앱·메뉴바는 앞 앱에 남았다. 판정은 **창을 들이기
    /// 전에** 프로세스 id 로 묻는다. 앞 앱을 재는 하네스가 시험에는 없어 원문으로 잰다.
    /// 뮤테이션: `else if (!wasFrontmost)` 갈래를 지우면 · 판정을 창을 들인 뒤로 옮기면 · 그 갈래에
    /// 관찰자를 달면(나중의 활성화가 숨긴 창을 다시 끌어낸다) 운다.
    #[test]
    fn the_upstream_activates_the_app_on_every_show() {
        let m = include_str!("../../warpui/src/platform/mac/objc/window.m").replace("\r\n", "\n");
        let body = m
            .split("void show_window_and_focus_app(WarpWindow<WarpWindowProtocol> *window, bool bringToFront) {")
            .nth(1)
            .and_then(|rest| rest.split("void hide_window(").next())
            .expect("window.m 에 show_window_and_focus_app 이 없다");
        let asked = body
            .find("BOOL wasFrontmost = pytmux_is_current_app([[NSWorkspace sharedWorkspace] frontmostApplication]);")
            .expect("앞 앱이 우리인가를 프로세스 id 로 안 묻는다");
        let ordered = body.find("[window makeKeyAndOrderFront:nil];").expect("창을 들이는 줄이 없다");
        assert!(asked < ordered, "판정을 창을 들인 뒤에 한다 — 비활성 패널이 키가 되면 그때는 이미 «활성» 으로 읽힌다");
        assert!(
            body.contains("} else if (!wasFrontmost) {\n"),
            "앞 앱이 아닌데 AppKit 이 «활성» 이라고 믿는 갈래가 없다 — 둘째 표시부터 활성 앱이 안 바뀐다"
        );
        let tail = body.split("} else if (!wasFrontmost) {\n").nth(1).unwrap_or("");
        assert!(
            tail.contains("[[NSApplication sharedApplication] activateIgnoringOtherApps:YES];"),
            "그 갈래가 앱을 활성화하지 않는다"
        );
        assert!(!tail.contains("addObserverForName"), "그 갈래에 관찰자가 달렸다 — 나중 활성화가 숨긴 창을 끌어낸다");
        assert_eq!(body.matches("addObserverForName").count(), 1, "관찰자는 `!isActive` 갈래 하나뿐이다");
        // 대조군: 첫 표시(`positionPinnedPanel`)는 상류 그대로 무조건 활성화한다.
        assert!(m.contains(
            "[self setMovable:NO];\n    [[NSApplication sharedApplication] activateIgnoringOtherApps:YES];\n    [self makeKeyAndOrderFront:nil];"
        ));
    }
}
