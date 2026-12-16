//! 창 자리 기억(pytmux-690) — 끌 때 창의 위치·크기·최대화를 적어 두고, 다시 켜면 그
//! 자리에 띄운다. 적어 둔 자리가 지금 모니터 밖이면(모니터를 뗐거나 해상도가 바뀌었다)
//! 가장 가까운 모니터의 작업 영역 안으로 끌어온다.
//!
//! # 갈래
//!
//! - **맞추기**([`fit`])와 **파일 모양**([`to_json`]·[`from_json`])은 순수 함수다 — OS 없이
//!   어느 상자에서나 잰다.
//! - OS 에 묻고 되돌리는 쪽([`adopt`]·[`save_now`])은 Windows 에서만 일한다. 다른 OS 에서는
//!   아무것도 안 한다(종전 거동 = 창 관리자가 자리를 정한다).
//!
//! # 왜 상류의 `window_bounds` 가 아니라 OS 의 창 배치인가
//!
//! 상류는 리사이즈 때 **논리 클라이언트** 원점을, 이동·초기 배치 때 **외곽** 원점을
//! 쓴다 — 그대로 왕복하면 켤 때마다 머리줄 높이만큼 밀린다. 그리고 최대화한 채 끄면
//! 지금 사각형은 화면 전체라 「되돌렸을 때의 크기」를 잃는다. `GetWindowPlacement` 는
//! 그 둘을 한 번에 준다: 최대화와 무관한 **보통 상태 사각형**(물리 픽셀) + 최대화 여부.
//!
//! # 저장 자리
//!
//! `<상태 디렉터리>/gui-window.json` — 상태 디렉터리는 소켓·포트파일과 같은 자리라
//! `PYTMUX_HOME` 격리를 그대로 따른다(격리 실험 GUI 가 사용자의 자리를 덮지 않는다).
//!
//! **창마다 따로 적는다**(pytmux-794 S2 · 다중 창). 열쇠는 창 순번이고 이름은
//! `base::multi_window::place_file` 한 곳이 정한다 — 순번 0(첫 창)은 종전 이름
//! `gui-window.json` 그대로라 창 하나만 쓰던 사용자의 기억이 이어진다. 둘째 창부터
//! `gui-window-<n>.json` 이다.

use std::path::PathBuf;

/// 화면 좌표의 사각형(물리 픽셀). 오른쪽·아래는 **안 들어간다**(Win32 `RECT` 와 같다).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Rect {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

impl Rect {
    pub fn new(left: i32, top: i32, right: i32, bottom: i32) -> Self {
        Self { left, top, right, bottom }
    }

    pub fn width(&self) -> i32 {
        self.right - self.left
    }

    pub fn height(&self) -> i32 {
        self.bottom - self.top
    }

    fn area(&self) -> i64 {
        i64::from(self.width().max(0)) * i64::from(self.height().max(0))
    }

    fn overlap(&self, other: &Rect) -> i64 {
        let w = self.right.min(other.right) - self.left.max(other.left);
        let h = self.bottom.min(other.bottom) - self.top.max(other.top);
        if w <= 0 || h <= 0 {
            0
        } else {
            i64::from(w) * i64::from(h)
        }
    }

    /// 사방을 `by` 만큼 줄인다(너무 작으면 그대로).
    fn inset(&self, by: i32) -> Rect {
        if self.width() <= 2 * by || self.height() <= 2 * by {
            return *self;
        }
        Rect::new(self.left + by, self.top + by, self.right - by, self.bottom - by)
    }

    /// 이 사각형 안의 점 중 `(x, y)` 에 가장 가까운 점까지 거리의 제곱.
    fn distance_sq_to(&self, x: i32, y: i32) -> i64 {
        let cx = x.clamp(self.left, self.right);
        let cy = y.clamp(self.top, self.bottom);
        let dx = i64::from(x - cx);
        let dy = i64::from(y - cy);
        dx * dx + dy * dy
    }
}

/// 적어 두는 것 한 벌.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Placement {
    /// 보통(최대화 아닌) 상태의 창 외곽 사각형 — 화면 좌표 · 물리 픽셀.
    pub rect: Rect,
    pub maximized: bool,
}

/// 이보다 작은 저장값은 버린다(손상 · 최소화 잔여값). 창이 점처럼 떠서 못 찾는 것보다
/// 기본 자리에 뜨는 편이 낫다.
const MIN_WIDTH: i32 = 200;
const MIN_HEIGHT: i32 = 120;

/// 「안에 있다」를 잴 때 봐주는 폭. Windows 10/11 의 창 외곽에는 **안 보이는 리사이즈
/// 테두리**(약 7px)가 있어, 화면 가장자리에 붙인 창의 외곽 사각형은 모니터 밖으로 몇
/// 픽셀 나간다. 그것을 「밖」으로 읽으면 켤 때마다 창이 몇 픽셀씩 안으로 밀린다.
const EDGE_SLACK: i32 = 16;

/// 저장한 사각형을 지금 모니터들에 맞춘다. `works` 는 각 모니터의 **작업 영역**(작업
/// 표시줄을 뺀 자리)이다.
///
/// - 모니터 정보가 없으면 그대로 둔다(모르면 안 건드린다).
/// - 사각형이 작업 영역들 안에 **다 들어가면**(가장자리 [`EDGE_SLACK`] 을 봐준다) 그대로
///   둔다 — 두 모니터에 걸쳐 둔 창도 여기 든다.
/// - 아니면 가장 많이 겹친 모니터를, 하나도 안 겹치면 가장 가까운 모니터를 골라 그
///   작업 영역 안으로 옮긴다. 그 영역보다 크면 먼저 줄인다.
pub fn fit(rect: Rect, works: &[Rect]) -> Rect {
    let works: Vec<Rect> = works.iter().copied().filter(|w| w.area() > 0).collect();
    if works.is_empty() {
        return rect;
    }
    let probe = rect.inset(EDGE_SLACK);
    let covered: i64 = works.iter().map(|w| w.overlap(&probe)).sum();
    if covered >= probe.area() {
        return rect;
    }
    let cx = rect.left + rect.width() / 2;
    let cy = rect.top + rect.height() / 2;
    let target = works
        .iter()
        .max_by(|a, b| {
            a.overlap(&rect)
                .cmp(&b.overlap(&rect))
                // 겹침이 같으면(대개 0) 가까운 쪽이 이긴다 — 거리는 작을수록 좋으니 뒤집는다.
                .then_with(|| b.distance_sq_to(cx, cy).cmp(&a.distance_sq_to(cx, cy)))
        })
        .copied()
        .expect("works 는 비어 있지 않다");
    let w = rect.width().min(target.width());
    let h = rect.height().min(target.height());
    let left = rect.left.clamp(target.left, target.right - w);
    let top = rect.top.clamp(target.top, target.bottom - h);
    Rect::new(left, top, left + w, top + h)
}

pub fn to_json(p: &Placement) -> String {
    serde_json::json!({
        "left": p.rect.left,
        "top": p.rect.top,
        "right": p.rect.right,
        "bottom": p.rect.bottom,
        "maximized": p.maximized,
    })
    .to_string()
}

/// 손상·모르는 모양·너무 작은 값이면 `None` — 그때는 기본 자리에 뜬다.
pub fn from_json(text: &str) -> Option<Placement> {
    let v: serde_json::Value = serde_json::from_str(text).ok()?;
    let int = |k: &str| v.get(k)?.as_i64().and_then(|n| i32::try_from(n).ok());
    let rect = Rect::new(int("left")?, int("top")?, int("right")?, int("bottom")?);
    if rect.width() < MIN_WIDTH || rect.height() < MIN_HEIGHT {
        return None;
    }
    let maximized = v.get("maximized").and_then(|m| m.as_bool()).unwrap_or(false);
    Some(Placement { rect, maximized })
}

/// 순번 `ordinal` 창의 저장 파일 자리(순번 0 = 종전 `gui-window.json`).
pub fn state_file(ordinal: u32) -> PathBuf {
    proto::endpoint::Rules::from_env()
        .state_dir()
        .join(base::multi_window::place_file(ordinal))
}

/// 갓 만든 창을 받아 둔다: 핸들을 그 순번으로 기억하고(끌 때 [`save_now`] 가 쓴다), 그
/// 순번의 저장값이 있으면 그 자리로 옮긴다. 창은 아직 첫 프레임 전이라(상류가 첫 프레임까지
/// «cloak» 해 둔다) 옮기는 모습이 안 보인다.
pub fn adopt(ctx: &warpui::AppContext, window_id: warpui::WindowId, ordinal: u32) {
    native::adopt(ctx, window_id, ordinal);
}

/// OS 창이 생긴 뒤의 첫 크기·이동 알림에서 [`adopt`] 를 마저 한다. winit 은 `add_window` 때 창을
/// 예약만 하므로 그 자리에서는 핸들이 없다 — 종전에는 거기서 포기해 자리를 한 번도 적지 못했다
/// (pytmux-690 실기 2026-12-16).
pub fn adopt_pending(ctx: &mut warpui::AppContext) {
    native::adopt_pending(ctx);
}

/// 지금 열린 **모든** 창의 배치를 적는다. 끝내는 자리([`crate::quit_now`])가 부른다 —
/// 실패해도 끝내기를 막지 않는다.
pub fn save_now() {
    native::save_now();
}

/// 순번 `ordinal` 창 하나만 적는다 — 다른 창이 남은 채 이 창만 닫을 때
/// (`multi_window::close_requested`). 그 뒤 [`forget`] 으로 핸들을 놓는다.
pub fn save_one(ordinal: u32) {
    native::save_one(ordinal);
}

/// 순번 `ordinal` 의 핸들을 놓는다(창이 닫혔다). 파일은 남긴다 — 다음에 그 순번을 받는 창이
/// 그 자리에 뜬다.
pub fn forget(ordinal: u32) {
    native::forget(ordinal);
}

#[cfg(windows)]
mod native {
    use std::sync::Mutex;

    use windows::Win32::Foundation::{HWND, LPARAM, POINT, RECT};
    use windows::Win32::Graphics::Gdi::{
        EnumDisplayMonitors, GetMonitorInfoW, HDC, HMONITOR, MONITOR_DEFAULTTOPRIMARY,
        MONITORINFO, MonitorFromPoint,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        GetWindowPlacement, IsWindow, SW_SHOWMAXIMIZED, SW_SHOWMINIMIZED, SW_SHOWNORMAL,
        SWP_NOACTIVATE, SWP_NOZORDER, SetWindowPlacement, SetWindowPos, WINDOWPLACEMENT,
        WPF_RESTORETOMAXIMIZED,
    };
    use windows::core::BOOL;

    use super::{Placement, Rect, fit, from_json, state_file, to_json};

    /// 끌 때 물을 창들 — `(순번, HWND)`. 창마다 한 칸(pytmux-794 S2).
    static SLOTS: Mutex<Vec<(u32, isize)>> = Mutex::new(Vec::new());

    thread_local! {
        /// 아직 OS 창이 없어 핸들을 못 얻은 창들 — `(순번, 창)`.
        static PENDING: std::cell::RefCell<Vec<(u32, warpui::WindowId)>> =
            const { std::cell::RefCell::new(Vec::new()) };
    }

    pub(super) fn adopt_pending(ctx: &warpui::AppContext) {
        for (ordinal, window_id) in PENDING.take() {
            adopt(ctx, window_id, ordinal);
        }
    }

    fn slots() -> std::sync::MutexGuard<'static, Vec<(u32, isize)>> {
        SLOTS.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn live(raw: isize) -> Option<HWND> {
        if raw == 0 {
            return None;
        }
        let h = HWND(raw as *mut core::ffi::c_void);
        unsafe { IsWindow(Some(h)) }.as_bool().then_some(h)
    }

    pub(super) fn adopt(ctx: &warpui::AppContext, window_id: warpui::WindowId, ordinal: u32) {
        let Some(window) = ctx.windows().platform_window(window_id) else {
            return;
        };
        let Some(raw) = warpui::windowing::winit::windows::native_hwnd(&*window) else {
            PENDING.with_borrow_mut(|p| p.push((ordinal, window_id)));
            return;
        };
        {
            let mut slots = slots();
            slots.retain(|&(n, _)| n != ordinal);
            slots.push((ordinal, raw));
        }
        let Ok(text) = std::fs::read_to_string(state_file(ordinal)) else {
            return; // 처음 켰다 — 기본 자리
        };
        let Some(saved) = from_json(&text) else {
            log::warn!("window-place: 저장값을 못 읽었다 — 기본 자리에 띄운다");
            return;
        };
        let target = fit(saved.rect, &work_areas());
        if target != saved.rect {
            log::info!("window-place: 저장 자리가 모니터 밖이라 옮겼다 {saved:?} → {target:?}");
        }
        apply(HWND(raw as *mut core::ffi::c_void), target, saved.maximized);
    }

    pub(super) fn save_now() {
        let all: Vec<(u32, isize)> = slots().clone();
        for (ordinal, raw) in all {
            save(ordinal, raw);
        }
    }

    pub(super) fn save_one(ordinal: u32) {
        let raw = slots().iter().find(|&&(n, _)| n == ordinal).map(|&(_, raw)| raw);
        if let Some(raw) = raw {
            save(ordinal, raw);
        }
    }

    pub(super) fn forget(ordinal: u32) {
        slots().retain(|&(n, _)| n != ordinal);
        PENDING.with_borrow_mut(|p| p.retain(|&(n, _)| n != ordinal));
    }

    fn save(ordinal: u32, raw: isize) {
        let Some(h) = live(raw) else {
            return;
        };
        let Some(p) = read(h) else {
            return;
        };
        if let Err(e) = base::atomicfile::write(&state_file(ordinal), &to_json(&p)) {
            log::warn!("window-place: 저장 실패: {e}");
        }
    }

    /// 지금 연결된 모니터들의 작업 영역(화면 좌표 · 물리 픽셀).
    fn work_areas() -> Vec<Rect> {
        unsafe extern "system" fn each(
            monitor: HMONITOR,
            _: HDC,
            _: *mut RECT,
            data: LPARAM,
        ) -> BOOL {
            let out = unsafe { &mut *(data.0 as *mut Vec<Rect>) };
            let mut info = MONITORINFO {
                cbSize: std::mem::size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            if unsafe { GetMonitorInfoW(monitor, &mut info) }.as_bool() {
                let r = info.rcWork;
                out.push(Rect::new(r.left, r.top, r.right, r.bottom));
            }
            BOOL(1)
        }
        let mut out: Vec<Rect> = Vec::new();
        unsafe {
            let _ = EnumDisplayMonitors(
                None,
                None,
                Some(each),
                LPARAM(&mut out as *mut Vec<Rect> as isize),
            );
        }
        out
    }

    /// `WINDOWPLACEMENT` 의 사각형은 **작업 영역 좌표**다(주 모니터 작업 영역의 왼쪽 위가
    /// 원점). 작업 표시줄이 위·왼쪽에 있으면 화면 좌표와 그만큼 갈린다 — 그 차이.
    fn workspace_offset() -> (i32, i32) {
        let mut info = MONITORINFO {
            cbSize: std::mem::size_of::<MONITORINFO>() as u32,
            ..Default::default()
        };
        let primary = unsafe { MonitorFromPoint(POINT { x: 0, y: 0 }, MONITOR_DEFAULTTOPRIMARY) };
        if unsafe { GetMonitorInfoW(primary, &mut info) }.as_bool() {
            (
                info.rcWork.left - info.rcMonitor.left,
                info.rcWork.top - info.rcMonitor.top,
            )
        } else {
            (0, 0)
        }
    }

    fn read(h: HWND) -> Option<Placement> {
        let mut wp = WINDOWPLACEMENT {
            length: std::mem::size_of::<WINDOWPLACEMENT>() as u32,
            ..Default::default()
        };
        unsafe { GetWindowPlacement(h, &mut wp) }.ok()?;
        let (dx, dy) = workspace_offset();
        let r = wp.rcNormalPosition;
        let rect = Rect::new(r.left + dx, r.top + dy, r.right + dx, r.bottom + dy);
        let show = wp.showCmd as i32;
        let maximized = show == SW_SHOWMAXIMIZED.0
            || (show == SW_SHOWMINIMIZED.0 && wp.flags.0 & WPF_RESTORETOMAXIMIZED.0 != 0);
        Some(Placement { rect, maximized })
    }

    fn apply(h: HWND, rect: Rect, maximized: bool) {
        let mut wp = WINDOWPLACEMENT {
            length: std::mem::size_of::<WINDOWPLACEMENT>() as u32,
            ..Default::default()
        };
        if unsafe { GetWindowPlacement(h, &mut wp) }.is_err() {
            return;
        }
        let (dx, dy) = workspace_offset();
        wp.rcNormalPosition = RECT {
            left: rect.left - dx,
            top: rect.top - dy,
            right: rect.right - dx,
            bottom: rect.bottom - dy,
        };
        wp.flags = Default::default();
        wp.showCmd = if maximized { SW_SHOWMAXIMIZED.0 as u32 } else { SW_SHOWNORMAL.0 as u32 };
        if let Err(e) = unsafe { SetWindowPlacement(h, &wp) } {
            log::warn!("window-place: SetWindowPlacement 실패: {e}");
            return;
        }
        // 배율이 다른 모니터로 건너가면 OS 가 WM_DPICHANGED 로 크기를 다시 매긴다 — 이제
        // 그 모니터 위에 있으니 한 번 더 놓으면 적어 둔 물리 크기 그대로 선다.
        if !maximized {
            let _ = unsafe {
                SetWindowPos(
                    h,
                    None,
                    rect.left,
                    rect.top,
                    rect.width(),
                    rect.height(),
                    SWP_NOZORDER | SWP_NOACTIVATE,
                )
            };
        }
    }
}

#[cfg(not(windows))]
mod native {
    pub(super) fn adopt(_ctx: &warpui::AppContext, _window_id: warpui::WindowId, _ordinal: u32) {}
    pub(super) fn adopt_pending(_ctx: &warpui::AppContext) {}
    pub(super) fn save_now() {}
    pub(super) fn save_one(_ordinal: u32) {}
    pub(super) fn forget(_ordinal: u32) {}
}

#[cfg(test)]
mod tests {
    use super::*;

    const FHD: Rect = Rect { left: 0, top: 0, right: 1920, bottom: 1040 };
    const RIGHT: Rect = Rect { left: 1920, top: 0, right: 3840, bottom: 1040 };

    #[test]
    fn a_window_inside_a_monitor_stays_put() {
        let r = Rect::new(100, 100, 900, 700);
        assert_eq!(fit(r, &[FHD]), r);
    }

    #[test]
    fn a_window_flush_with_the_edge_is_not_nudged_by_its_invisible_border() {
        // 왼쪽·위 가장자리에 붙인 창 — 외곽은 보이지 않는 테두리만큼 화면 밖이다.
        let r = Rect::new(-7, 0, 793, 600);
        assert_eq!(fit(r, &[FHD]), r);
    }

    #[test]
    fn a_window_spanning_two_monitors_stays_put() {
        let r = Rect::new(1500, 100, 2500, 800);
        assert_eq!(fit(r, &[FHD, RIGHT]), r);
    }

    #[test]
    fn a_window_on_a_detached_monitor_comes_back_to_the_nearest_one() {
        // 오른쪽 모니터에 두고 끈 뒤 그 모니터를 뗐다.
        let r = Rect::new(2200, 200, 3000, 800);
        let got = fit(r, &[FHD]);
        assert_eq!((got.width(), got.height()), (800, 600), "크기는 그대로");
        assert_eq!(got, Rect::new(1120, 200, 1920, 800), "오른쪽 끝에 붙어 들어온다");
    }

    #[test]
    fn a_partly_offscreen_window_is_pulled_fully_inside() {
        let r = Rect::new(1500, 600, 2300, 1200);
        assert_eq!(fit(r, &[FHD]), Rect::new(1120, 440, 1920, 1040));
    }

    #[test]
    fn a_window_far_away_goes_to_the_closest_monitor() {
        let left = Rect::new(-1920, 0, 0, 1080);
        let r = Rect::new(-5000, -3000, -4200, -2400);
        let got = fit(r, &[FHD, left]);
        assert_eq!(got, Rect::new(-1920, 0, -1120, 600));
    }

    #[test]
    fn a_window_bigger_than_the_monitor_is_shrunk_to_it() {
        let r = Rect::new(3000, 0, 6000, 2000);
        assert_eq!(fit(r, &[FHD]), FHD);
    }

    #[test]
    fn no_monitor_information_leaves_the_rect_alone() {
        let r = Rect::new(5000, 5000, 5800, 5600);
        assert_eq!(fit(r, &[]), r);
    }

    #[test]
    fn placement_round_trips_through_json() {
        let p = Placement { rect: Rect::new(-1500, 30, -300, 900), maximized: true };
        assert_eq!(from_json(&to_json(&p)), Some(p));
    }

    #[test]
    fn each_window_ordinal_has_its_own_file_and_the_first_keeps_the_old_name() {
        // pytmux-794 S2 — 창마다 따로 적는다. 순번 0 이 종전 파일을 그대로 써야 창 하나만 쓰던
        // 사용자의 기억(pytmux-690)이 이어진다.
        let first = state_file(0);
        assert_eq!(first.file_name().and_then(|n| n.to_str()), Some("gui-window.json"));
        let second = state_file(1);
        assert_eq!(second.file_name().and_then(|n| n.to_str()), Some("gui-window-1.json"));
        assert_eq!(first.parent(), second.parent(), "같은 상태 디렉터리라야 한다");
        // 이름에서 순번이 되돌아온다(같은 표 한 곳 — `base::multi_window`).
        for n in [0u32, 1, 5] {
            let name = state_file(n).file_name().unwrap().to_str().unwrap().to_owned();
            assert_eq!(base::multi_window::place_ordinal(&name), Some(n));
        }
    }

    #[test]
    fn broken_or_tiny_saved_values_are_ignored() {
        assert_eq!(from_json(""), None);
        assert_eq!(from_json("{not json"), None);
        assert_eq!(from_json(r#"{"left":0,"top":0}"#), None);
        assert_eq!(from_json(r#"{"left":0,"top":0,"right":50,"bottom":40}"#), None);
        // 최대화 칸이 없으면 보통 상태다.
        let p = from_json(r#"{"left":0,"top":0,"right":800,"bottom":600}"#).unwrap();
        assert!(!p.maximized);
    }
}
