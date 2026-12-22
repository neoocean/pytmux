//! [`ImageEngine`] 을 패널의 그림 자리([`PaneGfx`])에 잇고, 서버가 읽을 그림 와이어를 낸다.
//! 정본 `model.Pane` 의 `gfx_*` 와 `serverio` 가 `pane.gfx` 에서 바로 부르던 것.
//!
//! 서버가 한 프레임에 하는 일: `render` 뒤 [`PaneCore::gfx_wire`] 로 배치를 읽어 앞서 보낸 것과 다르면
//! 처음 보는 해시마다 [`PaneCore::gfx_image`] 로 `img-put` 을, 이어서 `img-place` 를 보낸다. `img-get`
//! 에는 같은 `gfx_image` 로 `img-data` 를 답한다(메시지는 `crate::gfx::img_*_msg`).

use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::Arc;

use serde_json::Value;

use super::{GfxCtx, GfxOutcome, Pane, PaneCore, PaneGfx, PaneOptions};
use crate::gfx::placeholder::{PLACEHOLDER, PhCell, PhColor};
use crate::gfx::sixel::SixelDecoder;
use crate::gfx::{Bitmap, ByteBudget, Ctx, DEFAULT_CELL_PX, ImageEngine, WirePlacement};
use crate::screen::{CellText, RowRef};

struct EngineGfx {
    engine: ImageEngine,
    /// 지금 받고 있는 sixel 본문.
    sixel: Option<SixelDecoder>,
    anim_wake: bool,
}

fn int<T: TryInto<i64>>(n: T) -> i64 {
    n.try_into().unwrap_or(i64::MAX)
}

fn cell_px(px: Option<(u32, u32)>) -> (i64, i64) {
    px.map_or(DEFAULT_CELL_PX, |(w, h)| (w.into(), h.into()))
}

fn engine_ctx(c: &GfxCtx) -> Ctx {
    Ctx {
        alt: c.alt,
        x: int(c.x),
        y: int(c.y),
        scrolled: int(c.scrolled),
        lines: int(c.lines),
        columns: int(c.columns),
        display_ok: c.display_ok,
        cell_px: cell_px(c.cell_px),
        now: c.now,
    }
}

/// 행의 플레이스홀더 칸들.
fn placeholder_cells(row: RowRef<'_>, cols: usize) -> Vec<PhCell> {
    row.cells()
        .take(cols)
        .enumerate()
        .filter(|(_, (t, _))| t.first() == Some(PLACEHOLDER))
        .filter_map(|(x, (t, s))| {
            let color = |c: crate::screen::attrs::Color| PhColor::from_name(&c.canon());
            let mut one = [0; 4];
            let text = match t {
                CellText::Cluster(s) => s,
                CellText::Char(c) => c.encode_utf8(&mut one),
                CellText::Stub => return None,
            };
            PhCell::parse(int(x), text, color(s.fg), color(s.ul_color))
        })
        .collect()
}

impl PaneGfx for EngineGfx {
    fn is_empty(&self) -> bool {
        self.engine.is_empty()
    }

    fn apc(&mut self, body: &str, cut: bool, ctx: &GfxCtx) -> GfxOutcome {
        let out = self.engine.handle(body, &engine_ctx(ctx), cut);
        self.anim_wake |= self.engine.has_anim();
        let size = |n: i64| usize::try_from(n).unwrap_or(0);
        GfxOutcome { reply: out.reply, advance: out.cursor.map(|m| (size(m.cols), size(m.rows))) }
    }

    fn sixel_begin(&mut self, params: &[u32]) -> bool {
        let params: Vec<i64> = params.iter().map(|&p| p.into()).collect();
        self.sixel = Some(SixelDecoder::new(&params));
        true
    }

    fn sixel_feed(&mut self, data: &str) {
        if let Some(d) = &mut self.sixel {
            d.feed(data.as_bytes());
        }
    }

    fn sixel_finish(&mut self, ctx: &GfxCtx, clip_rows: usize) -> Option<usize> {
        // 실패한 그림·칠한 것 없는 본문은 조용히 버린다 — sixel 에는 답할 통로가 없다.
        let img = self.sixel.take()?.finish().ok()??;
        let placed = self.engine.put_sixel(img.width, img.height, img.rgba, &engine_ctx(ctx), int(clip_rows));
        usize::try_from(placed.ok()?.1).ok()
    }

    fn has_sixel(&self, alt: bool) -> bool {
        self.engine.has_sixel(alt)
    }

    fn clear_sixel_area(&mut self, alt: bool, r0: u64, r1: u64, c0: usize, c1: usize) -> bool {
        self.engine.clear_sixel_area(alt, int(r0), int(r1), int(c0), int(c1))
    }

    fn scroll_down(&mut self, alt: bool, scrolled: u64, top: usize, bottom: usize, n: usize) {
        self.engine.scroll_down(alt, int(scrolled), int(top), int(bottom), int(n));
    }

    fn scroll_up_region(&mut self, alt: bool, scrolled: u64, top: usize, bottom: usize, n: usize) {
        self.engine.scroll_up_region(alt, int(scrolled), int(top), int(bottom), int(n));
    }

    fn region_scroll_up(&mut self, alt: bool, scrolled: u64, top: usize, bottom: usize, n: usize) {
        self.engine.region_scroll_up(alt, int(scrolled), int(top), int(bottom), int(n));
    }

    fn clear_display(&mut self, alt: bool, scrolled: u64, lines: usize, history: bool) {
        self.engine.clear_display(alt, int(scrolled), int(lines), history);
    }

    fn prune(&mut self, alt: bool, scrolled: u64, history_len: usize) {
        self.engine.prune(alt, int(scrolled), int(history_len));
    }

    fn drop_alt(&mut self) {
        self.engine.drop_alt();
    }

    fn reset(&mut self) {
        self.engine.reset();
    }

    fn placeholder_blanks(&self, alt: bool, row: RowRef<'_>, cols: usize) -> Option<Vec<usize>> {
        if !self.engine.has_virtual(alt) {
            return None;
        }
        let cells = placeholder_cells(row, cols);
        if cells.is_empty() {
            return None;
        }
        let blanks = self.engine.placeholder_blanks(alt, &cells, int(cols));
        Some(blanks.into_iter().filter_map(|x| usize::try_from(x).ok()).collect())
    }

    fn placeholder_sig(&self, alt: bool) -> u64 {
        if !self.engine.has_virtual(alt) {
            return 0;
        }
        let mut h = DefaultHasher::new();
        self.engine.placeholder_sig(alt).hash(&mut h);
        h.finish()
    }

    fn export_state(&self, main: u64, alt: Option<u64>, budget: &mut usize) -> Option<Value> {
        self.engine.export_state(int(main), alt.map(int), budget)
    }

    fn restore_state(&mut self, state: &Value, main: u64, alt: Option<u64>) -> bool {
        self.restore_state_at(state, main, alt, 0.0)
    }

    fn restore_state_at(&mut self, state: &Value, main: u64, alt: Option<u64>, now: f64) -> bool {
        let any = self.engine.restore_state(state, int(main), alt.map(int), now) > 0;
        self.anim_wake |= self.engine.has_anim();
        any
    }

    fn take_anim_wake(&mut self) -> bool {
        std::mem::take(&mut self.anim_wake)
    }

    fn engine(&self) -> Option<&ImageEngine> {
        Some(&self.engine)
    }

    fn engine_mut(&mut self) -> Option<&mut ImageEngine> {
        Some(&mut self.engine)
    }
}

impl Pane {
    /// 그림 엔진이 붙은 패널. `budget` 은 서버의 모든 패널이 나눠 쓰는 그림 바이트다
    /// (`ByteBudget::new(MAX_TOTAL_BYTES)` 하나를 돌려쓴다).
    pub fn with_graphics(cols: usize, rows: usize, opts: PaneOptions, budget: Arc<ByteBudget>) -> Pane {
        let mut p = Pane::new(cols, rows, opts);
        p.enable_graphics(budget);
        p
    }
}

impl PaneCore {
    /// 그림 엔진을 새로 붙인다(있던 그림은 버린다). 안 붙인 패널은 그림 시퀀스를 삼킨다.
    pub fn enable_graphics(&mut self, budget: Arc<ByteBudget>) {
        self.set_gfx(Some(Box::new(EngineGfx { engine: ImageEngine::new(budget), sixel: None, anim_wake: false })));
    }

    fn engine(&self) -> Option<&ImageEngine> {
        self.gfx.as_ref()?.engine()
    }

    /// 지금 보이는 화면의 배치 — 마지막 [`render`](Self::render) 의 창과 위아래 한 화면 여유. `row` 는 그
    /// 프레임의 `top` 과 같은 절대 행이다.
    pub fn gfx_wire(&self) -> Vec<WirePlacement> {
        let (top, lines) = (int(self.last_top), int(self.screen().lines()));
        let mut out = self.gfx_placements(top, lines);
        out.extend(self.gfx_placeholders(top - lines, top + 2 * lines));
        out
    }

    /// 절대 행 `top` 에서 `lines` 줄인 창(과 위아래 `lines` 줄 여유)에 걸치는 배치. 접힌 보기는
    /// 스크롤백 전체(`0`, 전체 줄 수)를 읽는다.
    pub fn gfx_placements(&self, top: i64, lines: i64) -> Vec<WirePlacement> {
        let s = self.screen();
        self.engine().map_or_else(Vec::new, |e| {
            e.wire_placements(self.alt_active(), int(s.scrolled()), int(s.history_len()), top, lines)
        })
    }

    /// 절대 행 `[lo, hi)` 의 유니코드 플레이스홀더 칸이 그리는 배치.
    pub fn gfx_placeholders(&self, lo: i64, hi: i64) -> Vec<WirePlacement> {
        let (s, alt) = (self.screen(), self.alt_active());
        let Some(e) = self.engine().filter(|e| e.has_virtual(alt)) else { return Vec::new() };
        let cols = s.columns();
        let rows = (lo.max(0)..hi.min(int(s.history_len() + s.lines()))).filter_map(|y| {
            let cells = placeholder_cells(s.abs_row(usize::try_from(y).ok()?)?, cols);
            (!cells.is_empty()).then_some((y, cells))
        });
        e.wire_placeholders(alt, rows, int(cols), cell_px(self.cell_px))
    }

    /// 해시로 그림을 찾는다(두 화면 · 애니메이션 프레임 포함). `img-put` 과 `img-get` 의 답이 쓴다.
    pub fn gfx_image(&self, hash: &str) -> Option<Arc<Bitmap>> {
        self.engine()?.image_by_hash(hash)
    }

    /// 지난번 물은 뒤 그림 명령이 왔고 애니메이션 그림이 있나 — 참이면 서버가 시계
    /// ([`AnimTimer::wake`](crate::gfx::AnimTimer::wake))를 깨운다.
    pub fn take_gfx_anim_wake(&mut self) -> bool {
        self.gfx.as_mut().is_some_and(|g| g.take_anim_wake())
    }

    /// 보이는 화면의 애니메이션을 한 걸음 — (바뀌었나, 다음 차례까지 초). `budget` 은 시계 한 번이
    /// 넘길 수 있는 남은 그림 수다.
    pub fn gfx_anim_step(&mut self, budget: &mut usize) -> (bool, Option<f64>) {
        let (alt, now) = (self.alt_active(), self.now());
        let engine = self.gfx.as_mut().and_then(|g| g.engine_mut());
        engine.map_or((false, None), |e| e.anim_step(alt, now, budget))
    }

    /// 보이는 화면에 돌릴 애니메이션이 있나(아무도 안 보는 패널의 시계가 묻는다).
    pub fn gfx_anim_live(&self) -> bool {
        self.engine().is_some_and(|e| e.anim_live(self.alt_active()))
    }
}
