// ★ **GUI 서브시스템으로 링크한다**(Windows). 안 걸면 이진이 콘솔 서브시스템이라
//   탐색기·바로가기로 띄울 때 Windows 가 먼저 검은 cmd 창을 붙여 주고 그 뒤에 창이
//   뜬다(사용자 실측 2026-08-02 · §10-20ⓒ). 짝은 `console::attach_parent()` 다 —
//   터미널에서 띄웠을 때는 부모 콘솔에 붙어 `--help`·실패 사유가 종전대로 보인다.
//   `not(test)` 인 이유: 이 속성은 **테스트 이진에도** 걸려, 그러면 `cargo test` 의
//   출력이 통째로 사라진다(초록/빨강을 못 보는 것이 결함보다 비싸다).
#![cfg_attr(all(windows, not(test)), windows_subsystem = "windows")]

//! pytmux 네이티브 클라이언트 — GUI 이진.
//!
//! ```sh
//! cargo run -p gui                    # 서버를 찾아 붙는다(없으면 정본으로 띄우고 붙는다)
//! cargo run -p gui -- --socket <경로>  # 그 엔드포인트로만 붙는다
//! cargo run -p gui -- demo            # 항상 블록 데모
//! ```
//!
//! # 어디까지 따라왔나
//!
//! **P2(화면 동등성)까지다.** 서버에 붙어 캔버스를 그린다. 탭바는 P3, 블록은 P4, Claude
//! 구역은 P5, 입력·마우스·복사는 P7 이고 TUI 가 이미 밟은 자리를 슬라이스마다 따라간다.
//! 한 슬라이스에 다 넣으면 무엇이 깨졌는지 가릴 수 없다(설계문서 §7 「GUI 따라붙이기」).
//!
//! macOS 에서는 빌드에 Xcode + Metal 툴체인이 필요하다(PROVENANCE.md §6). Windows 는
//! wgpu 의 dx12 를 타므로 그냥 빌드된다(§9-5 정정, p4 67739).

use std::borrow::Cow;
use std::time::Duration;

use anyhow::{Result, anyhow};
use warpui::{AssetProvider, platform};

mod a11y_text_area;
mod app_menu;
mod console;
mod crash_hook;
mod issue_focus;
mod mono_font;
mod multi_window;
mod notify_os;
mod pump_rate;
mod quick_window;
mod root_view;
mod secure_input;
mod rtt_chart;
mod session_view;
mod frame_timing;
mod ime;
mod images;
mod splitter;
mod theme;
mod titlebar;
mod window_place;

/// 서버 메시지를 퍼올리는 간격.
///
/// TUI 는 이벤트 루프가 매 프레임 채널을 훑지만(`run_until`), GUI 에는 그 자리에 해당하는
/// 루프가 없다 — 대신 주기 작업을 `ctx.spawn` 으로 띄워 뷰로 돌아온다.
///
use pump_rate::PUMP;

/// 다음 pump 까지 기다린다 — 타이머(하한 박자 `pump`) 또는 읽기 스레드의 깨움, 먼저 오는
/// 쪽(pytmux-782 S3). 깨움을 보내는 쪽이 사라졌으면 타이머만 남는다.
///
/// 깨움을 받으면 **곧장** 훑는다(pytmux-1025). 종전에는 반쯤 도착한 프레임을 안 그리려고 여기서
/// 2 ms 를 더 기다렸다. 이제 읽기 스레드가 한 번에 읽어 온 묶음(서버의 한 프레임 = layout +
/// 패널별 screen + status, 한 번의 write)을 전부 넣은 뒤에 깨운다 — `proto::link` 읽기 스레드.
async fn wait_for_pump(wake: &async_channel::Receiver<()>, pump: Duration) {
    pump_rate::wait_for_message_or_tick(wake, async {
        warpui::r#async::Timer::after(pump).await;
    })
    .await;
}

/// 번들 에셋 없음.
///
/// 이 클라이언트는 시스템 고정폭 글꼴만 쓰고 SVG 아이콘을 아직 안 쓴다. 에셋이 필요해지면
/// (P3 의 탭 아이콘 등) `rust_embed` 로 갈아끼운다. 그때까지는 "없다"를 정직하게 말한다 —
/// 빈 바이트를 돌려주면 로더가 깨진 리소스를 조용히 그린다.
struct NoAssets;

impl AssetProvider for NoAssets {
    fn get(&self, path: &str) -> Result<Cow<'_, [u8]>> {
        Err(anyhow!("번들 에셋이 없다 (요청: {path})"))
    }
}

/// 명령줄로 요청된 것. TUI 이진과 **같은 표기**다 — 두 이진이 다른 인자를 받으면
/// 사용자가 어느 쪽을 쓰는지 기억해야 한다.
#[derive(Debug, PartialEq)]
enum Args {
    Demo,
    /// `Some` 이면 **그 엔드포인트로만** 붙는다(자동 탐색 안 함).
    Attach(Option<String>),
    /// `--quick` — 퀵 터미널 전용 상주(pytmux-790 S1 · A′). 붙는 곳은 `Attach` 와 같은 규칙.
    Quick(Option<String>),
    Usage,
    Bad(String),
}

const USAGE: &str = "\
pytmux 네이티브 클라이언트(GUI)

  pytmux-gui                  떠 있는 서버에 붙습니다(없으면 서버를 띄우고 붙습니다)
  pytmux-gui attach           위와 같습니다(정본 `pytmux attach` 와 같은 낱말)
  pytmux-gui --socket <경로>  그 엔드포인트로만 붙습니다(`tcp:[NAME@]HOST:PORT` 도 됩니다)
                              서버가 없으면 **그 자리에** 띄우고 붙습니다(정본과 같습니다)
  pytmux-gui demo             서버 없이 블록 데모
  pytmux-gui --quick          퀵 터미널: 창 없이 상주하다가 전역 핫키로 화면 위에서 내려옵니다
                              (설정 `quick-terminal-hotkey` 가 있어야 켜집니다 — 기본은 꺼짐.
                              `--socket` 과 함께 쓸 수 있습니다. 지금은 Windows 에서만 잰 것입니다)
  pytmux-gui --frame-dump=<png>  몇 초 뒤 첫 화면을 PNG 로 덤프하고 끝냅니다(확인용)
  pytmux-gui --frame-keys=<키들>  덤프 전에 키를 넣습니다(예: esc,:,s,p,l — 확인용)
                              `wait` 를 끼우면 거기서 서버 왕복을 기다립니다
";

/// 인자 하나가 **어떤 시작**을 뜻하는가.
///
/// # 왜 갈라 두나
///
/// 이 갈림이 곧 제품의 성격이라 오라클이 붙잡고 있어야 한다. 실제로 여기가 결함이었다:
/// 인자 없이 띄우면 서버를 못 찾았을 때 **데모**로 갔고(§10-20ⓓ), 사용자는 자기 세션이
/// 사라진 화면을 봤다. 그 사유는 `eprintln!` 로만 났는데 GUI 서브시스템이 되면 그것도
/// 안 보인다 — "왜 데모인지 모른 채 데모를 본다"가 성립했다.
///
/// 이걸 `main` 안의 `match` 로 두면 되돌리는 변경이 **아무 테스트도 안 깨뜨린다**.
#[derive(Debug, PartialEq)]
enum Plan {
    /// 사용법을 찍고 정상 종료.
    Usage,
    /// 인자가 틀렸다.
    Bad(String),
    /// 서버 없이 블록 데모 — **명시 인자(`demo`)일 때만** 온다.
    Demo,
    /// 지목받은 곳에만 붙는다. 못 붙으면 실패다(폴백 없음).
    AttachTo(String),
    /// 찾아 붙고, 없으면 **띄우고** 붙는다(정본 `attach` 와 같은 모델).
    FindOrStart,
    /// 퀵 터미널 상주(pytmux-790) — `Some` 이면 그 엔드포인트, `None` 이면 찾거나 띄운다.
    /// 창은 **첫 핫키에서** 만든다(`quick_window` 모듈 문서).
    Quick(Option<String>),
}

/// 창을 만들 때 쓰는 선택지 한 벌.
///
/// # 왜 OS 에게 **안** 맡기나 (`pytmux/pytmux-1` — §10-20ⓐ 를 뒤집었다)
///
/// ⛔ **종전에 이 자리에 적혀 있던 근거는 기각됐다.** §10-20ⓐ(CL 69235)는
/// `TitleBar::Native` 를 골랐고 그 이유가 *"창 버튼 관습이 OS 마다 다르다 — 자리를 한
/// 벌로 박으면 한쪽이 늘 어색하다"* 였다. 제보(2026-08-02 · 자리 확정 2026-08-04 ·
/// 스크린샷)가 그것을 **사용자 판단으로 기각했다**: 맨 위 OS 띠를 없애고 그 역할을 앱 안
/// 머리줄(`pytmux-gui · <엔드포인트>` 를 띄우던 그 줄)이 받는다. **맥도 마찬가지**로
/// 띠가 사라진다.
///
/// 그래서 `TitleBar::Hidden` 이다 — 상류의 기본값이자 "앱이 자기 크롬을 다 그린다"(warp
/// 의 모양)라는 뜻이다. 그 줄을 그리는 곳과 OS 별 갈림(맥은 신호등이 왼쪽에 남는다)은
/// [`titlebar`] 모듈에 있다.
///
/// ⚠ **되돌아간 것이 아니다.** 이 값이 `Hidden` 이던 시절(§10-20ⓐ 이전)에는 창 버튼이
/// **아예 없었다** — 상류가 `hide_title_bar` 를 `true` 로 박아 뒀고 밖에서 건드릴 칸이
/// 없었기 때문이다. 지금은 그 칸이 있고(`AddWindowOptions::title_bar`), 우리가 버튼을
/// **그린다**. 그 차이를 오라클 `the_window_draws_its_own_chrome_now` 가 지킨다.
///
/// 제목은 계속 여기서 준다 — 창 자체에는 안 뜨지만 작업 표시줄·`Alt+Tab`·창 목록이
/// 그 이름을 쓴다(안 주면 winit 기본값 `winit window` 가 거기 뜬다. 실측 §10-20ⓐ).
/// 기동 cwd 를 옮길 곳 — cwd 가 파일 시스템 뿌리(`/`)이고 `HOME` 이 실제 디렉터리일 때만 그 홈
/// (pytmux-916). 그 밖은 `None`(옮기지 않는다). 순수 함수로 뺀 것은 두 갈래를 이 상자에서 재기
/// 위해서다 — 옮기는 줄은 유닉스에서만 컴파일된다.
#[cfg_attr(not(unix), allow(dead_code))]
fn launch_cwd(
    cwd: Option<&std::path::Path>,
    home: Option<&std::ffi::OsStr>,
) -> Option<std::path::PathBuf> {
    if cwd? != std::path::Path::new("/") {
        return None;
    }
    let home = std::path::PathBuf::from(home?);
    (home.is_absolute() && home.is_dir() && home != std::path::Path::new("/")).then_some(home)
}

fn window_options() -> warpui::AddWindowOptions {
    warpui::AddWindowOptions {
        title_bar: warpui::TitleBar::Hidden,
        title: Some("pytmux".to_owned()),
        ..Default::default()
    }
}

/// 갓 만든 창에게 **끌 수 있는 띠의 높이**를 알린다.
///
/// 상류는 "앱이 안 먹은 왼쪽 누름이 위에서 이 높이 안이면 창을 끈다(두 번 누르면
/// 최대화)"를 이 값으로 판정한다 — winit 은 `titlebar_height`, 맥은 네이티브 타이틀바
/// 컨테이너의 높이(신호등이 그 안에서 세로 가운데로 온다)다. ⛔ **안 부르면 상류 기본값
/// 35px 이 그대로 남아** 우리 줄(30px)보다 아래까지 끌리고, 맥에서는 신호등이 우리 줄
/// 밖에 앉는다.
///
/// 배율이 바뀌면 줄 높이도 바뀌므로 세션 뷰가 **다시 말한다**(`SessionView::pump`).
fn tell_window_the_band(ctx: &warpui::AppContext, window_id: warpui::WindowId, font_scale: f32) {
    if let Some(window) = ctx.windows().platform_window(window_id) {
        window.set_titlebar_height(titlebar::band_height(font_scale) as f64);
    }
}

/// 이 클라를 **지금** 끝낸다 — 끝내는 자리는 이 한 곳이다.
///
/// **마지막 창**을 닫는 것이 곧 앱을 끝내는 것이고(창이 여럿이면 그 밖의 창은 그 창만 닫힌다 —
/// [`multi_window`] · pytmux-794 S2), 그 뜻을 두 군데에 적으면 한쪽만 고쳐진다. 실제로
/// 그랬다(`pytmux/pytmux-163` — 아래 [`app_callbacks`]).
///
/// ⛔ 상류의 정상 종료(`window_target.exit()` → `LoopExiting`)를 기다리지 않는다:
/// 그 길은 **창이 실제로 드롭될 때만** 열리는데(§`app_callbacks`) 이 앱은 그 자리를
/// 안 쥐고 있다. 여기서 끊는 편이 "창은 사라졌는데 프로세스가 남는" 상태보다 낫다.
pub(crate) fn quit_now() -> ! {
    // 끝내는 자리가 여기 하나라 창 자리 기억(pytmux-690)도 여기서 적는다 — ×·Alt+F4·
    // detach·restart 가 전부 이 줄을 지난다.
    window_place::save_now();
    secure_input::release_all();
    std::process::exit(0)
}

/// 상류에게 건네는 콜백 한 벌.
///
/// # 왜 `AppCallbacks::default()` 가 아닌가 (`pytmux/pytmux-163`)
///
/// ⛔ **OS 가 닫는 길과 우리가 닫는 길이 갈라져 있었다.** 우리가 그리는 × 는
/// `press_window_button` → `quit_requested` → [`quit_now`] 로 프로세스를 끝내는데,
/// **Alt+F4**(그리고 작업 표시줄의 「창 닫기」·맥 신호등 빨강)는 그 자리를 안 지난다 —
/// 상류 이벤트 루프가 `WindowEvent::CloseRequested` 를 받아 `should_close_window` 를
/// 묻고, 콜백이 없으면 기본값 `Terminate` 로 창을 접는다.
///
/// 그 "접는다"가 끝까지 안 간다. 상류는 이벤트 루프의 창 상태를 지우고 **렌더러를
/// 드롭**한 뒤 `window_will_close` 를 부르는데, 창(winit `Window`)을 실제로 놓는 줄은
/// 그 콜백 안의 `handle_window_closed` 에만 있다 — 콜백이 `None` 이면 아무도 안 부른다.
/// 그래서:
///
/// - HWND 가 살아 있어 `WindowEvent::Destroyed` 가 안 오고 → `window_target.exit()` 도,
///   그 뒤의 `LoopExiting` → `exit(0)` 도 영영 안 온다 = **프로세스가 남는다**.
/// - 창은 투명하게(`with_transparent(true)`) 만들어져 있어, 렌더러가 사라지면 그릴 것이
///   없어 **바탕화면이 비쳐 보인다** = 사용자에게는 "창이 닫혔다"로 보인다.
///
/// 둘이 겹치면 제보 그대로가 된다: *창은 사라졌는데 작업관리자에는 남아 있다.*
///
/// 그래서 그 물음에 우리가 답한다 — **되묻지 않고 끝낸다.** 창 버튼이 하는 일과 같은
/// 일이고(같은 [`quit_now`]), 우리가 `ctx.close_window()` 로 닫을 때도 같은 곳으로
/// 온다(상류 `close_window_async` 가 같은 물음을 낸다) — 닫는 길이 셋이어도 끝은 하나다.
///
/// ⚠ 서버(파이썬 데몬)는 여기서 안 건드린다. tmux 와 같은 모델이라 **클라가 빠져도
/// 세션은 산다** — 다시 띄우면 그 세션에 도로 붙는다.
///
/// # 창이 여럿이면 (pytmux-794 S2)
///
/// 「되묻지 않고 끝낸다」는 **마지막 창**일 때만이다. 판정은 `base::multi_window` 의 표 한
/// 곳이고 [`multi_window::close_requested`] 가 묻는다 — 남은 창이 있으면 그 창만 닫으라고
/// 상류에 답한다. 그 창이 **실제로 놓이려면** `on_window_will_close` 가 `Some` 이라야 한다
/// (위 문단: 콜백이 없으면 `handle_window_closed` 를 아무도 안 부른다 — 창이 여럿이면 그것이
/// 곧 창 누수다). 놓인 창의 링크는 드롭될 때 소켓을 닫는다(`proto::link` 의 Drop).
///
/// # 퀵 창만 예외다 (pytmux-790)
///
/// 퀵 터미널 창의 닫기(Alt+F4 · 작업 표시줄 «창 닫기»)는 **숨김**이다 — 핫키로 다시 불러올
/// 창이라 프로세스를 끝내면 안 된다. 판정은 `base` 의 `close_verdict` 한 곳이고, 퀵 창이
/// 아닌 창은 **종전 그대로 `quit_now`** 다(그 대조를 `quick_terminal` 시험이 잰다).
/// 앱이 스스로 끝내는 길(`quit_requested` → `quit_now` — 분리·앱 종료·재시작)은 이 콜백을
/// 안 기다리고 끝내므로 퀵 프로세스도 그 길로는 깨끗이 끝난다.
fn app_callbacks() -> platform::AppCallbacks {
    platform::AppCallbacks {
        on_should_close_window: Some(Box::new(|window_id, ctx| {
            match quick_window::close_requested(window_id, ctx) {
                base::quick_terminal::CloseVerdict::Hide => {
                    warpui_core::platform::app::ApproveTerminateResult::Cancel
                }
                // 퀵 창이 아니면 다중 창 판정(pytmux-794 S2) — 마지막 창이면 `quit_now`(종전
                // 그대로), 다른 창이 남았으면 이 창만 닫는다.
                base::quick_terminal::CloseVerdict::Quit => {
                    multi_window::close_requested(window_id, ctx)
                }
            }
        })),
        // 창이 놓일 때 상류가 `handle_window_closed` 를 부르게 한다 — 없으면 창이 놓이지
        // 않는다(위 문서). 등록부를 맞추고 그 창의 뷰·링크를 놓는다(pytmux-794 S2).
        on_window_will_close: Some(Box::new(multi_window::window_closed)),
        // 맥 Dock «새 윈도우» — 같은 세션의 새 탭으로 새 창을 연다(pytmux-794 S2).
        on_new_window_requested: Some(Box::new(multi_window::open_new)),
        // 퀵 창의 자동 숨김(pytmux-790) — 퀵 모드가 아니면 아무 일도 안 한다.
        on_active_window_changed: Some(Box::new(quick_window::active_window_changed)),
        // 창 자리 기억은 OS 창이 생긴 뒤라야 핸들을 얻는다(pytmux-690).
        on_window_resized: Some(Box::new(window_place::adopt_pending)),
        on_window_moved: Some(Box::new(window_place::adopt_pending)),
        // OS 라이트/다크가 바뀌면 `theme auto` 의 캔버스가 따라간다(pytmux-786 2조각).
        on_os_appearance_changed: Some(Box::new(os_appearance_changed)),
        // 보안 키보드 입력(pytmux-794 S1)은 앞에 있을 때만 쥔다 — 뒤에서 쥐면 다른 앱의
        // 핫키·텍스트 확장이 막힌다. 맥만 이 알림을 낸다(다른 OS 는 백엔드가 무동작).
        on_become_active: Some(Box::new(|_ctx| secure_input::app_activated())),
        on_resigned_active: Some(Box::new(|_ctx| secure_input::app_resigned())),
        on_will_terminate: Some(Box::new(|_ctx| secure_input::release_all())),
        ..Default::default()
    }
}

/// OS 외관 이벤트의 몸 — 새 값을 읽어 캔버스에 걸고 모든 뷰를 다시 그리게 한다.
fn os_appearance_changed(ctx: &mut warpui::AppContext) {
    session_view::set_os_dark(ctx.system_theme() == warpui::platform::SystemTheme::Dark);
    ctx.invalidate_all_views();
}

/// 기동 실패를 사용자에게 남기고 끝낸다. 콘솔이 있으면 글로, 없으면(탐색기로 띄웠다)
/// 대화상자로 — **어느 쪽이든 사라지지는 않게**(`console::show_fatal` 문서).
pub(crate) fn fatal(has_console: bool, message: &str, code: i32) -> ! {
    console::say(&format!("{message}\n"), true);
    if !has_console {
        console::show_fatal(message);
    }
    secure_input::release_all();
    std::process::exit(code)
}

/// 로케일은 **첫 렌더 전에** 정해져 있어야 한다(영속 `.lang` > 설정 `lang` > 환경 —
/// `base::i18n` 모듈 문서). 영속 파일 자리는 붙은 엔드포인트에서 나온다: 데모(링크
/// 없음)면 영속 없이 설정·환경만 본다.
pub(crate) fn init_locale(socket: Option<&str>) {
    let lang_path = socket.map(|s| proto::endpoint::parse(s).lang_file());
    let config_lang = base::Config::load().lang;
    base::i18n::init(
        lang_path,
        (!config_lang.is_empty()).then_some(config_lang.as_str()),
    );
}

/// 읽기 스레드 → 이 루프 깨움(pytmux-782 S3). 용량 1 + try_send 라 연달아 온 메시지는
/// 신호 하나로 합쳐진다(메시지마다 훑으면 반쪽 프레임). 프로세스에 한 자리라 재접속으로
/// 링크가 새로 서도 그대로 깨운다 — **퀵 창(pytmux-790)** 이 쓴다(창이 하나다).
///
/// ⛔ 창이 여럿인 본 모드에서는 쓰지 않는다 — [`wake_for`] 를 쓴다(pytmux-794 S3).
pub(crate) fn install_wake() -> async_channel::Receiver<()> {
    let (wake_tx, wake_rx) = async_channel::bounded::<()>(1);
    proto::link::set_wake(Some(std::sync::Arc::new(move || {
        let _ = wake_tx.try_send(());
    })));
    wake_rx
}

/// 창 하나의 깨움 채널 — **그 창의 링크**에 건다(pytmux-794 S3).
///
/// # 왜 창마다인가
///
/// 종전에는 프로세스에 채널이 하나([`install_wake`])였고 창마다 그 수신자를 **복제해** 쥐었다.
/// `async_channel` 의 수신자 복제는 같은 줄을 나눠 먹는 것이라, 신호 하나는 **창 하나만** 깨운다
/// — 서버가 B 창에 보낸 프레임에 A 창이 깨어 빈손으로 훑고, B 는 33ms 타이머까지 앉아 있었다.
/// 이제 창마다 제 채널을 제 링크에 걸어, 그 링크의 읽기 스레드가 **그 창만** 깨운다. 재접속으로
/// 링크가 새로 서도 감독자가 훅을 옮긴다(`proto::supervise` 의 `set_wake_hook`).
///
/// 용량 1 + try_send 로 신호를 합치는 것은 [`install_wake`] 와 같다(반쪽 프레임을 막는다).
pub(crate) fn wake_for(link: &proto::ServerLink) -> async_channel::Receiver<()> {
    let (wake_tx, wake_rx) = async_channel::bounded::<()>(1);
    link.set_wake_hook(Some(std::sync::Arc::new(move || {
        let _ = wake_tx.try_send(());
    })));
    wake_rx
}

thread_local! {
    pub(crate) static COLD_RESTART_WINDOW: std::cell::Cell<Option<warpui::WindowId>> =
        const { std::cell::Cell::new(None) };
    static COLD_READY: std::cell::RefCell<Option<std::path::PathBuf>> =
        const { std::cell::RefCell::new(None) };
}

fn cold_result_window(
    requester: Option<warpui::WindowId>,
    current: warpui::WindowId,
    mut windows: impl Iterator<Item = warpui::WindowId>,
) -> bool {
    requester == Some(current) || requester.is_none_or(|id| !windows.any(|w| w == id))
}

/// 읽기 훅은 창을 열기 전에 서지만 첫 격자로 hello를 보내야 서버가 답한다.
/// 자리표가 그려진 뒤 같은 창의 펌프만 깨운다. 프레임 콜백 안에서 직접 펌프하지 않는다.
fn first_frame_wake(link: &proto::ServerLink) -> Option<impl Fn() + use<>> {
    link.hello_pending().then(|| {
        let wake = link.waker();
        move || wake.wake()
    })
}

/// 서버 메시지를 주기적으로 퍼올린다. GUI 에는 TUI 의 `run_until` 에 해당하는 자리가
/// 없어, 대신 주기 작업이 뷰로 돌아온다. 본 창과 퀵 창(pytmux-790)이 **같은 한 벌**을 쓴다.
pub(crate) fn start_pump(
    ctx: &mut warpui::ViewContext<session_view::SessionView>,
    wake_rx: async_channel::Receiver<()>,
) {
    let spawner = ctx.spawner();
    let (window_tx, window_rx) = async_channel::bounded(1);
    ctx.spawn(
        async move {
            let mut interval = PUMP;
            let mut was_minimized = false;
            let mut focus_fast_until = std::time::Instant::now();
            loop {
                let window_changed = pump_rate::wait_for_window_pump(
                    &window_rx,
                    wait_for_pump(&wake_rx, interval),
                )
                .await;
                let window_tx = window_tx.clone();
                let next = spawner
                    .spawn(move |view: &mut session_view::SessionView, ctx| {
                        let (dirty, issue_focus) = view.pump_with_focus(ctx);
                        if issue_focus {
                            // 포커스 요청이 창을 앞에 올리지 못한 경우에도 450ms 확인을 마친다.
                            focus_fast_until = std::time::Instant::now() + Duration::from_secs(1);
                        }
                        let id = ctx.window_id();
                        if view.cold_window_ready() && ctx.windows().platform_window(id).is_some() {
                            COLD_READY.with(|ready| {
                                if let Some(path) = ready.borrow_mut().take()
                                    && let Err(error) = std::fs::OpenOptions::new()
                                        .write(true).create_new(true).open(path)
                                {
                                    log::error!("{error}");
                                }
                            });
                            quick_window::finish_cold_hotkey(ctx);
                        }
                        if cold_result_window(COLD_RESTART_WINDOW.get(), id, ctx.window_ids()) {
                            let result = proto::boot::poll_restart_cold();
                            if result.is_some() {
                                COLD_RESTART_WINDOW.set(None);
                            }
                            finish_restart_cold(result, || quit_now(), |error| {
                                view.note_restart_cold_error(error);
                                ctx.notify();
                            });
                        }
                        #[cfg(not(target_os = "macos"))]
                        let minimized = ctx.windows().platform_window(id).and_then(|window| {
                            warpui::windowing::winit::watch_minimized(&*window, move || {
                                let _ = window_tx.try_send(());
                            })
                        });
                        #[cfg(target_os = "macos")]
                        let minimized = {
                            drop(window_tx);
                            None
                        };
                        let minimized = pump_rate::is_minimized(minimized);
                        if dirty || (!minimized && (window_changed || was_minimized)) {
                            ctx.notify();
                        }
                        // 끊겨도 감독자의 자동·수동 재접속 결과를 계속 줍는다(pytmux-585).
                        let needs_fast_tick = minimized
                            && (view.pump_needs_fast_tick()
                                || std::time::Instant::now() < focus_fast_until
                                || COLD_READY.with(|p| p.borrow().is_some())
                                || quick_window::cold_hotkey_pending());
                        let interval = pump_rate::interval(minimized, needs_fast_tick);
                        (interval, minimized, focus_fast_until)
                    })
                    .await;
                let Ok(next) = next else { break };
                (interval, was_minimized, focus_fast_until) = next;
            }
        },
        |_, _, _| {},
    );
}

fn plan_for(args: Args) -> Plan {
    match args {
        Args::Usage => Plan::Usage,
        Args::Bad(reason) => Plan::Bad(reason),
        Args::Demo => Plan::Demo,
        Args::Attach(Some(spec)) => Plan::AttachTo(spec),
        Args::Attach(None) => Plan::FindOrStart,
        Args::Quick(spec) => Plan::Quick(spec),
    }
}

/// `--frame-dump[=<path>]` 를 골라내고 나머지 인자를 돌려준다.
///
/// # 왜 화면 캡처가 아니라 자가 덤프인가
///
/// 이 저장소의 라이브 확인은 "창 안의 그림"을 봐야 하는데, macOS 에서 에이전트 셸이 띄운
/// 창은 **화면 캡처에 안 나온다** — 창이 멀쩡히 그려져도 "안 그려진다"로 오판하게 된다
/// (G9i 가 정확히 그 자리에 섰다). 드로어블 텍스처를 **앱이 직접 읽으면**(warpui
/// `request_frame_capture`) 화면도 권한도 필요 없다. Windows 하네스의 `PrintWindow`
/// 함정(까만 사각형을 성공으로 돌려준다)과 같은 부류의 답이다 — 화면이 아니라 원본에서 뜬다.
///
/// ⛔ **까닭은 「Background launchd 세션이라 컴포지트가 안 된다」가 아니다**(2026-08-09 실측 ·
/// `pytmux-150`). 종전에 이 자리에 그렇게 적혀 있었는데 지금 재면 `launchctl managername` 은
/// **Aqua** 고, 창은 `CGWindowList` 에 `onscreen=1` 로 정상으로 있다. 진짜 까닭은 **화면 기록
/// 권한**이고, 권한 없이 화면을 찍으면 실패하지 않고 **벽지 + 메뉴바만** 담긴 그림이 rc 0 으로
/// 나온다(거짓 초록). 갈래별 실측과 그때 쓸 하네스는 `client/CLAUDE.md` 의 macOS 절에 있다.
/// ⚠ 그리고 이 덤프는 **정의상 OS 크롬(맥 신호등)을 담지 못한다** — 그것을 봐야 하면
/// `scripts/capture_window_mac.sh`(권한 있는 셸에서) 뿐이다.
fn take_frame_dump(
    argv: impl IntoIterator<Item = String>,
) -> (Option<String>, Option<String>, Vec<String>) {
    let mut dump = None;
    let mut keys = None;
    let mut rest = Vec::new();
    let mut it = argv.into_iter();
    while let Some(arg) = it.next() {
        if arg == "--frame-dump" {
            dump = it.next();
        } else if let Some(value) = arg.strip_prefix("--frame-dump=") {
            dump = Some(value.to_owned());
        } else if arg == "--frame-keys" {
            keys = it.next();
        } else if let Some(value) = arg.strip_prefix("--frame-keys=") {
            keys = Some(value.to_owned());
        } else {
            rest.push(arg);
        }
    }
    (dump, keys, rest)
}

/// 덤프까지 기다리는 시간 — 서버 첫 프레임(layout·screen·status)이 붙고도 남는 값.
const FRAME_DUMP_DELAY: Duration = Duration::from_secs(4);

/// `--frame-keys` 하나를 읽는다 — 쉼표로 가른 토큰이고, 낱글자는 그 글자,
/// `esc`·`enter`·`tab`·`up`·`down`·`left`·`right`·`space` 는 그 키,
/// `ctrl-<글자>` 는 조합이다. 모르는 토큰은 버린다(하네스라 관대하게).
///
/// 덤프가 첫 화면만 찍을 수 있으면 팔레트·설정 같은 **키 뒤의 그림**은 영영 못
/// 찍는다 — 맥에서는 창에 키를 넣을 길이 없기 때문이다(Background 세션 —
/// `take_frame_dump` 문서). 그래서 키를 앱 안에서 넣는다(오라클과 같은 경로).
/// `wait` 는 키가 아니라 **한 배치의 끝**이다: 거기서 서버 왕복을 기다렸다 이어 넣는다.
/// 없으면 배치 하나다. 이것이 필요한 이유는 순서가 실제로 물리기 때문이다 — 팔레트로
/// 오버레이를 켠 **다음** 그 오버레이가 가져가는 키를 누르려면, 그 사이에 서버의 첫
/// 프레임이 와 있어야 한다(안 그러면 키가 그냥 셸로 간다 — 제품이 아니라 하네스의
/// 순서 때문에 "안 먹는다"로 보인다. 2026-08-02 달력 확인에서 실제로 그렇게 읽었다).
fn parse_frame_keys(spec: &str) -> Vec<Vec<(base::Key, base::Mods)>> {
    // 토큰 표는 core 의 것이다(계층 규칙 — 키 정의는 한 곳). 여기는 쉼표만 가른다.
    let mut batches = vec![Vec::new()];
    for token in spec.split(',') {
        if token == "wait" {
            batches.push(Vec::new());
        } else if let Some(key) = base::keys::parse_token(token) {
            batches.last_mut().expect("배치가 하나는 있다").push(key);
        }
    }
    batches
}

/// 잡은 프레임을 PNG 로 남긴다. 실패는 stderr 로 — 하네스가 rc 로 판정한다.
fn save_frame(mut frame: warpui_core::platform::CapturedFrame, path: &str) {
    frame.ensure_rgba();
    let ok = image::save_buffer(
        path,
        &frame.data,
        frame.width,
        frame.height,
        image::ColorType::Rgba8,
    );
    match ok {
        Ok(()) => {
            println!("frame-dump: {path} ({}x{})", frame.width, frame.height);
            secure_input::release_all();
            std::process::exit(0);
        }
        Err(e) => {
            eprintln!("frame-dump 실패: {e}");
            secure_input::release_all();
            std::process::exit(1);
        }
    }
}

fn finish_restart_cold(
    result: Option<Result<(), String>>,
    quit: impl FnOnce(),
    report: impl FnOnce(&str),
) {
    match result {
        Some(Ok(())) => quit(),
        Some(Err(error)) => report(&error),
        None => {}
    }
}

fn parse_args(argv: impl IntoIterator<Item = String>, measuring: bool) -> Args {
    let mut socket = None;
    let mut demo = false;
    let mut attach = false;
    let mut quick = false;
    let mut it = argv.into_iter();
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "demo" => demo = true,
            // 정본 `pytmux attach` — 인자 없음과 같은 뜻이다(정본 서브파서에도 인자가 없다 ·
            // pytmux-586 G1). 서브커맨드는 `pytmux` 의 것이고 GUI 는 붙는 낱말만 받는다.
            "attach" => attach = true,
            // 퀵 터미널 상주(pytmux-790) — GUI 만의 낱말이다(갈림 대장 `Axis::Cli` 줄).
            "--quick" => quick = true,
            "-h" | "--help" => return Args::Usage,
            "--socket" => match it.next() {
                Some(value) => socket = Some(value),
                None => return Args::Bad("--socket 뒤에 경로가 없습니다".into()),
            },
            other => match other.strip_prefix("--socket=") {
                Some(value) => socket = Some(value.to_owned()),
                None => return Args::Bad(format!("모르는 인자: {other}")),
            },
        }
    }
    if measuring && (demo || quick) {
        return Args::Bad("--frame-timing 은 demo 또는 --quick 과 함께 쓸 수 없습니다".into());
    }
    if demo {
        if quick {
            return Args::Bad("demo 는 서버에 붙지 않습니다 — --quick 과 함께 쓸 수 없습니다".into());
        }
        if attach || socket.is_some() {
            return Args::Bad("demo 는 서버에 붙지 않습니다 — attach·--socket 과 함께 쓸 수 없습니다".into());
        }
        return Args::Demo;
    }
    if quick {
        return Args::Quick(socket);
    }
    Args::Attach(socket)
}

/// 내장 서버 런타임 덩어리(pytmux-739 · `build.rs` 의 `embed_runtime`). 비어 있으면 없는 것이다.
static RUNTIME: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/runtime.bin"));

fn main() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    if args.next().as_deref() == Some(std::ffi::OsStr::new(proto::boot::RESTART_COLD_HELPER_ARG)) {
        proto::bundle::register(RUNTIME);
        let socket = args
            .next()
            .and_then(|arg| arg.into_string().ok())
            .unwrap_or_default();
        init_locale(Some(&socket));
        return proto::boot::run_restart_cold_helper(&socket, args).map_err(|error| {
            println!("{error}");
            anyhow::anyhow!("{error}")
        });
    }

    let cold_first = std::env::var_os("PYTMUX_COLD_REATTACH_ONLY").is_some();
    if cold_first {
        COLD_READY.set(std::env::var_os(proto::boot::COLD_READY_ENV).map(Into::into));
    }
    // SAFETY: startup is still single-threaded. Later connections use the normal startup path.
    unsafe {
        std::env::remove_var("PYTMUX_COLD_REATTACH_ONLY");
        std::env::remove_var(proto::boot::COLD_READY_ENV);
    }

    // ★ 터미널에서 띄웠으면 부모 콘솔에 붙어, 아래의 사용법·오류·기동
    //   실패 사유가 종전처럼 보이게 한다. 러스트 std 가 표준 핸들을 첫 출력 때 캐시하므로
    //   한 줄이라도 먼저 내면 늦는다(`console` 모듈 문서).
    let has_console = console::attach_parent();
    // 이진에 실린 서버 런타임(pytmux-739) — 개발 빌드는 빈 조각이라 아무 일도 없다.
    proto::bundle::register(RUNTIME);
    // 기동 시각을 여기서 못박는다 — 처음 읽는 자리(버전 판)에서 초기화되면 업타임이
    // "판을 처음 연 시각"부터 세어 늘 0 근처가 된다(`base::build::started`).
    base::build::mark_start();
    // 로거가 없으면 `log::info!` 는 **어디로도 안 간다** — 진단을 남긴 줄 알고
    // 아무것도 안 남긴 상태가 된다. 기본은 조용하고(`RUST_LOG` 미설정 시 warn
    // 이상), 필요할 때 `RUST_LOG=info` 로 켠다.
    env_logger::init();
    // Finder·Dock 으로 띄우면 launchd 가 cwd 를 `/` 로 준다 — 그대로 서버를 띄우면 첫 셸과
    // 새 탭이 전부 `/` 에서 시작한다(pytmux-916 · 맥 실기 pytmux-907). 터미널 앱 관례대로 홈으로
    // 옮긴다. 셸에서 띄운 경우(cwd 가 `/` 가 아니다)는 그 자리 그대로다.
    #[cfg(unix)]
    if let Some(home) = launch_cwd(
        std::env::current_dir().ok().as_deref(),
        std::env::var_os("HOME").as_deref(),
    ) {
        let _ = std::env::set_current_dir(home);
    }
    // `--ime-probe` 는 하네스 손잡이다(정본에 짝이 없다 · 갈림 대장의 GuiOnly 줄 — `DIVERGE` 표식은
    //   CanonDiffers 줄만 가리킨다) — 창을 안 띄우고
    //   **메인 스레드에서** 입력 소스를 한 번 읽어 `<소스 ID>\t<한|EN>` 한 줄을 찍고 끝난다
    //   (못 읽으면 `-\t-`). 정본 `oskbd.current_source_id()` 와 같은 말이라 둘을 맞대 배지
    //   판정이 같은지를 사람 손 없이 잰다(pytmux-590). 서버에 붙지 않는다.
    if std::env::args().skip(1).any(|a| a == "--ime-probe") {
        let id = ime::source_id();
        let word = base::ime_source::badge_word(id.as_deref()).unwrap_or("-");
        console::say(&format!("{}\t{word}\n", id.as_deref().unwrap_or("-")), false);
        return Ok(());
    }
    // 시동 실패를 사용자에게 남긴다. 콘솔이 있으면 글로, 없으면(탐색기로 띄웠다)
    // 대화상자로 — **어느 쪽이든 사라지지는 않게**(`console::show_fatal` 문서).
    let die = |message: String, code: i32| -> ! { fatal(has_console, &message, code) };
    // 크래시 자가 재기동(pytmux-639 G10 · 정본 `run_client`) — 붙기 **전에** 건다(붙다가 죽어도
    // 같은 규칙이다). 규칙은 `base::crash`, 잇는 것은 `crash_hook`.
    let (frame_dump, frame_keys, mut argv) = take_frame_dump(std::env::args().skip(1));
    let mut timing_path = None;
    argv.retain(|arg| match arg.strip_prefix("--frame-timing=") {
        Some(path) => { timing_path = Some(std::path::PathBuf::from(path)); false }
        None => true,
    });
    // 측정 프로세스는 하네스가 소유하므로 실패하면 새 PID로 재기동하지 않는다.
    if timing_path.is_none() {
        crash_hook::install(has_console);
    }
    // `--crash-probe` 는 하네스 손잡이다(정본에 짝이 없다 · 갈림 대장의 GuiOnly 줄) — 메인 스레드에서
    //   곧장 패닉해 크래시 자가 재기동 사슬을 서버 없이 잰다(`tests/crash_relaunch_tests.rs`).
    //   재기동이 같은 인자를 넘기므로 사슬 끝(한도 초과)까지 그대로 간다.
    let crash_probe = argv.iter().any(|a| a == "--crash-probe");
    let argv: Vec<String> = argv.into_iter().filter(|a| a != "--crash-probe").collect();
    let plan = plan_for(parse_args(argv, timing_path.is_some()));
    match &plan {
        Plan::AttachTo(spec) | Plan::Quick(Some(spec)) => {
            crash_hook::set_endpoint(&proto::endpoint::parse(spec))
        }
        _ => {
            if let Some(endpoint) = proto::endpoint::resolve()
                .or_else(|| proto::endpoint::candidates().into_iter().next())
            {
                crash_hook::set_endpoint(&endpoint);
            }
        }
    }
    if crash_probe {
        panic!("--crash-probe: 크래시 자가 재기동 확인용 패닉");
    }
    // **지정된 엔드포인트는 폴백하지 않는다** — 지목받은 곳에 못 붙었는데 데모가 뜨면
    // 사용자는 "붙었다"고 읽는다.
    let link = match plan {
        Plan::Usage => {
            console::say(USAGE, false);
            return Ok(());
        }
        Plan::Bad(reason) => die(format!("pytmux-gui: {reason}\n\n{USAGE}"), 2),
        Plan::Demo => None,
        // 퀵 터미널 상주는 창·접속의 차례가 달라 따로 간다(창은 첫 핫키에서 선다).
        Plan::Quick(spec) => return quick_window::run(spec, has_console, cold_first),
        // 지목받은 곳에 서버가 없으면 **그 자리에** 띄우고 붙는다(정본 `main` 의 `need_spawn`
        // · pytmux-586 G2). 다른 서버·데모로는 여전히 안 간다.
        // ★ 여기서는 **연결만** 한다 — hello 는 창이 서고 첫 레이아웃이 격자를 잰 뒤 그 크기로
        //   나간다(pytmux-639 G6 · 종전에는 80×24 를 싣고 첫 Resize 가 바로잡았다).
        Plan::AttachTo(spec) if cold_first => Some(proto::ServerLink::connect_to(&spec)?),
        Plan::AttachTo(spec) => match proto::boot::connect_or_start_at(&spec) {
            Ok(link) => Some(link),
            Err(e) => die(format!("pytmux-gui: {spec} 에 붙지 못했습니다: {e}"), 1),
        },
        // 정본 `attach` 와 같은 모델이다: 없으면 **띄우고** 붙는다. 실패는 실패로
        // 끝난다 — 데모로 떨어지면 사용자는 자기 세션이 사라졌다고 읽는다.
        Plan::FindOrStart => match proto::boot::connect_or_start() {
            Ok(link) => Some(link),
            Err(e) => die(format!("pytmux-gui: {e}"), 1),
        },
    };

    // 붙은 뒤의 크래시는 **붙은 곳**의 기록 파일로(정본 `state_base(sock_path)`).
    if let Some(l) = link.as_ref() {
        crash_hook::set_endpoint(&proto::endpoint::parse(l.socket()));
    }
    // 로케일은 첫 렌더 전에(`init_locale` 문서).
    init_locale(link.as_ref().map(|l| l.socket()));
    // 머리줄 높이는 글자 배율을 탄다(§10-21ⓐ) — 창에게 알릴 띠 높이도 그렇다.
    // 세션 뷰는 배율이 바뀔 때마다 다시 말한다(`SessionView::pump`); 여기는 첫 값이다.
    let font_scale = base::Config::load().font_scale;

    // ⛔ `AppCallbacks::default()` 를 넣지 않는다 — 그러면 OS 가 닫는 길(Alt+F4)이
    //    끝까지 안 가고 프로세스가 남는다(`app_callbacks` 문서 · `pytmux/pytmux-163`).
    #[cfg_attr(not(target_os = "macos"), allow(unused_mut))]
    let mut app_builder = platform::AppBuilder::new(app_callbacks(), Box::new(NoAssets), None);
    // 맥 메인 메뉴 — 앱 메뉴 «종료»(Cmd+Q)가 우리 끝내는 곳으로 간다(pytmux-906). 메뉴가 없으면
    // Cmd+Q 는 키 대응을 받을 항목이 없어 아무 일도 안 한다(`app_menu` 문서).
    #[cfg(target_os = "macos")]
    {
        use warpui::platform::mac::AppExt;
        app_builder.set_menu_bar_builder(|_| app_menu::menu_bar(|_| {
            if !proto::boot::restart_cold_pending() {
                quit_now();
            }
        }));
        // Dock 아이콘 메뉴 «새 창»(pytmux-917) — 창이 떠 있어도 Dock 으로 새 창을 연다.
        app_builder.set_dock_menu_builder(|_| app_menu::dock_menu(multi_window::open_new));
    }

    // 새 창이 붙을 곳(pytmux-794 S2) — 재접속과 같은 이름(`origin`)이다. 데모면 없다.
    multi_window::set_origin(link.as_ref().map(|l| l.origin().to_owned()));

    let _ = app_builder.run(move |ctx| {
        // `theme auto` 의 첫 값 — 뷰를 만들기 전에 OS 외관을 읽는다(pytmux-786 2조각).
        session_view::set_os_dark(ctx.system_theme() == warpui::platform::SystemTheme::Dark);
        // core 의 키 바인딩 표를 GUI 키맵에 등록한다(뷰를 만들기 전에).
        root_view::init(ctx);
        match link {
            Some(link) => {
                let frame_dump = frame_dump.clone();
                // 이 창만의 깨움(pytmux-794 S3) — 새 창도 같은 함수로 제 것을 받는다(`multi_window::open_new`).
                let wake_rx = wake_for(&link);
                let timing_path = timing_path.clone();
                let mut options = window_options();
                if timing_path.is_some() {
                    options.window_style = warpui::platform::WindowStyle::PositionedNoFocus;
                }
                let (window_id, _) = ctx.add_window(options, move |ctx| {
                    start_pump(ctx, wake_rx.clone());
                    // 라이브 확인 하네스(`take_frame_dump` 문서) — 첫 프레임들이 붙은
                    // 뒤 드로어블을 뜨고 끝낸다.
                    if frame_dump.is_some() || timing_path.is_some() {
                        let path = frame_dump.clone();
                        let timing_path = timing_path.clone();
                        let measuring = timing_path.is_some();
                        let spawner = ctx.spawner();
                        let keys = frame_keys.clone().map(|s| parse_frame_keys(&s));
                        ctx.spawn(
                            async move {
                                warpui::r#async::Timer::after(FRAME_DUMP_DELAY).await;
                                // 키를 먼저 넣는다(`parse_frame_keys` 문서) — 오라클과
                                // 같은 경로(handle_key)라, 찍히는 그림이 곧 사용자가
                                // 그 키로 볼 그림이다.
                                if let Some(batches) = keys {
                                    let count = batches.len();
                                    for (i, batch) in batches.into_iter().enumerate() {
                                        let (signal, receipt) = (measuring && i + 1 == count)
                                            .then(|| async_channel::bounded::<()>(1)).unzip();
                                        let _ = spawner
                                            .spawn(move |view: &mut session_view::SessionView, ctx| {
                                                let window = measuring.then(|| ctx.windows().platform_window(ctx.window_id())).flatten();
                                                let timing = window.as_ref().and_then(|w| w.as_ctx().frame_timings());
                                                if i == 0 && let Some(timing) = timing {
                                                    timing.clear();
                                                }
                                                for (key, mods) in batch {
                                                    if let Some(timing) = timing {
                                                        timing.key_received(warpui::frame_timing::Instant::now());
                                                    }
                                                    view.handle_key(key, mods);
                                                    view.pump(ctx);
                                                }
                                                if let Some(signal) = signal {
                                                    ctx.on_next_frame_drawn(move || { let _ = signal.try_send(()); });
                                                }
                                                ctx.notify();
                                            })
                                            .await;
                                        // 키가 만든 상태(서버 왕복 포함)가 그려질 틈을
                                        // 준다 — `wait` 로 가른 배치 사이에도 같은 틈이다.
                                        if let Some(receipt) = receipt {
                                            // 마지막 키 뒤에는 실제 그리기 완료를 기다린 뒤 통계를 읽는다.
                                            let result = futures_lite::future::or(
                                                async { receipt.recv().await.map_err(|_| "완료 채널이 닫혔습니다") },
                                                async {
                                                    warpui::r#async::Timer::after(Duration::from_secs(10)).await;
                                                    Err("마지막 프레임이 10초 안에 그려지지 않았습니다")
                                                },
                                            ).await;
                                            if let Err(e) = result {
                                                eprintln!("frame timing: {e}");
                                                secure_input::release_all();
                                                std::process::exit(1);
                                            }
                                        } else {
                                            let delay = if measuring { Duration::from_millis(100) } else { Duration::from_secs(2) };
                                            warpui::r#async::Timer::after(delay).await;
                                        }
                                    }
                                }
                                let _ = spawner
                                    .spawn(move |_: &mut session_view::SessionView, ctx| {
                                        let id = ctx.window_id();
                                        let window = ctx.windows().platform_window(id);
                                        if let Some(dest) = timing_path {
                                            let timing = window.as_ref().and_then(|w| w.as_ctx().frame_timings());
                                            if let Err(e) = frame_timing::save(&dest, timing.map(|t| t.as_ref())) {
                                                log::error!("frame timing: {e}");
                                                secure_input::release_all();
                                                std::process::exit(1);
                                            }
                                            if path.is_none() {
                                                secure_input::release_all();
                                                std::process::exit(0);
                                            }
                                        }
                                        if let (Some(window), Some(path)) = (window, path) {
                                            window.as_ctx().request_frame_capture(Box::new(
                                                move |frame| save_frame(frame, &path),
                                            ));
                                        }
                                    })
                                    .await;
                            },
                            |_, _, _| {},
                        );
                    }
                    session_view::SessionView::new(link, ctx).with_issue_focus()
                });
                // 창이 생긴 **뒤에** 말한다 — 이 값이 없으면 상류 기본값 35px 이 남는다.
                tell_window_the_band(ctx, window_id, font_scale);
                // 지난번 자리로(pytmux-690). 첫 프레임 전이라 옮기는 모습이 안 보인다.
                // 등록부에 넣어 순번을 받고 그 순번의 자리로 간다(pytmux-794 S2).
                multi_window::adopt(ctx, window_id);
            }
            None => {
                let frame_dump = frame_dump.clone();
                let (window_id, _) = ctx.add_window(window_options(), move |ctx| {
                    // 데모 창도 같은 하네스를 받는다 — 서버 없이 순수 그리기를 확인하는 판.
                    if let Some(path) = frame_dump.clone() {
                        let spawner = ctx.spawner();
                        ctx.spawn(
                            async move {
                                warpui::r#async::Timer::after(FRAME_DUMP_DELAY).await;
                                let _ = spawner
                                    .spawn(move |_: &mut root_view::RootView, ctx| {
                                        let id = ctx.window_id();
                                        if let Some(window) = ctx.windows().platform_window(id) {
                                            window.as_ctx().request_frame_capture(Box::new(
                                                move |frame| save_frame(frame, &path),
                                            ));
                                        }
                                    })
                                    .await;
                            },
                            |_, _, _| {},
                        );
                    }
                    root_view::RootView::new(ctx)
                });
                tell_window_the_band(ctx, window_id, font_scale);
                multi_window::adopt(ctx, window_id);
            }
        }
    });

    Ok(())
}

// 첫 `#[cfg(test)]` 앞이 제품 코드라고 보는 원문 검사들이 있다. 이 줄을 위로 올리지 않는다.
#[cfg(test)]
mod frame_bench;

#[cfg(test)]
mod tests {
    use super::*;

    /// `wait_for_pump` 를 다른 스레드에서 돌려 몇 초 안에 끝나는지 본다(안 끝나면 None —
    /// 시험이 매달리지 않게).
    fn pump_returns_within(
        wake: async_channel::Receiver<()>,
        pump: Duration,
        limit: Duration,
    ) -> Option<Duration> {
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let t0 = std::time::Instant::now();
            warpui::r#async::block_on(wait_for_pump(&wake, pump));
            let _ = tx.send(t0.elapsed());
        });
        rx.recv_timeout(limit).ok()
    }

    #[test]
    fn a_wake_from_the_reader_thread_pumps_without_waiting_for_the_timer() {
        // 타이머를 한 시간으로 두면, 끝났다는 것은 깨움이 끝냈다는 뜻이다(pytmux-782 S3).
        let (tx, rx) = async_channel::bounded::<()>(1);
        tx.try_send(()).unwrap();
        pump_returns_within(rx, Duration::from_secs(3600), Duration::from_secs(5))
            .expect("깨움을 받고도 타이머(1시간)를 기다렸다");
    }

    #[test]
    fn a_wake_pumps_at_once_with_no_settle_wait() {
        // pytmux-1025: 깨움 뒤에 고정 대기가 없다 — 이미 와 있는 깨움이면 첫 poll 에 끝난다.
        // (반쪽 프레임은 읽기 스레드가 막는다 · proto `tests/link_wake.rs`.)
        let (tx, rx) = async_channel::bounded::<()>(1);
        tx.try_send(()).unwrap();
        warpui::r#async::block_on(async {
            let waiting = std::pin::pin!(wait_for_pump(&rx, Duration::from_secs(3600)));
            assert!(
                futures_lite::future::poll_once(waiting).await.is_some(),
                "깨움을 받고도 한 번 더 기다렸다"
            );
        });
    }

    #[test]
    fn without_a_wake_the_timer_still_pumps() {
        // 시계·RTT ping·IME·전환 붙잡기는 서버 메시지 없이도 pump 를 요구한다.
        let (_tx, rx) = async_channel::bounded::<()>(1);
        assert!(
            pump_returns_within(rx, Duration::from_millis(20), Duration::from_secs(5)).is_some(),
            "깨움이 없으면 타이머가 pump 해야 한다"
        );
        let (tx, rx) = async_channel::bounded::<()>(1);
        drop(tx); // 보내는 쪽이 사라져도 타이머는 남는다
        assert!(
            pump_returns_within(rx, Duration::from_millis(20), Duration::from_secs(5)).is_some(),
            "깨움 채널이 닫히면 타이머까지 멈췄다"
        );
    }

    fn args(list: &[&str]) -> Args {
        parse_args(list.iter().map(|s| (*s).to_owned()), false)
    }

    #[test]
    fn frame_timing_requires_an_attached_session() {
        for mode in ["demo", "--quick"] {
            assert!(matches!(parse_args([mode.into()], true), Args::Bad(_)));
        }
        assert_eq!(parse_args(["attach".into()], true), Args::Attach(None));
        assert_eq!(parse_args(["--socket".into(), "demo".into()], true), Args::Attach(Some("demo".into())));
    }

    #[test]
    fn the_two_binaries_take_the_same_arguments() {
        // 두 이진이 다른 인자를 받으면 사용자가 어느 쪽을 쓰는지 기억해야 한다.
        assert_eq!(args(&[]), Args::Attach(None));
        assert_eq!(args(&["demo"]), Args::Demo);
        let want = Args::Attach(Some("/tmp/p.sock".into()));
        assert_eq!(args(&["--socket", "/tmp/p.sock"]), want);
        assert_eq!(args(&["--socket=/tmp/p.sock"]), want);
        assert_eq!(args(&["--help"]), Args::Usage);
    }

    #[test]
    fn attach_is_the_canonical_word_for_no_arguments() {
        // 정본 `pytmux attach` 는 인자 없음과 같다(pytmux-586 G1).
        assert_eq!(args(&["attach"]), Args::Attach(None));
        assert_eq!(plan_for(args(&["attach"])), Plan::FindOrStart);
        assert_eq!(
            args(&["attach", "--socket", "/tmp/p.sock"]),
            Args::Attach(Some("/tmp/p.sock".into()))
        );
        assert_eq!(
            args(&["--socket=/tmp/p.sock", "attach"]),
            Args::Attach(Some("/tmp/p.sock".into()))
        );
        // demo 는 붙지 않는다 — 붙는 낱말과 함께면 모순이다.
        assert!(matches!(args(&["attach", "demo"]), Args::Bad(_)));
        assert!(matches!(args(&["demo", "--socket", "/x"]), Args::Bad(_)));
        assert!(USAGE.contains("pytmux-gui attach"), "{USAGE}");
    }

    #[test]
    fn no_arguments_means_start_the_server_not_show_a_demo() {
        // ★ §10-20ⓓ 가 여기였다. 인자 없이 띄웠을 때 데모로 가면 사용자는 자기 세션이
        //   사라졌다고 읽는다. 데모는 **명시 인자일 때만** 온다.
        assert_eq!(plan_for(args(&[])), Plan::FindOrStart);
        assert_eq!(plan_for(args(&["demo"])), Plan::Demo);
        // 지목받은 곳은 폴백하지 않는다 — 데모도, 새 서버도 아니다.
        assert_eq!(
            plan_for(args(&["--socket=/tmp/p.sock"])),
            Plan::AttachTo("/tmp/p.sock".into())
        );
        assert_eq!(plan_for(args(&["--help"])), Plan::Usage);
        assert!(matches!(plan_for(args(&["--nope"])), Plan::Bad(_)));
    }

    #[test]
    fn the_window_draws_its_own_chrome_now() {
        // ★ `pytmux/pytmux-1` 이 §10-20ⓐ 를 뒤집었다(사용자 판단). OS 띠가 남아 있으면
        //   제보가 요구한 그림 자체가 성립하지 않는다 — 머리줄이 타이틀바가 됐는데 그
        //   위에 진짜 타이틀바가 하나 더 있는 꼴이다.
        let options = window_options();
        assert_eq!(options.title_bar, warpui::TitleBar::Hidden);
        // ⛔ **`Hidden` 하나로는 부족하다.** §10-20ⓐ 이전에도 이 값은 `Hidden` 이었고
        //    그때는 창 버튼이 **아예 없었다**. 지금은 우리가 그린다(맥은 OS 신호등이
        //    그 자리를 지킨다 — `titlebar` 모듈 머리말의 표).
        if cfg!(target_os = "macos") {
            assert!(titlebar::BUTTONS.is_empty());
        } else {
            assert_eq!(titlebar::BUTTONS.len(), 3, "창 버튼 셋을 우리가 그려야 한다");
        }
        // 제목은 계속 준다 — 창에는 안 뜨지만 작업 표시줄·`Alt+Tab` 이 그 이름을 쓴다
        // (안 주면 winit 기본값 `winit window` 가 거기 뜬다 — §10-20ⓐ 실측).
        assert_eq!(options.title.as_deref(), Some("pytmux"));
    }

    #[test]
    fn quick_is_its_own_plan_and_keeps_the_endpoint_rule() {
        // pytmux-790 S1 — `--quick` 은 붙는 곳 규칙(지목 = 그곳만 · 없음 = 찾거나 띄움)을 그대로
        // 이고 창의 차례만 다르다. demo 와는 모순이다(붙지 않는 판).
        assert_eq!(plan_for(args(&["--quick"])), Plan::Quick(None));
        assert_eq!(
            plan_for(args(&["--quick", "--socket", "/tmp/p.sock"])),
            Plan::Quick(Some("/tmp/p.sock".into()))
        );
        assert_eq!(plan_for(args(&["--socket=/tmp/p.sock", "--quick"])), Plan::Quick(Some("/tmp/p.sock".into())));
        assert!(matches!(args(&["--quick", "demo"]), Args::Bad(_)));
        // 대조군: `--quick` 이 없으면 종전 그대로다.
        assert_eq!(plan_for(args(&[])), Plan::FindOrStart);
        assert!(USAGE.contains("pytmux-gui --quick"), "{USAGE}");
    }

    #[test]
    fn an_unknown_argument_is_refused_instead_of_being_ignored() {
        // 조용히 무시하면 `--socket` 오타가 **다른 서버에 붙는** 것으로 나타난다.
        assert!(matches!(args(&["--sockett=/x"]), Args::Bad(_)));
        assert!(matches!(args(&["--socket"]), Args::Bad(_)));
    }

    #[test]
    fn frame_keys_tokens_map_to_the_documented_keys() {
        use base::{Key, Mods};
        let keys = parse_frame_keys("esc,:,s,ctrl-b,%,enter,tab,up,space,insert,잘못된토큰");
        assert_eq!(
            keys,
            vec![vec![
                (Key::Escape, Mods::NONE),
                (Key::Char(':'), Mods::NONE),
                (Key::Char('s'), Mods::NONE),
                (Key::Char('b'), Mods::CTRL),
                (Key::Char('%'), Mods::NONE),
                (Key::Enter, Mods::NONE),
                (Key::Tab, Mods::NONE),
                (Key::Up, Mods::NONE),
                (Key::Char(' '), Mods::NONE),
                (Key::Insert, Mods::NONE),
            ]],
            "모르는 토큰은 버리고 나머지는 문서의 표 그대로다"
        );
        // `wait` 는 키가 아니라 **배치의 끝**이다 — 그 자리에서 서버 왕복을 기다린다.
        assert_eq!(
            parse_frame_keys("esc,wait,left"),
            vec![
                vec![(Key::Escape, Mods::NONE)],
                vec![(Key::Left, Mods::NONE)],
            ],
            "wait 가 배치를 가르지 않으면 순서를 못 만든다"
        );
    }

    #[test]
    fn the_os_close_request_is_answered_by_us_not_by_the_default() {
        // ★ `pytmux/pytmux-163` 이 여기였다. 이 배선이 없으면 상류 기본값이 답하고,
        //   그 길은 창을 실제로 놓지 않아 **프로세스가 남는다**(`app_callbacks` 문서).
        //   콜백은 부르면 프로세스가 끝나므로(`quit_now`) 여기서는 **달려 있는지**까지
        //   잰다 — 그 배선을 지우는 변이를 이 단언이 잡는다.
        assert!(
            app_callbacks().on_should_close_window.is_some(),
            "Alt+F4 를 상류 기본값에 맡기면 창만 사라지고 프로세스가 남는다"
        );
        // 나머지 자리는 비워 둔다 — 필요 없는 훅을 채우면 상류의 미검증 경로가 는다.
        let callbacks = app_callbacks();
        assert!(callbacks.on_os_appearance_changed.is_some(), "OS 외관 따라가기 배선");
        assert!(callbacks.on_should_terminate_app.is_none());
        // ★ pytmux-794 S2 — 창이 여럿이면 «이 창만 닫기» 가 생긴다. 이 콜백이 없으면 상류가
        //   `handle_window_closed` 를 안 불러 닫힌 창이 놓이지 않는다(창 누수 · 유령 접속).
        assert!(
            callbacks.on_window_will_close.is_some(),
            "창을 놓는 콜백이 없으면 닫힌 창과 그 접속이 남는다"
        );
        assert!(callbacks.on_new_window_requested.is_some(), "맥 Dock «새 윈도우» 배선");
    }

    #[test]
    fn the_mac_main_menu_quits_through_quit_now() {
        // ★ pytmux-906 — 맥 Cmd+Q 는 메인 메뉴 «종료» 의 키 대응이다. 메뉴를 거는 줄이 없으면
        //   Cmd+Q 가 아무 데도 안 간다(제보 그대로). 그 줄은 맥에서만 컴파일되므로 여기서는
        //   **소스에 있는지**를 잰다 — 배선 제거 · 다른 몸(표준 terminate:) 변이가 빨강이다.
        let source = include_str!("main.rs").replace("\r\n", "\n");
        let production = source.split("#[cfg(test)]").next().expect("본문은 늘 한 토막 있다");
        assert!(
            production.contains(
                "#[cfg(target_os = \"macos\")]\n    {\n        use warpui::platform::mac::AppExt;\n        app_builder.set_menu_bar_builder(|_| app_menu::menu_bar(|_| {"
            ),
            "맥 메인 메뉴 배선이 빠졌다 — Cmd+Q 가 다시 죽는다"
        );
        assert_eq!(production.matches("set_menu_bar_builder(").count(), 1);
        // pytmux-917 — Dock 메뉴 «새 창» 배선(창이 떠 있을 때 Dock 으로 새 창을 여는 유일한 길).
        assert!(
            production.contains(
                "app_builder.set_dock_menu_builder(|_| app_menu::dock_menu(multi_window::open_new));"
            ),
            "맥 Dock 메뉴 «새 창» 배선이 빠졌다"
        );
    }

    /// ★ pytmux-916 — Finder·Dock 기동(cwd `/`)이면 홈으로, 그 밖은 그대로.
    #[test]
    fn a_launch_from_the_filesystem_root_moves_to_home() {
        use std::path::Path;
        let home = std::env::temp_dir();
        let home_os = home.as_os_str();
        // 맥 Finder·Dock 의 길 — launchd 가 준 `/` 는 홈으로.
        let root = Path::new("/");
        assert_eq!(launch_cwd(Some(root), Some(home_os)), Some(home.clone()));
        // 셸에서 띄웠다 — 그 자리 그대로.
        assert_eq!(launch_cwd(Some(&home), Some(home_os)), None);
        assert_eq!(launch_cwd(Some(Path::new("/tmp")), Some(home_os)), None);
        // 홈이 없거나 · 없는 디렉터리거나 · 상대 경로거나 · 뿌리면 안 옮긴다.
        assert_eq!(launch_cwd(Some(root), None), None);
        let missing = home.join("pytmux-916-no-such-dir");
        assert_eq!(launch_cwd(Some(root), Some(missing.as_os_str())), None);
        assert_eq!(launch_cwd(Some(root), Some(std::ffi::OsStr::new("rel/home"))), None);
        assert_eq!(launch_cwd(None, Some(home_os)), None);
        // 배선 — 유닉스 기동 첫머리에서 실제로 옮긴다(호출 제거 변이를 잡는다).
        let source = include_str!("main.rs").replace("\r\n", "\n");
        let production = source.split("#[cfg(test)]").next().expect("본문은 늘 한 토막 있다");
        assert!(
            production.contains("    #[cfg(unix)]\n    if let Some(home) = launch_cwd(")
                && production.contains("let _ = std::env::set_current_dir(home);"),
            "기동 cwd 를 홈으로 옮기는 줄이 빠졌다"
        );
    }

    /// ★ pytmux-915 — 첫 창에 준 제목(`window_options().title`)이 맥 NSWindow 에 실제로 걸린다.
    /// 상류 맥 백엔드는 그 값을 안 읽어 창이 이름 없이 떴다(맥 실기 pytmux-907 · AXTitle 빈 글).
    /// 그 줄은 맥에서만 컴파일되므로 **상류 소스의 글**을 잰다(재임포트 오라클 · PROVENANCE §1).
    #[test]
    fn the_mac_backend_applies_the_window_title() {
        assert_eq!(window_options().title.as_deref(), Some("pytmux"));
        let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../warpui/src/platform/mac/window.rs");
        let src = std::fs::read_to_string(path).expect("mac/window.rs 를 못 읽었다").replace("\r\n", "\n");
        let open = src
            .split("    pub fn open(\n")
            .nth(1)
            .and_then(|rest| rest.split("\n    pub fn open_url(").next())
            .expect("Window::open 몸을 못 찾았다");
        assert!(
            open.contains("if let Some(title) = options.title.as_deref() {")
                && open.contains("set_window_title(native_window_ref, &NSString::from_str(title))"),
            "맥 Window::open 이 options.title 을 안 건다 — PROVENANCE §1 pytmux-915 를 다시 적용할 것"
        );
    }

    #[test]
    fn the_close_path_consults_the_window_count() {
        // pytmux-794 S2 — OS 닫기 요청은 퀵 판정 다음에 **다중 창 판정**을 묻는다(창 수를 보는
        // 것은 `multi_window::decide` — 그 원문 오라클은 그 모듈 시험에 있다). 종전처럼 곧장
        // `quit_now` 로 가면 창이 둘일 때 하나를 닫아도 둘 다 사라진다.
        let source = include_str!("main.rs").replace("\r\n", "\n");
        let production = source.split("#[cfg(test)]").next().expect("본문은 늘 한 토막 있다");
        for needle in [
            "base::quick_terminal::CloseVerdict::Quit => {\n                    multi_window::close_requested(window_id, ctx)\n                }",
            "on_window_will_close: Some(Box::new(multi_window::window_closed)),",
            "on_new_window_requested: Some(Box::new(multi_window::open_new)),",
            // 깨움은 더는 여기 안 싣는다 — 창마다 제 링크에 건다(S3 · `wake_for`).
            "multi_window::set_origin(link.as_ref().map(|l| l.origin().to_owned()));",
        ] {
            assert!(production.contains(needle), "main.rs 배선이 빠졌다: `{needle}`");
        }
        assert!(
            !production.contains("CloseVerdict::Quit => quit_now()"),
            "닫기 요청이 창 수를 안 보고 곧장 앱을 끝낸다"
        );
        // 두 창 갈래(링크 · 데모)가 모두 등록부를 지난다 — 순번 없이 자리 기억으로 곧장 가면
        // 두 번째 창이 첫 창의 자리 파일을 덮는다.
        assert_eq!(production.matches("multi_window::adopt(ctx, window_id);").count(), 2);
        // 등록은 OS 창보다 먼저 온다 — 이 줄이 빠지면 자리를 조용히 안 적는다(pytmux-690).
        assert!(production.contains("on_window_resized: Some(Box::new(window_place::adopt_pending))"));
        assert!(!production.contains("window_place::adopt("), "창 등록을 건너뛰는 길이 돌아왔다");
    }

    #[test]
    fn the_app_is_built_with_our_callbacks() {
        // ⛔ 위 오라클은 **함수**만 본다 — `AppBuilder` 에 그것을 넘기는 줄이 지워지면
        //    아무 테스트도 안 깨진다(그 자리가 정확히 회귀 지점이었다). GUI 에는 앱을
        //    띄우지 않고 그 줄을 잴 하네스가 없으니 원문으로 잰다.
        //    ⚠ 시험 자리는 잘라내고 본다 — 안 그러면 이 단언들이 **자기 문자열**을
        //    찾아내 제품이 어떻든 통과한다(자기 참조 = 거짓 초록).
        let source = include_str!("main.rs");
        let production = source
            .split("#[cfg(test)]")
            .next()
            .expect("본문은 늘 한 토막 있다");
        assert!(
            production.contains("AppBuilder::new(app_callbacks()"),
            "AppBuilder 에 우리 콜백을 안 넘기면 Alt+F4 가 다시 기본값으로 간다"
        );
        assert!(
            !production.contains("AppBuilder::new(platform::AppCallbacks::default()"),
            "기본 콜백 한 벌을 그대로 넘기는 줄이 돌아왔다"
        );
    }

    #[test]
    fn cold_result_returns_to_requester_or_surviving_window() {
        let requester = warpui::WindowId::from_usize(1);
        let other = warpui::WindowId::from_usize(2);
        assert!(cold_result_window(Some(requester), requester, [other, requester].into_iter()));
        assert!(!cold_result_window(Some(requester), other, [other, requester].into_iter()));
        assert!(cold_result_window(Some(requester), other, [other].into_iter()));
    }

    #[test]
    fn cold_reattach_only_is_consumed_before_window_startup() {
        let gui = include_str!("main.rs").split("#[cfg(test)]").next().unwrap();
        let boot = include_str!("../../proto/src/boot.rs")
            .split("pub fn connect_or_start_at").nth(1).unwrap();
        assert!(gui.find("std::env::remove_var(\"PYTMUX_COLD_REATTACH_ONLY\")").unwrap()
            < gui.find("AppBuilder::new(app_callbacks()").unwrap());
        assert!(gui.contains("Plan::AttachTo(spec) if cold_first => Some(proto::ServerLink::connect_to(&spec)?)"));
        assert!(!boot.contains("PYTMUX_COLD_REATTACH_ONLY"));
    }

    #[test]
    fn cold_restart_waits_for_successor_before_quitting() {
        use std::cell::Cell;

        let quit = Cell::new(false);
        finish_restart_cold(None, || quit.set(true), |_| panic!("unexpected error"));
        assert!(!quit.get());

        let error = Cell::new(String::new());
        finish_restart_cold(
            Some(Err("successor failed".into())),
            || quit.set(true),
            |message| error.set(message.to_owned()),
        );
        assert!(!quit.get());
        assert_eq!(error.into_inner(), "successor failed");

        finish_restart_cold(Some(Ok(())), || quit.set(true), |_| panic!("unexpected error"));
        assert!(quit.get());
    }

    #[test]
    fn frame_dump_is_peeled_off_before_normal_parsing() {
        // 하네스 플래그가 평소 인자와 섞여도 `parse_args` 는 그것을 모른 채 지나간다 —
        // 두 이진이 같은 인자를 받는다는 규칙(위 테스트)을 안 건드리기 위해서다.
        let take = |list: &[&str]| take_frame_dump(list.iter().map(|s| (*s).to_owned()));
        let (dump, keys, rest) = take(&["--frame-dump=/tmp/a.png", "--frame-keys=esc,:", "--socket=/x"]);
        assert_eq!(dump.as_deref(), Some("/tmp/a.png"));
        assert_eq!(keys.as_deref(), Some("esc,:"));
        assert_eq!(rest, vec!["--socket=/x".to_owned()]);
        let (dump, _, rest) = take(&["--frame-dump", "/tmp/b.png", "demo"]);
        assert_eq!(dump.as_deref(), Some("/tmp/b.png"));
        assert_eq!(rest, vec!["demo".to_owned()]);
        let (dump, keys, rest) = take(&["demo"]);
        assert_eq!(dump, None);
        assert_eq!(keys, None);
        assert_eq!(rest, vec!["demo".to_owned()]);
    }
}
