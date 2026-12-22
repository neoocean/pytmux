//! 애니메이션 상태 · 픽셀 섞기 · 자동 재생 시계. 규칙의 까닭은 정본 `kittygfx.py` ★ 애니메이션 ·
//! ★ 자동 재생.

use std::sync::Arc;

use super::{Bitmap, GfxError, MAX_BLEND_PIXELS, MAX_LIVE_ANIMS, MIN_ANIM_GAP, Result};

/// 그림 한 장의 애니메이션 상태. 프레임 번호는 1 부터이고 1 번 = 뿌리다.
#[derive(Debug)]
pub struct Anim {
    /// 2 번째부터의 프레임 — 각자 완성된 RGBA 한 장, 뿌리와 같은 크기.
    pub frames: Vec<Arc<Bitmap>>,
    /// `gaps[k-1]` = k 번 프레임 간격(ms) · 0 = 재생이 건너뛰는 프레임. 길이는 늘 [`Anim::count`].
    pub gaps: Vec<i64>,
    pub current: usize,
    /// 0 = 아직 안 정함 · 1 정지 · 2 로딩 · 3 재생.
    pub state: u8,
    /// 0 = 끝없음 · n = n 번.
    pub max_loops: i64,
    /// 지금까지 돈 횟수.
    pub loops: i64,
    /// 지금 프레임이 보이기 시작한 때(`Ctx::now` 의 시계).
    pub shown_at: f64,
}

impl Default for Anim {
    fn default() -> Self {
        Self {
            frames: Vec::new(),
            gaps: vec![0],
            current: 1,
            state: 0,
            max_loops: 0,
            loops: 0,
            shown_at: 0.0,
        }
    }
}

impl Anim {
    pub fn count(&self) -> usize {
        1 + self.frames.len()
    }

    pub(crate) fn gap(&self, k: usize) -> i64 {
        k.checked_sub(1).and_then(|i| self.gaps.get(i)).copied().unwrap_or(0)
    }

    fn done(&self) -> bool {
        self.max_loops != 0 && self.loops >= self.max_loops
    }

    /// 자동 재생 대상인가(그려졌나는 엔진이 따로 본다).
    pub fn running(&self) -> bool {
        matches!(self.state, 2 | 3)
            && !self.frames.is_empty()
            && !self.done()
            && self.gaps.iter().any(|g| *g != 0)
    }

    /// 다음에 보일 프레임. 로딩이 마지막에서 기다리거나 반복을 다 돌았으면 `None`.
    pub(crate) fn advance(&mut self) -> Option<usize> {
        let n = self.count();
        let mut k = self.current;
        for _ in 0..n {
            k = k % n + 1;
            if k == 1 {
                if self.state == 2 {
                    return None;
                }
                self.loops += 1;
                if self.done() {
                    return None;
                }
            }
            if self.gap(k) != 0 {
                return Some(k);
            }
        }
        None
    }

    /// 지금 프레임이 끝나는 때.
    pub(crate) fn due(&self) -> f64 {
        self.shown_at + self.gap(self.current) as f64 / 1000.0
    }
}

pub(crate) fn rgb_to_rgba(rgb: &[u8]) -> Vec<u8> {
    rgb.chunks_exact(3).flat_map(|p| [p[0], p[1], p[2], 255]).collect()
}

/// 얹을 원본 — 폭 `w` 픽셀, 픽셀당 `bpp`(3 또는 4) 바이트.
pub(crate) struct Src<'a> {
    pub data: &'a [u8],
    pub w: i64,
    pub bpp: i64,
}

/// `src` 의 사각형(`from` 에서 `size`)을 RGBA 캔버스 `dst`(`dim`)의 `to` 에 얹는다. 캔버스 밖은
/// 잘린다. 원본 사각형은 원본 안이라고 부르는 쪽이 보장한다. `blend` 면 스트레이트 알파 over.
pub(crate) fn blit(
    dst: &mut [u8],
    dim: (i64, i64),
    src: &Src,
    from: (i64, i64),
    to: (i64, i64),
    size: (i64, i64),
    blend: bool,
) -> Result<()> {
    let w = size.0.min(dim.0 - to.0);
    let h = size.1.min(dim.1 - to.1);
    if w <= 0 || h <= 0 {
        return Ok(());
    }
    let src_row = |j: i64| {
        let at = ((from.1 + j) * src.w + from.0) * src.bpp;
        &src.data[at as usize..(at + w * src.bpp) as usize]
    };
    let blend = blend && src.bpp == 4;
    if blend {
        // 쓰기 전에 센다 — 넘으면 캔버스를 건드리지 않고 거절한다.
        let semi: usize = (0..h)
            .map(|j| src_row(j).chunks_exact(4).filter(|p| !matches!(p[3], 0 | 255)).count())
            .sum();
        if semi > MAX_BLEND_PIXELS {
            return Err(GfxError::new("EFBIG", "too many translucent pixels to blend"));
        }
    }
    for j in 0..h {
        let at = ((to.1 + j) * dim.0 + to.0) * 4;
        let out = &mut dst[at as usize..(at + w * 4) as usize];
        let row = src_row(j);
        if src.bpp == 3 {
            for (d, s) in out.chunks_exact_mut(4).zip(row.chunks_exact(3)) {
                d[..3].copy_from_slice(s);
                d[3] = 255;
            }
        } else if !blend {
            out.copy_from_slice(row);
        } else {
            for (d, s) in out.chunks_exact_mut(4).zip(row.chunks_exact(4)) {
                match s[3] {
                    0 => {}
                    255 => d.copy_from_slice(s),
                    sa => blend_px(d, s, u32::from(sa)),
                }
            }
        }
    }
    Ok(())
}

fn blend_px(d: &mut [u8], s: &[u8], sa: u32) {
    let da = u32::from(d[3]);
    let oa = sa * 255 + da * (255 - sa); // 결과 알파 × 255
    let k = da * (255 - sa);
    for c in 0..3 {
        d[c] = ((u32::from(s[c]) * sa * 255 + u32::from(d[c]) * k + oa / 2) / oa) as u8;
    }
    d[3] = ((oa + 127) / 255) as u8;
}

/// 자동 재생 시계 — 서버 전체에 하나. 정본 `AnimTimer` 에서 루프(`call_later`)를 떼어 낸 상태
/// 기계다: 서버는 [`AnimTimer::due`] 까지 자고 [`AnimTimer::fire`] 를 부른다.
///
/// 패널은 [`AnimTimer::wake`] 로 들어오고, `fire` 의 `step` 이 `None` 을 돌려주면 스스로 빠진다.
#[derive(Debug)]
pub struct AnimTimer<K> {
    panes: Vec<K>,
    due: Option<f64>,
    last: Option<f64>,
}

impl<K> Default for AnimTimer<K> {
    fn default() -> Self {
        Self { panes: Vec::new(), due: None, last: None }
    }
}

impl<K: PartialEq> AnimTimer<K> {
    const FLOOR: f64 = MIN_ANIM_GAP as f64 / 1000.0;

    pub fn new() -> Self {
        Self::default()
    }

    /// 걸린 타이머가 깨는 시각. 빈 시계는 `None`.
    pub fn due(&self) -> Option<f64> {
        self.due
    }

    pub fn len(&self) -> usize {
        self.panes.len()
    }

    pub fn is_empty(&self) -> bool {
        self.panes.is_empty()
    }

    /// 그 패널을 보게 한다 — 걸린 타이머가 더 늦으면 당긴다(하한 안에서).
    pub fn wake(&mut self, pane: K, now: f64) {
        if !self.panes.contains(&pane) {
            self.panes.push(pane);
        }
        let at = self.last.map_or(now, |l| now.max(l + Self::FLOOR));
        if self.due.is_none_or(|d| d > at) {
            self.due = Some(at);
        }
    }

    pub fn close(&mut self) {
        self.panes.clear();
        self.due = None;
    }

    /// 깰 때가 됐다. `step(패널, 남은 그림 수)` 가 할 일:
    /// - 패널이 트리에서 사라졌거나 엔진이 없다 → `None`
    /// - 그림을 그릴 클라가 보고 있다 → `engine.anim_step(alt, now, budget).1`
    /// - 안 보인다 → `engine.anim_live(alt).then_some(ANIM_IDLE_POLL)`
    pub fn fire(&mut self, now: f64, mut step: impl FnMut(&K, &mut usize) -> Option<f64>) {
        self.last = Some(now);
        let mut budget = MAX_LIVE_ANIMS;
        let mut next: Option<f64> = None;
        self.panes.retain(|p| match step(p, &mut budget) {
            Some(wait) => {
                next = Some(next.map_or(wait, |n| n.min(wait)));
                true
            }
            None => false,
        });
        self.due = next.map(|n| now + n.max(Self::FLOOR));
    }
}
