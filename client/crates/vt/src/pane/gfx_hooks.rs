//! 그림 엔진의 자리. 패널은 이 특성으로만 부른다 — 진짜 엔진을 잇는 것은 `gfx_engine.rs` 다.
//! 메서드는 정본 `kittygfx.ImageEngine` 에서 패널이 부르는 것과 하나씩 맞는다.
//!
//! 전부 기본 구현이 있다 — 붙지 않은 패널은 그림 시퀀스를 삼킨다.

use serde_json::Value;

use super::PaneCore;
use crate::gfx::ImageEngine;
use crate::screen::{RowRef, Screen};

/// 명령이 온 순간의 화면 사정.
#[derive(Clone, Copy, Debug)]
pub struct GfxCtx {
    pub alt: bool,
    pub x: usize,
    pub y: usize,
    pub scrolled: u64,
    pub lines: usize,
    pub columns: usize,
    /// 지금 그림을 그릴 클라가 붙어 있나.
    pub display_ok: bool,
    /// 셀의 (폭, 높이) 픽셀. 아무도 안 알렸으면 `None`.
    pub cell_px: Option<(u32, u32)>,
    /// 패널 시계(초).
    pub now: f64,
}

#[derive(Clone, Default, Debug, PartialEq, Eq)]
pub struct GfxOutcome {
    /// 앱에게 돌려줄 글.
    pub reply: Option<String>,
    /// 놓은 그림의 (열, 행) — 커서를 그만큼 옮긴다.
    pub advance: Option<(usize, usize)>,
}

pub trait PaneGfx: Send {
    /// 배치도 그림도 없나.
    fn is_empty(&self) -> bool {
        true
    }
    /// APC `G` 본문 하나.
    fn apc(&mut self, _body: &str, _cut: bool, _ctx: &GfxCtx) -> GfxOutcome {
        GfxOutcome::default()
    }
    /// DCS `q` 머리. 참이면 본문이 [`sixel_feed`](Self::sixel_feed) 로 온다.
    fn sixel_begin(&mut self, _params: &[u32]) -> bool {
        false
    }
    fn sixel_feed(&mut self, _data: &str) {}
    /// 본문이 끝났다 — 놓은 그림의 행 수. `clip_rows` 가 0 이 아니면 그 높이에서 자른다.
    fn sixel_finish(&mut self, _ctx: &GfxCtx, _clip_rows: usize) -> Option<usize> {
        None
    }
    fn has_sixel(&self, _alt: bool) -> bool {
        false
    }
    /// 글·지우기가 덮은 칸의 sixel 을 지운다. 그 화면에 sixel 이 남았으면 참.
    fn clear_sixel_area(&mut self, _alt: bool, _r0: u64, _r1: u64, _c0: usize, _c1: usize) -> bool {
        false
    }
    fn scroll_down(&mut self, _alt: bool, _scrolled: u64, _top: usize, _bottom: usize, _n: usize) {}
    fn scroll_up_region(&mut self, _alt: bool, _scrolled: u64, _top: usize, _bottom: usize, _n: usize) {}
    fn region_scroll_up(&mut self, _alt: bool, _scrolled: u64, _top: usize, _bottom: usize, _n: usize) {}
    fn clear_display(&mut self, _alt: bool, _scrolled: u64, _lines: usize, _history: bool) {}
    /// 스크롤백 밖으로 밀려난 배치를 푼다.
    fn prune(&mut self, _alt: bool, _scrolled: u64, _history_len: usize) {}
    fn drop_alt(&mut self) {}
    /// RIS · 새 셸.
    fn reset(&mut self) {}
    /// 그림이 서는 플레이스홀더 칸(오름차순). 없으면 `None`.
    fn placeholder_blanks(&self, _alt: bool, _row: RowRef<'_>, _cols: usize) -> Option<Vec<usize>> {
        None
    }
    /// 가상 배치 집합의 지문 — 바뀌면 행을 전부 다시 만든다.
    fn placeholder_sig(&self, _alt: bool) -> u64 {
        0
    }
    /// 재시작에 넘길 값. `budget` 은 서버 전체가 나눠 쓰는 남은 바이트다.
    fn export_state(&self, _main: u64, _alt: Option<u64>, _budget: &mut usize) -> Option<Value> {
        None
    }
    /// 되살렸으면 참.
    fn restore_state(&mut self, _state: &Value, _main: u64, _alt: Option<u64>) -> bool {
        false
    }
    /// `now`(패널 시계)를 받는 [`restore_state`](Self::restore_state) — 되살린 애니메이션의 첫 차례를 잰다.
    fn restore_state_at(&mut self, state: &Value, main: u64, alt: Option<u64>, _now: f64) -> bool {
        self.restore_state(state, main, alt)
    }
    /// 지난번 물은 뒤 그림 명령이 왔고 애니메이션 그림이 있나(자동 재생 시계를 깨울 때).
    fn take_anim_wake(&mut self) -> bool {
        false
    }
    /// 와이어·애니메이션을 읽을 진짜 엔진.
    fn engine(&self) -> Option<&ImageEngine> {
        None
    }
    fn engine_mut(&mut self) -> Option<&mut ImageEngine> {
        None
    }
}

impl PaneCore {
    /// 그림 엔진을 붙인다.
    pub fn set_gfx(&mut self, gfx: Option<Box<dyn PaneGfx>>) {
        self.gfx = gfx;
        self.arm_gfx();
    }

    pub fn gfx(&self) -> Option<&dyn PaneGfx> {
        self.gfx.as_deref()
    }

    pub fn gfx_mut(&mut self) -> Option<&mut (dyn PaneGfx + 'static)> {
        self.gfx.as_deref_mut()
    }

    /// 그림을 그릴 클라가 있나. DA1 이 sixel 을 광고할지도 이것이 정한다.
    pub fn set_gfx_display_ok(&mut self, on: bool) {
        self.gfx_display_ok = on;
    }

    /// 셀 픽셀 크기. 바뀌었으면 참 — 부른 쪽이 PTY 크기를 다시 알린다.
    pub fn set_cell_px(&mut self, px: Option<(u32, u32)>) -> bool {
        let changed = self.cell_px != px;
        self.cell_px = px;
        changed
    }

    /// `TIOCSWINSZ` 의 픽셀 칸. 셀 크기를 모르면 `None`.
    pub fn winsize_pixels(&self) -> Option<(u32, u32)> {
        let (w, h) = self.cell_px?;
        Some(((self.cols as u32).saturating_mul(w), (self.rows as u32).saturating_mul(h)))
    }

    /// 화면이 엔진에 알려야 할 것을 켠다 — 그림이 없는 패널은 뜨거운 길에서 아무것도 안 낸다.
    fn arm_gfx(&mut self) {
        let Some(g) = &self.gfx else {
            self.main.watch_scroll = false;
            self.main.watch_overwrite = false;
            return;
        };
        let any = !g.is_empty();
        let arm = |s: &mut Screen, alt: bool| {
            s.watch_scroll |= any;
            s.watch_overwrite |= any && g.has_sixel(alt);
        };
        arm(&mut self.main, false);
        if let Some(alt) = &mut self.alt {
            arm(alt, true);
        }
    }

    fn gfx_ctx(&self) -> GfxCtx {
        let s = self.screen();
        let c = s.cursor();
        GfxCtx {
            alt: self.alt_active(),
            x: c.x,
            y: c.y,
            scrolled: s.scrolled(),
            lines: s.lines(),
            columns: s.columns(),
            display_ok: self.gfx_display_ok,
            cell_px: self.cell_px,
            now: self.now(),
        }
    }

    pub(super) fn on_apc(&mut self, body: &str, cut: bool) {
        let ctx = self.gfx_ctx();
        let Some(g) = &mut self.gfx else { return };
        let out = g.apc(body, cut, &ctx);
        self.arm_gfx();
        if let Some(r) = out.reply {
            self.reply(r.as_bytes(), false);
        }
        if let Some((cols, rows)) = out.advance {
            for _ in 1..rows {
                self.screen_mut().index();
                self.settle();
            }
            self.screen_mut().advance_after_image(cols);
        }
    }

    pub(super) fn on_sixel_end(&mut self) {
        let mut ctx = self.gfx_ctx();
        let fixed = self.screen().sixel_display_mode();
        if fixed {
            (ctx.x, ctx.y) = (0, 0);
        }
        let Some(g) = &mut self.gfx else { return };
        let Some(rows) = g.sixel_finish(&ctx, if fixed { ctx.lines } else { 0 }) else { return };
        self.arm_gfx();
        if fixed {
            return;
        }
        // 커서는 그림 아래 줄의 0열로 간다(tmux 와 같다).
        for _ in 0..rows {
            self.screen_mut().index();
            self.settle();
        }
        let s = self.screen_mut();
        s.carriage_return();
        s.mark_cursor_row();
    }

    pub(super) fn gfx_prune(&mut self) {
        let Some(g) = self.gfx.as_mut().filter(|g| !g.is_empty()) else { return };
        g.prune(false, self.main.scrolled(), self.main.history_len());
        if let Some(alt) = &self.alt {
            g.prune(true, alt.scrolled(), 0);
        }
    }

    pub(super) fn gfx_export(&self, budget: &mut usize) -> Option<Value> {
        let g = self.gfx.as_ref().filter(|g| !g.is_empty())?;
        g.export_state(self.main.scrolled(), self.alt.as_ref().map(Screen::scrolled), budget)
    }

    pub(super) fn gfx_restore(&mut self, state: &Value) {
        let (alt, now) = (self.alt.as_ref().map(Screen::scrolled), self.now());
        let Some(g) = &mut self.gfx else { return };
        if state.is_object() && g.restore_state_at(state, self.main.scrolled(), alt, now) {
            self.gfx_prune();
            self.arm_gfx();
            self.dirty = true;
        }
    }
}
